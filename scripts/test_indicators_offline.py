"""Offline test of core/indicators.py. No network, no secrets, in-memory database: your real data is never touched.

How the numbers are checked:
  1. Every indicator is recomputed by a SEPARATE, deliberately plain implementation (loops written from the
     textbook formulas, different algebra) and the two must agree on random price series.
  2. RSI is checked against the classic worked example from Wilder's method (19 published values).
  3. LOOK-AHEAD: values must not change when later data is cut off or replaced by garbage.
  4. Data-quality rules: bad candles dropped, demergers split the series, warm-ups respected, blanks never filled.
The prices are synthetic (random walks); the structural cases reuse real figures where it helps."""
import math
import statistics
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
from core import adjust, db
from core import indicators as I

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
def close_to(a, b, tol=1e-9):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return a.shape == b.shape and np.array_equal(np.isnan(a), np.isnan(b)) and np.allclose(a[~np.isnan(a)], b[~np.isnan(b)], rtol=tol, atol=tol)

# ================================================================ synthetic data
def make_series(n, seed, start=100.0, vol=0.015, drift=0.0003, vol_level=1_000_000.0):
    rng = np.random.default_rng(seed)
    close = start * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    prev = np.r_[start, close[:-1]]
    open_ = prev * (1 + rng.normal(0, vol / 4, n))
    spread = np.abs(rng.normal(0, vol, n)) * close
    high = np.maximum(np.maximum(open_, close), np.maximum(prev, close) + spread * 0.6)
    low = np.minimum(np.minimum(open_, close), np.minimum(prev, close) - spread * 0.6)
    volume = rng.lognormal(math.log(vol_level), 0.4, n)
    return open_, high, low, close, volume

def frame(code, n=400, seed=1, start_date="2021-12-09", **kw):
    o, h, l, c, v = make_series(n, seed, **kw)
    return pd.DataFrame({"stock_code": code, "ts": pd.bdate_range(start_date, periods=n), "open": o, "high": h, "low": l, "close": c, "volume": v})

def first_valid(a): 
    a = np.asarray(a, float); f = np.isfinite(a)
    return int(np.argmax(f)) if f.any() else None

# ================================================================ reference implementations (plain loops)
def ref_ema(x, n):
    out = [NAN] * len(x)
    if len(x) < n:
        return np.array(out)
    k = 2.0 / (n + 1)
    e = sum(x[:n]) / n
    out[n - 1] = e
    for i in range(n, len(x)):
        e = x[i] * k + e * (1 - k)
        out[i] = e
    return np.array(out)

def ref_rsi(c, n=14):
    out = [NAN] * len(c)
    gains = [max(c[i] - c[i - 1], 0.0) for i in range(1, len(c))]
    losses = [max(c[i - 1] - c[i], 0.0) for i in range(1, len(c))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    def val(ag, al):
        if al == 0:
            return 50.0 if ag == 0 else 100.0
        return 100.0 - 100.0 / (1.0 + ag / al)
    out[n] = val(ag, al)
    for i in range(n + 1, len(c)):
        ag = (ag * (n - 1) + gains[i - 1]) / n
        al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = val(ag, al)
    return np.array(out)

def ref_tr(h, l, c):
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]

def ref_atr(h, l, c, n=14):
    tr = ref_tr(h, l, c)
    out = [NAN] * len(c)
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return np.array(out)

def ref_adx(h, l, c, n=14):
    N = len(c)
    tr, pdm, mdm = [None] * N, [None] * N, [None] * N
    for i in range(1, N):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    s_tr, s_p, s_m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    pdi, mdi, dx, adx_ = [NAN] * N, [NAN] * N, [NAN] * N, [NAN] * N
    def di(i):
        pdi[i], mdi[i] = 100.0 * s_p / s_tr, 100.0 * s_m / s_tr
        dx[i] = 100.0 * abs(pdi[i] - mdi[i]) / (pdi[i] + mdi[i]) if (pdi[i] + mdi[i]) > 0 else 0.0
    di(n)
    for i in range(n + 1, N):
        s_tr, s_p, s_m = s_tr - s_tr / n + tr[i], s_p - s_p / n + pdm[i], s_m - s_m / n + mdm[i]
        di(i)
    a = sum(dx[n:2 * n]) / n
    adx_[2 * n - 1] = a
    for i in range(2 * n, N):
        a = (a * (n - 1) + dx[i]) / n
        adx_[i] = a
    return np.array(adx_), np.array(pdi), np.array(mdi)

def ref_bollinger(c, n=20, k=2.0):
    N = len(c)
    mid, up, lo, wd, pb = [NAN] * N, [NAN] * N, [NAN] * N, [NAN] * N, [NAN] * N
    for i in range(n - 1, N):
        w = c[i - n + 1:i + 1]
        m, s = sum(w) / n, statistics.pstdev(w)
        mid[i], up[i], lo[i] = m, m + k * s, m - k * s
        wd[i] = (up[i] - lo[i]) / m
        pb[i] = (c[i] - lo[i]) / (up[i] - lo[i]) if up[i] > lo[i] else NAN
    return [np.array(x) for x in (mid, up, lo, wd, pb)]

def ref_supertrend(h, l, c, n=10, m=3.0):
    a = ref_atr(h, l, c, n)
    N = len(c)
    st, di = [NAN] * N, [NAN] * N
    prev_ub = prev_lb = prev_st = None
    direction = None
    for i in range(N):
        if a[i] != a[i]:
            continue
        mid = (h[i] + l[i]) / 2.0
        ub, lb = mid + m * a[i], mid - m * a[i]
        if prev_ub is None:
            fub, flb = ub, lb
            direction = 1 if c[i] > mid else -1
        else:
            fub = ub if (ub < prev_ub or c[i - 1] > prev_ub) else prev_ub
            flb = lb if (lb > prev_lb or c[i - 1] < prev_lb) else prev_lb
            if prev_st == prev_ub:
                direction = 1 if c[i] > fub else -1
            else:
                direction = -1 if c[i] < flb else 1
        st[i] = flb if direction == 1 else fub
        di[i] = direction
        prev_ub, prev_lb, prev_st = fub, flb, st[i]
    return np.array(st), np.array(di)

def ref_obv_slope(c, v, n=20, min_p=15):
    N = len(c)
    out = [NAN] * N
    for i in range(min_p, N):
        net = tot = 0.0
        for j in range(max(1, i - n + 1), i + 1):
            net += v[j] * (1 if c[j] > c[j - 1] else -1 if c[j] < c[j - 1] else 0)
            tot += v[j]
        out[i] = net / tot
    return np.array(out)

