"""Option-chain features and implied volatility. Everything is worked out on read from the chain snapshots.

WHAT BREEZE GIVES (from your probe): per strike, last price, open interest, change in open interest, volume, bid and ask,
and the spot price. It does NOT give implied volatility or Greeks, so they are computed here.

THE MODEL. NSE options are European (exercise only at expiry), so the Black-Scholes family applies exactly. Implied
volatility is found with the FORWARD form of Black's formula:

    call = DF * (F * N(d1) - K * N(d2))      put = DF * (K * N(-d2) - F * N(-d1))
    d1 = (ln(F / K) + 0.5 * sigma^2 * T) / (sigma * sqrt(T)),   d2 = d1 - sigma * sqrt(T),   DF = exp(-r * T)

where F is the forward price. Using F from put-call parity makes the result independent of the dividend and the
interest assumption: for a strike with both a call and a put, F = K + (C - P) / DF. That is how the forward is found
(the median over the strikes closest to the money). The risk-free rate r only affects the discount factor, which cancels
for the implied forward, so RATE matters very little. It is a parameter, not a measured number.

T is calendar days to expiry / 365. The expiry is taken at the close, so T = days / 365 with a floor of MIN_DAYS.

WHAT IS CALCULATED
  iv_by_strike       implied volatility for every usable strike (out-of-the-money options are used: puts below the forward,
                     calls above it, because they carry the least intrinsic value and the cleanest price)
  atm_iv             implied volatility at the forward, interpolated between the nearest usable strikes below and above it;
                     both must be within ATM_BAND (5%) of the forward, otherwise it is left blank
  expected_move      forward x atm_iv x sqrt(T): one standard deviation of the move to expiry, in rupees and in percent
  skew_25            iv(put at 25 delta) - iv(call at 25 delta): positive when downside protection costs more
  pcr_oi, pcr_vol    put open interest / call open interest, and the same for volume
  walls              the strikes with the largest call open interest above spot (resistance) and the largest put open
                     interest below spot (support), the share of the side's open interest at that strike, and the daily
                     change of open interest at the wall (oi_change is the day's change in contracts)
  max_pain           the strike at which the option sellers would pay out the least at expiry
  iv_rank / iv_percentile   where today's atm_iv sits in the stored history (blank until enough days exist)

QUALITY RULES (a quote is used only if it passes all of them)
  - the last price must be positive and the traded time must be on the snapshot day (is_stale False);
  - the price must be above the intrinsic floor of the forward (otherwise the quote is below arbitrage and no
    volatility exists);
  - the price must be at least MIN_PRICE (a tick or two is noise);
  - the volatility must be between IV_MIN and IV_MAX;
  - an option with no open interest and no volume is skipped.
  Anything else is left blank. Nothing is filled in.

A SNAPSHOT AFTER THE CLOSE carries the day's closing prices. A snapshot taken during the market carries prices of
different times for different strikes, so its implied volatilities are less consistent. The label of each snapshot is kept.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

RATE = 0.065
MIN_DAYS = 0.5
MIN_PRICE = 0.15
IV_MIN, IV_MAX = 0.01, 3.0
ATM_BAND = 0.05             # both strikes used for the at-the-money volatility must be within this share of the forward
NEAR_STRIKES = 6            # strikes either side of the forward used to estimate it
MIN_PAIR_STRIKES = 2        # strikes with both a call and a put needed for a forward estimate
SKEW_DELTA = 0.25
HISTORY_MIN = 20            # days of history before an IV rank or percentile is given
MAX_GAP_DAYS = 5            # changes are not given across a hole of more than this many calendar days between snapshots
IV_ITERATIONS = 40          # bisection steps: the bracket (width 3) halves each step, so 40 steps resolve volatility to 3e-12

CHAIN_COLUMNS = ["snapshot_date", "snapshot_label", "stock_code", "expiry_date", "opt_type", "strike_price", "ltp", "spot_price",
                 "open_interest", "oi_change", "total_qty_traded", "is_stale"]
SUMMARY_COLUMNS = [
    "snapshot_date", "snapshot_label", "stock_code", "expiry_date", "dte", "spot", "forward", "forward_basis_pct", "n_pairs", "atm_iv",
    "expected_move", "expected_move_pct", "skew_25", "n_iv", "pcr_oi", "pcr_vol", "call_oi", "put_oi",
    "call_wall", "call_wall_share", "call_wall_oi_chg", "put_wall", "put_wall_share", "put_wall_oi_chg", "max_pain", "stale_share", "note"]


class OptionsError(Exception):
    """A problem the user must see. The message says what to send us."""


# ================================================================ Black's formula and the solver
_ERFC = np.frompyfunc(math.erfc, 1, 1)
_SQRT2 = math.sqrt(2.0)


def _ncdf(x) -> np.ndarray:
    """Standard normal distribution function for arrays, 0.5 * erfc(-x / sqrt 2): full relative accuracy in the lower tail,
    where 0.5 * (1 + erf) loses it. NaN stays NaN."""
    x = np.asarray(x, dtype=float)
    out = np.full(x.shape, np.nan)
    m = np.isfinite(x)
    if m.any():
        out[m] = 0.5 * np.asarray(_ERFC(-x[m] / _SQRT2), dtype=float)
    return out


def black_price(forward, strike, t, sigma, is_call, rate: float = RATE):
    """Black (1976) price of a European option on a forward, with discounting. Works on scalars and on arrays."""
    F, K, T, S, C = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (forward, strike, t, sigma)), np.asarray(is_call, dtype=bool))
    out = np.full(F.shape, np.nan)
    ok = np.isfinite(F) & np.isfinite(K) & np.isfinite(T) & np.isfinite(S) & (F > 0) & (K > 0) & (T >= 0) & (S >= 0)
    df = np.exp(-rate * np.where(ok, T, 0.0))
    flat = ok & ((S <= 0) | (T <= 0))
    live = ok & ~flat
    out[flat] = np.where(C[flat], df[flat] * np.maximum(F[flat] - K[flat], 0.0), df[flat] * np.maximum(K[flat] - F[flat], 0.0))
    if live.any():
        f, k, v = F[live], K[live], S[live] * np.sqrt(T[live])
        d1 = (np.log(f / k) + 0.5 * v * v) / v
        d2 = d1 - v
        call = df[live] * (f * _ncdf(d1) - k * _ncdf(d2))
        put = df[live] * (k * _ncdf(-d2) - f * _ncdf(-d1))
        out[live] = np.where(C[live], call, put)
    return out if out.ndim else float(out)


def black_delta(forward, strike, t, sigma, is_call, rate: float = RATE):
    """Delta with respect to the forward, discounted (the usual quoted delta). Arrays or scalars."""
    F, K, T, S, C = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (forward, strike, t, sigma)), np.asarray(is_call, dtype=bool))
    out = np.full(F.shape, np.nan)
    ok = np.isfinite(F) & np.isfinite(K) & np.isfinite(T) & np.isfinite(S) & (F > 0) & (K > 0) & (T > 0) & (S > 0)
    if ok.any():
        v = S[ok] * np.sqrt(T[ok])
        d1 = (np.log(F[ok] / K[ok]) + 0.5 * v * v) / v
        df = np.exp(-rate * T[ok])
        out[ok] = np.where(C[ok], df * _ncdf(d1), -df * _ncdf(-d1))
    return out if out.ndim else float(out)


def implied_vols(price, forward, strike, t, is_call, rate: float = RATE, lo: float = IV_MIN, hi: float = IV_MAX) -> np.ndarray:
    """Implied volatility for arrays of options by bisection. NaN where the price admits none: not positive, at or below the
    intrinsic floor, at or above the upper bound, or outside [lo, hi]. Price rises with volatility, so bisection always works."""
    P, F, K, T, C = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (price, forward, strike, t)), np.asarray(is_call, dtype=bool))
    out = np.full(P.shape, np.nan)
    ok = np.isfinite(P) & np.isfinite(F) & np.isfinite(K) & np.isfinite(T) & (P > 0) & (F > 0) & (K > 0) & (T > 0)
    df = np.exp(-rate * np.where(ok, T, 0.0))
    intrinsic = df * np.where(C, np.maximum(F - K, 0.0), np.maximum(K - F, 0.0))
    upper = df * np.where(C, F, K)
    ok &= (P > intrinsic + 1e-12) & (P < upper)
    idx = np.flatnonzero(ok.ravel())
    if idx.size == 0:
        return out if out.ndim else float("nan")
    p, f, k, tt, cc = P.ravel()[idx], F.ravel()[idx], K.ravel()[idx], T.ravel()[idx], C.ravel()[idx]
    a, b = np.full(p.shape, lo), np.full(p.shape, hi)
    bracket = (black_price(f, k, tt, a, cc, rate) < p) & (black_price(f, k, tt, b, cc, rate) > p)
    for _ in range(IV_ITERATIONS):
        m = 0.5 * (a + b)
        low = black_price(f, k, tt, m, cc, rate) < p
        a, b = np.where(low, m, a), np.where(low, b, m)
    iv = 0.5 * (a + b)
    flat = out.ravel()
    flat[idx[bracket]] = iv[bracket]
    return flat.reshape(P.shape) if P.ndim else float(flat[0])


def implied_vol(price: float, forward: float, strike: float, t: float, is_call: bool, rate: float = RATE,
                lo: float = IV_MIN, hi: float = IV_MAX):
    """Implied volatility of one option, or None when the price admits none."""
    v = implied_vols(price, forward, strike, t, is_call, rate, lo, hi)
    return None if not math.isfinite(float(v)) else float(v)


def implied_forward(calls: pd.Series, puts: pd.Series, t: float, spot: float, rate: float = RATE):
    """Forward from put-call parity: F = K + (C - P) / DF at the strikes nearest the money. Returns (forward, n_pairs).
    calls and puts are indexed by strike. Falls back to spot * exp(r t) when fewer than MIN_PAIR_STRIKES pairs exist."""
    both = pd.concat([calls.rename("c"), puts.rename("p")], axis=1, join="inner").dropna()
    both = both[(both["c"] > 0) & (both["p"] > 0)]
    if len(both) < MIN_PAIR_STRIKES:
        return (spot * math.exp(rate * t) if spot and spot > 0 else float("nan")), len(both)
    df = math.exp(-rate * t)
    near = both.iloc[np.argsort(np.abs(both.index.to_numpy(float) - spot))[:NEAR_STRIKES]]
    f = near.index.to_numpy(float) + (near["c"].to_numpy(float) - near["p"].to_numpy(float)) / df
    return float(np.median(f)), len(both)


# ================================================================ one chain
def _usable(chain: pd.DataFrame) -> pd.DataFrame:
    """Clean copy of a chain table: numbers as numbers, option type in capitals, stale flag as True/False (a missing flag counts as
    stale), and only calls and puts with a positive strike."""
    c = chain.copy()
    for k in ("strike_price", "ltp", "spot_price", "open_interest", "oi_change", "total_qty_traded"):
        c[k] = pd.to_numeric(c[k], errors="coerce").astype(float) if k in c else np.nan
    if "is_stale" in c:
        raw = c["is_stale"].to_numpy(dtype=object)
        c["is_stale"] = np.where(pd.isna(raw), True, raw).astype(bool)
    else:
        c["is_stale"] = True
    c["opt_type"] = c["opt_type"].astype(str).str.strip().str.upper().astype(object)     # plain objects: slicing them is much faster than arrow strings
    for k in ("stock_code", "snapshot_label"):
        if k in c:
            c[k] = c[k].astype(str).astype(object)
    return c[c["opt_type"].isin(["CE", "PE"]) & (c["strike_price"] > 0)]


def chain_iv(chain: pd.DataFrame, dte: float, rate: float = RATE):
    """Implied volatility for every usable strike of ONE chain (one stock, one expiry, one snapshot).
    Returns (table with strike, opt_type, price, iv, delta, used; forward; n_pairs; spot)."""
    return _chain_iv(_usable(chain), dte, rate)


def _chain_iv(c: pd.DataFrame, dte: float, rate: float = RATE):
    spot = float(pd.to_numeric(c["spot_price"], errors="coerce").median()) if len(c) else float("nan")
    t = max(float(dte), MIN_DAYS) / 365.0
    fresh = c[~c["is_stale"] & (c["ltp"] > 0) & (c["ltp"] >= MIN_PRICE)]
    calls = fresh[fresh.opt_type == "CE"].drop_duplicates("strike_price", keep="last").set_index("strike_price")["ltp"].sort_index()
    puts = fresh[fresh.opt_type == "PE"].drop_duplicates("strike_price", keep="last").set_index("strike_price")["ltp"].sort_index()
    fwd, n_pairs = implied_forward(calls, puts, t, spot, rate)
    k = fresh["strike_price"].to_numpy(float)
    is_call = (fresh["opt_type"] == "CE").to_numpy()
    price = fresh["ltp"].to_numpy(float)
    otm = (np.where(is_call, k >= fwd, k <= fwd)) & np.isfinite(fwd)
    # a small-volume row far from the money is not skipped here: the price and bound checks decide
    iv = np.full(len(k), np.nan)
    if otm.any():
        iv[otm] = implied_vols(price[otm], fwd, k[otm], t, is_call[otm], rate)
    delta = np.full(len(k), np.nan)
    good = np.isfinite(iv)
    if good.any():
        delta[good] = black_delta(fwd, k[good], t, iv[good], is_call[good], rate)
    tab = pd.DataFrame({"strike": k, "opt_type": fresh["opt_type"].to_numpy(), "price": price, "iv": iv, "delta": delta, "used": good})
    return tab, fwd, n_pairs, spot


def atm_iv(tab: pd.DataFrame, forward: float) -> float:
    """Implied volatility at the forward, linear in strike between the nearest usable strike below and above."""
    u = tab[tab["used"]].groupby("strike")["iv"].mean().sort_index()
    if len(u) < 2 or not math.isfinite(forward):
        return float("nan")
    k = u.index.to_numpy(float)
    lo, hi = k[k <= forward], k[k >= forward]
    if not len(lo) or not len(hi):
        return float("nan")
    k0, k1 = lo.max(), hi.min()
    if (forward - k0) / forward > ATM_BAND or (k1 - forward) / forward > ATM_BAND:
        return float("nan")                     # the nearest usable strikes are too far away to say what the at-the-money volatility is
    if k0 == k1:
        return float(u.loc[k0])
    return float(u.loc[k0] + (u.loc[k1] - u.loc[k0]) * (forward - k0) / (k1 - k0))


def skew_25(tab: pd.DataFrame, delta_level: float = SKEW_DELTA) -> float:
    """iv of the put at -25 delta minus iv of the call at +25 delta, interpolated on delta. Blank without both wings."""
    u = tab[tab["used"] & tab["delta"].notna()]
    out = {}
    for typ, target in (("PE", -delta_level), ("CE", delta_level)):
        w = u[u.opt_type == typ].sort_values("delta")
        if len(w) < 2:
            return float("nan")
        d, v = w["delta"].to_numpy(float), w["iv"].to_numpy(float)
        if not (d.min() <= target <= d.max()):
            return float("nan")
        out[typ] = float(np.interp(target, d, v))
    return out["PE"] - out["CE"]


def max_pain(chain: pd.DataFrame) -> float:
    """The strike at which the total payout to option buyers at expiry is the smallest (open interest in contracts).
    Ties go to the lower strike."""
    return _max_pain(_usable(chain))


def _max_pain(c: pd.DataFrame) -> float:
    c = c[c["open_interest"] > 0]
    if c.empty:
        return float("nan")
    strikes = np.sort(c["strike_price"].unique())
    ce = c[c.opt_type == "CE"].groupby("strike_price")["open_interest"].sum()
    pe = c[c.opt_type == "PE"].groupby("strike_price")["open_interest"].sum()
    call_k, call_oi = ce.index.to_numpy(float), ce.to_numpy(float)
    put_k, put_oi = pe.index.to_numpy(float), pe.to_numpy(float)
    pay = np.maximum(strikes[:, None] - call_k[None, :], 0.0) @ call_oi + np.maximum(put_k[None, :] - strikes[:, None], 0.0) @ put_oi
    return float(strikes[np.flatnonzero(pay <= pay.min() + 1e-9)[0]])


def walls(chain: pd.DataFrame, spot: float):
    """(call_wall, share, oi_change, put_wall, share, oi_change): the largest call open interest at or above spot and the largest
    put open interest at or below it. share is that strike's part of all open interest on its side. Ties go to the lower strike."""
    return _walls(_usable(chain), spot)


