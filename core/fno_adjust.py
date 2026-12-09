"""Futures and options around splits and bonuses, and one continuous futures series per stock.

NOTHING IS CHANGED IN THE DATABASE. Everything here is worked out on read, from futures_daily, the
corporate_actions table and your cash prices, so there is no new table to back up.

WHY THIS EXISTS
  On the ex-date of a bonus or split the exchange adjusts the F&O contracts: the price is divided by the
  factor and the quantity (open interest and volume, which Breeze reports in shares, not lots) is multiplied
  by it. Whether Breeze's HISTORY for earlier days was re-stated is not documented, so each event is judged
  from your own data, the way cash prices were judged in Step 10d:
    price  : does the contract's close fall by about the announced factor across the ex-date?
    open interest : does it rise by about that factor? (the quantity is expected to be scaled)
  Price and open interest are decided separately, because they can disagree. A price rule needs a clear
  signal: with a small factor (below about 1.5) open interest is too noisy to read, so it follows the price.

  price_action / oi_action   apply  divide earlier prices by the factor / multiply earlier OI and volume by it
                             none   earlier days already agree with later days
                             check  the evidence is in between or contradicts: nothing is applied, you decide
                             no_data nothing to compare
  A decision can be forced either way with config/futures_overrides.csv (symbol, ex_date, action apply or skip).

  Only events whose ex-date lies INSIDE a contract's stored candles matter. A contract that started trading
  after the ex-date needs nothing. Events that fall after the last stored candle are not decided yet.
  Demergers and capital reductions have no announced factor: the return across that ex-date is simply
  blanked (level_break), nothing is rescaled.

THE CONTINUOUS SERIES (one row per stock and day)
  near contract = the contract with the nearest expiry on or after that day. It counts only if it expires within
  MAX_NEAR_DTE days: a stored contract that is really the third month (as the December contract was in October)
  must never be passed off as the near month. Days before that have no near contract.
  near_ret    the one-day return of the SAME contract, so a roll from one contract to the next never creates a
              jump. NaN on a demerger ex-date and where the contract has no previous candle within 7 days.
  cont_close  those returns chained, scaled so the last value equals the latest near close.
  near_oi_chg change in the near contract's own open interest. On the day it expires this is not a signal.
  total_oi_chg change in open interest of near plus next, counting only contracts that exist on both days and
              have not expired yet. This is the number to use for buildup in the last days before expiry.
  spread_pct  next close / near close - 1 (the calendar spread).
  basis_pct   near close / cash close - 1, with cash prices already adjusted and cleaned. basis_ann annualises it
              (blank within BASIS_MIN_DTE days of expiry). |basis_pct| above BASIS_SUSPECT is flagged: it is the
              check that adjusted futures and adjusted cash prices agree.

OPTION CHAINS
  A snapshot is raw as of its own day. If an ex-date falls between two snapshots of a stock, strikes and open
  interest on the two days are in different units: chain_event_breaks() lists those pairs with the scales, and
  map_strikes() pairs yesterday's strikes (divided by the factor) with today's. The strike rule is the one in the
  BSE notice for Tech Mahindra's bonus; the NSE rule has not been checked against your data yet, so the mapping
  reports how many strikes it matched.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from core import adjust

MAX_NEAR_DTE = 40          # a stored contract further from expiry than this is not the near month
MAX_NEXT_GAP_DAYS = 45     # the next contract must expire within this many days after the near one
LATE_DAYS = 5              # an ex-date counts if a candle exists within this many days after it
LOOK = 3                   # candles on each side of an ex-date (median)
WEAK_LN = 0.4              # |ln factor| below this: open interest is too noisy to judge (factor below ~1.5)
OI_SCALED = (0.7, 1.4)     # t = ln(ratio) / ln(factor): open interest rose by about the factor
OI_FLAT = (-0.5, 0.3)      # open interest did not change
OWN_GAP_DAYS = 7           # no own-contract return across a longer hole in a contract's candles
BASIS_MIN_DTE = 3
BASIS_SUSPECT = 0.12
FACTOR_KINDS = ("factor",)
LEVEL_KINDS = ("demerger", "capital_reduction")
PRICE_COLS = ("open", "high", "low", "close")

DECISION_COLUMNS = ["stock_code", "expiry_date", "ex_date", "nse_symbol", "factor", "price_status",
                    "price_observed", "price_t", "oi_evidence", "oi_ratio", "oi_t", "price_action",
                    "oi_action", "status", "note"]
CONT_COLUMNS = ["stock_code", "trade_date", "near_ok", "reason", "near_expiry", "dte", "is_expiry_day", "roll",
                "near_open", "near_high", "near_low", "near_close", "near_volume", "near_oi",
                "next_expiry", "next_close", "next_oi", "oi_total", "spread_pct", "near_ret", "near_oi_chg",
                "total_oi_chg", "break_flag", "cont_close", "cont_filled"]


class FnoAdjustError(Exception):
    """A problem the user must see. The message says what to send us."""


# ================================================================ preparing inputs
def _day(s):
    """Whole days as datetime64[ns], whatever time unit or text the input uses, so results never depend on it."""
    return pd.to_datetime(s).dt.normalize().astype("datetime64[ns]")


def _ts(x) -> pd.Timestamp:
    return pd.Timestamp(x).normalize().as_unit("ns")


def _prep_fut(fut: pd.DataFrame) -> pd.DataFrame:
    """A sorted copy with day-level dates, numeric prices, and no rows without a usable close."""
    cols = ["stock_code", "expiry_date", "trade_date", "open", "high", "low", "close", "volume", "open_interest"]
    out = fut[[c for c in cols if c in fut.columns]].copy()
    if out.empty:
        return pd.DataFrame({c: pd.Series(dtype="float64" if c not in ("stock_code", "expiry_date", "trade_date") else "object") for c in cols}
                            ).astype({"expiry_date": "datetime64[ns]", "trade_date": "datetime64[ns]"})
    out["stock_code"] = out["stock_code"].astype(str)
    out["expiry_date"] = _day(out["expiry_date"])
    out["trade_date"] = _day(out["trade_date"])
    for c in PRICE_COLS + ("volume", "open_interest"):
        out[c] = pd.to_numeric(out[c], errors="coerce").astype(float) if c in out else np.nan
    out = out[out["close"].notna() & (out["close"] > 0) & out["expiry_date"].notna() & out["trade_date"].notna()]
    return out.sort_values(["stock_code", "expiry_date", "trade_date"], kind="stable").reset_index(drop=True)


def _positive(x) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    return a[np.isfinite(a) & (a > 0)]


def load_overrides(path, events: pd.DataFrame | None = None) -> dict:
    """config/futures_overrides.csv: symbol, ex_date (YYYY-MM-DD), action (apply or skip).
    Returns {(breeze_code, 'YYYY-MM-DD'): 'apply' | 'skip'}. A missing file means no overrides."""
    p = Path(path)
    if not p.exists():
        return {}
    raw = pd.read_csv(p, dtype=str, keep_default_na=False, comment="#")
    raw.columns = [c.strip().lower() for c in raw.columns]
    need = {"symbol", "ex_date", "action"}
    if need - set(raw.columns):
        raise FnoAdjustError(f"{p.name}: needs the columns symbol, ex_date, action. Found {list(raw.columns)}.")
    code_of = {}
    if events is not None and len(events):
        code_of = dict(zip(events["nse_symbol"].astype(str).str.upper(), events["breeze_code"]))
    out, bad = {}, []
    for r in raw.itertuples():
        action = str(r.action).strip().lower()
        d = pd.to_datetime(str(r.ex_date).strip(), errors="coerce")
        sym = str(r.symbol).strip().upper()
        if action not in ("apply", "skip") or pd.isna(d) or not sym:
            bad.append(f"{r.symbol},{r.ex_date},{r.action}")
            continue
        out[(code_of.get(sym, sym), d.strftime("%Y-%m-%d"))] = action
    if bad:
        raise FnoAdjustError(f"{p.name}: these rows are not valid (action must be apply or skip, date YYYY-MM-DD): {bad[:5]}")
    return out


# ================================================================ judging events against the futures
def judge_oi(factor: float, before, after):
    """Evidence about the quantity. Returns (evidence, ratio, t). ratio = after / before; t is 1 when open interest
    rose by exactly the factor and 0 when it did not change."""
    b, a = _positive(before), _positive(after)
    if not len(b) or not len(a) or not factor or factor <= 0 or abs(math.log(factor)) < 1e-9:
        return "no_data", None, None
    ratio = float(np.median(a) / np.median(b))
    t = math.log(ratio) / math.log(factor)
    if abs(math.log(factor)) < WEAK_LN:
        return "weak", ratio, t
    if OI_SCALED[0] <= t <= OI_SCALED[1]:
        return "scaled", ratio, t
    if OI_FLAT[0] <= t <= OI_FLAT[1]:
        return "flat", ratio, t
    return "other", ratio, t


def decide(price_status: str, oi_evidence: str):
    """(price_action, oi_action) from the two pieces of evidence."""
    price_action = {"unadjusted": "apply", "already_adjusted": "none", "check": "check"}.get(price_status, "no_data")
    if oi_evidence == "scaled":
        oi_action = "apply"
    elif oi_evidence == "flat":
        oi_action = "none"
    elif oi_evidence == "other":
        oi_action = "check"
    else:                                   # weak or no data: follow the price
        oi_action = {"apply": "apply", "none": "none", "check": "check"}.get(price_action, "no_data")
    return price_action, oi_action


def _status(price_action: str, oi_action: str) -> str:
    acts = {price_action, oi_action}
    if "check" in acts:
        return "check"
    if "apply" in acts:
        return "applied"
    if acts == {"none"}:
        return "consistent"
    if acts <= {"none", "no_data"} and "none" in acts:
        return "consistent"
    return "no_data"


def judge_events(fut: pd.DataFrame, events: pd.DataFrame, overrides: dict | None = None) -> pd.DataFrame:
    """One row per (contract, bonus or split) whose ex-date lies inside the contract's stored candles."""
    f = _prep_fut(fut)
    overrides = overrides or {}
    if f.empty or events is None or len(events) == 0:
        return pd.DataFrame(columns=DECISION_COLUMNS)
    ev = events[events["kind"].isin(FACTOR_KINDS)] if "kind" in events else events
    by_code = {code: g for code, g in ev.groupby("breeze_code")}
    rows = []
    for (code, exp), g in f.groupby(["stock_code", "expiry_date"], sort=False):
        evs = by_code.get(code)
        if evs is None:
            continue
        dates = g["trade_date"].to_numpy("datetime64[ns]")
        close = g["close"].to_numpy(float)
        oi = g["open_interest"].to_numpy(float)
        for e in evs.itertuples():
            ex = np.datetime64(pd.Timestamp(e.ex_date).normalize(), "ns")
            i = int(np.searchsorted(dates, ex, side="left"))
            if i == 0 or i >= len(dates) or (dates[i] - ex) > np.timedelta64(LATE_DAYS, "D"):
                continue                      # the contract began after the ex-date, or has not reached it, or a hole
            factor = float(e.factor)
            before, after = slice(max(0, i - LOOK), i), slice(i, i + LOOK)
            p_status, p_obs, p_t = adjust.judge(factor, close[before], close[after])
            oi_ev, oi_ratio, oi_t = judge_oi(factor, oi[before], oi[after])
            p_act, o_act = decide(p_status, oi_ev)
            note = ""
            key = (code, pd.Timestamp(e.ex_date).strftime("%Y-%m-%d"))
            ov = overrides.get(key)
            if ov == "apply":
                p_act = o_act = "apply"; note = "override apply"
            elif ov == "skip":
                p_act = o_act = "none"; note = "override skip"
            elif oi_ev == "weak":
                note = "open interest too noisy to judge for a factor this small; follows the price"
            elif p_act == "apply" and o_act == "none":
                note = "price fell but open interest did not rise: price adjusted, quantity left as it is"
            elif p_act == "none" and o_act == "apply":
                note = "price already agrees but open interest rose: quantity scaled only"
            rows.append((code, exp, _ts(e.ex_date), getattr(e, "nse_symbol", ""), factor, p_status, p_obs, p_t,
                         oi_ev, oi_ratio, oi_t, p_act, o_act, _status(p_act, o_act), note))
    return pd.DataFrame(rows, columns=DECISION_COLUMNS)


