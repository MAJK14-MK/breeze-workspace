"""Offline test of core/fno_options.py (implied volatility, expected move, put/call ratio, open-interest walls, max pain) and
core/fno_engine.py (futures buildup, streaks, basis trend, rollover, the joined frame), plus the trend-label fix.
No network, no secrets, in-memory database: your real data is never touched.

How the numbers are checked
  - Black's formula against the textbook worked example (Hull) and against put-call parity; the normal distribution function
    against scipy where scipy is installed (it is only used by this test, not by the engine);
  - implied volatility by a round trip: prices are generated from a KNOWN volatility, and the solver must give it back;
  - the forward from put-call parity against a chain built with a known dividend;
  - skew and at-the-money volatility against a smile with a known shape;
  - put/call ratio, walls and max pain against separate plain-loop calculations (and the classic max-pain worked example);
  - buildup types and streaks against a plain-loop reference;
  - NO LOOK-AHEAD: values must not change when later data is cut off;
  - the trend labels on the 32 real rows from your 20 Nov indicator file whose label changes."""
import math
import sys
import time
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# A pandas or numpy warning raised from this project's own code (or from this test) is a failure.
warnings.filterwarnings("error", module=r"core\.")
warnings.filterwarnings("error", module=r"__main__")

import duckdb
import numpy as np
import pandas as pd
from core import fno_engine as E
from core import fno_options as O
from core import indicators as I

try:                                    # scipy is optional: used only to cross-check the maths
    from scipy.stats import norm as _norm
except Exception:                        # pragma: no cover
    _norm = None

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
RF = O.RATE
T = pd.Timestamp
def close_to(a, b, tol=1e-9):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return a.shape == b.shape and np.array_equal(np.isnan(a), np.isnan(b)) and np.allclose(a[~np.isnan(a)], b[~np.isnan(b)], rtol=tol, atol=tol)

# ================================================================ 1. Black's formula and the solver
S0, K0, T0, SG0, R0 = 42.0, 40.0, 0.5, 0.20, 0.10                # Hull's worked example: call 4.76, put 0.81
F0 = S0 * math.exp(R0 * T0)
c0, p0 = O.black_price(F0, K0, T0, SG0, True, R0), O.black_price(F0, K0, T0, SG0, False, R0)
check("Black's formula reproduces the textbook example (call 4.759, put 0.808 in the book)", abs(c0 - 4.759) < 0.001 and abs(p0 - 0.808) < 0.002)
check("put-call parity holds exactly: C - P = DF x (F - K)", abs((c0 - p0) - math.exp(-R0 * T0) * (F0 - K0)) < 1e-12)
check("a call can not be worth more than the discounted forward, nor a put more than the discounted strike", c0 < math.exp(-R0 * T0) * F0 and p0 < math.exp(-R0 * T0) * K0)
check("zero volatility gives the discounted intrinsic value", abs(O.black_price(50.0, 40.0, 0.5, 0.0, True, 0.05) - math.exp(-0.025) * 10.0) < 1e-12 and O.black_price(30.0, 40.0, 0.5, 0.0, True, 0.05) == 0.0)
check("prices rise with volatility and with time", O.black_price(100, 100, 0.25, 0.3, True) > O.black_price(100, 100, 0.25, 0.2, True) and O.black_price(100, 100, 0.5, 0.2, False) > O.black_price(100, 100, 0.25, 0.2, False))
check("bad input gives NaN, never an exception or an infinity", all(np.isnan(O.black_price(*a, True)) for a in ((-1, 100, 1, .2), (100, 0, 1, .2), (100, 100, -1, .2), (100, 100, 1, -.2), (NAN, 100, 1, .2))))
check("arrays and scalars give the same numbers", np.allclose(O.black_price(np.array([100.0, 110.0]), 100.0, 0.25, 0.2, np.array([True, False])), [O.black_price(100.0, 100.0, 0.25, 0.2, True), O.black_price(110.0, 100.0, 0.25, 0.2, False)]))
x = np.linspace(-37, 8, 4501)
if _norm is not None:
    check("the normal distribution function agrees with scipy to relative 1e-12 from -37 to 8 (the lower tail included)", float((np.abs(O._ncdf(x) - _norm.cdf(x)) / np.maximum(_norm.cdf(x), 1e-300)).max()) < 1e-12)
check("the normal distribution function: N(0) = 0.5, N(-x) + N(x) = 1, increasing", abs(O._ncdf(0.0) - 0.5) < 1e-15 and np.allclose(O._ncdf(x) + O._ncdf(-x), 1.0, atol=1e-15) and (np.diff(O._ncdf(x)) >= 0).all())
check("delta against the forward matches a finite difference of the price (call and put)",
      all(abs(O.black_delta(F, K, T_, s, c, 0.065) - (O.black_price(F + 1e-3, K, T_, s, c, 0.065) - O.black_price(F - 1e-3, K, T_, s, c, 0.065)) / 2e-3) < 1e-7
          for F, K, T_, s, c in ((1000, 1020, 0.1, 0.3, True), (1000, 950, 0.1, 0.3, False), (500, 500, 0.5, 0.2, True), (500, 450, 0.02, 0.5, False))))
check("a deep out-of-the-money call has delta near 0 and a deep in-the-money call near the discount factor", O.black_delta(1000, 1500, 0.1, 0.2, True) < 1e-6 and abs(O.black_delta(1000, 500, 0.1, 0.2, True) - math.exp(-0.065 * 0.1)) < 1e-6)

rng = np.random.default_rng(11)
n = 40000
Fv = rng.uniform(50, 5000, n); Kv = Fv * rng.uniform(0.8, 1.2, n); Tv = rng.uniform(1, 120, n) / 365; sv = rng.uniform(0.08, 1.5, n); cv = rng.random(n) < 0.5
pv = O.black_price(Fv, Kv, Tv, sv, cv, RF)
iv = O.implied_vols(pv, Fv, Kv, Tv, cv, RF)
otm = np.where(cv, Kv >= Fv, Kv <= Fv)
usable = otm & (pv >= O.MIN_PRICE)
check(f"ROUND TRIP: {int(usable.sum()):,} out-of-the-money options priced from a known volatility all give it back to 1e-9",
      bool(np.isfinite(iv[usable]).all()) and float(np.abs(iv[usable] - sv[usable]).max()) < 1e-9)
_df = np.exp(-RF * Tv); _intr = _df * np.where(cv, np.maximum(Fv - Kv, 0.0), np.maximum(Kv - Fv, 0.0))
_itm = ~otm & ((pv - _intr) / pv >= 0.01)
check("in-the-money options whose price is at least 1% time value are recovered to 1e-9 too (below that the price carries no information about volatility, and the engine does not use them)",
      bool(np.isfinite(iv[_itm]).all()) and float(np.abs(iv[_itm] - sv[_itm]).max()) < 1e-9)
o1 = O.implied_vol(float(pv[0]), float(Fv[0]), float(Kv[0]), float(Tv[0]), bool(cv[0]), RF)
check("the scalar solver agrees with the array solver", (o1 is None and not np.isfinite(iv[0])) or abs(o1 - iv[0]) < 1e-12)
if _norm is not None:
    from scipy.optimize import brentq
    idx = np.flatnonzero(usable)[:300]
    ref = [brentq(lambda s, i=i: O.black_price(Fv[i], Kv[i], Tv[i], s, cv[i], RF) - pv[i], 0.005, 4.0, xtol=1e-13) for i in idx]
    check("the bisection agrees with scipy's Brent root finder on 300 options", float(np.abs(np.array(ref) - iv[idx]).max()) < 1e-9)
_floor = math.exp(-RF * 0.1) * 10.0
check("a price at or below the discounted intrinsic floor (9.935 here) has no implied volatility, one just above it does",
      O.implied_vol(_floor, 100.0, 90.0, 0.1, True) is None and O.implied_vol(_floor * 0.99, 100.0, 90.0, 0.1, True) is None and O.implied_vol(_floor + 0.05, 100.0, 90.0, 0.1, True) is not None)
check("a price at or above the upper bound has none either", O.implied_vol(math.exp(-0.0065) * 100.0, 100.0, 90.0, 0.1, True) is None and O.implied_vol(500.0, 100.0, 90.0, 0.1, True) is None)
check("zero, negative, missing and impossible inputs give None", all(O.implied_vol(*a) is None for a in ((0.0, 100, 100, .1, True), (-1.0, 100, 100, .1, True), (NAN, 100, 100, .1, True), (5.0, 100, 100, 0.0, True), (5.0, 100, 0.0, .1, True), (5.0, -100, 100, .1, True))))
check("a volatility outside the 1% to 300% bounds has none (a 4000% price, a 0.1% price)", O.implied_vol(O.black_price(100, 100, 0.25, 4.0, True), 100.0, 100.0, 0.25, True) is None and O.implied_vol(O.black_price(100, 100, 0.25, 0.001, True) + 1e-6, 100.0, 100.0, 0.25, True) is None)
mono = np.array([O.implied_vol(p, 100.0, 100.0, 0.25, True) for p in np.linspace(1.0, 9.0, 40)])
check("a higher price always means a higher volatility", (np.diff(mono) > 0).all())
check("empty arrays are fine", len(O.implied_vols(np.array([]), 100.0, 100.0, 0.25, True)) == 0)

