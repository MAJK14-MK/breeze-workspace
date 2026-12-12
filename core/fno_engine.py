"""The F&O engine (roadmap Phase 2 and the verdict of Phase 3): pure functions on clean tables (see core/fno_data.py). No screen, no database, no Breeze, no network.

WHAT IT COMPUTES, per symbol and day, from the end-of-day option chain and the near-month future
  BUILDUP        price up + open interest up = long buildup; price down + OI up = short buildup; price up + OI down = short covering; price down + OI down = long unwinding. The price and the open interest are
                 the NEAR-MONTH FUTURE's, compared with the previous day's SAME contract: on the day the near month rolls to the next one the change is empty (the two contracts' open interest can not be compared).
  STREAK         how many days in a row the same buildup type has held, ending today.
  OI WALLS       the strike with the most put open interest (support) and the most call open interest (resistance) in the nearest expiry, within +-15% of the spot (far strikes carry old, stale open interest).
  RISING FLOOR   the support strike over the last 3 days of the SAME expiry: rising, falling, flat or mixed. The same for the resistance (the ceiling).
  PCR, MAX PAIN  put open interest over call open interest; the strike at which option BUYERS in total would lose the most if the expiry settled there.
  ATM IV, IV RANK  the at-the-money implied volatility from the chain's last traded prices, and where it sits within its own saved history. THE RANK IS EMPTY until 20 days of history exist (the roadmap: for
                 stocks it needs months of saved data).
  BASIS          the future's close minus the spot, as a share of the spot, and whether it is widening or narrowing over 3 days of the same contract.
  EXPECTED MOVE  spot x IV x sqrt(days / 365).

THE SWING VERDICT (Phase 3) takes a trade idea (direction, entry, stop, target 1, optional target 2) and scores four things, each +1, 0 or -1: the buildup; the rising floor (or falling ceiling for a short); whether an
OI wall stands between the entry and target 1; and whether target 1 is within the expected move. A total of +2 or more is 'supports', -2 or less is 'against', anything else 'neutral'. THESE RULES ARE UNTESTED
ASSUMPTIONS (roadmap principle 4): scripts/fno_tools.py log + report keep a record of every verdict next to what actually happened, so they can be judged after 4 weeks.
"""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

from core import opt_greeks as G

BUILDUPS = ("long_buildup", "short_buildup", "short_covering", "long_unwinding", "none")
SUPPORTIVE = {1: ("long_buildup", "short_covering"), -1: ("short_buildup", "long_unwinding")}
STREAK_MIN = 3
WALL_WINDOW_PCT = 0.15
FLOOR_DAYS = 3
BASIS_DAYS, BASIS_TOL = 3, 0.0005
IV_RANK_MIN_DAYS = 20
HOLD_DAYS = 5
SCORE_SUPPORTS, SCORE_AGAINST = 2, -2
REACH_EASY, REACH_STRETCH = 1.0, 2.0
VERDICTS = ("supports", "neutral", "against", "no_data", "invalid")
OVERVIEW_COLUMNS = ["symbol", "date", "spot", "fut_close", "price_chg_pct", "oi_chg_pct", "buildup", "streak", "pcr", "support", "resistance", "max_pain", "support_shift", "resistance_shift", "floor", "ceiling",
                    "atm_iv", "iv_rank", "iv_percentile", "iv_days", "basis_pct", "basis_trend", "expiry", "days_to_expiry", "em_pct"]