# ================================================================ adjusting
def _suffix(dates: np.ndarray, ex: np.ndarray, factors: np.ndarray) -> np.ndarray:
    """Product of the factors whose ex-date is AFTER each row's date (rows on or after the ex-date are untouched)."""
    order = np.argsort(ex)
    ex, factors = ex[order], factors[order]
    suffix = np.concatenate([np.cumprod(factors[::-1])[::-1], [1.0]])
    return suffix[np.searchsorted(ex, dates, side="right")]


def adjust_futures(fut: pd.DataFrame, decisions: pd.DataFrame) -> pd.DataFrame:
    """A copy with earlier prices divided and earlier open interest and volume multiplied, per the decisions.
    Adds px_factor and oi_factor (1.0 means untouched). The input is never changed."""
    out = _prep_fut(fut)
    n = len(out)
    px, oi = np.ones(n), np.ones(n)
    if n and decisions is not None and len(decisions):
        pos_of = out.groupby(["stock_code", "expiry_date"], sort=False).indices
        dates_all = out["trade_date"].to_numpy("datetime64[ns]")
        for (code, exp), d in decisions.groupby(["stock_code", "expiry_date"]):
            pos = pos_of.get((code, pd.Timestamp(exp)))
            if pos is None:
                continue
            for action_col, target in (("price_action", px), ("oi_action", oi)):
                a = d[d[action_col] == "apply"]
                if len(a):
                    ex = pd.to_datetime(a["ex_date"]).dt.normalize().to_numpy("datetime64[ns]")
                    target[pos] = _suffix(dates_all[pos], ex, a["factor"].to_numpy(float))
    for c in PRICE_COLS:
        out[c] = out[c] / px
    out["volume"] = out["volume"] * oi
    out["open_interest"] = out["open_interest"] * oi
    out["px_factor"], out["oi_factor"] = px, oi
    return out