def _walls(c: pd.DataFrame, spot: float):
    c = c[c["open_interest"] > 0]
    out = []
    for typ, above in (("CE", True), ("PE", False)):
        side = c[c.opt_type == typ]
        total = float(side["open_interest"].sum())
        k = side["strike_price"].to_numpy(float)
        cand = np.flatnonzero((k >= spot) if above else (k <= spot))
        if cand.size == 0 or total <= 0:
            out += [float("nan")] * 3
            continue
        oi = side["open_interest"].to_numpy(float)[cand]
        best = cand[np.lexsort((k[cand], -oi))[0]]                   # largest open interest, then the lower strike
        chg = side["oi_change"].to_numpy(float)[best]
        out += [float(k[best]), float(side["open_interest"].to_numpy(float)[best]) / total, float(chg) if np.isfinite(chg) else float("nan")]
    return tuple(out)


def summarise_chain(chain: pd.DataFrame, snapshot_date, label: str, code: str, expiry, rate: float = RATE) -> dict:
    """One row of SUMMARY_COLUMNS for one chain."""
    return _summarise_prepared(_usable(chain), snapshot_date, label, code, expiry, rate)


def _summarise_prepared(c: pd.DataFrame, snapshot_date, label: str, code: str, expiry, rate: float = RATE) -> dict:
    exp_d = pd.Timestamp(expiry).normalize()
    snap_d = pd.Timestamp(snapshot_date).normalize()
    dte = float((exp_d - snap_d).days)
    tab, fwd, n_pairs, spot = _chain_iv(c, dte, rate)
    is_ce = (c["opt_type"] == "CE").to_numpy()
    oi, vol = c["open_interest"].to_numpy(float), c["total_qty_traded"].to_numpy(float)
    call_oi, put_oi = float(np.nansum(oi[is_ce])), float(np.nansum(oi[~is_ce]))
    call_v, put_v = float(np.nansum(vol[is_ce])), float(np.nansum(vol[~is_ce]))
    iv0 = atm_iv(tab, fwd)
    t = max(dte, MIN_DAYS) / 365.0
    em = fwd * iv0 * math.sqrt(t) if math.isfinite(iv0) and math.isfinite(fwd) else float("nan")
    cw, cs, cc, pw, ps, pc = _walls(c, spot)
    notes = []
    if dte <= 0:
        notes.append("expiry day: prices are settling, so volatility and moves are not a view")
    if n_pairs < MIN_PAIR_STRIKES:
        notes.append("forward from spot (too few call/put pairs)")
    if not math.isfinite(iv0):
        notes.append("no usable at-the-money volatility")
    return {
        "snapshot_date": snap_d, "snapshot_label": label, "stock_code": code, "expiry_date": exp_d, "dte": dte, "spot": spot,
        "forward": fwd, "forward_basis_pct": fwd / spot - 1.0 if spot and spot > 0 and math.isfinite(fwd) else float("nan"),
        "n_pairs": n_pairs, "atm_iv": iv0, "expected_move": em,
        "expected_move_pct": em / spot if spot and spot > 0 and math.isfinite(em) else float("nan"),
        "skew_25": skew_25(tab), "n_iv": int(tab["used"].sum()),
        "pcr_oi": put_oi / call_oi if call_oi > 0 else float("nan"), "pcr_vol": put_v / call_v if call_v > 0 else float("nan"),
        "call_oi": call_oi, "put_oi": put_oi, "call_wall": cw, "call_wall_share": cs, "call_wall_oi_chg": cc,
        "put_wall": pw, "put_wall_share": ps, "put_wall_oi_chg": pc, "max_pain": _max_pain(c),
        "stale_share": float(c["is_stale"].mean()) if len(c) else float("nan"), "note": "; ".join(notes)}


