"""Data-quality flags for daily prices, and a reader that returns clean, split-adjusted prices.

NOTHING IS CHANGED IN THE DATABASE. Flags are worked out from the adjusted prices and from the
corporate_actions table every time they are asked for, so there is no extra table to back up, and a
restored database gives the same flags.

Four flags:

  bad_candle     a candle whose price is not real: a one-day spike of 1.5x or more (up or down) that
                 came back to the old level within a few sessions. Real examples in your data: the
                 2022 Tata Steel, AU Bank, Torrent Pharma and Jubilant candles left at the unadjusted
                 price, and Britannia's two candles near Rs 28. A move this size that fully reverses
                 is not plausible for these large F&O stocks; that is my judgment, set by HARD_FACTOR.
                 The candle's prices must not be used, and neither must the return INTO it or OUT of it.
  suspect_spike  the same pattern but a smaller move (19% to 1.5x). It may be real, so it is only
                 listed for review; the candle stays usable.
  level_break    the ex-date of a demerger or capital reduction. The price level changes by an amount
                 nobody announced as a factor, so the one-day return across that date is not a real return.
  gap            the first candle after more than 7 calendar days without candles. The return into it
                 spans several days, so it is not a one-day return.

What an indicator should do (the reader adds these columns):
  price_ok     False only for a bad_candle. Do not use that candle's open, high, low or close.
  return_ok    False for a bad_candle, the candle after it, a level_break and a gap.
  ret          the one-day close-to-close return, or NaN wherever return_ok is False.
  dq_flags     the flag names on that candle, joined with ';' (named dq_flags because 'flags' is a pandas attribute).

Not flagged on purpose: splits and bonuses (they are adjusted, so no jump remains), price-band days
and real crashes (real moves must stay in the data).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core import adjust, corp_actions

HARD_FACTOR = 1.5                      # reverting moves of this size or more are bad_candle; smaller are suspect_spike
SPAN_WINDOW = corp_actions.REBOUND_WINDOW   # a spike lasting longer than this many sessions is not treated as a spike
LATE_DAYS = 5                          # an ex-date counts if a candle exists within this many days after it
GAP_DAYS = 7
LEVEL_KINDS = ("demerger", "capital_reduction")
FLAG_COLUMNS = ["stock_code", "trade_date", "flag", "detail"]


def _empty_flags() -> pd.DataFrame:
    return pd.DataFrame({"stock_code": pd.Series(dtype="object"), "trade_date": pd.Series(dtype="datetime64[ns]"),
                         "flag": pd.Series(dtype="object"), "detail": pd.Series(dtype="object")})


def _frame(rows) -> pd.DataFrame:
    if not rows:
        return _empty_flags()
    out = pd.DataFrame(rows, columns=FLAG_COLUMNS)
    out["trade_date"] = pd.to_datetime(out["trade_date"])
    return out


def _series(adj: pd.DataFrame) -> dict:
    """{code: (candle dates as datetime64[ns], closes)} sorted by date, ignoring non-positive closes."""
    d = adj[["stock_code", "ts", "close"]].copy()
    d["ts"] = pd.to_datetime(d["ts"]).dt.normalize()
    d["close"] = pd.to_numeric(d["close"], errors="coerce")
    d = d[d["close"] > 0].sort_values(["stock_code", "ts"])
    return {code: (g["ts"].to_numpy("datetime64[ns]"), g["close"].to_numpy(float))
            for code, g in d.groupby("stock_code", sort=False)}


# ================================================================ the four detectors
def spike_flags(adj: pd.DataFrame, hard_factor: float = HARD_FACTOR,
                min_move: float = corp_actions.MIN_MOVE) -> pd.DataFrame:
    """bad_candle and suspect_spike, using the detector's 'bad_print' events on the ADJUSTED prices."""
    if adj.empty:
        return _empty_flags()
    series = _series(adj)
    det = corp_actions.detect(pd.DataFrame({"code": adj["stock_code"], "ts": adj["ts"], "close": adj["close"]}), min_move)
    rows = []
    for r in det[det["class"] == "bad_print"].itertuples():
        dates, closes = series[r.code]
        day = np.datetime64(pd.Timestamp(r.date), "ns")
        i = int(np.searchsorted(dates, day, side="left"))
        if i == 0 or i >= len(dates) or dates[i] != day:
            continue
        p0 = closes[i - 1]
        end = i + 1                    # candles i .. end-1 are away from the old level
        while end < len(closes) and end - i <= SPAN_WINDOW and abs(math.log(closes[end] / p0)) > corp_actions.REVERT_TOL:
            end += 1
        flag = "bad_candle" if r.factor >= hard_factor else "suspect_spike"
        detail = f"{r.direction} x{r.factor:.2f} from {p0:,.2f}; back at the old level after {end - i} session(s)"
        rows += [(r.code, pd.Timestamp(dates[k]), flag, detail) for k in range(i, end)]
    return _frame(rows)