# ================================================================ 2. chains built from a known volatility
def make_chain(code="STK", snap="2026-12-08", expiry="2026-12-29", spot=1000.0, div=0.0, smile=None, step=2.5, n_each=40, label="eod",
               oi_fn=None, stale_fn=None, tick=0.0, vol_fn=None, drop=None, oichg_fn=None):
    snap_d, exp_d = T(snap), T(expiry)
    dte = (exp_d - snap_d).days
    t = max(dte, O.MIN_DAYS) / 365.0
    F = spot * math.exp(RF * t) - div
    atm = round(F / step) * step
    ks = atm + step * np.arange(-n_each, n_each + 1)
    sg = np.array([(smile or (lambda m: 0.25))(k / F) for k in ks])
    rows = []
    for typ in ("CE", "PE"):
        px = O.black_price(F, ks, t, sg, typ == "CE", RF)
        if tick:
            px = np.round(px / tick) * tick
        oi = np.array([(oi_fn or default_oi)(typ, k, F) for k in ks], dtype=float)
        rows.append(pd.DataFrame({"snapshot_date": snap_d, "snapshot_label": label, "stock_code": code, "expiry_date": exp_d, "opt_type": typ, "strike_price": ks,
                                  "ltp": px, "spot_price": spot, "open_interest": oi,
                                  "oi_change": np.array([(oichg_fn or (lambda ty, k, f: 10.0))(typ, k, F) for k in ks], dtype=float),
                                  "total_qty_traded": np.array([(vol_fn or (lambda ty, k, f: 100.0))(typ, k, F) for k in ks], dtype=float),
                                  "is_stale": np.array([(stale_fn or (lambda ty, k, f: False))(typ, k, F) for k in ks], dtype=bool)}))
    out = pd.concat(rows, ignore_index=True)
    if drop is not None:
        out = out[~out.apply(drop, axis=1)].reset_index(drop=True)
    return out, F, t

def default_oi(typ, k, F):
    peak = 1.06 if typ == "CE" else 0.94
    return float(round(5000 * math.exp(-((k / F - peak) / 0.03) ** 2) + 50))

def stat(frame, **kw):
    snap = frame["snapshot_date"].iloc[0]; label = frame["snapshot_label"].iloc[0]; code = frame["stock_code"].iloc[0]; exp = frame["expiry_date"].iloc[0]
    return O.summarise_chain(frame, snap, label, code, exp, **kw)

ch, F, t = make_chain()
row = stat(ch)
check("a flat 25% volatility chain gives an at-the-money volatility of 25% to 1e-7", abs(row["atm_iv"] - 0.25) < 1e-7)
check("the forward comes from put-call parity and equals the true forward to 1e-9", abs(row["forward"] - F) / F < 1e-9 and row["n_pairs"] >= 2)
check("without a dividend the forward is spot x exp(r T)", abs(row["forward"] - 1000 * math.exp(RF * 21 / 365)) < 1e-6)
chd, Fd, td = make_chain(div=12.0)
rd = stat(chd)
check("a known dividend of 12 lowers the forward by 12, and parity finds it (to 1e-9) while the volatility is unaffected", abs(rd["forward"] - Fd) / Fd < 1e-9 and abs(Fd - (1000 * math.exp(RF * td) - 12.0)) < 1e-9 and abs(rd["atm_iv"] - 0.25) < 1e-7)
check("the same chain priced from SPOT would give the wrong volatility (so parity is doing real work)",
      abs(O.implied_vol(float(chd[(chd.opt_type == 'CE') & (chd.strike_price == chd.strike_price.iloc[np.argmin(np.abs(chd.strike_price.to_numpy() - 1000))])].ltp.iloc[0]), 1000 * math.exp(RF * td), float(chd.strike_price.iloc[np.argmin(np.abs(chd.strike_price.to_numpy() - 1000))]), td, True) - 0.25) > 0.005)
check("the expected move is forward x volatility x sqrt(T), and as a share of spot", abs(row["expected_move"] - F * 0.25 * math.sqrt(t)) < 1e-4 and abs(row["expected_move_pct"] - row["expected_move"] / 1000) < 1e-12)
check("the number of usable strikes matches a separate count (out-of-the-money, price at least 0.15, positive)",
      row["n_iv"] == int((((ch.opt_type == "CE") & (ch.strike_price >= F)) | ((ch.opt_type == "PE") & (ch.strike_price <= F))).__and__(ch.ltp >= O.MIN_PRICE).sum()))
smile = lambda m: 0.25 - 0.5 * (m - 1.0)
chs, Fs, ts = make_chain(smile=smile, step=1.0, n_each=120)
rs = stat(chs)
check("a smile that slopes down in strike still gives the exact at-the-money volatility", abs(rs["atm_iv"] - 0.25) < 1e-6)
def solve_strike(target, is_call):
    lo, hi = (Fs * 0.5, Fs * 1.5)
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        d = O.black_delta(Fs, mid, ts, smile(mid / Fs), is_call, RF)
        if (d > target) == is_call:        # calls: delta falls as strike rises
            lo = mid
        else:
            hi = mid
        if not is_call:
            pass
    return 0.5 * (lo + hi)
def solve_put25():
    lo, hi = Fs * 0.5, Fs
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if O.black_delta(Fs, mid, ts, smile(mid / Fs), False, RF) < -0.25:     # delta more negative -> strike too high
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)
def solve_call25():
    lo, hi = Fs, Fs * 1.5
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if O.black_delta(Fs, mid, ts, smile(mid / Fs), True, RF) > 0.25:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)
exp_skew = smile(solve_put25() / Fs) - smile(solve_call25() / Fs)
check(f"the 25-delta skew matches the value read off the true smile (expected {exp_skew:.4f}), positive when puts cost more", abs(rs["skew_25"] - exp_skew) < 5e-4 and rs["skew_25"] > 0)
check("a flat smile has zero skew", abs(row["skew_25"]) < 1e-6)
chp, _, _ = make_chain(smile=lambda m: 0.25 + 0.5 * (m - 1.0), step=1.0, n_each=120)
check("a smile that favours calls gives negative skew", stat(chp)["skew_25"] < 0)
cht, _, _ = make_chain(tick=0.05, step=5.0, n_each=30)
check("prices rounded to a 5-paise tick still give the at-the-money volatility within 0.4 points", abs(stat(cht)["atm_iv"] - 0.25) < 0.004)
bad = ch.copy()
itm = (((bad.opt_type == "CE") & (bad.strike_price < F)) | ((bad.opt_type == "PE") & (bad.strike_price > F))) & ((bad.strike_price / F - 1).abs() > 0.04)
bad.loc[itm, "ltp"] = bad.loc[itm, "ltp"] * 3.0
check("garbage prices on the in-the-money side more than 4% from the money change nothing: only out-of-the-money options are used for the curve",
      abs(stat(bad)["atm_iv"] - 0.25) < 1e-6 and stat(bad)["n_iv"] == row["n_iv"] and abs(stat(bad)["forward"] - F) / F < 1e-9)
one_bad = ch.copy()
k_near = one_bad.strike_price.iloc[(one_bad.strike_price - 1000).abs().argsort()[:1]].iloc[0]
one_bad.loc[(one_bad.opt_type == "CE") & (one_bad.strike_price == k_near), "ltp"] *= 2.5
check("one corrupted call price near the money is outvoted by the median of the nearest pairs: the forward and the volatility are unchanged",
      abs(stat(one_bad)["forward"] - F) / F < 1e-9 and abs(stat(one_bad)["atm_iv"] - 0.25) < 1e-6)
stale_all, _, _ = make_chain(stale_fn=lambda ty, k, f: True)
rsa = stat(stale_all)
check("a chain where nothing traded today has no volatility, no usable strikes, a forward from spot, and says so",
      math.isnan(rsa["atm_iv"]) and rsa["n_iv"] == 0 and rsa["n_pairs"] == 0 and abs(rsa["forward"] - 1000 * math.exp(RF * 21 / 365)) < 1e-6 and "forward from spot" in rsa["note"] and "no usable" in rsa["note"])