def summarise_snapshots(snapshots: pd.DataFrame, rate: float = RATE) -> pd.DataFrame:
    """Summaries for every chain in a table of snapshot rows (columns as CHAIN_COLUMNS)."""
    missing = [c for c in CHAIN_COLUMNS if c not in snapshots.columns]
    if missing:
        raise OptionsError(f"The snapshot table is missing columns {missing}.")
    s = snapshots.copy()
    s["snapshot_date"] = pd.to_datetime(s["snapshot_date"]).dt.normalize().astype("datetime64[ns]")
    s["expiry_date"] = pd.to_datetime(s["expiry_date"]).dt.normalize().astype("datetime64[ns]")
    s["stock_code"] = s["stock_code"].astype(str)
    s["snapshot_label"] = s["snapshot_label"].astype(str)
    s["opt_type"] = s["opt_type"].astype(str).str.strip().str.upper()
    s = _usable(s)
    s = s.drop_duplicates(["snapshot_date", "snapshot_label", "stock_code", "expiry_date", "opt_type", "strike_price"], keep="last")
    rows = []
    for (snap, label, code, exp), g in s.groupby(["snapshot_date", "snapshot_label", "stock_code", "expiry_date"], sort=True):
        rows.append(_summarise_prepared(g, snap, label, str(code), exp, rate))
    out = pd.DataFrame(rows, columns=SUMMARY_COLUMNS) if rows else pd.DataFrame(columns=SUMMARY_COLUMNS)
    return out