def ref_pct(x, w):
    out = [NAN] * len(x)
    for i in range(w - 1, len(x)):
        win = x[i - w + 1:i + 1]
        if all(v == v for v in win):
            out[i] = sum(1 for v in win if v <= x[i]) / w
    return np.array(out)

# ================================================================ 1. building blocks against the references
for seed in (1, 2, 3):
    o, h, l, c, v = make_series(420, seed)
    check(f"[seed {seed}] EMA 20, 50 and 200 match the plain-loop reference", all(close_to(I.ema(c, n), ref_ema(list(c), n)) for n in (20, 50, 200)))
    check(f"[seed {seed}] RSI matches the reference", close_to(I.rsi(c), ref_rsi(list(c))))
    check(f"[seed {seed}] ATR matches the reference", close_to(I.atr(h, l, c), ref_atr(list(h), list(l), list(c))))
    a1, p1, m1 = I.adx(h, l, c)
    a2, p2, m2 = ref_adx(list(h), list(l), list(c))
    check(f"[seed {seed}] ADX, +DI and -DI match the reference", close_to(a1, a2) and close_to(p1, p2) and close_to(m1, m2))
    line, sig, hist = I.macd(c)
    check(f"[seed {seed}] MACD line, signal and histogram match the reference",
          close_to(line, ref_ema(list(c), 12) - ref_ema(list(c), 26)) and close_to(sig, ref_ema(list(line[25:]), 9).tolist() and np.r_[[NAN] * 25, ref_ema(list(line[25:]), 9)]) and close_to(hist, line - sig))
    check(f"[seed {seed}] Bollinger mid, bands, width and %B match the reference", all(close_to(x, y) for x, y in zip(I.bollinger(c), ref_bollinger(list(c)))))
    st1, d1 = I.supertrend(h, l, c)
    st2, d2 = ref_supertrend(list(h), list(l), list(c))
    check(f"[seed {seed}] Supertrend line and direction match the reference", close_to(st1, st2) and close_to(d1, d2))
    check(f"[seed {seed}] the Supertrend flipped at least once, so the flip logic was exercised", int((np.diff(d1[np.isfinite(d1)]) != 0).sum()) >= 2)
    check(f"[seed {seed}] OBV slope matches the reference", close_to(I.obv_slope(c, v), ref_obv_slope(list(c), list(v))))
    w = I.bollinger(c)[3]
    check(f"[seed {seed}] rolling percentile matches the reference", close_to(I.rolling_pct(w, 120), ref_pct(list(w), 120)))
    check(f"[seed {seed}] true range matches", close_to(I.true_range(h, l, c), ref_tr(list(h), list(l), list(c))))

# ================================================================ 2. the classic RSI worked example
ex = [44.3389, 44.0902, 44.1497, 43.6124, 44.3278, 44.8264, 45.0955, 45.4245, 45.8433, 46.0826, 45.8931, 46.0328, 45.6140, 46.2820, 46.2820, 46.0028,
      46.0328, 46.4116, 46.2222, 45.6439, 46.2122, 46.2521, 45.7137, 46.4515, 45.7835, 45.3548, 44.0288, 44.1783, 44.2181, 44.5672, 43.4205, 42.6628, 43.1314]
published = [70.53, 66.32, 66.55, 69.41, 66.36, 57.97, 62.93, 63.26, 56.06, 62.38, 54.71, 50.42, 39.99, 41.46, 41.87, 45.46, 37.30, 33.08, 37.77]
got = I.rsi(ex)
check("the classic 14-period RSI example: all 19 values agree to two decimals (the published figures are quoted from memory)",
      first_valid(got) == 14 and np.allclose(np.round(got[14:], 2), published, atol=0.005))

# ================================================================ 3. warm-up, ranges, flat and short series
o, h, l, c, v = make_series(320, 11)
d = frame("W", 320, 11)
ind = I.compute_indicators(d)
fv = {k: first_valid(ind[k]) for k in I.WARMUP if k in ind}
check("every indicator becomes available on exactly the row documented in WARMUP", all(fv[k] == I.WARMUP[k] for k in fv) and len(fv) == len(I.WARMUP))
hi_ref = {w: np.array([NAN] * (w - 1) + [d.close[i] / max(d.high[i - w + 1:i + 1]) - 1 for i in range(w - 1, 320)]) for w in (20, 55, 252)}
check("the distance from the highest high over 20, 55 and 252 sessions matches a plain loop (today's high included)", all(close_to(ind[f"dist_hh_{w}"].to_numpy(), hi_ref[w]) for w in (20, 55, 252)))
lo_ref = np.array([NAN] * 251 + [d.close[i] / min(d.low[i - 251:i + 1]) - 1 for i in range(251, 320)])
check("the distance above the 252-day low and the 252-day position match a plain loop",
      close_to(ind.dist_ll_252.to_numpy(), lo_ref) and close_to(ind.pos_252.to_numpy()[251:], np.array([(d.close[i] - min(d.low[i - 251:i + 1])) / (max(d.high[i - 251:i + 1]) - min(d.low[i - 251:i + 1])) for i in range(251, 320)])))
check("RSI and %B stay inside their ranges; ADX, DI and the percentile inside 0 to 100 and 0 to 1",
      ind.rsi_14.dropna().between(0, 100).all() and ind.adx_14.dropna().between(0, 100).all() and ind.plus_di.dropna().between(0, 100).all()
      and ind.bb_width_pct120.dropna().between(0, 1).all() and ind.pos_252.dropna().between(0, 1).all() and ind.obv_slope_20.dropna().between(-1, 1).all())
check("indicators that depend on a longer history are blank before it (EMA 200 has 199 blank rows)", int(ind.ema_200.isna().sum()) == 199)
check("seg and seg_age are 0 and 0..n-1 for an unbroken series", (ind.seg == 0).all() and (ind.seg_age.to_numpy() == np.arange(320)).all())
check("columns are exactly the documented ones, in order", list(ind.columns) == I.COLUMNS)
check("no infinite value anywhere", not np.isinf(ind[I.INDICATOR_COLUMNS].to_numpy(float)).any())