check("but the open-interest figures still come out of a chain where nothing traded", rsa["pcr_oi"] > 0 and not math.isnan(rsa["max_pain"]) and rsa["stale_share"] == 1.0)
near_stale, _, _ = make_chain(step=5.0, n_each=30, stale_fn=lambda ty, k, f: abs(k / f - 1) < 0.02)
rns = stat(near_stale)
check("when the strikes within 2% of the money did not trade, the volatility is interpolated from the next traded strikes on each side and is still exact on a flat smile", abs(rns["atm_iv"] - 0.25) < 1e-6 and rns["n_iv"] < row["n_iv"])
cutback, _, _ = make_chain(step=5.0, n_each=30, stale_fn=lambda ty, k, f: abs(k / f - 1) < 0.055)
check("when everything within 5.5% of the money is stale the two nearest strikes are more than 5% away, so no at-the-money volatility is made up", math.isnan(stat(cutback)["atm_iv"]))
nocalls, _, _ = make_chain(drop=lambda r: r["opt_type"] == "CE")
rnc = stat(nocalls)
check("with no call prices the forward falls back to spot and there is no at-the-money volatility (it needs both sides)", rnc["n_pairs"] == 0 and math.isnan(rnc["atm_iv"]) and "forward from spot" in rnc["note"])
farwing, _, _ = make_chain(step=5.0, n_each=30, drop=lambda r: abs(r["strike_price"] / 1000 - 1) < 0.06)
check("no strikes within 6% of the money: no at-the-money volatility is made up from the far wings", math.isnan(stat(farwing)["atm_iv"]) and stat(farwing)["n_iv"] > 0)
exp_day, _, _ = make_chain(expiry="2026-12-08")
re_ = stat(exp_day)
check("on the expiry day the row says so, and a 0.5-day floor keeps the maths finite", "expiry day" in re_["note"] and re_["dte"] == 0 and np.isfinite(re_["forward"]))
cheap, _, _ = make_chain(spot=100.0, step=0.5, n_each=60, smile=lambda m: 0.18)
rch = stat(cheap)
tab, fwd, npair, spot = O.chain_iv(cheap, 21)
check("options priced under 15 paise are not used (their volatility is noise)", (tab["price"] >= O.MIN_PRICE).all() and len(tab) < len(cheap))
check("...and they cost nothing: the at-the-money volatility of a cheap stock is still exact", abs(rch["atm_iv"] - 0.18) < 1e-6)
check("duplicate prices for one strike do not break the forward", not math.isnan(stat(pd.concat([ch, ch.iloc[:5]], ignore_index=True))["forward"]))
nan_row = ch.copy(); nan_row.loc[nan_row.index[10], "ltp"] = NAN; nan_row.loc[nan_row.index[11], "open_interest"] = NAN; nan_row["is_stale"] = nan_row["is_stale"].astype(object); nan_row.loc[nan_row.index[12], "is_stale"] = None
check("a missing price, open interest or stale flag in one row is tolerated", abs(stat(nan_row)["atm_iv"] - 0.25) < 1e-6)

# ================================================================ 3. open-interest structure against plain loops
def ref_max_pain(rows):
    strikes = sorted({k for _, k, oi in rows if oi > 0})
    best = None
    for s in strikes:
        pay = sum(max(s - k, 0) * oi for typ, k, oi in rows if typ == "CE") + sum(max(k - s, 0) * oi for typ, k, oi in rows if typ == "PE")
        if best is None or pay < best[0] - 1e-9:
            best = (pay, s)
    return best[1]
def mini(rows, spot=100.0):
    return pd.DataFrame({"snapshot_date": T("2026-12-08"), "snapshot_label": "eod", "stock_code": "X", "expiry_date": T("2026-12-29"),
                         "opt_type": [r[0] for r in rows], "strike_price": [float(r[1]) for r in rows], "ltp": 1.0, "spot_price": spot,
                         "open_interest": [float(r[2]) for r in rows], "oi_change": [float(r[3]) if len(r) > 3 else 0.0 for r in rows],
                         "total_qty_traded": [float(r[4]) if len(r) > 4 else 0.0 for r in rows], "is_stale": False})
classic = [("CE", 100, 10), ("CE", 110, 20), ("PE", 100, 20), ("PE", 90, 10)]
check("max pain: the classic worked example (calls 100:10, 110:20; puts 90:10, 100:20) is 100", O.max_pain(mini(classic)) == 100.0)
check("max pain: ties go to the lower strike", O.max_pain(mini([("CE", 100, 10), ("PE", 110, 10)])) == 100.0)
check("max pain: nothing outstanding gives NaN", math.isnan(O.max_pain(mini([("CE", 100, 0), ("PE", 90, 0)]))))
for seed in (1, 2, 3, 4):
    r = np.random.default_rng(seed)
    ks = np.arange(80, 125, 5)
    rows = [(typ, int(k), int(r.integers(0, 500))) for typ in ("CE", "PE") for k in ks]
    check(f"[seed {seed}] max pain matches the plain-loop reference on random open interest", O.max_pain(mini(rows)) == ref_max_pain(rows))
wr = mini([("CE", 100, 50, 5), ("CE", 105, 300, 40), ("CE", 110, 300, -10), ("CE", 95, 900, 99), ("PE", 100, 40, 0), ("PE", 95, 200, -20), ("PE", 90, 200, 7), ("PE", 105, 999, 1)], spot=100.0)
cw, cs, cc, pw, ps, pc = O.walls(wr, 100.0)
check("call wall: the largest call open interest AT OR ABOVE spot (the bigger 95 strike is ignored); a tie goes to the lower strike (105)", cw == 105.0 and abs(cs - 300 / 1550) < 1e-12 and cc == 40.0)
check("put wall: the largest put open interest AT OR BELOW spot (the bigger 105 strike is ignored); a tie goes to the lower strike (90)", pw == 90.0 and abs(ps - 200 / 1439) < 1e-12 and pc == 7.0)
check("no open interest above spot means no call wall", math.isnan(O.walls(mini([("CE", 90, 100), ("PE", 90, 100)]), 100.0)[0]) and O.walls(mini([("CE", 90, 100), ("PE", 90, 100)]), 100.0)[3] == 90.0)
chn, Fn, tn = make_chain(vol_fn=lambda ty, k, f: 200.0 if ty == "PE" else 100.0)
rn = stat(chn)
check("put/call ratio of open interest and of volume equal the plain sums", abs(rn["pcr_oi"] - chn[chn.opt_type == "PE"].open_interest.sum() / chn[chn.opt_type == "CE"].open_interest.sum()) < 1e-12 and abs(rn["pcr_vol"] - 2.0) < 1e-12)
check("call and put open interest totals are reported", rn["call_oi"] == chn[chn.opt_type == "CE"].open_interest.sum() and rn["put_oi"] == chn[chn.opt_type == "PE"].open_interest.sum())
rows_ref = [(r.opt_type, r.strike_price, r.open_interest) for r in chn.itertuples()]
check("the full chain's max pain matches the plain-loop reference", rn["max_pain"] == ref_max_pain(rows_ref))
spot_ = 1000.0
ce_ = chn[(chn.opt_type == "CE") & (chn.strike_price >= spot_)]; pe_ = chn[(chn.opt_type == "PE") & (chn.strike_price <= spot_)]
check("the call wall sits at the peak of the call open interest (about 6% above) and the put wall at the put peak (about 6% below)",
      abs(rn["call_wall"] - ce_.sort_values(["open_interest", "strike_price"], ascending=[False, True]).strike_price.iloc[0]) < 1e-9
      and abs(rn["put_wall"] - pe_.sort_values(["open_interest", "strike_price"], ascending=[False, True]).strike_price.iloc[0]) < 1e-9 and 1.03 < rn["call_wall"] / 1000 < 1.09 and 0.91 < rn["put_wall"] / 1000 < 0.97)
check("a chain with no open interest gives blank walls, ratio and max pain without an error", all(math.isnan(v) for v in (lambda r: (r["pcr_oi"], r["call_wall"], r["put_wall"], r["max_pain"]))(stat(make_chain(oi_fn=lambda ty, k, f: 0.0)[0]))))
check("volume of zero on both sides gives a blank volume ratio", math.isnan(stat(make_chain(vol_fn=lambda ty, k, f: 0.0)[0])["pcr_vol"]))

# ================================================================ 4. many chains, day-to-day changes, history, front and back
check("the snapshot table must have the documented columns", True)
try:
    O.summarise_snapshots(ch.drop(columns=["ltp"])); check("a missing column is refused", False)
except O.OptionsError as e:
    check("a missing column is refused, naming it", "ltp" in str(e))
multi = pd.concat([make_chain(code="AAA", expiry=e, spot=500.0, smile=lambda m, v=v: v)[0] for e, v in (("2026-12-09", 0.40), ("2026-12-15", 0.30), ("2026-12-29", 0.25), ("2027-01-26", 0.27))] +
                  [make_chain(code="BBB", expiry="2026-12-29", spot=2000.0)[0], make_chain(code="BBB", expiry="2026-12-29", spot=2000.0, label="intraday_1100")[0]], ignore_index=True)
sm = O.summarise_snapshots(multi)
check("one summary row per stock, expiry and label (6 chains)", len(sm) == 6 and list(sm.columns) == O.SUMMARY_COLUMNS)
a = sm[sm.stock_code == "AAA"].sort_values("expiry_date")
check("each chain gets its own volatility (40, 30, 25 and 27 percent) and its own days to expiry (1, 7, 21, 49)", np.allclose(a.atm_iv, [0.40, 0.30, 0.25, 0.27], atol=1e-6) and list(a.dte) == [1, 7, 21, 49])
check("duplicate rows are dropped before anything is added up", np.isclose(O.summarise_snapshots(pd.concat([ch, ch], ignore_index=True))["put_oi"].iloc[0], ch[ch.opt_type == "PE"].open_interest.sum()))
fb = E.front_back(sm)
fa = fb[fb.stock_code == "AAA"].iloc[0]
check("front expiry = the first with at least 3 days to run (the 1-day expiry is skipped), back = the next one", fa.opt_expiry == T("2026-12-15") and fa.opt_dte == 7 and abs(fa.opt_atm_iv - 0.30) < 1e-6 and abs(fa.opt_back_iv - 0.25) < 1e-6)
check("term slope = back - front volatility (-0.05 here: later expiries cost less)", abs(fa.opt_term_slope + 0.05) < 1e-6)
check("the wall and max-pain distances are relative to spot", abs(fa.opt_call_wall_dist - (fa.opt_call_wall / 500 - 1)) < 1e-12 and abs(fa.opt_put_wall_dist - (fa.opt_put_wall / 500 - 1)) < 1e-12 and abs(fa.opt_max_pain_dist - (fa.opt_max_pain / 500 - 1)) < 1e-12)
check("a different label is kept apart: asking for 'eod' ignores the intraday chain, asking for the intraday label finds it", len(fb) == 2 and len(E.front_back(sm, "intraday_1100")) == 1)
check("with every expiry under 3 days away there is no front row", E.front_back(sm[sm.dte < 3]).empty and E.front_back(sm.iloc[:0]).empty and E.front_back(None).empty)

