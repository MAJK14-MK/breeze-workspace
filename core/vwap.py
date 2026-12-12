"""VWAP of an index future (roadmap Phase 4: 'VWAP'). Pure functions on minute bars, plus small read-only readers and one atomic writer for the files scripts/vwap.py saves. No screen, no Breeze, no network.

WHY A FUTURE. VWAP (volume-weighted average price) needs the volume traded at each price. An index (NIFTY, Bank Nifty) is a computed level, not a traded instrument: it has NO volume, and neither do the option chains
the intraday poller stores. The near-month index FUTURE trades all day with real volume, so its VWAP is the standard stand-in. scripts/vwap.py fetches its 1-minute bars once after the close.

  data/vwap/YYYY-MM-DD/<SYMBOL>.parquet     one file per day and symbol: dt, open, high, low, close, volume, oi (the cleaned minute bars of the 09:15-15:30 session)

THE FORMULA. For each minute the typical price is (high + low + close) / 3; the VWAP so far is the running sum of typical price x volume divided by the running sum of volume. It is empty until the first minute with
volume. A minute with no volume adds nothing. THE DAY'S VWAP is its value after the last minute.

VOLUME THAT IS A RUNNING TOTAL. Some feeds give the day's cumulative volume instead of the volume of each minute. A series that rises at almost every minute (never falls in 98% of the steps and rises in 90%) for at
least 20 minutes is read as cumulative and turned into per-minute volume by differencing; fix_cumulative_volume says so, and scripts/vwap.py prints it. A genuine per-minute series is practically never like that.

This describes the session; it does not say buy or sell.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

VWAP_DIR = "vwap"
SESSION_START, SESSION_END = (9, 15), (15, 30)
EXPECTED_BARS = 375
DATE_NAMES = ("datetime", "date", "ts", "timestamp", "time")
OI_NAMES = ("open_interest", "oi")
CUMULATIVE_MIN_BARS, CUMULATIVE_NONDECREASING, CUMULATIVE_RISING = 20, 0.98, 0.90
AT_TOLERANCE_PCT = 0.01
BAR_COLUMNS = ["dt", "open", "high", "low", "close", "volume", "oi"]


class VwapError(Exception):
    """The minute bars could not be used. The message says why."""


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(",", "", regex=False).str.strip(), errors="coerce")


def _col(df: pd.DataFrame, names) -> str | None:
    lower = {str(c).lower(): c for c in df.columns}
    return next((lower[n] for n in names if n in lower), None)


def parse_minute_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Breeze's minute rows as a clean table (BAR_COLUMNS). The time column is the first of datetime/date/ts/timestamp/time, the others are matched by name (open, high, low, close, volume, open_interest or oi),
    all without regard to case. A missing high or low falls back to the close; a missing open interest is empty. Rows whose time or close can not be read are dropped; a minute that appears twice keeps its last
    row; the result is sorted by time. Raises VwapError naming the columns found when the time, the close or the volume column is missing (a VWAP can not be worked out without volume)."""
    if df is None or not len(df.columns):
        raise VwapError("Breeze returned no columns.")
    dc, cc, vc = _col(df, DATE_NAMES), _col(df, ("close",)), _col(df, ("volume", "vol"))
    missing = [n for n, c in (("time", dc), ("close", cc), ("volume", vc)) if c is None]
    if missing:
        raise VwapError(f"the rows have no {', '.join(missing)} column that this tool recognises (columns found: {', '.join(map(str, df.columns))}).")
    close = _num(df[cc])
    hc, lc, oc, ic = _col(df, ("high",)), _col(df, ("low",)), _col(df, ("open",)), _col(df, OI_NAMES)
    stamps = pd.to_datetime(df[dc].astype(str).str[:19].str.replace("T", " ", regex=False), format="mixed", errors="coerce")        # each value on its own: pandas would otherwise fix ONE format from the first row and drop the rest
    out = pd.DataFrame({"dt": stamps.astype("datetime64[ns]"), "open": _num(df[oc]) if oc else close, "high": _num(df[hc]) if hc else close,
                        "low": _num(df[lc]) if lc else close, "close": close, "volume": _num(df[vc]), "oi": _num(df[ic]) if ic else float("nan")})
    out = out.dropna(subset=["dt", "close"])
    out["high"], out["low"], out["open"] = out["high"].fillna(out["close"]), out["low"].fillna(out["close"]), out["open"].fillna(out["close"])
    out["volume"] = out["volume"].fillna(0.0)
    return out.drop_duplicates("dt", keep="last").sort_values("dt").reset_index(drop=True)[BAR_COLUMNS]


def session_bars(bars: pd.DataFrame, day, start=SESSION_START, end=SESSION_END) -> pd.DataFrame:
    """The bars of one day inside the session: from `start` to `end` inclusive (default 09:15 to 15:30). A bar of another day or outside the hours is dropped."""
    day = pd.Timestamp(day).normalize()
    t0, t1 = day + pd.Timedelta(hours=start[0], minutes=start[1]), day + pd.Timedelta(hours=end[0], minutes=end[1])
    return bars[(bars["dt"] >= t0) & (bars["dt"] <= t1)].reset_index(drop=True)


def fix_cumulative_volume(bars: pd.DataFrame) -> tuple:
    """(bars, cumulative): when the volume looks like a running total (see the module text) it is replaced by per-minute volume (each step's increase, the first minute's own total kept) and `cumulative` is True;
    otherwise the bars are returned unchanged and `cumulative` is False."""
    v = bars["volume"].to_numpy(dtype=float)
    if len(v) < CUMULATIVE_MIN_BARS:
        return bars, False
    steps = np.diff(v)
    if (steps >= 0).mean() >= CUMULATIVE_NONDECREASING and (steps > 0).mean() >= CUMULATIVE_RISING:
        out = bars.copy()
        out["volume"] = np.concatenate([[v[0]], np.clip(steps, 0.0, None)])
        return out, True
    return bars, False