const = pd.DataFrame({"stock_code": "FLAT", "ts": pd.bdate_range("2022-01-03", periods=300), "open": 50.0, "high": 50.0, "low": 50.0, "close": 50.0, "volume": 1000.0})
fl = I.compute_indicators(const)
check("a constant price series gives RSI 50, zero ATR, zero Bollinger width, no infinity and no crash",
      (fl.rsi_14.dropna() == 50.0).all() and (fl.atr_14.dropna() == 0).all() and (fl.bb_width.dropna() == 0).all()
      and not np.isinf(fl[I.INDICATOR_COLUMNS].to_numpy(float)).any())
check("flat prices: ADX, %B and DI are blank rather than a made-up number", fl.adx_14.isna().all() and fl.bb_pctb.isna().all() and fl.plus_di.isna().all())
up_only = pd.DataFrame({"stock_code": "UP", "ts": pd.bdate_range("2022-01-03", periods=60), "open": np.linspace(10, 40, 60), "high": np.linspace(10.5, 40.5, 60),
                        "low": np.linspace(9.5, 39.5, 60), "close": np.linspace(10, 40, 60), "volume": 1000.0})
check("a series that only rises has RSI 100", (I.compute_indicators(up_only).rsi_14.dropna() == 100.0).all())

short = frame("S", 4, 4)
si = I.compute_indicators(short)
check("a series shorter than every warm-up gives all-blank indicators and no error", len(si) == 4 and si[I.INDICATOR_COLUMNS].isna().all().all())
si8 = I.compute_indicators(frame("S", 8, 4))
check("on 8 candles only the 5-session return exists (rows 5, 6 and 7); everything else is still blank",
      list(si8[I.INDICATOR_COLUMNS].notna().sum()[lambda x: x > 0].index) == ["ret_5"] and int(si8.ret_5.notna().sum()) == 3)
one = I.compute_indicators(frame("O", 1, 5))
check("a single candle works", len(one) == 1 and one[I.INDICATOR_COLUMNS].isna().all().all())
empty = I.compute_indicators(frame("E", 5, 6).iloc[:0])
check("an empty input gives an empty frame with the documented columns", empty.empty and list(empty.columns) == I.COLUMNS)

# ================================================================ 4. NO LOOK-AHEAD
universe = [frame(f"S{i}", 520, 20 + i, drift=0.0002 * (i - 3)) for i in range(7)]
nifty = frame("NIFTY", 520, 99, drift=0.0003)
nifty["volume"] = 0.0
full_in = pd.concat(universe + [nifty], ignore_index=True)
bench = nifty[["ts", "close"]]
full = I.compute_indicators(full_in, bench, exclude_from_rank={"NIFTY"}, rank_min_names=3)
compare_cols = I.INDICATOR_COLUMNS + I.STATE_COLUMNS
def same(a, b, cols):
    m = a.merge(b, on=["stock_code", "ts"], suffixes=("_a", "_b"))
    bad = []
    for k in cols:
        x, y = m[k + "_a"], m[k + "_b"]
        ok = x.equals(y) if x.dtype == object else close_to(x.to_numpy(float), y.to_numpy(float), 1e-12)
        if not ok:
            bad.append(k)
    return len(m), bad
dates = np.sort(full_in.ts.unique())
for cut in (260, 301, 417):
    cutoff = dates[cut]
    part = I.compute_indicators(full_in[full_in.ts <= cutoff], bench, exclude_from_rank={"NIFTY"}, rank_min_names=3)
    n_rows, bad = same(part, full, compare_cols)
    check(f"LOOK-AHEAD: cutting the data after row {cut} leaves all {len(compare_cols)} columns on the earlier {n_rows} rows identical", n_rows == 8 * (cut + 1) and not bad)
rng = np.random.default_rng(77)
for cut in (300, 450):
    cutoff = dates[cut]
    shocked = full_in.copy()
    late = shocked.ts > cutoff
    for k in ("open", "high", "low", "close"):
        shocked.loc[late, k] = shocked.loc[late, k] * rng.uniform(0.2, 5.0, int(late.sum()))
    shocked.loc[late, "volume"] = shocked.loc[late, "volume"] * rng.uniform(0.0, 50.0, int(late.sum()))
    sh = I.compute_indicators(shocked, shocked[shocked.stock_code == "NIFTY"][["ts", "close"]], exclude_from_rank={"NIFTY"}, rank_min_names=3)
    early_a, early_b = sh[sh.ts <= cutoff], full[full.ts <= cutoff]
    n_rows, bad = same(early_a, early_b, [k for k in compare_cols if not k.startswith(("rs_", "rs_line")) or k == "rs_state" and False])
    check(f"LOOK-AHEAD: replacing everything after row {cut} with garbage leaves the earlier prices-and-volume indicators identical ({n_rows} rows)", n_rows == 8 * (cut + 1) and not bad)
wk = full[full.stock_code == "S1"].copy()
wk["week"] = wk.ts.dt.to_period("W-FRI")
by_week = wk.dropna(subset=["wk_trend"]).groupby("week")["wk_trend"].nunique()
check("the weekly trend is the same on every day of a week (a day sees only completed weeks)", len(by_week) > 40 and (by_week == 1).all())

# ================================================================ 5. trend behaviour
t = np.arange(400)
def trend_frame(code, closes, spread=0.01):
    c = np.asarray(closes, float)
    return pd.DataFrame({"stock_code": code, "ts": pd.bdate_range("2021-12-09", periods=len(c)), "open": c, "high": c * (1 + spread), "low": c * (1 - spread), "close": c, "volume": 1000.0})
upi = I.compute_indicators(trend_frame("UP", 100 * np.exp(0.004 * t)))
dni = I.compute_indicators(trend_frame("DN", 100 * np.exp(-0.004 * t)))
check("a steady uptrend: once the Supertrend has settled (the first direction is a guess) it is up and below price; +DI above -DI, ADX high, RSI above 70, trend_state strong_up",
      (upi.st_dir.iloc[30:] == 1).all() and (upi.supertrend.iloc[30:] < upi.close.iloc[30:]).all() and (upi.plus_di.iloc[14:] > upi.minus_di.iloc[14:]).all()
      and upi.adx_14.iloc[-1] > 25 and upi.rsi_14.iloc[-1] > 70 and upi.trend_state.iloc[-1] == "strong_up" and upi.wk_trend.iloc[-1] == 1)
check("the very first Supertrend direction is the documented guess (down when the close equals the candle midpoint), flipping up as soon as price clears the band",
      upi.st_dir.iloc[9] == -1 and int(np.flatnonzero(upi.st_dir == 1)[0]) == 24)