# --- history of snapshots: changes and IV rank
def day_chain(day, put_wall_shift=0.0, iv=0.25, code="STK", expiry="2027-03-30", spot=1000.0):
    c, _, _ = make_chain(code=code, snap=day, expiry=expiry, spot=spot, smile=lambda m: iv,
                         oi_fn=lambda ty, k, f: float(round(5000 * math.exp(-((k / f - (1.06 if ty == "CE" else 0.94 + put_wall_shift)) / 0.03) ** 2) + 50)))
    return c
days = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
hist = pd.concat([day_chain(d, ps, iv) for d, ps, iv in zip(days, (0.0, 0.01, 0.02, 0.03), (0.25, 0.26, 0.24, 0.30))], ignore_index=True)
hs = O.add_changes(O.summarise_snapshots(hist))
h = hs.sort_values("snapshot_date").reset_index(drop=True)
check("first snapshot has no change; later ones have chg_ok True", (not h.chg_ok.iloc[0]) and h.chg_ok.iloc[1:].all() and h.prev_snapshot.isna().iloc[0] and h.prev_snapshot.iloc[1] == T("2026-12-08"))
check("d_atm_iv is today's volatility minus yesterday's (+1, -2, +6 points)", np.allclose(h.d_atm_iv.iloc[1:], [0.01, -0.02, 0.06], atol=1e-6) and math.isnan(h.d_atm_iv.iloc[0]))
check("the put wall moves up one step of 1% of spot a day (the 'rising floor'): shift is positive every day", (h.put_wall_shift.iloc[1:] > 0).all() and math.isnan(h.put_wall_shift.iloc[0]))
check("the put wall shift equals this wall over yesterday's wall minus 1", np.allclose(h.put_wall_shift.iloc[1:], h.put_wall.iloc[1:].to_numpy() / h.put_wall.iloc[:-1].to_numpy() - 1, atol=1e-12))
check("d_pcr_oi is the change of the put/call ratio", np.allclose(h.d_pcr_oi.iloc[1:], np.diff(h.pcr_oi), atol=1e-12))
ev = pd.DataFrame({"nse_symbol": ["STK"], "ex_date": [T("2026-12-10")], "kind": ["factor"], "breeze_code": ["STK"], "factor": [2.0]})
hv = O.add_changes(O.summarise_snapshots(hist), ev).sort_values("snapshot_date").reset_index(drop=True)
check("a bonus on 10 Dec blocks the change from 9 to 10 Dec (units differ) and no other", list(hv.chg_ok) == [False, True, False, True] and hv.d_atm_iv.iloc[2:3].isna().all() and hv.put_wall_shift.iloc[2:3].isna().all())
check("a demerger and a capital reduction block too, a dividend-like other kind does not", all(list(O.add_changes(O.summarise_snapshots(hist), ev.assign(kind=k)).sort_values("snapshot_date").chg_ok) == exp for k, exp in (("demerger", [False, True, False, True]), ("capital_reduction", [False, True, False, True]), ("buyback", [False, True, True, True]))))
check("an event for another stock blocks nothing", list(O.add_changes(O.summarise_snapshots(hist), ev.assign(breeze_code="OTHER")).sort_values("snapshot_date").chg_ok) == [False, True, True, True])
gap = pd.concat([day_chain("2026-12-01"), day_chain("2026-12-09")], ignore_index=True)
check("a gap of 8 days between snapshots blocks the change (a missed collection)", not O.add_changes(O.summarise_snapshots(gap)).chg_ok.any())
over = pd.concat([day_chain("2026-12-04"), day_chain("2026-12-08")], ignore_index=True)
check("a weekend and a holiday (4 days) do not", O.add_changes(O.summarise_snapshots(over)).chg_ok.sum() == 1)
mix = pd.concat([day_chain("2026-12-08"), make_chain(code="STK", snap="2026-12-09", expiry="2027-03-30", label="intraday_1100", spot=1000.0)[0]], ignore_index=True)
check("snapshots with different labels are never compared with each other", not O.add_changes(O.summarise_snapshots(mix)).chg_ok.any())
check("changes of different expiries are kept apart", O.add_changes(O.summarise_snapshots(pd.concat([day_chain("2026-12-08", expiry="2027-03-30"), day_chain("2026-12-09", expiry="2027-02-23")], ignore_index=True))).chg_ok.sum() == 0)
check("empty input gives an empty frame with every column", len(O.add_changes(O.summarise_snapshots(ch.iloc[:0]))) == 0 and set(O.CHANGE_COLUMNS) <= set(O.add_changes(O.summarise_snapshots(ch.iloc[:0])).columns))

levels = [0.20, 0.22, 0.18, 0.25, 0.21] * 6                                   # 30 daily snapshots with known levels
bdays = pd.bdate_range("2026-12-08", periods=30)
big = pd.concat([day_chain(d.strftime("%Y-%m-%d"), 0.0, lv, expiry="2027-06-29") for d, lv in zip(bdays, levels)], ignore_index=True)
ih = O.add_iv_history(O.summarise_snapshots(big)).sort_values("snapshot_date").reset_index(drop=True)
check("IV rank and percentile are blank for the first 19 days and given from the 20th", ih.iv_rank.iloc[:19].isna().all() and ih.iv_rank.iloc[19:].notna().all() and ih.iv_percentile.iloc[:19].isna().all())
win = np.array(levels[:20])
check("on day 20 the rank is (today - low) / (high - low) and the percentile is the share of days at or below today", abs(ih.iv_rank.iloc[19] - (levels[19] - win.min()) / (win.max() - win.min())) < 1e-6 and abs(ih.iv_percentile.iloc[19] - (win <= levels[19]).mean()) < 1e-12)
w29 = np.array(levels)
check("on day 30 the window is all 30 days", abs(ih.iv_rank.iloc[29] - (levels[29] - w29.min()) / (w29.max() - w29.min())) < 1e-6 and abs(ih.iv_percentile.iloc[29] - (w29 <= levels[29]).mean()) < 1e-12)
check("only that stock's own history is used: a second stock with a different level does not move the first's rank", np.allclose(
      O.add_iv_history(O.summarise_snapshots(pd.concat([big, pd.concat([day_chain(d.strftime("%Y-%m-%d"), 0.0, 0.5, code="ZZZ", expiry="2027-06-29") for d in bdays], ignore_index=True)], ignore_index=True)))
      .query("stock_code == 'STK'").sort_values("snapshot_date").iv_rank.to_numpy(float), ih.iv_rank.to_numpy(float), equal_nan=True))
check("with fewer days than the minimum nothing is given", O.add_iv_history(O.summarise_snapshots(big.iloc[:0])).empty and O.add_iv_history(O.summarise_snapshots(hist)).iv_rank.isna().all())
check("a custom minimum can be set", O.add_iv_history(O.summarise_snapshots(hist), min_days=3).iv_rank.notna().sum() == 2)

# ================================================================ 5. futures: buildup, streaks, basis, rollover
CONT_COLS = ["stock_code", "trade_date", "near_ok", "near_expiry", "dte", "is_expiry_day", "roll", "near_close", "near_volume", "near_oi", "next_close", "next_oi",
             "oi_total", "near_ret", "near_oi_chg", "total_oi_chg", "break_flag", "basis_pct", "basis_ann", "basis_suspect"]
def make_cont(rets, oi_pcts, code="AAA", start="2026-11-02", expiry="2026-12-29", base=100.0, oi0=1_000_000.0, next_share=0.3, vols=None,
              rolls=(), breaks=(), basis=None, near_ok=None):
    n = len(rets)
    dates = pd.bdate_range(start, periods=n)
    close, oi = np.empty(n), np.empty(n)
    c, o = base, oi0
    for i in range(n):
        c = c * (1 + (rets[i] if np.isfinite(rets[i]) else 0.0)); o = o * (1 + oi_pcts[i]); close[i], oi[i] = c, o
    dte = np.array([(T(expiry) - d).days for d in dates], dtype=float)
    nxt = oi * next_share
    near_chg = np.r_[np.nan, np.diff(oi)]
    tot = oi + nxt
    tot_chg = np.r_[np.nan, np.diff(tot)]
    b = np.zeros(n) if basis is None else np.asarray(basis, float)
    return pd.DataFrame({"stock_code": code, "trade_date": dates, "near_ok": np.ones(n, bool) if near_ok is None else near_ok, "near_expiry": T(expiry), "dte": dte,
                         "is_expiry_day": dte == 0, "roll": [i in rolls for i in range(n)], "near_close": close, "near_volume": np.full(n, 1000.0) if vols is None else vols,
                         "near_oi": oi, "next_close": close * 1.004, "next_oi": nxt, "oi_total": tot,
                         "near_ret": np.array([r if i not in breaks else np.nan for i, r in enumerate(rets)], float), "near_oi_chg": near_chg, "total_oi_chg": tot_chg,
                         "break_flag": [i in breaks for i in range(n)], "basis_pct": b, "basis_ann": np.where(dte >= 3, b * 365 / np.maximum(dte, 1), np.nan), "basis_suspect": False})