def vwap_series(bars: pd.DataFrame) -> pd.DataFrame:
    """The running VWAP of the bars, in the bars' own order: columns typical (the minute's typical price), cum_volume and vwap (empty until the first minute with volume)."""
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    vol = bars["volume"].clip(lower=0.0)
    cum_v = vol.cumsum()
    cum_pv = (tp * vol).cumsum()
    vwap = cum_pv / cum_v.where(cum_v > 0)
    return pd.DataFrame({"typical": tp, "cum_volume": cum_v, "vwap": vwap}, index=bars.index)


def quality(bars: pd.DataFrame, expected: int = EXPECTED_BARS) -> list:
    """Plain sentences about what is odd in the day's bars: minutes missing from the 375 of a full session, minutes with no volume, no volume at all. An empty list when nothing is odd."""
    notes = []
    n = int(len(bars))
    if n < expected:
        notes.append(f"{expected - n} of the {expected} minutes of a full session are missing ({n} bars).")
    if n:
        zero = int((bars["volume"] <= 0).sum())
        if zero == n:
            notes.append("No minute has any volume: a VWAP can not be worked out.")
        elif zero:
            notes.append(f"{zero} minute(s) have no volume.")
    return notes


def summarize(bars: pd.DataFrame) -> dict:
    """The day in numbers: {'bars', 'first', 'last', 'open', 'high', 'low', 'close', 'vwap' (after the last minute), 'close_vs_vwap_pct', 'position' ('above', 'below', 'at' or 'unknown'), 'above_share' (the share of minutes
    that closed above the running VWAP), 'crosses' (how many times the close crossed the running VWAP), 'volume', 'oi_change', 'range_pct'}. Empty bars give {'bars': 0}."""
    if not len(bars):
        return {"bars": 0}
    vs = vwap_series(bars)
    close, vw = bars["close"], vs["vwap"]
    known = vw.notna()
    diff = (close - vw)[known]
    above_share = float((diff > 0).mean()) if len(diff) else float("nan")
    signs = np.sign(diff.to_numpy())
    signs = signs[signs != 0]
    crosses = int((signs[1:] != signs[:-1]).sum()) if len(signs) > 1 else 0
    last_vw = float(vw.iloc[-1]) if pd.notna(vw.iloc[-1]) else float("nan")
    last_close = float(close.iloc[-1])
    pct = (last_close - last_vw) / last_vw * 100.0 if last_vw == last_vw and last_vw > 0 else float("nan")
    position = "unknown" if pct != pct else ("at" if abs(pct) <= AT_TOLERANCE_PCT else ("above" if pct > 0 else "below"))
    oi = bars["oi"].dropna()
    first_open = float(bars["open"].iloc[0])
    return {"bars": int(len(bars)), "first": bars["dt"].iloc[0], "last": bars["dt"].iloc[-1], "open": first_open, "high": float(bars["high"].max()), "low": float(bars["low"].min()), "close": last_close, "vwap": last_vw,
            "close_vs_vwap_pct": pct, "position": position, "above_share": above_share, "crosses": crosses, "volume": float(bars["volume"].clip(lower=0.0).sum()),
            "oi_change": float(oi.iloc[-1] - oi.iloc[0]) if len(oi) > 1 else float("nan"), "range_pct": (float(bars["high"].max()) - float(bars["low"].min())) / first_open * 100.0 if first_open > 0 else float("nan")}


# ================================================================ the files
def day_dir(data, day) -> Path:
    return Path(data) / VWAP_DIR / f"{pd.Timestamp(day):%Y-%m-%d}"


def bars_path(data, day, symbol: str) -> Path:
    return day_dir(data, day) / f"{str(symbol).upper()}.parquet"


def list_days(data) -> list:
    """The days that have at least one saved file, newest first (as Timestamps)."""
    root = Path(data) / VWAP_DIR
    out = []
    for p in root.iterdir() if root.is_dir() else []:
        try:
            if p.is_dir() and any(p.glob("*.parquet")):
                out.append(pd.Timestamp(p.name))
        except ValueError:
            continue
    return sorted(out, reverse=True)


def list_symbols(data, day) -> list:
    d = day_dir(data, day)
    return sorted(p.stem for p in d.glob("*.parquet")) if d.is_dir() else []


def read_bars(data, day, symbol: str) -> pd.DataFrame:
    """The saved bars of a day and symbol (BAR_COLUMNS), or an empty table when the file is missing or unreadable."""
    try:
        df = pd.read_parquet(bars_path(data, day, symbol))
        df["dt"] = pd.to_datetime(df["dt"]).astype("datetime64[ns]")
        return df[BAR_COLUMNS].sort_values("dt").reset_index(drop=True)
    except Exception:                                                # noqa: BLE001
        return pd.DataFrame(columns=BAR_COLUMNS)


def write_bars(data, day, symbol: str, bars: pd.DataFrame) -> tuple:
    """Save a day's bars atomically. A day already saved is replaced only when the new bars are at least as many (a shorter fetch never overwrites a fuller one). Returns ('written' | 'kept_existing', path)."""
    p = bars_path(data, day, symbol)
    existing = read_bars(data, day, symbol)
    if len(existing) > len(bars):
        return "kept_existing", p
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    try:
        bars[BAR_COLUMNS].to_parquet(tmp, index=False)
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return "written", p