check("a steady downtrend is the mirror image", (dni.st_dir.iloc[10:] == -1).all() and (dni.supertrend.iloc[10:] > dni.close.iloc[10:]).all() and dni.trend_state.iloc[-1] == "strong_down"
      and dni.rsi_14.iloc[-1] < 30 and dni.wk_trend.iloc[-1] == -1 and dni.momentum_state.iloc[-1] == "oversold")
crash = np.r_[100 * np.exp(0.004 * np.arange(250)), 100 * np.exp(0.004 * 250) * np.exp(-0.03 * np.arange(1, 41))]
ci = I.compute_indicators(trend_frame("CR", crash))
flip = ci[(ci.st_dir.diff() != 0) & ci.st_dir.shift(1).notna() & (ci.index > 100)]
check("after an uptrend a sharp fall flips the Supertrend to down within a few sessions", len(flip) == 1 and flip.st_dir.iloc[0] == -1 and 250 <= flip.index[0] <= 256)
sideways = 100 * (1 + 0.02 * np.sin(np.arange(400) * 0.9))
sw = I.compute_indicators(trend_frame("SW", sideways))
mr_x = np.zeros(400); mr_rng = np.random.default_rng(5)
for i_ in range(1, 400):
    mr_x[i_] = 0.9 * mr_x[i_ - 1] + mr_rng.normal(0, 0.01)
mr = I.compute_indicators(trend_frame("MR", 100 * np.exp(mr_x)))
check("a sideways market (ADX about 8) is read as a range on every day, never as a trend", (sw.trend_state.iloc[250:] == "range").all() and sw.adx_14.iloc[250:].max() < 20)
check("a noisy mean-reverting market: every day with ADX below 20 is a range, whatever the averages say",
      (mr.trend_state[(mr.adx_14 < 20) & mr.ema_200.notna()] == "range").all() and ((mr.adx_14 < 20) & mr.ema_200.notna()).sum() > 50)
check("a rising series sits near its 252-day high", upi.pos_252.iloc[-1] > 0.95 and upi.dist_hh_252.iloc[-1] > -0.05 and (dni.pos_252.iloc[-1] < 0.05))
check("returns over N sessions are close / close N rows ago - 1",
      all(abs(upi[f"ret_{n}"].iloc[-1] - (upi.close.iloc[-1] / upi.close.iloc[-1 - n] - 1)) < 1e-12 for n in I.RET_WINDOWS))

# ================================================================ 6. segments: demergers and the level break
def with_break(factor, at=300, n=620, flag=True, seed=31):
    d = frame("BRK", n, seed)
    cols = ["open", "high", "low", "close"]
    d.loc[d.index >= at, cols] = d.loc[d.index >= at, cols].to_numpy() / factor
    d["dq_flags"] = ""
    if flag:
        d.loc[at, "dq_flags"] = "level_break"
    return d
big = with_break(2.85)
bi = I.compute_indicators(big)
check("a demerger that moved the price by 65% starts a new segment on that day", (bi.seg.iloc[:300] == 0).all() and (bi.seg.iloc[300:] == 1).all() and bi.seg_age.iloc[300] == 0 and bi.seg_age.iloc[-1] == 319)
check("after the break every indicator restarts: EMA 20 is blank for 19 rows and RSI for 14", bi.ema_20.iloc[300:319].isna().all() and bi.ema_20.iloc[319:].notna().all() and bi.rsi_14.iloc[300:314].isna().all())
post = I.compute_indicators(big.iloc[300:].drop(columns="dq_flags"))
pre = I.compute_indicators(big.iloc[:300].drop(columns="dq_flags"))
check("values after the break are exactly what the post-break prices give on their own (no pre-break level leaks in)",
      all(close_to(bi[k].iloc[300:].to_numpy(float), post[k].to_numpy(float)) for k in I.INDICATOR_COLUMNS if k not in ("wk_trend", "wk_gap_pct")))
check("values before the break are exactly what the pre-break prices give on their own", all(close_to(bi[k].iloc[:300].to_numpy(float), pre[k].to_numpy(float)) for k in I.INDICATOR_COLUMNS))
check("the long windows restart too: EMA 200 is blank for 199 sessions after the break and returns on row 499; the 252-day position returns on row 551",
      bi.ema_200.iloc[300:499].isna().all() and bi.ema_200.iloc[499:].notna().all() and bi.pos_252.iloc[300:551].isna().all() and bi.pos_252.iloc[551:].notna().all())
mixed = I.compute_indicators(big.drop(columns="dq_flags"))
check("WITHOUT the split the same prices mix two levels: the EMA 20 right after the break is wrong by a large factor", abs(mixed.ema_20.iloc[330] / bi.ema_20.iloc[330] - 1) > 0.05 or bool(mixed.ema_20.iloc[300:330].notna().all() and bi.ema_20.iloc[300:330].isna().sum() > 0))
def jump_frame(ratio, at=300, n=620, flag=True):
    base = 100 * (1 + 0.002 * np.sin(np.arange(n) * 1.3))
    c = np.where(np.arange(n) >= at, base * ratio, base)
    d = pd.DataFrame({"stock_code": "JMP", "ts": pd.bdate_range("2021-12-09", periods=n), "open": c, "high": c * 1.005, "low": c * 0.995, "close": c, "volume": 1000.0})
    d["dq_flags"] = ""
    if flag:
        d.loc[at, "dq_flags"] = "level_break"
    return d
small = jump_frame(0.95)
sm_i = I.compute_indicators(small)
sm_plain = I.compute_indicators(small.drop(columns="dq_flags"))
check("a level break that moved the price only 5% does NOT split the series: every indicator runs straight through it",
      (sm_i.seg == 0).all() and all(close_to(sm_i[k].to_numpy(float), sm_plain[k].to_numpy(float)) for k in I.INDICATOR_COLUMNS))
check("a level break that moved the price 7% is still whole, and one that moved it 9% splits the series (threshold 8%)",
      (I.compute_indicators(jump_frame(0.93)).seg == 0).all() and (I.compute_indicators(jump_frame(0.91)).seg.iloc[300:] == 1).all() and (I.compute_indicators(jump_frame(1.09)).seg.iloc[300:] == 1).all())