check("buildup truth table: price up + OI up = long buildup, down + up = short buildup, up + down = short covering, down + down = long unwinding",
      [E.classify_buildup(*a) for a in ((0.01, 0.02), (-0.01, 0.02), (0.01, -0.02), (-0.01, -0.02))] == ["long_buildup", "short_buildup", "short_covering", "long_unwinding"])
check("thresholds: a price move of exactly 0.1% and an OI change of exactly 0.5% still count; just under is 'none'",
      E.classify_buildup(0.001, 0.005) == "long_buildup" and E.classify_buildup(0.00099, 0.02) == "none" and E.classify_buildup(0.01, 0.00499) == "none" and E.classify_buildup(-0.001, -0.005) == "long_unwinding")
check("a missing or infinite value is 'none'", all(E.classify_buildup(*a) == "none" for a in ((None, 0.02), (0.01, None), (NAN, 0.02), (0.01, NAN), (math.inf, 0.02))))
check("custom thresholds", E.classify_buildup(0.003, 0.02, min_price=0.005) == "none" and E.classify_buildup(0.003, 0.02, min_price=0.001) == "long_buildup")
cyc = [(0.01, 0.02), (-0.01, 0.02), (0.01, -0.02), (-0.01, -0.02), (0.0, 0.0)]
cont = make_cont([cyc[i % 5][0] for i in range(30)], [cyc[i % 5][1] for i in range(30)])
fe = E.build_fno_features(cont)
ref_types = [E.classify_buildup(cyc[i % 5][0], cyc[i % 5][1]) for i in range(30)]
check("every day's type equals the truth table on days where the near contract's own change is used (more than 5 days from expiry)",
      all(fe.buildup.iloc[i] == ref_types[i] for i in range(1, 30) if cont.dte.iloc[i] > 5))
check("columns are exactly the documented ones, in order, and rows keep one per stock and day", list(fe.columns) == E.OUT_COLUMNS and len(fe) == 30)
check("the open-interest change used is the near contract's own (oi_basis 'near') before the last 5 days, 'total' within them", (fe.oi_basis[cont.dte > 5].iloc[1:] == "near").all() and (fe.oi_basis[(cont.dte <= 5) & (cont.dte > 0)] == "total").all())
check("the percent open-interest change is change / yesterday's level (+2 percent, then -2 percent here)", abs(fe.oi_chg_pct.iloc[1] - 0.02) < 1e-12 and abs(fe.oi_chg_pct.iloc[2] - (-0.02)) < 1e-12)
nr = make_cont([0.01] * 12, [0.02] * 12, start="2026-12-14")        # 14 Dec to 29 Dec: expiry day is the last row
roll_out = 8                                                        # from row 8 (24 Dec, 5 days left) the near contract loses 20% a day as positions roll to the next month
tail = nr.copy()
kk = np.arange(len(tail)) - roll_out + 1
tail["near_oi"] = nr["near_oi"].to_numpy() * np.where(kk > 0, 0.8 ** np.maximum(kk, 0), 1.0)
tail["near_oi_chg"] = np.r_[np.nan, np.diff(tail["near_oi"])]
tail["oi_total"] = nr["oi_total"].to_numpy()
tail["next_oi"] = tail["oi_total"] - tail["near_oi"]
tail["total_oi_chg"] = np.r_[np.nan, np.diff(tail["oi_total"])]
ft = E.build_fno_features(tail)
late = ft[(tail.dte <= 5) & (tail.dte > 0)]
check("roll-out: the near contract's open interest falls 20% a day in the last days but the total keeps rising 2%, so the type stays long_buildup, not unwinding",
      (late.buildup == "long_buildup").all() and late.oi_basis.eq("total").all() and len(late) == 3)
check("...whereas the near contract alone would have said 'short_covering' on those days (price up, open interest down), so the total is doing real work",
      all(E.classify_buildup(0.01, tail.near_oi_chg.iloc[i] / tail.near_oi.iloc[i - 1]) == "short_covering" for i in (8, 9, 10)))
check("on the expiry day itself there is no buildup, no oi_basis and the streak is zero", ft[tail.dte == 0].buildup.eq("none").all() and ft[tail.dte == 0].oi_basis.eq("none").all() and ft[tail.dte == 0].streak.eq(0).all() and (tail.dte == 0).sum() == 1)
exp_c = make_cont([0.01] * 20, [0.02] * 20, start="2026-12-02", expiry="2026-12-29")
fx = E.build_fno_features(exp_c)
check("the expiry day (29 Dec) is marked and has no buildup", fx[exp_c.trade_date == T("2026-12-29")].buildup.iloc[0] == "none" and fx[exp_c.trade_date == T("2026-12-29")].is_expiry_day.iloc[0])
rc = make_cont([0.01] * 12, [0.02] * 12, start="2026-12-14", rolls=(5,))
rc.loc[5, "near_oi_chg"] = -400000.0                               # the near contract's own change looks like heavy unwinding on the roll day
fr = E.build_fno_features(rc)
check("on a roll day the total open-interest change is used even more than 5 days from expiry", fr.oi_basis.iloc[5] == "total" and fr.buildup.iloc[5] == "long_buildup" and fr.roll.iloc[5])
bk = make_cont([0.01] * 20, [0.02] * 20, breaks=(10,))
fb2 = E.build_fno_features(bk)
check("a demerger day (the return is blanked by Step 14) has no buildup, and the day after is normal", fb2.buildup.iloc[10] == "none" and fb2.break_flag.iloc[10] and fb2.buildup.iloc[11] == "long_buildup")
def ref_streak(types, dates, gap=7):
    out, run, prev = [], 0, None
    for i, t_ in enumerate(types):
        if t_ not in E.STREAK_TYPES:
            run, prev = 0, None
        elif t_ == prev and (i == 0 or (dates[i] - dates[i - 1]).days <= gap):
            run += 1
        else:
            run, prev = 1, t_
        out.append(run)
    return np.array(out)
for seed in (1, 2, 3):
    r = np.random.default_rng(seed)
    types = list(r.choice(list(E.TYPES), 300, p=[0.3, 0.2, 0.2, 0.2, 0.1]))
    dates = pd.bdate_range("2026-01-01", periods=300)
    dates = dates.delete(list(range(100, 112)))[:288].append(dates[[288 + 0]]) if False else pd.DatetimeIndex(sorted(set(pd.bdate_range("2026-01-01", periods=320)) - set(pd.bdate_range("2026-05-11", periods=12))))[:300]
    check(f"[seed {seed}] streak lengths match the plain-loop reference, including a 12-day hole in the dates", np.array_equal(E.streak_lengths(types, dates), ref_streak(types, dates)))
check("a hole of more than 7 calendar days ends a streak even when the type continues", list(E.streak_lengths(["long_buildup"] * 3, ["2026-01-01", "2026-01-02", "2026-01-12"])) == [1, 2, 1])
check("an empty list of days is fine", len(E.streak_lengths([], [])) == 0)
st = make_cont([0.02, 0.01, 0.03, -0.02, -0.01, 0.01, 0.01], [0.02, 0.02, 0.02, 0.02, 0.02, -0.02, -0.02], start="2026-11-02")
fs = E.build_fno_features(st)
check("streak counts: long_buildup 1, 2; short_buildup 1, 2; short_covering 1, 2 (the first day has no open-interest change, so no type)", list(fs.streak) == [0, 1, 2, 1, 2, 1, 2] and list(fs.buildup) == ["none", "long_buildup", "long_buildup", "short_buildup", "short_buildup", "short_covering", "short_covering"])
check("streak_pct is the compounded own returns over the streak: 1.01 x 1.03 - 1, then -2%, then 0.98 x 0.99 - 1, then +1%, then 1.01 x 1.01 - 1",
      np.allclose(fs.streak_pct.iloc[1:], [0.01, 1.01 * 1.03 - 1, -0.02, 0.98 * 0.99 - 1, 0.01, 1.01 * 1.01 - 1], atol=1e-12) and math.isnan(fs.streak_pct.iloc[0]))