CHANGE_COLUMNS = ["prev_snapshot", "chg_ok", "d_pcr_oi", "d_atm_iv", "put_wall_shift", "call_wall_shift", "max_pain_shift"]
LEVEL_KINDS = ("factor", "demerger", "capital_reduction")


def add_changes(summary: pd.DataFrame, events: pd.DataFrame | None = None, max_gap_days: int = MAX_GAP_DAYS) -> pd.DataFrame:
    """Day-to-day changes of the SAME expiry of the same stock, from the previous snapshot with the same label:
      d_pcr_oi, d_atm_iv           change in the put/call ratio and in the at-the-money volatility
      put_wall_shift, call_wall_shift, max_pain_shift   change of each strike as a share of its previous value
                                   (a put wall moving up from day to day is the 'rising floor')
    A change is given only when chg_ok is True: a previous snapshot exists, it is at most max_gap_days earlier, and no bonus,
    split, demerger or capital reduction of that stock falls between the two (strikes and open interest are then in
    different units, see Step 14). Otherwise the change columns are blank. events needs breeze_code, ex_date and kind."""
    out = summary.copy()
    for c in CHANGE_COLUMNS:
        out[c] = np.nan
    out["prev_snapshot"] = pd.NaT
    out["chg_ok"] = False
    if out.empty:
        return out
    out = out.sort_values(["stock_code", "expiry_date", "snapshot_label", "snapshot_date"], kind="stable").reset_index(drop=True)
    g = out.groupby(["stock_code", "expiry_date", "snapshot_label"], sort=False)
    prev = {c: g[c].shift(1) for c in ("snapshot_date", "pcr_oi", "atm_iv", "put_wall", "call_wall", "max_pain")}
    cur = out["snapshot_date"]
    days = (cur - prev["snapshot_date"]).dt.days
    blocked = np.zeros(len(out), dtype=bool)
    if events is not None and len(events):
        ev = events[events["kind"].isin(LEVEL_KINDS)]
        for code, e in ev.groupby("breeze_code"):
            rows = (out["stock_code"] == str(code)).to_numpy()
            if not rows.any():
                continue
            for ex in pd.to_datetime(e["ex_date"]).dt.normalize():
                blocked |= rows & (prev["snapshot_date"] < ex).to_numpy() & (ex <= cur).to_numpy()
    ok = (prev["snapshot_date"].notna() & (days <= max_gap_days) & ~blocked).to_numpy()
    out["prev_snapshot"] = prev["snapshot_date"]
    out["chg_ok"] = ok
    def where(v):
        return np.where(ok, v, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        out["d_pcr_oi"] = where(out["pcr_oi"] - prev["pcr_oi"])
        out["d_atm_iv"] = where(out["atm_iv"] - prev["atm_iv"])
        for name, col in (("put_wall_shift", "put_wall"), ("call_wall_shift", "call_wall"), ("max_pain_shift", "max_pain")):
            out[name] = where(np.where(prev[col] > 0, out[col] / prev[col] - 1.0, np.nan))
    return out.sort_values(["snapshot_date", "snapshot_label", "stock_code", "expiry_date"], kind="stable").reset_index(drop=True)


def add_iv_history(summary: pd.DataFrame, min_days: int = HISTORY_MIN) -> pd.DataFrame:
    """Add iv_rank (0 to 1 between the stored low and high) and iv_percentile for the NEAR expiry of each stock, using only
    that stock's earlier and current days. Blank until min_days days are stored. Chains started on 2026-12-08, so these stay
    blank for a month. The series compared is the atm_iv of the nearest expiry with at least 5 days to run on each day."""
    out = summary.copy()
    out["iv_rank"], out["iv_percentile"] = np.nan, np.nan
    if out.empty:
        return out
    eod = out[(out["snapshot_label"] == "eod") & (out["dte"] >= 5) & out["atm_iv"].notna()]
    near = eod.sort_values(["stock_code", "snapshot_date", "dte"]).groupby(["stock_code", "snapshot_date"], as_index=False).head(1)
    for code, g in near.groupby("stock_code"):
        g = g.sort_values("snapshot_date")
        iv = g["atm_iv"].to_numpy(float)
        for i in range(len(g)):
            if i + 1 < min_days:
                continue
            win = iv[:i + 1]
            lo, hi = win.min(), win.max()
            idx = g.index[i]
            out.loc[idx, "iv_rank"] = (iv[i] - lo) / (hi - lo) if hi > lo else np.nan
            out.loc[idx, "iv_percentile"] = float((win <= iv[i]).mean())
    return out


# ================================================================ from the database
def load_chain_summaries(con, codes=None, since=None, rate: float = RATE, events: pd.DataFrame | None = None) -> pd.DataFrame:
    """Read chain snapshots from the database and return the summaries with day-to-day changes and IV history added. Read-only."""
    where, params = [], []
    if codes:
        where.append("stock_code IN (" + ",".join("?" for _ in codes) + ")")
        params += list(codes)
    if since is not None:
        where.append("CAST(snapshot_date AS VARCHAR) >= ?")
        params.append(pd.Timestamp(since).strftime("%Y-%m-%d"))
    sql = "SELECT " + ", ".join(CHAIN_COLUMNS) + " FROM option_chain_snapshots" + (" WHERE " + " AND ".join(where) if where else "")
    try:
        cur = con.execute(sql, params)
    except Exception as e:
        raise OptionsError("The option_chain_snapshots table does not exist yet. Run scripts/collect_fno.py chains first.") from e
    snap = pd.DataFrame(cur.fetchall(), columns=CHAIN_COLUMNS)
    return add_iv_history(add_changes(summarise_snapshots(snap, rate), events))