def level_break_flags(adj: pd.DataFrame, actions: pd.DataFrame | None) -> pd.DataFrame:
    """level_break on the first candle on or after the ex-date of each demerger or capital reduction."""
    if adj.empty or actions is None or len(actions) == 0:
        return _empty_flags()
    series = _series(adj)
    rows = []
    for r in actions[actions["kind"].isin(LEVEL_KINDS)].itertuples():
        s = series.get(r.breeze_code)
        if s is None:
            continue
        dates = s[0]
        ex = np.datetime64(pd.Timestamp(r.ex_date).normalize(), "ns")
        i = int(np.searchsorted(dates, ex, side="left"))
        if i >= len(dates) or (dates[i] - ex) > np.timedelta64(LATE_DAYS, "D"):
            continue
        rows.append((r.breeze_code, pd.Timestamp(dates[i]), "level_break", f"{r.kind}: {r.purpose}"))
    return _frame(rows)


def gap_flags(adj: pd.DataFrame, min_days: int = GAP_DAYS) -> pd.DataFrame:
    if adj.empty:
        return _empty_flags()
    g = corp_actions.find_gaps(pd.DataFrame({"code": adj["stock_code"], "ts": adj["ts"]}), min_days)
    return _frame([(r.code, pd.Timestamp(r.first_candle_after), "gap",
                    f"{r.days} days without candles (after {r.last_candle_before})") for r in g.itertuples()])


def build_flags(adj: pd.DataFrame, actions: pd.DataFrame | None) -> pd.DataFrame:
    """All flags for the adjusted daily candles. Columns: stock_code, trade_date, flag, detail."""
    parts = [spike_flags(adj), level_break_flags(adj, actions), gap_flags(adj)]
    parts = [p for p in parts if len(p)]
    if not parts:
        return _empty_flags()
    out = pd.concat(parts, ignore_index=True)
    return out.sort_values(["stock_code", "trade_date", "flag"]).reset_index(drop=True)


# ================================================================ attaching flags to candles
def apply_flags(df: pd.DataFrame, flags: pd.DataFrame) -> pd.DataFrame:
    """Add dq_flags, price_ok and return_ok to the candles. Returns a copy sorted by stock_code and ts."""
    out = df.copy()
    out["ts"] = pd.to_datetime(out["ts"])
    out = out.sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)
    names: dict[str, set] = {}
    if len(flags):
        fkey = flags["stock_code"].astype(str) + "|" + pd.to_datetime(flags["trade_date"]).dt.strftime("%Y-%m-%d")
        for k, f in zip(fkey, flags["flag"]):
            names.setdefault(k, set()).add(f)
    joined = {k: ";".join(sorted(v)) for k, v in names.items()}
    key = out["stock_code"].astype(str) + "|" + out["ts"].dt.strftime("%Y-%m-%d")
    out["dq_flags"] = pd.Series([joined.get(k, "") for k in key], index=out.index, dtype=object)
    has = lambda name: out["dq_flags"].str.contains(name, regex=False).to_numpy(bool)
    bad, brk, gap = has("bad_candle"), has("level_break"), has("gap")
    codes = out["stock_code"].to_numpy()
    same = np.r_[False, codes[1:] == codes[:-1]] if len(out) else np.zeros(0, bool)
    after_bad = np.r_[False, bad[:-1]] & same if len(out) else np.zeros(0, bool)
    out["price_ok"] = ~bad
    out["return_ok"] = ~(bad | after_bad | brk | gap)
    return out


def add_returns(df: pd.DataFrame) -> pd.DataFrame:
    """Add ret: the one-day close-to-close return, NaN wherever return_ok is False or there is no previous candle."""
    out = df.copy()
    out["ts"] = pd.to_datetime(out["ts"])
    out = out.sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)
    n = len(out)
    codes = out["stock_code"].to_numpy()
    close = pd.to_numeric(out["close"], errors="coerce").to_numpy(float)
    same = np.r_[False, codes[1:] == codes[:-1]] if n else np.zeros(0, bool)
    prev = np.r_[np.nan, close[:-1]] if n else np.zeros(0)
    with np.errstate(divide="ignore", invalid="ignore"):
        ret = close / prev - 1
    ret[~same] = np.nan
    with np.errstate(invalid="ignore"):
        ret[(close <= 0) | (prev <= 0)] = np.nan      # a return built on a zero or negative price is not a return
    if "return_ok" in out:
        ret[~out["return_ok"].to_numpy(bool)] = np.nan
    ret[~np.isfinite(ret)] = np.nan
    out["ret"] = ret
    return out


def load_clean_daily(con, codes=None, drop_bad_candles: bool = False) -> pd.DataFrame:
    """Daily candles with the confirmed split/bonus adjustments applied, flagged, with clean returns.

    Columns: stock_code, ts, open, high, low, close, volume, adj_factor, dq_flags, price_ok, return_ok, ret.
    Sorted by stock_code and ts. With drop_bad_candles=True the bad candles are removed (their
    neighbours' returns stay NaN). The database is only read.
    """
    adj = adjust.load_adjusted_daily(con, codes)
    adj["ts"] = pd.to_datetime(adj["ts"])
    try:
        actions = adjust.read_table(con)
    except adjust.AdjustError:
        actions = None
    out = add_returns(apply_flags(adj, build_flags(adj, actions)))
    return out[out["price_ok"]].reset_index(drop=True) if drop_bad_candles else out