def _f(x):
    """A plain float, or NaN."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v


def _ok(x) -> bool:
    return x is not None and isinstance(x, (int, float, np.floating, np.integer)) and math.isfinite(float(x))


# ================================================================ buildup and streak
def buildup_type(price_chg, oi_chg) -> str:
    """'long_buildup', 'short_buildup', 'short_covering', 'long_unwinding', or 'none' when either change is empty or exactly zero."""
    if not (_ok(price_chg) and _ok(oi_chg)) or price_chg == 0 or oi_chg == 0:
        return "none"
    if price_chg > 0:
        return "long_buildup" if oi_chg > 0 else "short_covering"
    return "short_buildup" if oi_chg > 0 else "long_unwinding"


def near_futures_series(futures: pd.DataFrame) -> pd.DataFrame:
    """One row per symbol and day for the NEAREST contract that has not expired (expiry on or after the day), with the day-on-day change in price and open interest against the SAME contract's previous row
    (empty on a roll day and on a symbol's first day) and the buildup type."""
    cols = ["symbol", "date", "expiry", "close", "oi", "volume", "price_chg_pct", "oi_chg_pct", "buildup"]
    f = futures.dropna(subset=["date", "expiry", "close"])
    f = f[f["expiry"] >= f["date"]]
    if not len(f):
        return pd.DataFrame(columns=cols)
    f = f.sort_values(["symbol", "date", "expiry"]).groupby(["symbol", "date"], as_index=False).head(1).sort_values(["symbol", "date"]).reset_index(drop=True)
    g = f.groupby("symbol")
    same = (f["expiry"] == g["expiry"].shift()).to_numpy()
    prev_close, prev_oi = g["close"].shift().to_numpy(dtype=float), g["oi"].shift().to_numpy(dtype=float)
    close, oi = f["close"].to_numpy(dtype=float), f["oi"].to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        f["price_chg_pct"] = np.where(same & (prev_close > 0), (close / prev_close - 1.0) * 100.0, np.nan)
        f["oi_chg_pct"] = np.where(same & (prev_oi > 0), (oi / prev_oi - 1.0) * 100.0, np.nan)
    f["buildup"] = [buildup_type(p, o) for p, o in zip(f["price_chg_pct"], f["oi_chg_pct"])]
    return f[cols]


def streak_of(types) -> tuple:
    """(type, length) of the run of the same buildup type that ends the list; ('none', 0) when the last is 'none' or the list is empty."""
    types = list(types)
    if not types or types[-1] in (None, "none"):
        return "none", 0
    last, n = types[-1], 0
    for t in reversed(types):
        if t != last:
            break
        n += 1
    return last, n


# ================================================================ one day's chain
def oi_by_strike(c: pd.DataFrame) -> pd.DataFrame:
    """Call and put open interest per strike (rows without a figure count as zero), sorted by strike."""
    if not len(c):
        return pd.DataFrame(columns=["call_oi", "put_oi"], dtype=float)
    p = c.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").reindex(columns=["CE", "PE"]).fillna(0.0)
    p.columns = ["call_oi", "put_oi"]
    return p.sort_index()


def oi_walls(c: pd.DataFrame, spot=None, window_pct=WALL_WINDOW_PCT) -> dict:
    """{'support', 'resistance', 'support_oi', 'resistance_oi'}: the strikes with the most put and the most call open interest, within +-window_pct of the spot when both are known. A tie goes to the strike
    nearer the spot, then the lower one. None where there is no open interest at all."""
    p = oi_by_strike(c)
    sp = _f(spot)
    if window_pct and math.isfinite(sp) and sp > 0:
        p = p[(p.index >= sp * (1 - window_pct)) & (p.index <= sp * (1 + window_pct))]

    def top(col):
        s = p[col]
        s = s[s > 0]
        if not len(s):
            return None, None
        cands = s[s == s.max()].index
        k = min(cands, key=lambda x: (abs(x - sp) if math.isfinite(sp) else 0.0, x))
        return float(k), float(s.max())
    sup, sup_oi = top("put_oi")
    res, res_oi = top("call_oi")
    return {"support": sup, "resistance": res, "support_oi": sup_oi, "resistance_oi": res_oi}


def pcr(c: pd.DataFrame):
    """Total put open interest over total call open interest; None when there are no calls."""
    p = oi_by_strike(c)
    call, put = float(p["call_oi"].sum()), float(p["put_oi"].sum())
    return put / call if call > 0 else None


def max_pain(c: pd.DataFrame, spot=None):
    """The strike that minimises what option BUYERS would collect in total if the expiry settled there: sum over call strikes below it of call OI x distance, plus over put strikes above it of put OI x distance.
    A tie goes to the strike nearer the spot, then the lower one. None when there is no open interest."""
    p = oi_by_strike(c)
    if not len(p) or float(p["call_oi"].sum() + p["put_oi"].sum()) <= 0:
        return None
    ks, co, po = p.index.to_numpy(dtype=float), p["call_oi"].to_numpy(dtype=float), p["put_oi"].to_numpy(dtype=float)
    pain = np.array([(co * np.maximum(k - ks, 0.0)).sum() + (po * np.maximum(ks - k, 0.0)).sum() for k in ks])
    best = np.flatnonzero(pain == pain.min())
    sp = _f(spot)
    pick = min(best, key=lambda i: (abs(ks[i] - sp) if math.isfinite(sp) else 0.0, ks[i]))
    return float(ks[pick])


def atm_iv(c: pd.DataFrame, spot, now: datetime, expiry, rate: float = G.RATE):
    """The at-the-money implied volatility of one expiry: the mean of the call's and the put's, at the strike nearest the spot among those that have a traded price on both sides (a tie goes to the lower
    strike). With only one side priced, that one. None when no strike has a usable price, the spot is unknown, or the expiry has no time left."""
    sp = _f(spot)
    if not math.isfinite(sp) or sp <= 0:
        return None
    T = G.years_to_expiry(now, pd.Timestamp(expiry).date())
    if T <= 0:
        return None
    px = c[c["ltp"] > 0]
    both = sorted(set(px[px.side == "CE"].strike) & set(px[px.side == "PE"].strike))
    pool = both or sorted(set(px.strike))
    if not pool:
        return None
    k0 = min(pool, key=lambda k: (abs(k - sp), k))
    ivs = []
    for side in ("CE", "PE"):
        x = px[(px.strike == k0) & (px.side == side)]["ltp"]
        if len(x):
            v = G.implied_vol(side, float(x.iloc[0]), sp, float(k0), T, rate)
            if v is not None:
                ivs.append(v)
    return float(np.mean(ivs)) if ivs else None


def chain_metrics(g: pd.DataFrame, d: pd.Timestamp, window_pct=WALL_WINDOW_PCT, rate: float = G.RATE):
    """The figures of one symbol on one day (g = that day's rows): the nearest expiry on or after the day and its spot, walls, PCR and max pain; and the ATM IV of the nearest expiry that still has time left
    (on the expiry day itself the next one). None when no expiry on or after the day exists."""
    exps = sorted(pd.Timestamp(e) for e in g["expiry"].dropna().unique() if pd.Timestamp(e) >= d)
    if not exps:
        return None
    near = exps[0]
    c = g[g["expiry"] == near]
    sp = c["spot"].dropna()
    sp = sp[sp > 0]
    spot = float(sp.median()) if len(sp) else float("nan")
    out = {"expiry": near, "spot": spot, **oi_walls(c, spot, window_pct), "pcr": pcr(c), "max_pain": max_pain(c, spot)}
    iv_exp = near if near > d else (exps[1] if len(exps) > 1 else None)
    now = datetime(d.year, d.month, d.day, 15, 30)
    out["atm_iv"] = atm_iv(g[g["expiry"] == iv_exp], spot, now, iv_exp, rate) if iv_exp is not None else None
    return out


def daily_metrics(chains: pd.DataFrame, window_pct=WALL_WINDOW_PCT, rate: float = G.RATE) -> pd.DataFrame:
    """chain_metrics for every symbol and day: columns symbol, date and the figures."""
    rows = []
    for (sym, d), g in chains.groupby(["symbol", "date"]):
        m = chain_metrics(g, d, window_pct, rate)
        if m is not None:
            rows.append({"symbol": sym, "date": d, **m})
    return pd.DataFrame(rows).sort_values(["symbol", "date"]).reset_index(drop=True) if rows else pd.DataFrame(columns=["symbol", "date", "expiry", "spot", "support", "resistance", "support_oi", "resistance_oi", "pcr", "max_pain", "atm_iv"])


# ================================================================ trends and ranks
def trend_state(values, n: int = FLOOR_DAYS) -> str:
    """'rising' when the last n values never fall and end higher than they began; 'falling' for the mirror; 'flat' when all equal; 'mixed' otherwise; 'unknown' with fewer than n usable values."""
    v = [float(x) for x in values if _ok(x)][-n:]
    if len(v) < n:
        return "unknown"
    steps = [b - a for a, b in zip(v[:-1], v[1:])]
    if all(s == 0 for s in steps):
        return "flat"
    if all(s >= 0 for s in steps):
        return "rising"
    if all(s <= 0 for s in steps):
        return "falling"
    return "mixed"


def basis_trend(pcts, lookback: int = BASIS_DAYS, tol: float = BASIS_TOL) -> str:
    """'widening' when today's basis (a fraction of spot) is more than `tol` above the one `lookback` observations earlier, 'narrowing' when more than `tol` below, otherwise 'flat'; 'unknown' with too few."""
    v = [float(x) for x in pcts if _ok(x)]
    if len(v) <= lookback:
        return "unknown"
    d = v[-1] - v[-1 - lookback]
    return "widening" if d > tol else ("narrowing" if d < -tol else "flat")


def iv_rank(iv, history, min_days: int = IV_RANK_MIN_DAYS):
    """{'rank', 'percentile', 'days'}: rank = where today's IV sits between the lowest and highest of the saved history (0-100; 50 when they are equal); percentile = the share of saved days at or below it.
    None with fewer than `min_days` days of history or no IV."""
    h = [float(x) for x in history if _ok(x)]
    if not _ok(iv) or len(h) < min_days:
        return None
    lo, hi = min(h), max(h)
    rank = 50.0 if hi == lo else min(max((iv - lo) / (hi - lo) * 100.0, 0.0), 100.0)
    return {"rank": rank, "percentile": float(np.mean([x <= iv for x in h]) * 100.0), "days": len(h)}


def expected_move_pct(iv, days) -> float:
    """One standard deviation of the move over `days` calendar days, in percent: IV x sqrt(days / 365) x 100."""
    return float(iv) * math.sqrt(max(float(days), 0.0) / 365.0) * 100.0 if _ok(iv) and _ok(days) else float("nan")


# ================================================================ the overview
def build_overview(chains: pd.DataFrame, futures: pd.DataFrame, asof=None, history_days: int = 30, window_pct=WALL_WINDOW_PCT, rate: float = G.RATE) -> tuple:
    """(overview table, notes): one row per symbol that has a chain on `asof` (default: the newest day), with every figure in OVERVIEW_COLUMNS. Figures that need data the symbol does not have are empty, and the
    notes say how many symbols lack what (for example no future stored for the day, or too few days for an IV rank)."""
    notes = []
    if not len(chains):
        return pd.DataFrame(columns=OVERVIEW_COLUMNS), ["There are no option chains to work from."]
    days = sorted(chains["date"].unique())
    asof = pd.Timestamp(asof) if asof is not None else pd.Timestamp(days[-1])
    use = [d for d in days if d <= asof][-history_days:]
    if asof not in use:
        return pd.DataFrame(columns=OVERVIEW_COLUMNS), [f"No option chain is stored for {asof:%d %b %Y}."]
    dm = daily_metrics(chains[chains["date"].isin(use)], window_pct, rate)
    fut = near_futures_series(futures[futures["date"] <= asof]) if len(futures) else pd.DataFrame(columns=["symbol", "date", "expiry", "close", "oi", "price_chg_pct", "oi_chg_pct", "buildup"])
    rows, no_fut, no_oi = [], 0, 0
    for sym, h in dm[dm["date"] <= asof].groupby("symbol"):
        h = h.sort_values("date")
        today = h[h["date"] == asof]
        if not len(today):
            continue
        t = today.iloc[0]
        same = h[h["expiry"] == t["expiry"]]
        prev = same[same["date"] < asof].tail(1)
        fs = fut[fut["symbol"] == sym].sort_values("date")
        fday = fs[fs["date"] == asof]
        bu, streak_n, price_chg, oi_chg, fclose, basis_pct, btrend = "none", 0, float("nan"), float("nan"), float("nan"), float("nan"), "unknown"
        if len(fday):
            f0 = fday.iloc[0]
            price_chg, oi_chg, fclose = _f(f0["price_chg_pct"]), _f(f0["oi_chg_pct"]), _f(f0["close"])
            bu, streak_n = streak_of(fs[fs["date"] <= asof]["buildup"])
            if not _ok(oi_chg):
                no_oi += 1
            if _ok(fclose) and _ok(t["spot"]) and t["spot"] > 0:
                basis_pct = (fclose - t["spot"]) / t["spot"]
                same_f = fs[fs["expiry"] == f0["expiry"]].merge(h[["date", "spot"]], on="date", how="inner")
                btrend = basis_trend(((same_f["close"] - same_f["spot"]) / same_f["spot"]).tolist())
        else:
            no_fut += 1
        hist_iv = h[h["date"] < asof]["atm_iv"].tolist()
        ivr = iv_rank(t["atm_iv"], hist_iv)
        dte = (pd.Timestamp(t["expiry"]) - asof).days
        rows.append({"symbol": sym, "date": asof, "spot": _f(t["spot"]), "fut_close": fclose, "price_chg_pct": price_chg, "oi_chg_pct": oi_chg, "buildup": bu, "streak": streak_n, "pcr": _f(t["pcr"]), "support": _f(t["support"]),
                     "resistance": _f(t["resistance"]), "max_pain": _f(t["max_pain"]), "support_shift": (_f(t["support"]) - _f(prev.iloc[0]["support"])) if len(prev) else float("nan"),
                     "resistance_shift": (_f(t["resistance"]) - _f(prev.iloc[0]["resistance"])) if len(prev) else float("nan"), "floor": trend_state(same["support"].tolist()), "ceiling": trend_state(same["resistance"].tolist()),
                     "atm_iv": _f(t["atm_iv"]), "iv_rank": ivr["rank"] if ivr else float("nan"), "iv_percentile": ivr["percentile"] if ivr else float("nan"), "iv_days": len([x for x in hist_iv if _ok(x)]),
                     "basis_pct": basis_pct, "basis_trend": btrend, "expiry": t["expiry"], "days_to_expiry": dte, "em_pct": expected_move_pct(_f(t["atm_iv"]), max(dte, 1))})
    df = pd.DataFrame(rows, columns=OVERVIEW_COLUMNS).sort_values("symbol").reset_index(drop=True) if rows else pd.DataFrame(columns=OVERVIEW_COLUMNS)
    if no_fut:
        notes.append(f"{no_fut} symbol(s) have no future stored for {asof:%d %b %Y}: their buildup, streak and basis are empty.")
    if no_oi:
        notes.append(f"{no_oi} symbol(s) have no previous-day open interest to compare with (a first day, a roll day, or no open-interest column): their buildup is empty.")
    n_hist = int(df["iv_days"].max()) if len(df) else 0
    if len(df) and not df["iv_rank"].notna().any():
        notes.append(f"The IV rank is empty: it needs {IV_RANK_MIN_DAYS} days of saved chains and there are {n_hist + 1}.")
    return df, notes


def symbol_history(chains: pd.DataFrame, futures: pd.DataFrame, symbol: str, window_pct=WALL_WINDOW_PCT) -> pd.DataFrame:
    """One symbol's days in order: the walls, PCR, max pain, ATM IV and spot from its chains, with the near-month future's price change, open-interest change and buildup."""
    dm = daily_metrics(chains[chains["symbol"] == symbol], window_pct)
    if not len(dm):
        return dm
    fs = near_futures_series(futures[futures["symbol"] == symbol]) if len(futures) else pd.DataFrame(columns=["date", "price_chg_pct", "oi_chg_pct", "buildup"])
    return dm.merge(fs[["date", "close", "price_chg_pct", "oi_chg_pct", "buildup"]].rename(columns={"close": "fut_close"}), on="date", how="left").sort_values("date").reset_index(drop=True)


# ================================================================ the swing verdict
def swing_verdict(idea: dict, row, hold_days: int = HOLD_DAYS) -> dict:
    """Score a trade idea against one overview row. idea: direction (+1 long / -1 short), entry, stop, t1, optional t2. row: an overview row (dict or Series) or None.
    Returns {'verdict', 'score', 'factors': [(name, points, text)]}. See the module text for the four factors and the thresholds."""
    d = idea.get("direction")
    E, X, T1, T2 = (_f(idea.get(k)) for k in ("entry", "stop", "t1", "t2"))
    if d not in (1, -1) or not all(math.isfinite(v) for v in (E, X, T1)) or (T1 - E) * d <= 0 or (E - X) * d <= 0:
        return {"verdict": "invalid", "score": 0, "factors": [("idea", 0, "The stop must be on the other side of the entry from target 1, and target 1 beyond the entry in the trade's direction.")]}
    if row is None or (isinstance(row, pd.Series) and row.empty):
        return {"verdict": "no_data", "score": 0, "factors": [("data", 0, "No F&O data is stored for this symbol on that day.")]}
    r = dict(row)
    factors = []
    bu, n = r.get("buildup"), int(r.get("streak") or 0) if _ok(r.get("streak")) else 0
    word = bu.replace("_", " ") if isinstance(bu, str) else "none"
    if bu in SUPPORTIVE[d]:
        factors.append(("buildup", 1, f"{word.capitalize()} for {n} day(s): it agrees with a {'long' if d == 1 else 'short'}." + (" A run of 3 or more." if n >= STREAK_MIN else "")))
    elif bu in SUPPORTIVE[-d]:
        factors.append(("buildup", -1, f"{word.capitalize()} for {n} day(s): it points the other way."))
    else:
        factors.append(("buildup", 0, "No buildup signal today (empty or unchanged open interest)."))
    st = r.get("floor") if d == 1 else r.get("ceiling")
    label = "support strike" if d == 1 else "resistance strike"
    good, bad = ("rising", "falling") if d == 1 else ("falling", "rising")
    factors.append(("floor" if d == 1 else "ceiling", 1 if st == good else (-1 if st == bad else 0), f"The {label} has been {st if st in ('rising', 'falling', 'flat', 'mixed') else 'unknown'} over {FLOOR_DAYS} days."))
    wall = _f(r.get("resistance") if d == 1 else r.get("support"))
    wname = "resistance" if d == 1 else "support"
    if not math.isfinite(wall):
        factors.append(("wall", 0, f"No {wname} wall is known."))
    elif (wall - E) * d > 0 and (T1 - wall) * d > 0:
        factors.append(("wall", -1, f"The {wname} wall at {wall:,.0f} stands between the entry {E:,.0f} and target 1 {T1:,.0f}."))
    elif (wall - T1) * d >= 0:
        factors.append(("wall", 1, f"The {wname} wall at {wall:,.0f} is beyond target 1 {T1:,.0f}: the path is clear."))
    else:
        factors.append(("wall", 0, f"Price is already past the {wname} wall at {wall:,.0f}."))
    if factors[-1][1] == 1 and math.isfinite(T2) and (T2 - wall) * d > 0:
        factors[-1] = (factors[-1][0], 1, factors[-1][2] + f" Target 2 {T2:,.0f} lies beyond that wall.")
    iv = _f(r.get("atm_iv"))
    if math.isfinite(iv) and iv > 0:
        em = E * iv * math.sqrt(hold_days / 365.0)
        reach = abs(T1 - E) / em if em > 0 else float("inf")
        pts = 1 if reach <= REACH_EASY else (-1 if reach > REACH_STRETCH else 0)
        factors.append(("expected move", pts, f"Target 1 is {abs(T1 - E):,.0f} away; one standard move over {hold_days} days is {em:,.0f} (IV {iv * 100:.1f}%): {reach:.1f} times it."))
    else:
        factors.append(("expected move", 0, "No implied volatility is known, so the expected move could not be compared."))
    score = sum(p for _, p, _ in factors)
    return {"verdict": "supports" if score >= SCORE_SUPPORTS else ("against" if score <= SCORE_AGAINST else "neutral"), "score": score, "factors": factors}


def verdict_report(checks: pd.DataFrame, min_n: int = 30, cost_r: float = 0.05) -> pd.DataFrame:
    """The record of the verdicts against what happened. checks has swing_verdict, label (1 target, 0 not, NaN not known yet) and r_multiple. One row per verdict plus 'all': signals, how many have an outcome,
    the hit rate, the mean R after an assumed cost, and 'enough' (at least min_n outcomes: below that the figures are noise)."""
    rows = []
    for name in list(VERDICTS[:4]) + ["all"]:
        s = checks if name == "all" else checks[checks["swing_verdict"] == name]
        lab = s[s["label"].notna()]
        rows.append({"verdict": name, "signals": int(len(s)), "with_outcome": int(len(lab)), "hit_rate": float(lab["label"].mean()) if len(lab) else float("nan"),
                     "mean_r_after_cost": float(lab["r_multiple"].mean() - cost_r) if len(lab) else float("nan"), "enough": bool(len(lab) >= min_n)})
    return pd.DataFrame(rows)