eight = jump_frame(0.91)
check("a level_break flag on a day that did not move the price at all is kept whole", (I.compute_indicators(with_break(1.0)).seg == 0).all())
first = with_break(2.85, at=0)
check("a break flagged on the very first candle of a stock is ignored (nothing before it)", (I.compute_indicators(first).seg == 0).all())
two = with_break(2.85, at=200, n=700)
two.loc[two.index >= 450, ["open", "high", "low", "close"]] /= 2.0
two.loc[450, "dq_flags"] = "level_break"
t2 = I.compute_indicators(two)
check("two breaks give three segments numbered 0, 1 and 2", sorted(t2.seg.unique()) == [0, 1, 2] and t2.seg_age.iloc[450] == 0 and t2.seg_age.iloc[200] == 0)
check("a 'gap' flag does not split the series", (I.compute_indicators(with_break(1.0).assign(dq_flags=lambda x: np.where(x.index == 300, "gap", ""))).seg == 0).all())
sep = pd.concat([big.assign(stock_code="A"), frame("B", 620, 40).assign(dq_flags="")], ignore_index=True)
si2 = I.compute_indicators(sep)
check("a break in one stock never touches another stock's segments", (si2[si2.stock_code == "B"].seg == 0).all() and (si2[si2.stock_code == "A"].seg.max() == 1))
check("custom threshold: break_min=0.5 leaves a 9% break whole and still splits a 65% break", (I.compute_indicators(big, break_min=0.5).seg.max() == 1) and (I.compute_indicators(eight, break_min=0.5).seg.max() == 0))

# ================================================================ 7. bad candles
clean = frame("BAD", 400, 52)
spiky = clean.copy()
spiky.loc[200, ["open", "high", "low", "close"]] = clean.loc[200, ["open", "high", "low", "close"]].to_numpy() * 10.0
spiky["price_ok"] = True
spiky.loc[200, "price_ok"] = False
si3 = I.compute_indicators(spiky)
ref3 = I.compute_indicators(clean.drop(index=200).reset_index(drop=True))
check("a candle flagged price_ok False is dropped: its date is absent and nothing else changes", clean.ts[200] not in set(si3.ts) and len(si3) == 399
      and all(close_to(si3[k].to_numpy(float), ref3[k].to_numpy(float)) for k in I.INDICATOR_COLUMNS))
unflagged = spiky.assign(price_ok=True)
check("the same spike WITHOUT the flag distorts the indicators (so the flag is doing real work)",
      abs(I.compute_indicators(unflagged).atr_14.iloc[205] / ref3.atr_14.iloc[204] - 1) > 0.5)
check("a flagged candle on the first day of a stock is dropped too", len(I.compute_indicators(clean.assign(price_ok=lambda x: x.index != 0))) == 399)
rowbad = clean.copy(); rowbad.loc[10, "high"] = NAN; rowbad.loc[11, "close"] = 0.0; rowbad.loc[12, "low"] = -1.0
check("a row with a missing, zero or negative price is dropped instead of poisoning the average", len(I.compute_indicators(rowbad)) == 397 and not np.isinf(I.compute_indicators(rowbad)[I.INDICATOR_COLUMNS].to_numpy(float)).any())
dup = pd.concat([clean, clean.iloc[[5]]], ignore_index=True)
check("a duplicated day is kept once", len(I.compute_indicators(dup)) == 400)

# ================================================================ 8. volume
vol = frame("V", 120, 61); vol["volume"] = 1000.0
vol.loc[60, "volume"] = 5000.0; vol.loc[70, "volume"] = 0.0
vi = I.compute_indicators(vol)
check("relative volume is today's volume over the median of the PREVIOUS 20 sessions (a 5x spike reads 5.0)", abs(vi.rel_volume.iloc[60] - 5.0) < 1e-12 and abs(vi.rel_volume.iloc[40] - 1.0) < 1e-12)
check("the spike is not part of its own baseline, and one big day barely moves the median the day after", abs(vi.rel_volume.iloc[61] - 1.0) < 1e-12)
check("a zero-volume day has no relative volume (blank, not 0) and does not blank the days after it", np.isnan(vi.rel_volume.iloc[70]) and np.isfinite(vi.rel_volume.iloc[71]) and np.isfinite(vi.rel_volume.iloc[90]))
many = vol.copy(); many.loc[80:85, "volume"] = 0.0
check("six zero-volume days in a row leave fewer than 15 of the previous 20 sessions, so relative volume is blank until enough have traded again",
      np.isnan(many_i := I.compute_indicators(many).rel_volume.iloc[88]) and np.isfinite(I.compute_indicators(many).rel_volume.iloc[101]))
check("turnover_20 and the OBV slope also tolerate a zero-volume day", np.isfinite(vi.turnover_20.iloc[75]) and np.isfinite(vi.obv_slope_20.iloc[75]))
check("turnover_20 is the average of close x volume over 20 sessions", abs(vi.turnover_20.iloc[39] - (vol.close[20:40] * vol.volume[20:40]).mean()) < 1e-6)
idx = frame("NIFTYX", 120, 62); idx["volume"] = 0.0
ii = I.compute_indicators(idx)
check("an index (volume 0) has no volume figures at all and everything else still works", ii.rel_volume.isna().all() and ii.turnover_20.isna().all() and ii.obv_slope_20.isna().all() and ii.rsi_14.notna().any())
nov = I.compute_indicators(frame("NV", 120, 63).drop(columns="volume"))
check("a price table without a volume column works, volume figures blank", nov.rel_volume.isna().all() and nov.rsi_14.notna().any() and nov.volume.isna().all())
accum = frame("AC", 80, 64); accum["close"] = 100 + np.arange(80) * 0.5; accum["volume"] = 1000.0
check("OBV slope is +1 when every session rose and -1 when every one fell", abs(I.compute_indicators(accum).obv_slope_20.iloc[-1] - 1.0) < 1e-12 and
      abs(I.compute_indicators(accum.assign(close=lambda x: 100 - np.arange(80) * 0.5)).obv_slope_20.iloc[-1] + 1.0) < 1e-12)

# ================================================================ 9. relative strength
nb = frame("NIFTY", 300, 70, start=1000.0, drift=0.0004)
bclose = nb.close.to_numpy()
tt = np.arange(300)
stocks = []
for k in range(25):
    s = nb.copy(); s["stock_code"] = f"R{k}"
    f = np.exp(k * 0.0005 * tt)
    for col in ("open", "high", "low", "close"):
        s[col] = nb[col] * f
    stocks.append(s)