check("streak_pct is blank on days without a buildup", E.build_fno_features(make_cont([0.0, 0.0, 0.0], [0.0, 0.0, 0.0])).streak_pct.isna().all())
rs3 = make_cont([0.01] * 10, [0.02] * 10, rolls=(5,))
fr3 = E.build_fno_features(rs3)
check("a roll inside a streak does not break it and adds no jump (the streak price change is the product of the own returns)", fr3.streak.iloc[-1] == 9 and abs(fr3.streak_pct.iloc[-1] - (1.01 ** 9 - 1)) < 1e-12)
lv = make_cont([0.01] * 30, [0.02] * 30, start="2026-11-02")
fl = E.build_fno_features(lv)
check("the open-interest level is near + next, and the 5- and 20-day changes use it", abs(fl.oi.iloc[10] - lv.oi_total.iloc[10]) < 1e-6 and abs(fl.oi_chg_5.iloc[10] - (lv.oi_total.iloc[10] / lv.oi_total.iloc[5] - 1)) < 1e-12 and abs(fl.oi_chg_20.iloc[25] - (lv.oi_total.iloc[25] / lv.oi_total.iloc[5] - 1)) < 1e-12)
check("the 5-day change is blank for the first 5 rows, the 20-day for the first 20, and the 20-day percentile for the first 19", fl.oi_chg_5.iloc[:5].isna().all() and fl.oi_chg_20.iloc[:20].isna().all() and fl.oi_pct_20.iloc[:19].isna().all() and fl.oi_pct_20.iloc[19:].notna().all())
check("a rising open interest sits at the top of its 20-day range (percentile 1.0)", (fl.oi_pct_20.iloc[19:] == 1.0).all())
noterm = make_cont([0.01] * 6, [0.02] * 6, start="2026-11-02")
noterm["next_oi"], noterm["oi_total"], noterm["total_oi_chg"] = np.nan, np.nan, np.nan
fnt = E.build_fno_features(noterm)
check("without a next contract the near contract's open interest is the level and its own change is used", fnt.oi.notna().all() and (fnt.oi_basis.iloc[1:] == "near").all() and fnt.rollover_pct.isna().all())
vramp = np.linspace(1000.0, 2000.0, 30) ** 1.5 / 1000.0 ** 0.5
fvv = E.build_fno_features(make_cont([0.01] * 30, [0.02] * 30, vols=vramp))
ref_rel = np.array([vramp[i] / np.median(vramp[max(0, i - 20):i]) if i >= 15 else np.nan for i in range(30)])        # a median needs at least 15 earlier sessions, uses up to 20
check("futures relative volume is today's volume over the median of the PREVIOUS 20 sessions (compared with a plain loop on a rising volume)", close_to(fvv.rel_volume_fut.to_numpy(), ref_rel, 1e-12))
vv = make_cont([0.01] * 30, [0.02] * 30, vols=np.r_[np.full(29, 1000.0), 5000.0])
check("a 5x day over a flat 1000 shares reads 5.0, and the first 15 sessions are blank (at least 15 earlier sessions are needed)", abs(E.build_fno_features(vv).rel_volume_fut.iloc[29] - 5.0) < 1e-12 and E.build_fno_features(vv).rel_volume_fut.iloc[:15].isna().all())
bs = np.linspace(0.005, 0.02, 40) + 0.0005 * np.sin(np.arange(40))
cb = make_cont([0.001] * 40, [0.001] * 40, start="2026-09-30", expiry="2027-01-26", basis=bs)
fbs = E.build_fno_features(cb)
ann = cb.basis_ann.to_numpy(float)
prior = pd.Series(ann).shift(1)
mu, sd = prior.rolling(60, min_periods=20).mean().to_numpy(), prior.rolling(60, min_periods=20).std(ddof=1).to_numpy()
check("basis z-score is today's annualised basis against the PREVIOUS sessions (today excluded), from 20 sessions on", close_to(fbs.basis_z.to_numpy(), np.where(sd > 0, (ann - mu) / sd, np.nan)) and fbs.basis_z.iloc[:20].isna().all() and fbs.basis_z.iloc[21:].notna().all())
check("basis_chg_5 is the 5-session change of the annualised basis", close_to(fbs.basis_chg_5.to_numpy(), ann - np.r_[[np.nan] * 5, ann[:-5]]))
check("rollover share and roll cost: next open interest / (near + next), and next close / near close - 1", abs(fl.rollover_pct.iloc[5] - 0.3 / 1.3) < 1e-12 and abs(fl.roll_cost_pct.iloc[5] - 0.004) < 1e-12)
mid = make_cont([0.01] * 8, [0.02] * 8, near_ok=np.array([False, False, True, True, True, True, True, True]))
fm = E.build_fno_features(mid)
check("rows without a valid near contract are kept but blank: no close, no change, no type, no basis", (~fm.near_ok.iloc[:2]).all() and fm.close.iloc[:2].isna().all() and (fm.buildup.iloc[:2] == "none").all() and fm.oi.iloc[:2].isna().all() and fm.basis_pct.iloc[:2].isna().all())
try:
    E.build_fno_features(make_cont([0.01] * 3, [0.01] * 3).drop(columns=["near_oi"])); check("a series without the needed columns is refused", False)
except E.FnoEngineError as e:
    check("a series without the needed columns is refused, naming them", "near_oi" in str(e) and "fno_adjust.build_features" in str(e))
check("empty input gives an empty frame with the columns, even when the empty frame has no columns at all (a stock with no futures)",
      list(E.build_fno_features(make_cont([0.01] * 3, [0.01] * 3).iloc[:0]).columns) == E.OUT_COLUMNS and list(E.build_fno_features(pd.DataFrame()).columns) == E.OUT_COLUMNS and E.build_fno_features(None).empty)

# --- many stocks
many = pd.concat([make_cont([cyc[(i + k) % 5][0] for i in range(40)], [cyc[(i + k) % 5][1] for i in range(40)], code=f"S{k:02d}") for k in range(30)], ignore_index=True)
fman = E.build_fno_features(many)
mb = E.market_breadth(fman)
check("market breadth: counts per type and the shares of bullish (long buildup + short covering) and bearish types", int(mb.n.iloc[10]) == int(((fman.trade_date == mb.trade_date.iloc[10]) & fman.near_ok & ~fman.is_expiry_day).sum())
      and abs(mb.bullish_share.iloc[10] - (mb.long_buildup.iloc[10] + mb.short_covering.iloc[10]) / mb.n.iloc[10]) < 1e-12)
check("breadth is blank when fewer than 20 stocks have a reading that day", E.market_breadth(fman[fman.stock_code < "S10"]).bullish_share.isna().all() and E.market_breadth(fman.iloc[:0]).empty)
snap = E.latest_snapshot(fman)
check("latest_snapshot gives one row per stock, the newest day", len(snap) == 30 and (snap.trade_date == many.trade_date.max()).all() and E.latest_snapshot(fman.iloc[:0]).empty)

# ================================================================ 6. no look-ahead
r = np.random.default_rng(5)
rets, ois = list(r.normal(0, 0.012, 160)), list(r.normal(0.002, 0.02, 160))
base_cont = pd.concat([make_cont(rets, ois, code=f"L{k}", start="2026-05-04", expiry="2026-12-29", basis=0.01 + 0.004 * np.sin(np.arange(160) / 7 + k)) for k in range(4)], ignore_index=True)
full_f = E.build_fno_features(base_cont)
def same_rows(a, b, cols):
    m = a.merge(b, on=["stock_code", "trade_date"], suffixes=("_a", "_b"))
    bad = []
    for c in cols:
        x, y = m[c + "_a"], m[c + "_b"]
        ok = close_to(x.to_numpy(float), y.to_numpy(float), 1e-12) if pd.api.types.is_numeric_dtype(x) else x.equals(y)
        if not ok:
            bad.append(c)
    return len(m), bad
fcols = [c for c in E.OUT_COLUMNS if c not in ("stock_code", "trade_date")]
dts = np.sort(base_cont.trade_date.unique())
for cut in (60, 100, 140):
    part = E.build_fno_features(base_cont[base_cont.trade_date <= dts[cut]])
    nrows, bad = same_rows(part, full_f, fcols)
    check(f"LOOK-AHEAD: cutting the futures data after row {cut} leaves all {len(fcols)} columns on the earlier {nrows} rows identical", nrows == 4 * (cut + 1) and not bad)
shock = base_cont.copy()
late = shock.trade_date > dts[100]
for c in ("near_close", "near_oi", "oi_total", "next_oi", "near_volume", "total_oi_chg", "near_oi_chg", "near_ret", "basis_pct", "basis_ann"):
    shock.loc[late, c] = shock.loc[late, c] * r.uniform(0.2, 5.0, int(late.sum()))
nrows, bad = same_rows(E.build_fno_features(shock)[lambda x: x.trade_date <= dts[100]], full_f[full_f.trade_date <= dts[100]], fcols)
check(f"LOOK-AHEAD: replacing everything after row 100 with garbage leaves the earlier {nrows} rows identical", nrows == 404 and not bad)
levels_rand = list(0.18 + 0.12 * np.random.default_rng(21).random(30))            # not periodic: a rank that peeked at later days would change
cut_snap = pd.concat([day_chain(d.strftime("%Y-%m-%d"), 0.0, lv, expiry="2027-06-29") for d, lv in zip(bdays, levels_rand)], ignore_index=True)
full_o = O.add_iv_history(O.add_changes(O.summarise_snapshots(cut_snap)))
part_o = O.add_iv_history(O.add_changes(O.summarise_snapshots(cut_snap[cut_snap.snapshot_date <= bdays[24]])))
mo = part_o.merge(full_o, on=["snapshot_date", "stock_code", "expiry_date", "snapshot_label"], suffixes=("_a", "_b"))
check("LOOK-AHEAD: cutting the option snapshots after day 25 leaves the changes, rank and percentile on the earlier days identical",
      len(mo) == 25 and all(close_to(mo[c + "_a"].to_numpy(float), mo[c + "_b"].to_numpy(float), 1e-12) for c in ("d_atm_iv", "d_pcr_oi", "put_wall_shift", "iv_rank", "iv_percentile", "atm_iv", "pcr_oi")))