def level_break_days(fut: pd.DataFrame, events: pd.DataFrame) -> set:
    """{(stock_code, first candle on or after the ex-date)} for each demerger or capital reduction."""
    f = _prep_fut(fut)
    if f.empty or events is None or len(events) == 0 or "kind" not in events:
        return set()
    days = {c: g["trade_date"].drop_duplicates().sort_values().to_numpy("datetime64[ns]") for c, g in f.groupby("stock_code")}
    out = set()
    for e in events[events["kind"].isin(LEVEL_KINDS)].itertuples():
        d = days.get(e.breeze_code)
        if d is None:
            continue
        ex = np.datetime64(pd.Timestamp(e.ex_date).normalize(), "ns")
        i = int(np.searchsorted(d, ex, side="left"))
        if 0 < i < len(d) and (d[i] - ex) <= np.timedelta64(LATE_DAYS, "D"):
            out.add((e.breeze_code, _ts(d[i])))
    return out


# ================================================================ the continuous series
def _empty_cont() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="object") for c in CONT_COLUMNS})


def build_continuous(fut: pd.DataFrame, max_near_dte: int = MAX_NEAR_DTE, max_next_gap: int = MAX_NEXT_GAP_DAYS,
                     breaks: set | None = None) -> pd.DataFrame:
    """One row per stock and day. Pass already adjusted futures. See the module notes for every column."""
    f = _prep_fut(fut)
    if f.empty:
        return _empty_cont()
    breaks = breaks or set()
    nan = np.nan
    rows = []
    for code, g in f.groupby("stock_code", sort=False):
        contracts = {}
        for exp, h in g.groupby("expiry_date", sort=True):
            h = h.sort_values("trade_date").set_index("trade_date")
            hole = h.index.to_series().diff().dt.days
            ret = h["close"] / h["close"].shift(1) - 1
            ret[(hole > OWN_GAP_DAYS).to_numpy()] = nan
            oichg = h["open_interest"] - h["open_interest"].shift(1)
            oichg[(hole > OWN_GAP_DAYS).to_numpy()] = nan
            contracts[exp] = h.assign(own_ret=ret.to_numpy(), own_oi_chg=oichg.to_numpy())
        prev_date, prev_near = None, None
        stock_rows = []
        for d in sorted(g["trade_date"].unique()):
            d = _ts(d)
            live = sorted(e for e, h in contracts.items() if e >= d and d in h.index)
            if not live:
                prev_date = d
                continue
            near = live[0]
            dte = int((near - d).days)
            if dte > max_near_dte:
                stock_rows.append({"stock_code": code, "trade_date": d, "near_ok": False,
                                   "reason": f"the stored contract expires in {dte} days, so it is not the near month"})
                prev_date = d
                continue
            h = contracts[near]
            r = h.loc[d]
            nxt = live[1] if len(live) > 1 and (live[1] - near).days <= max_next_gap else None
            hn = contracts[nxt].loc[d] if nxt is not None else None
            tot_chg, have = 0.0, False
            for c in (near, nxt):
                if c is None or c <= d or prev_date is None or prev_date not in contracts[c].index:
                    continue
                a, b = contracts[c].at[d, "open_interest"], contracts[c].at[prev_date, "open_interest"]
                if np.isfinite(a) and np.isfinite(b):
                    tot_chg += float(a - b)
                    have = True
            is_break = (code, d) in breaks
            stock_rows.append({
                "stock_code": code, "trade_date": d, "near_ok": True, "reason": "ok", "near_expiry": near, "dte": dte,
                "is_expiry_day": dte == 0, "roll": prev_near is not None and near != prev_near,
                "near_open": r["open"], "near_high": r["high"], "near_low": r["low"], "near_close": r["close"],
                "near_volume": r["volume"], "near_oi": r["open_interest"],
                "next_expiry": nxt if nxt is not None else pd.NaT,
                "next_close": hn["close"] if hn is not None else nan, "next_oi": hn["open_interest"] if hn is not None else nan,
                "oi_total": (r["open_interest"] + hn["open_interest"]) if hn is not None else nan,
                "spread_pct": (hn["close"] / r["close"] - 1) if hn is not None else nan,
                "near_ret": nan if is_break else r["own_ret"], "near_oi_chg": r["own_oi_chg"],
                "total_oi_chg": tot_chg if have else nan, "break_flag": is_break})
            prev_near, prev_date = near, d
        # return-chained close for this stock: later days define the scale, the last value is the real latest close
        ok = [i for i, x in enumerate(stock_rows) if x["near_ok"]]
        if ok:
            ret = np.array([stock_rows[i]["near_ret"] for i in ok], dtype=float)
            filled = np.isnan(ret)
            filled[0] = False
            growth = 1.0 + np.where(np.isnan(ret), 0.0, ret)
            tail = np.concatenate([np.cumprod(growth[::-1])[::-1][1:], [1.0]])
            cont = stock_rows[ok[-1]]["near_close"] / tail
            for k, i in enumerate(ok):
                stock_rows[i]["cont_close"] = float(cont[k])
                stock_rows[i]["cont_filled"] = bool(filled[k])
        rows += stock_rows
    out = pd.DataFrame(rows)
    for c in CONT_COLUMNS:
        if c not in out:
            out[c] = nan
    out = out[CONT_COLUMNS].sort_values(["stock_code", "trade_date"], kind="stable").reset_index(drop=True)
    for c in ("near_expiry", "next_expiry"):
        out[c] = pd.to_datetime(out[c])
    for c in ("is_expiry_day", "roll", "break_flag", "cont_filled"):
        out[c] = out[c].fillna(False).astype(bool)
    return out