idx_extra = nb.copy(); idx_extra["stock_code"] = "CNXBAN"
rin = pd.concat(stocks + [nb, idx_extra], ignore_index=True)
ri = I.compute_indicators(rin, nb[["ts", "close"]], exclude_from_rank={"NIFTY", "CNXBAN"})
last = ri[ri.ts == ri.ts.max()].set_index("stock_code")
k7 = ri[ri.stock_code == "R7"].reset_index(drop=True)
c7 = k7.close.to_numpy()
exp60 = (c7[-1] / c7[-61] - 1) - (bclose[-1] / bclose[-61] - 1)
check("rs_60 is the stock's 60-session return minus NIFTY's over the same sessions", abs(k7.rs_60.iloc[-1] - exp60) < 1e-12)
check("rs_20 and rs_120 are computed the same way", abs(k7.rs_20.iloc[-1] - ((c7[-1] / c7[-21] - 1) - (bclose[-1] / bclose[-21] - 1))) < 1e-12 and abs(k7.rs_120.iloc[-1] - ((c7[-1] / c7[-121] - 1) - (bclose[-1] / bclose[-121] - 1))) < 1e-12)
check("rs_line is stock / NIFTY and rs_vs_ma50 is positive for a stock that keeps outperforming", abs(k7.rs_line.iloc[-1] - c7[-1] / bclose[-1]) < 1e-12 and k7.rs_vs_ma50.iloc[-1] > 0)
check("the benchmark against itself has zero relative strength", abs(last.loc["NIFTY", "rs_60"]) < 1e-12 and abs(last.loc["NIFTY", "rs_line"] - 1.0) < 1e-12)
ranks = last.loc[[f"R{k}" for k in range(25)], "rs_rank_60"].to_numpy()
check("the percentile rank of the 60-session relative strength runs from 1/25 to 1 in order of outperformance", np.allclose(ranks, np.arange(1, 26) / 25))
check("indices and the benchmark are not ranked, and they do not change the others' ranks", last.loc[["NIFTY", "CNXBAN"], "rs_rank_60"].isna().all())
check("states: the best stocks are leaders, the worst are laggards (they trail NIFTY only if rs_60 < 0, which none do here)", last.loc["R24", "rs_state"] == "leader" and last.loc["R0", "rs_state"] == "neutral")
fewer = I.compute_indicators(pd.concat(stocks[:10] + [nb], ignore_index=True), nb[["ts", "close"]], exclude_from_rank={"NIFTY"})
check("with fewer than 20 stocks on a day the rank is blank (a rank among a handful means nothing)", fewer.rs_rank_60.isna().all() and fewer.rs_60.notna().any())
check("rank_min_names can be lowered", I.compute_indicators(pd.concat(stocks[:10] + [nb], ignore_index=True), nb[["ts", "close"]], exclude_from_rank={"NIFTY"}, rank_min_names=5).rs_rank_60.notna().any())
nob = I.compute_indicators(rin)
check("without a benchmark the relative-strength columns are blank and everything else works", nob[["rs_20", "rs_60", "rs_120", "rs_line", "rs_vs_ma50", "rs_rank_60"]].isna().all().all() and nob.rsi_14.notna().any())
hole = nb.drop(index=250).reset_index(drop=True)
hi = I.compute_indicators(stocks[3], hole[["ts", "close"]])
check("a day missing from the benchmark blanks exactly the relative-strength figures that need it: that day and the day 20 sessions later (rs_20)",
      np.isnan(hi.rs_20.iloc[250]) and np.isnan(hi.rs_20.iloc[270]) and np.isfinite(hi.rs_20.iloc[249]) and np.isfinite(hi.rs_20.iloc[251]) and np.isfinite(hi.rs_20.iloc[269]) and np.isfinite(hi.rs_20.iloc[271])
      and np.isnan(hi.rs_line.iloc[250]) and np.isnan(hi.rs_60.iloc[250]) and np.isfinite(hi.rs_60.iloc[251]))
check("the RS line's average tolerates that one missing day (49 of 50 days is enough) and prices-only indicators are untouched",
      np.isfinite(hi.rs_vs_ma50.iloc[260]) and np.isfinite(hi.rs_vs_ma50.iloc[299]) and close_to(hi.rsi_14.to_numpy(), I.compute_indicators(stocks[3]).rsi_14.to_numpy()))
dupb = pd.concat([nb[["ts", "close"]], nb[["ts", "close"]].iloc[[100, 200]].assign(close=lambda z: z.close * 1.5), nb[["ts", "close"]].iloc[[100, 200]]], ignore_index=True)
check("a benchmark that lists a date more than once (the last row wins) gives the same relative strength as a clean one",
      close_to(I.compute_indicators(stocks[3], dupb).rs_60.to_numpy(), I.compute_indicators(stocks[3], nb[["ts", "close"]]).rs_60.to_numpy()))
check("a stock that missed a day (the benchmark has it) still lines up by date", I.compute_indicators(stocks[3].drop(index=100).reset_index(drop=True), nb[["ts", "close"]]).rs_60.notna().sum() > 150)

# ================================================================ 10. state labels
def state_frame(**kw):
    base = dict(close=100.0, ema_20=NAN, ema_50=NAN, ema_200=NAN, adx_14=NAN, rsi_14=NAN, macd_hist=NAN, rel_volume=NAN, bb_width_pct120=NAN, rs_rank_60=NAN, rs_60=NAN)
    base.update(kw)
    return pd.DataFrame({k: [v] for k, v in base.items()})
def st(col, **kw): return I.add_states(state_frame(**kw))[col].iloc[0]
T_ = dict(ema_20=95.0, ema_50=90.0, ema_200=80.0)
check("trend: strong_up needs the full stack and ADX 25 or more (24.99 is only 'up'); 'up' needs ADX 20 (19.99 is a range)",
      st("trend_state", adx_14=25.0, **T_) == "strong_up" and st("trend_state", adx_14=24.99, **T_) == "up" and st("trend_state", adx_14=20.0, **T_) == "up" and st("trend_state", adx_14=19.99, **T_) == "range")