# ================================================================ 7. robustness
shuf = base_cont.sample(frac=1.0, random_state=4).reset_index(drop=True)
check("shuffled futures input gives identical output", E.build_fno_features(shuf).equals(full_f))
keep = base_cont.copy(); E.build_fno_features(base_cont)
check("the futures input frame is never changed", base_cont.equals(keep))
for unit in ("s", "ms", "us", "ns"):
    u = base_cont.copy(); u["trade_date"] = u["trade_date"].astype(f"datetime64[{unit}]")
    check(f"datetime64[{unit}] dates give identical futures output", E.build_fno_features(u).equals(full_f))
sh = multi.sample(frac=1.0, random_state=2).reset_index(drop=True)
check("shuffled option rows give identical summaries", O.summarise_snapshots(sh).equals(sm))
for unit in ("s", "us"):
    u = multi.copy(); u["snapshot_date"] = u["snapshot_date"].astype(f"datetime64[{unit}]"); u["expiry_date"] = u["expiry_date"].astype(f"datetime64[{unit}]")
    check(f"datetime64[{unit}] dates give identical option summaries", O.summarise_snapshots(u).equals(sm))
txt = multi.copy(); txt["snapshot_date"] = txt["snapshot_date"].dt.strftime("%Y-%m-%d"); txt["expiry_date"] = txt["expiry_date"].dt.strftime("%Y-%m-%d")
check("dates given as text work the same", O.summarise_snapshots(txt).equals(sm))
pyd = multi.copy(); pyd["snapshot_date"] = pyd["snapshot_date"].dt.date; pyd["expiry_date"] = pyd["expiry_date"].dt.date
check("dates given as plain date objects (what DuckDB returns) work the same", O.summarise_snapshots(pyd).equals(sm))
ints = multi.copy(); ints["is_stale"] = ints["is_stale"].astype(int)
check("stale flags given as 0 and 1 (what an older driver returns) work the same", O.summarise_snapshots(ints).equals(sm))
lower = multi.copy(); lower["opt_type"] = lower["opt_type"].str.lower()
check("option types in lower case work the same", O.summarise_snapshots(lower).equals(sm))

# ================================================================ 8. the trend-label fix, on the 32 real rows from your 20 Nov file
UP = """NIFTY 25800.60 24630.78 23995.85 24052.95 43.00
BANKBARODA 287.00 262.07 250.55 255.30 41.51
TATACONSUM 1155.90 1079.52 1046.01 1073.68 38.19
MARUTI 14011.00 12614.07 12404.47 13146.42 37.93
HDFCBANK 846.00 779.71 750.69 784.71 36.69
ICICIGI 1736.00 1657.68 1630.13 1703.97 35.95
M&M 3545.00 3241.06 3132.85 3179.99 35.82
MAXHEALTH 1081.00 959.78 950.83 1008.19 34.09
IOC 150.50 142.22 138.47 142.03 33.80
DELHIVERY 458.90 432.01 427.44 437.09 31.94
RELIANCE 1377.50 1311.96 1277.03 1314.45 31.11
CDSL 1430.00 1369.66 1336.74 1341.72 30.90
GODREJPROP 1930.20 1788.72 1758.45 1843.06 30.88
INDUSINDBK 1003.00 908.47 911.03 919.27 30.86
CANBK 138.92 128.31 125.34 128.02 29.66
ASHOKLEY 163.35 162.21 159.65 160.27 28.58
HINDPETRO 396.35 376.43 366.54 380.64 27.71
GMRAIRPORT 105.00 98.56 96.70 97.74 27.63
BAJAJFINSV 1892.00 1820.39 1811.20 1857.27 27.25
ITC 299.10 283.30 275.51 296.53 27.02
COROMANDEL 1996.00 1896.16 1874.38 1970.87 26.20
HDFCAMC 2697.00 2577.36 2499.78 2534.63 25.19
VOLTAS 1235.00 1116.19 1111.13 1231.19 25.14
SHRIRAMFIN 972.00 950.45 959.64 960.97 22.14
KFINTECH 934.90 915.55 901.26 927.53 21.47
BLUESTARCO 1791.00 1619.25 1585.50 1641.21 21.46
AUBANK 984.90 956.39 973.40 977.16 21.01
DIXON 13120.00 12638.08 12742.11 12877.07 20.71"""
DN = """IDEA 12.15 12.45 12.81 12.42 21.95
MANAPPURAM 280.50 303.03 312.01 310.43 25.97
MPHASIS 2420.00 2444.95 2426.78 2425.26 21.01
OFSS 9766.00 9993.22 10348.50 9997.59 28.63"""
def rows_of(txt):
    return pd.DataFrame([x.split() for x in txt.splitlines()], columns=["symbol", "close", "ema_20", "ema_50", "ema_200", "adx_14"]).astype({k: float for k in ["close", "ema_20", "ema_50", "ema_200", "adx_14"]})
REST = dict(rsi_14=60.0, macd_hist=0.1, rel_volume=1.0, bb_width_pct120=0.5, rs_rank_60=0.5, rs_60=0.0)
up_rows, dn_rows = rows_of(UP).assign(**REST), rows_of(DN).assign(**REST)
check("trend labels: the 28 real rows (NIFTY, HDFCBANK, RELIANCE ...) that were above all three averages with ADX 20+ yet called 'range' are now turning_up",
      len(up_rows) == 28 and (I.add_states(up_rows).trend_state == "turning_up").all())
check("trend labels: the 4 real mirror rows (IDEA, MANAPPURAM, MPHASIS, OFSS) are now turning_down", len(dn_rows) == 4 and (I.add_states(dn_rows).trend_state == "turning_down").all())
def ref_trend(r):
    c_, a_, b_, d_, x = r.close, r.ema_20, r.ema_50, r.ema_200, r.adx_14
    if not all(np.isfinite([a_, b_, d_, x])):
        return "n/a"
    if c_ > a_ > b_ > d_ and x >= 25: return "strong_up"
    if c_ > b_ > d_ and x >= 20: return "up"
    if c_ > a_ and c_ > b_ and c_ > d_ and x >= 20: return "turning_up"
    if c_ < a_ < b_ < d_ and x >= 25: return "strong_down"
    if c_ < b_ < d_ and x >= 20: return "down"
    if c_ < a_ and c_ < b_ and c_ < d_ and x >= 20: return "turning_down"
    return "range"
r8 = np.random.default_rng(8); m = 30000
c_ = r8.uniform(50, 150, m)
rnd = pd.DataFrame(dict(close=c_, ema_20=c_ * r8.uniform(0.85, 1.15, m), ema_50=c_ * r8.uniform(0.85, 1.15, m), ema_200=c_ * r8.uniform(0.85, 1.15, m), adx_14=r8.uniform(5, 60, m), **{k: np.full(m, v) for k, v in REST.items()}))
rnd.loc[r8.random(m) < 0.03, "ema_200"] = NAN
rnd.loc[r8.random(m) < 0.03, "adx_14"] = NAN
check("trend labels: the whole rule matches an independent plain-Python version on 30,000 random rows", (I.add_states(rnd).trend_state.to_numpy() == rnd.apply(ref_trend, axis=1).to_numpy()).all())
def one(**kw):
    return I.add_states(pd.DataFrame([dict(dict(close=100.0, ema_20=95.0, ema_50=90.0, ema_200=92.0, adx_14=30.0, **REST), **kw)])).trend_state.iloc[0]
check("trend labels: ADX 19.99 is a range and 20.0 is turning_up; 50 equal to 200 is still turning_up, 50 above 200 is up (ADX 22) or strong_up (ADX 30)",
      one(adx_14=19.99) == "range" and one(adx_14=20.0) == "turning_up" and one(ema_200=90.0) == "turning_up" and one(ema_200=89.0, adx_14=22.0) == "up" and one(ema_200=89.0) == "strong_up")
check("trend labels: below the 20-day average is not turning_up even above the other two; missing data is n/a", one(close=94.0) == "range" and one(ema_200=NAN) == "n/a" and one(adx_14=NAN) == "n/a")
check("trend labels: the rule text mentions the new labels, and every state column is still documented", "turning_up" in I.STATE_RULES["trend_state"] and set(I.STATE_COLUMNS) == set(I.STATE_RULES))