def add_basis(cont: pd.DataFrame, cash: pd.DataFrame) -> pd.DataFrame:
    """Add cash_close, basis_pct, basis_ann and basis_suspect. cash needs stock_code, ts, close and may carry price_ok."""
    out = cont.copy()
    if cash is None or len(cash) == 0 or out.empty:
        out["cash_close"], out["basis_pct"], out["basis_ann"], out["basis_suspect"] = nan_cols(len(out))
        return out
    c = cash[["stock_code", "ts", "close"] + (["price_ok"] if "price_ok" in cash else [])].copy()
    if "price_ok" in c:
        c = c[c["price_ok"].astype(bool)]
    c["trade_date"] = _day(c["ts"])
    c["cash_close"] = pd.to_numeric(c["close"], errors="coerce")
    c = c[c["cash_close"] > 0][["stock_code", "trade_date", "cash_close"]].drop_duplicates(["stock_code", "trade_date"])
    c["stock_code"] = c["stock_code"].astype(str)
    out = out.merge(c, how="left", on=["stock_code", "trade_date"])
    with np.errstate(divide="ignore", invalid="ignore"):
        basis = out["near_close"] / out["cash_close"] - 1
        dte = out["dte"].astype(float)
        ann = np.where(dte >= BASIS_MIN_DTE, basis * 365.0 / dte, np.nan)
    out["basis_pct"] = basis
    out["basis_ann"] = ann
    out["basis_suspect"] = (basis.abs() > BASIS_SUSPECT).fillna(False).astype(bool)
    return out.sort_values(["stock_code", "trade_date"], kind="stable").reset_index(drop=True)