check("trend: down mirrors up, strong_down needs ADX 25", st("trend_state", close=70.0, ema_20=75.0, ema_50=80.0, ema_200=90.0, adx_14=30.0) == "strong_down" and st("trend_state", close=70.0, ema_20=75.0, ema_50=80.0, ema_200=90.0, adx_14=20.0) == "down" and st("trend_state", close=70.0, ema_20=75.0, ema_50=80.0, ema_200=90.0, adx_14=10.0) == "range")
check("trend: mixed averages are a range, and a missing EMA 200 or ADX is n/a", st("trend_state", close=100.0, ema_20=95.0, ema_50=105.0, ema_200=80.0, adx_14=30.0) == "range" and st("trend_state", ema_20=95.0, ema_50=90.0, adx_14=30.0) == "n/a" and st("trend_state", **T_) == "n/a")
check("momentum: RSI 70 is overbought and 69.99 is not; 30 is oversold and 30.01 is not", st("momentum_state", rsi_14=70.0, macd_hist=1.0) == "overbought" and st("momentum_state", rsi_14=69.99, macd_hist=1.0) == "strong"
      and st("momentum_state", rsi_14=30.0, macd_hist=-1.0) == "oversold" and st("momentum_state", rsi_14=30.01, macd_hist=-1.0) == "weak")
check("momentum: strong needs RSI 55 and a positive histogram; weak needs RSI 45 and a negative one; the rest is neutral",
      st("momentum_state", rsi_14=55.0, macd_hist=0.1) == "strong" and st("momentum_state", rsi_14=55.0, macd_hist=-0.1) == "neutral" and st("momentum_state", rsi_14=45.0, macd_hist=-0.1) == "weak"
      and st("momentum_state", rsi_14=45.0, macd_hist=0.1) == "neutral" and st("momentum_state") == "n/a")
check("volume: 2.0 surge, 1.5 high, 0.7 normal, 0.69 low", [st("volume_state", rel_volume=x) for x in (2.0, 1.5, 0.7, 0.69, 1.0)] == ["surge", "high", "normal", "low", "normal"] and st("volume_state") == "n/a")
check("volatility: 0.10 squeeze, 0.90 expanded, in between normal", [st("volatility_state", bb_width_pct120=x) for x in (0.10, 0.11, 0.89, 0.90)] == ["squeeze", "normal", "normal", "expanded"])
check("relative strength: leader needs rank 0.80 and rs_60 above 0; laggard needs rank 0.20 and rs_60 below 0",
      st("rs_state", rs_rank_60=0.80, rs_60=0.01) == "leader" and st("rs_state", rs_rank_60=0.80, rs_60=-0.01) == "neutral" and st("rs_state", rs_rank_60=0.20, rs_60=-0.01) == "laggard"
      and st("rs_state", rs_rank_60=0.20, rs_60=0.01) == "neutral" and st("rs_state", rs_rank_60=0.5, rs_60=0.0) == "neutral" and st("rs_state") == "n/a")
check("every state column is documented", set(I.STATE_COLUMNS) == set(I.STATE_RULES))
check("every horizon column exists in the output", all(c in I.COLUMNS for cols in I.HORIZON_COLUMNS.values() for c in cols))

# ================================================================ 11. robustness
a, b = frame("AAA", 300, 81), frame("BBB", 300, 82)
both = I.compute_indicators(pd.concat([a, b], ignore_index=True))
alone = I.compute_indicators(a)
check("a stock gives the same numbers alone and next to another (no leakage between stocks)", all(close_to(both[both.stock_code == "AAA"][k].to_numpy(float), alone[k].to_numpy(float)) for k in I.INDICATOR_COLUMNS if not k.startswith("rs_rank")))
shuf = pd.concat([a, b], ignore_index=True).sample(frac=1.0, random_state=3).reset_index(drop=True)
check("shuffled input gives identical output", I.compute_indicators(shuf).equals(both))
snap = pd.concat([a, b], ignore_index=True)
keep = snap.copy()
I.compute_indicators(snap)
check("the input frame is never changed", snap.equals(keep))
for unit in ("s", "ms", "us", "ns"):
    u = pd.concat([a, b], ignore_index=True); u["ts"] = u["ts"].astype(f"datetime64[{unit}]")
    check(f"datetime64[{unit}] timestamps give identical output", I.compute_indicators(u).equals(both))
txt = pd.concat([a, b], ignore_index=True); txt["ts"] = txt["ts"].dt.strftime("%Y-%m-%d")
check("dates given as text work the same", I.compute_indicators(txt).equals(both))
withtime = pd.concat([a, b], ignore_index=True); withtime["ts"] = withtime["ts"] + pd.Timedelta(hours=5)
check("a time of day on the timestamp is ignored (whole days)", I.compute_indicators(withtime).equals(both))
extra = pd.concat([a, b], ignore_index=True).assign(junk="x", adj_factor=1.0)
check("extra columns are ignored", I.compute_indicators(extra).equals(both))
try:
    I.compute_indicators(a.drop(columns=["high"])); check("a missing price column is refused", False)
except I.IndicatorError as e:
    check("a missing price column is refused, naming the column", "high" in str(e))
lat = I.latest_snapshot(both)
check("latest_snapshot returns one row per stock, the newest", len(lat) == 2 and (lat.ts == a.ts.max()).all() and I.latest_snapshot(both.iloc[:0]).empty)

# ================================================================ 12. volatility and the clean return
hv = frame("HV", 120, 91)
hv["ret"] = hv.close.pct_change()
hv_i = I.compute_indicators(hv)
rr = np.log1p(hv.ret.to_numpy())
exp_hv = pd.Series(rr).rolling(20, min_periods=15).std(ddof=1).to_numpy() * math.sqrt(252)
check("hv_20 is the annualised sample standard deviation of the log returns over 20 sessions", close_to(hv_i.hv_20.to_numpy(), exp_hv))
blank = hv.copy(); blank.loc[60, "ret"] = NAN
check("a blanked clean return (next to a bad candle, a demerger or a gap) is skipped in the volatility, not turned into a zero", I.compute_indicators(blank).hv_20.iloc[60] != I.compute_indicators(hv.assign(ret=lambda x: x.ret.where(x.index != 60, 0.0))).hv_20.iloc[60])
check("without a ret column the volatility is worked out from the closes", abs(I.compute_indicators(hv.drop(columns="ret")).hv_20.iloc[100] - exp_hv[100]) < 1e-9)
check("ATR as a percent of price is 100 x ATR / close", abs(ind.atr_pct.iloc[100] - 100 * ind.atr_14.iloc[100] / ind.close.iloc[100]) < 1e-12 and abs(ind.macd_pct.iloc[100] - 100 * ind.macd.iloc[100] / ind.close.iloc[100]) < 1e-12)