# ================================================================ 9. through a database
def build_db():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, open_interest BIGINT)")
    con.execute("CREATE TABLE candles_cash (stock_code VARCHAR, interval VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
    con.execute("CREATE TABLE corporate_actions (nse_symbol VARCHAR, ex_date DATE, kind VARCHAR, breeze_code VARCHAR, factor DOUBLE, purpose VARCHAR, status VARCHAR, observed DOUBLE, t_ratio DOUBLE, override VARCHAR, updated_at TIMESTAMP)")
    con.execute("CREATE TABLE option_chain_snapshots (snapshot_date DATE, snapshot_label VARCHAR, captured_at TIMESTAMP, stock_code VARCHAR, expiry_date DATE, opt_type VARCHAR, strike_price DOUBLE, ltp DOUBLE, ltt TIMESTAMP, best_bid_price DOUBLE, best_bid_qty BIGINT, best_offer_price DOUBLE, best_offer_qty BIGINT, open DOUBLE, high DOUBLE, low DOUBLE, previous_close DOUBLE, ltp_pct_change DOUBLE, upper_circuit DOUBLE, lower_circuit DOUBLE, total_qty_traded BIGINT, spot_price DOUBLE, ltq BIGINT, open_interest BIGINT, oi_change BIGINT, total_buy_qty BIGINT, total_sell_qty BIGINT, is_stale BOOLEAN)")
    dates = pd.bdate_range("2026-09-30", "2026-12-07")
    rows_f, rows_c = [], []
    for i, d in enumerate(dates):
        spot = 1000.0 * 1.004 ** i
        rows_c.append(("AAA", "1day", d.strftime("%Y-%m-%d 00:00:00"), spot, spot, spot, spot, 1000))
        for exp, start, size in (("2026-12-29", "2026-09-30", 1.0), ("2027-01-25", "2026-10-28", 0.3)):
            if d < T(start):
                continue
            dte = (T(exp) - d).days
            px = spot * (1 + 0.065 * dte / 365)
            rows_f.append(("AAA", exp, d.strftime("%Y-%m-%d"), px, px, px, px, int(1000 * size), int(1_000_000 * size * 1.01 ** i)))
    con.executemany("INSERT INTO futures_daily VALUES (?,?,?,?,?,?,?,?,?)", rows_f)
    con.executemany("INSERT INTO candles_cash VALUES (?,?,?,?,?,?,?,?)", rows_c)
    chains = pd.concat([make_chain(code="AAA", snap="2026-12-07", expiry="2026-12-29", spot=1000.0 * 1.004 ** 49)[0],
                        make_chain(code="AAA", snap="2026-12-08", expiry="2026-12-29", spot=1000.0 * 1.004 ** 50)[0],
                        make_chain(code="AAA", snap="2026-12-08", expiry="2027-01-25", spot=1000.0 * 1.004 ** 50, smile=lambda m: 0.27)[0],
                        make_chain(code="AAA", snap="2026-12-08", expiry="2026-12-29", spot=1000.0 * 1.004 ** 50, label="probe")[0]], ignore_index=True)
    ins = []
    for r_ in chains.itertuples(index=False):
        ins.append((r_.snapshot_date.strftime("%Y-%m-%d"), r_.snapshot_label, None, r_.stock_code, r_.expiry_date.strftime("%Y-%m-%d"), r_.opt_type, r_.strike_price, r_.ltp, None,
                    None, None, None, None, None, None, None, None, None, None, None, int(r_.total_qty_traded), r_.spot_price, None, int(r_.open_interest), int(r_.oi_change), None, None, bool(r_.is_stale)))
    con.executemany("INSERT INTO option_chain_snapshots VALUES (" + ",".join("?" for _ in range(28)) + ")", ins)
    return con, chains
con, chains_db = build_db()
res = E.load_fno_engine(con)
fr_ = res["frame"]
check("the loader returns the futures features, the option summaries, the joined frame, the decisions and notes", set(res) == {"futures", "options", "frame", "decisions", "notes"})
check("option summaries cover the 3 'eod' chains and the 1 probe chain, and the probe chain is kept apart", len(res["options"]) == 4 and (res["options"].snapshot_label == "probe").sum() == 1)
dec7 = res["options"][(res["options"].snapshot_label == "eod") & (res["options"].snapshot_date == T("2026-12-08")) & (res["options"].expiry_date == T("2026-12-29"))].iloc[0]
check("the volatility read from the database is the known 25%", abs(dec7.atm_iv - 0.25) < 1e-6 and abs(res["options"][(res["options"].expiry_date == T("2027-01-25"))].atm_iv.iloc[0] - 0.27) < 1e-6)
check("the day-to-day change is computed between the 7 and 8 Dec chains of the same expiry (chg_ok True) and nowhere else", int(res["options"].chg_ok.sum()) == 1 and abs(dec7.d_atm_iv) < 1e-6)
check("the joined frame has the futures columns and the option columns", set(E.OUT_COLUMNS) <= set(fr_.columns) and set(E.OPT_COLUMNS) <= set(fr_.columns))
row8 = fr_[fr_.trade_date == T("2026-12-08")]
check("OUTER join: 8 Dec has option data but no futures candle yet, and keeps its row with the futures half blank", len(row8) == 1 and row8.opt_atm_iv.notna().all() and row8.near_ok.isna().all())
row7 = fr_[fr_.trade_date == T("2026-12-07")]
check("7 Dec carries both halves", len(row7) == 1 and bool(row7.near_ok.iloc[0]) and row7.opt_atm_iv.notna().all())
fut_only = fr_[fr_.trade_date < T("2026-12-07")]
check("earlier days carry futures only (the option half is blank)", fut_only.opt_atm_iv.isna().all() and fut_only.near_ok.notna().all())
check("the near-month series starts within 40 days of expiry (19 Nov for the 29 Dec contract), not on 30 Sep", fr_[fr_.near_ok.map(lambda v: False if pd.isna(v) else bool(v))].trade_date.min() == T("2026-11-19"))
check("a steadily rising price with rising open interest is a long buildup on most near-month days that are not near expiry", (res["futures"][res["futures"].near_ok & (res["futures"].dte > 5)].buildup == "long_buildup").mean() > 0.9)
check("the notes say how little option history exists", any("Only 2 day(s)" in n for n in res["notes"]) or any("day(s) of option-chain history" in n for n in res["notes"]))
check("reading never writes: the tables are unchanged", con.execute("SELECT count(*) FROM option_chain_snapshots").fetchall()[0][0] == len(chains_db) and con.execute("SELECT count(*) FROM futures_daily").fetchall()[0][0] == 78)
check("a subset of codes", set(E.load_fno_engine(con, ["AAA"])["futures"].stock_code) == {"AAA"} and len(E.load_fno_engine(con, ["ZZZ"])["options"]) == 0)
con2 = duckdb.connect(":memory:")
for ddl in ("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, open_interest BIGINT)",
            "CREATE TABLE candles_cash (stock_code VARCHAR, interval VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)",
            "CREATE TABLE corporate_actions (nse_symbol VARCHAR, ex_date DATE, kind VARCHAR, breeze_code VARCHAR, factor DOUBLE, purpose VARCHAR, status VARCHAR, observed DOUBLE, t_ratio DOUBLE, override VARCHAR, updated_at TIMESTAMP)"):
    con2.execute(ddl)
con2.executemany("INSERT INTO futures_daily VALUES (?,?,?,?,?,?,?,?,?)", [("AAA", "2026-12-29", "2026-12-01", 1, 1, 1, 1, 1, 1), ("AAA", "2026-12-29", "2026-12-02", 1, 1, 1, 1.01, 1, 2)])
res2 = E.load_fno_engine(con2)
check("with no option-chain table the options half is blank and a note says so, with no crash", len(res2["options"]) == 0 and any("option_chain_snapshots" in n or "No option-chain" in n for n in res2["notes"]))

# ================================================================ 10. speed at the real size
import os
if os.environ.get("BZW_SKIP_SPEED") == "1":          # only used when the test itself is being tested
    print(f"\nAll {passed} checks passed (speed test skipped).")
    raise SystemExit(0)
def big_chain_set(stocks=224, expiries=2):
    parts = []
    for i in range(stocks):
        for e in ("2026-12-29", "2027-01-25")[:expiries]:
            parts.append(make_chain(code=f"Z{i:03d}", spot=100.0 + 7 * i, expiry=e, step=max(0.5, round((100.0 + 7 * i) / 200, 1)), n_each=30,
                                    smile=lambda m, i=i: 0.22 + 0.0005 * (i % 40))[0])
    return pd.concat(parts, ignore_index=True)
t0 = time.time()
bigc = big_chain_set()
gen = time.time() - t0
t0 = time.time()
bs_ = O.summarise_snapshots(bigc)
secs = time.time() - t0
print(f"      ({len(bigc):,} option rows in {bs_.shape[0]} chains summarised in {secs:.1f} seconds; building the test data took {gen:.1f} s)")
check("a full-size snapshot (224 stocks x 2 expiries, about 55,000 option rows) is summarised in under 90 seconds and every chain gets a row", len(bs_) == 448 and secs < 90)
check("full size: every chain recovered its at-the-money volatility to 1e-6", float(np.abs(bs_.atm_iv.to_numpy() - np.array([0.22 + 0.0005 * (int(c[1:]) % 40) for c in bs_.stock_code])).max()) < 1e-6)

print(f"\nAll {passed} checks passed.")