def nan_cols(n):
    return (np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan), np.zeros(n, dtype=bool))


# ================================================================ putting it together
def build_features(fut: pd.DataFrame, cash: pd.DataFrame, events: pd.DataFrame, overrides: dict | None = None,
                   max_near_dte: int = MAX_NEAR_DTE):
    """Returns (features, decisions). features is the continuous series with the basis added."""
    decisions = judge_events(fut, events, overrides)
    adjusted = adjust_futures(fut, decisions)
    cont = build_continuous(adjusted, max_near_dte=max_near_dte, breaks=level_break_days(fut, events))
    return add_basis(cont, cash), decisions


def load_futures_features(con, codes=None, overrides_path=None):
    """Read futures, corporate actions and cleaned cash prices from the database and return (features, decisions).
    The database is only read."""
    from core import quality

    cur = con.execute("SELECT stock_code, expiry_date, trade_date, open, high, low, close, volume, open_interest FROM futures_daily")
    fut = pd.DataFrame(cur.fetchall(), columns=["stock_code", "expiry_date", "trade_date", "open", "high", "low", "close", "volume", "open_interest"])
    if codes:
        fut = fut[fut["stock_code"].isin(codes)]
    events = adjust.read_table(con)
    cash = quality.load_clean_daily(con, codes)
    overrides = load_overrides(overrides_path, events) if overrides_path else {}
    return build_features(fut, cash, events, overrides)