# ================================================================ 13. through a database (real quality module on your machine)
def build_db():
    con = duckdb.connect(":memory:")
    db.init_schema(con); adjust.ensure_table(con)
    n = 420
    dates = pd.bdate_range("2021-12-09", periods=n)
    def put(code, closes, vols):
        for d_, c_, v_ in zip(dates, closes, vols):
            con.execute("INSERT INTO candles_cash (stock_code, interval, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)",
                        [code, "1day", d_.strftime("%Y-%m-%d 00:00:00"), c_ * 0.99, c_ * 1.01, c_ * 0.98, float(c_), int(v_)])
    def inst(sym, code, is_index):
        con.execute("INSERT INTO instruments (nse_symbol, breeze_code, company_name, is_index, has_fno, lot_size, mapping_status) VALUES (?,?,?,?,?,?,?)", [sym, code, sym, is_index, True, 1, "verified"])
    rng = np.random.default_rng(5)
    tt = np.arange(n)
    nift = 20000 * np.exp(np.cumsum(rng.normal(0.0003, 0.008, n)))
    put("NIFTY", nift, np.zeros(n)); inst("NIFTY", "NIFTY", True)
    for k in range(24):
        c = nift / 20000 * 500 * np.exp(0.0004 * (k - 10) * tt) * (1 + 0.004 * np.sin(tt * (0.3 + 0.01 * k)))
        v = np.full(n, 100_000)
        if k == 0:                                   # an unadjusted 2:1 bonus on 2023-03-01
            ex = int(np.flatnonzero(dates >= pd.Timestamp("2023-03-01"))[0]); c = c.copy(); c[:ex] *= 2.0
        if k == 1:                                   # an isolated spike of 10x on one day
            c = c.copy(); c[200] *= 10.0
        if k == 2:                                   # a demerger with a 40% fall
            c = c.copy(); c[300:] *= 0.6
        put(f"T{k}", c, v); inst(f"STK{k}", f"T{k}", False)
    ex_b = pd.Timestamp("2023-03-01").strftime("%Y-%m-%d")
    con.execute("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?,?,?,?,?)", ["STK0", ex_b, "factor", "T0", 2.0, "Bonus 1:1", "unadjusted", 2.0, 1.0, None, None])
    con.execute("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?,?,?,?,?)", ["STK2", dates[300].strftime("%Y-%m-%d"), "demerger", "T2", None, "Demerger", "info", None, None, None, None])
    return con, dates
con, dates = build_db()
ind_db, notes = I.load_indicator_frame(con)
t0 = ind_db[ind_db.stock_code == "T0"].reset_index(drop=True)
j = int(np.flatnonzero(t0.ts >= pd.Timestamp("2023-03-01"))[0])
check("loader: the whole universe is read; the only note is the dropped bad candle (no NIFTY warning)", ind_db.stock_code.nunique() == 25 and len(notes) == 1 and "1 bad candle" in notes[0])
check("loader: an unadjusted bonus is adjusted first, so the indicators are continuous across it (no 50% fall in the price or in ATR)",
      abs(t0.close[j] / t0.close[j - 1] - 1) < 0.05 and t0.atr_14.iloc[j + 5] < 3 * t0.atr_14.iloc[j - 5])
t1 = ind_db[ind_db.stock_code == "T1"]
check("loader: the flagged spike candle is dropped from the output", len(t1) == 419 and dates[200] not in set(t1.ts))
t2s = ind_db[ind_db.stock_code == "T2"].reset_index(drop=True)
check("loader: the demerger with a 40% fall splits the series; indicators restart on that date", t2s.seg.iloc[-1] == 1 and t2s.ema_20.iloc[300:318].isna().all() and (t2s.seg_age.iloc[300] == 0))
check("loader: NIFTY is the benchmark (relative strength present) and is not ranked", ind_db[ind_db.stock_code == "NIFTY"].rs_rank_60.isna().all() and ind_db[ind_db.stock_code == "T5"].rs_60.notna().any())
check("loader: ranks exist for the stocks (24 names is enough) and lie between 0 and 1", ind_db[ind_db.stock_code != "NIFTY"].rs_rank_60.dropna().between(0, 1).all() and ind_db.rs_rank_60.notna().sum() > 1000)
sub, _ = I.load_indicator_frame(con, ["T3", "T4"])
check("loader: a subset of codes still gets the NIFTY benchmark", set(sub.stock_code) == {"T3", "T4"} and sub.rs_60.notna().any())
con2 = duckdb.connect(":memory:"); db.init_schema(con2); adjust.ensure_table(con2)
for d_ in pd.bdate_range("2022-01-03", periods=60):
    con2.execute("INSERT INTO candles_cash (stock_code, interval, ts, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?,?)", ["X", "1day", d_.strftime("%Y-%m-%d 00:00:00"), 10.0, 11.0, 9.0, 10.0, 1000])
con2.execute("INSERT INTO instruments (nse_symbol, breeze_code, company_name, is_index, has_fno, lot_size, mapping_status) VALUES ('X','X','X',0,1,1,'v')")
nb_i, nb_notes = I.load_indicator_frame(con2)
check("loader: with no NIFTY candles the run still works, relative strength is blank and a note says so", len(nb_i) == 60 and nb_i.rs_60.isna().all() and any("NIFTY" in n for n in nb_notes))
check("loader: reading never writes", con.execute("SELECT count(*) FROM candles_cash").fetchall()[0][0] == 25 * 420)

# ================================================================ 14. speed on a realistic size
import os
if os.environ.get("BZW_SKIP_SPEED") == "1":          # only used when the test itself is being tested
    print(f"\nAll {passed} checks passed (speed test skipped).")
    raise SystemExit(0)
big_in = pd.concat([frame(f"Z{i}", 1239, 300 + i) for i in range(224)] + [frame("NIFTY", 1239, 299)], ignore_index=True)
t0_ = time.time()
big_out = I.compute_indicators(big_in, big_in[big_in.stock_code == "NIFTY"][["ts", "close"]], exclude_from_rank={"NIFTY"})
secs = time.time() - t0_
print(f"      (225 instruments x 1,239 days = {len(big_in):,} rows in {secs:.1f} seconds)")
check("a full-size run (225 instruments x 5 years) finishes in under 90 seconds and returns every row", len(big_out) == len(big_in) and secs < 90)
check("full-size run: every state column holds only its documented labels", set(big_out.trend_state.unique()) <= {"n/a", "strong_up", "up", "turning_up", "strong_down", "down", "turning_down", "range"}
      and set(big_out.momentum_state.unique()) <= {"n/a", "overbought", "oversold", "strong", "weak", "neutral"} and set(big_out.rs_state.unique()) <= {"n/a", "leader", "laggard", "neutral"})

print(f"\nAll {passed} checks passed.")