# ================================================================ option chains
def chain_event_breaks(snapshots: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """Pairs of consecutive snapshot days of one stock with a split, bonus or level change between them.

    snapshots: columns stock_code, snapshot_date (one row per stock and day is enough).
    A pair (prev, cur) has an event when prev < ex-date <= cur. strike_scale = 1 / factor takes yesterday's strikes
    to today's; oi_scale = factor takes yesterday's open interest (in shares) to today's.
    """
    cols = ["stock_code", "prev_snapshot", "snapshot", "ex_date", "kind", "factor", "strike_scale", "oi_scale"]
    if snapshots is None or len(snapshots) == 0 or events is None or len(events) == 0:
        return pd.DataFrame(columns=cols)
    s = snapshots[["stock_code", "snapshot_date"]].copy()
    s["stock_code"] = s["stock_code"].astype(str)
    s["snapshot_date"] = _day(s["snapshot_date"])
    s = s.drop_duplicates().sort_values(["stock_code", "snapshot_date"])
    ev = events[events["kind"].isin(FACTOR_KINDS + LEVEL_KINDS)]
    by_code = {c: g for c, g in ev.groupby("breeze_code")}
    rows = []
    for code, g in s.groupby("stock_code"):
        evs = by_code.get(code)
        if evs is None:
            continue
        d = g["snapshot_date"].tolist()
        for prev, cur in zip(d[:-1], d[1:]):
            for e in evs.itertuples():
                ex = pd.Timestamp(e.ex_date).normalize()
                if prev < ex <= cur:
                    fac = float(e.factor) if e.kind in FACTOR_KINDS and pd.notna(e.factor) else np.nan
                    rows.append((code, _ts(prev), _ts(cur), _ts(ex), e.kind, fac, 1.0 / fac if fac == fac else np.nan, fac))
    return pd.DataFrame(rows, columns=cols)


def map_strikes(prev_strikes, factor: float, cur_strikes, rel_tol: float = 0.005) -> pd.DataFrame:
    """Pair yesterday's strikes (divided by the factor) with the nearest strike listed today.

    Returns prev_strike, target, cur_strike (NaN where nothing lies within rel_tol of the target) and a match rate in
    attrs['match_rate']."""
    p = np.sort(np.unique(np.asarray(prev_strikes, dtype=float)))
    c = np.sort(np.unique(np.asarray(cur_strikes, dtype=float)))
    target = p / float(factor)
    matched = np.full(len(p), np.nan)
    if len(c):
        i = np.clip(np.searchsorted(c, target), 1, len(c) - 1) if len(c) > 1 else np.zeros(len(p), dtype=int)
        left, right = c[np.maximum(i - 1, 0)], c[i]
        best = np.where(np.abs(left - target) <= np.abs(right - target), left, right)
        ok = np.abs(best - target) <= rel_tol * np.abs(target)
        matched[ok] = best[ok]
    out = pd.DataFrame({"prev_strike": p, "target": target, "cur_strike": matched})
    out.attrs["match_rate"] = float(np.isfinite(matched).mean()) if len(p) else float("nan")
    return out
