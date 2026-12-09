"""The signal log: every setup the screener showed, written down the evening it was shown, so Step 20 can measure what happened next.

APPEND-ONLY, FIRST WRITE WINS. One Parquet file per signal date in data/signals/ (signals_2026-12-08.parquet). Once a (symbol, setup) row has been
logged for a date it is never changed: a later rebuild for the same date only adds setups that were not there. So the log holds what was known
when the signal was first written, not what a later rule change or later data would have said. A rebuild for a date that has no file yet
creates it; a date with no setups still gets a (empty) file, so the log shows which days were processed.

THE DATE. signal_date is the date of the price candles the indicators were computed on, not the day the build ran. Futures and option data newer
than that date are not used for the verdict or the plan (core/screener.py), so a row never contains information from after its own date.

NOT YET BACKED UP. The log lives in data/signals/, which the Hugging Face sync (Step 12) does not cover; it is small (a few hundred rows a day).
Copy the folder somewhere safe now and then until the backup is extended.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core import screener

LOG_COLUMNS = screener.SIGNAL_COLUMNS + ["logged_at"]
KEY = ["symbol", "setup"]
TEXT = {"signal_date", "symbol", "stock_code", "name", "setup", "setup_label", "direction", "fo_verdict", "t1_source", "t2_source", "room", "trend_state", "flags", "why",
        "fut_asof", "opt_asof", "logged_at"}
BOOLS = {"is_index", "has_fno"}
INTS = {"priority", "rules_version"}


class SignalLogError(Exception):
    """A problem the user must see. The message says what to do."""


def log_path(folder, signal_date: str) -> Path:
    return Path(folder) / f"signals_{signal_date}.parquet"


def _coerce(df: pd.DataFrame) -> pd.DataFrame:
    """The documented columns in the documented order with fixed types, whatever came in."""
    out = pd.DataFrame(index=df.index)
    for c in LOG_COLUMNS:
        s = df[c] if c in df else pd.Series([None] * len(df), index=df.index)
        if c in TEXT:
            out[c] = s.map(lambda v: "" if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NA else str(v)).astype(object)
        elif c in BOOLS:
            out[c] = s.map(lambda v: False if v is None or v is pd.NA or (isinstance(v, float) and np.isnan(v)) else bool(v)).astype(bool)
        elif c in INTS:
            out[c] = pd.to_numeric(s, errors="coerce").fillna(0).astype("int64")
        else:
            out[c] = pd.to_numeric(s, errors="coerce").astype("float64")
    return out.reset_index(drop=True)


def _write(path: Path, df: pd.DataFrame):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        df.to_parquet(tmp, index=False, compression="zstd")
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)                       # a half-written temporary file is never left behind, and the real file was never touched
        raise


def append_day(folder, signals: pd.DataFrame, signal_date: str, logged_at: datetime | None = None) -> dict:
    """Add the day's signals. Existing (symbol, setup) rows are kept exactly as they were. Returns {'date', 'new', 'kept', 'total', 'file'}."""
    if not signal_date or len(str(signal_date)) != 10:
        raise SignalLogError(f"The signal date must look like 2026-12-08, got {signal_date!r}.")
    when = (logged_at or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    if len(signals):
        dates = {str(d) for d in signals["signal_date"].unique()}
        if dates != {str(signal_date)}:
            raise SignalLogError(f"These signals are dated {sorted(dates)} but they are being logged for {signal_date}.")
    path = log_path(folder, str(signal_date))
    new = _coerce(signals) if len(signals) else _coerce(pd.DataFrame(columns=LOG_COLUMNS))
    new["logged_at"] = when
    if path.exists():
        try:
            old = _coerce(pd.read_parquet(path))
        except Exception as e:                                   # noqa: BLE001
            raise SignalLogError(f"{path.name} cannot be read ({type(e).__name__}). It was left untouched; move it away to start that day again.") from e
        have = set(zip(old["symbol"], old["setup"]))
        add = new[[(s, k) not in have for s, k in zip(new["symbol"], new["setup"])]]
        combined = pd.concat([old, add], ignore_index=True) if len(add) else old
        res = {"date": str(signal_date), "new": int(len(add)), "kept": int(len(old)), "total": int(len(combined)), "file": path.name}
        if len(add):
            _write(path, combined)
        return res
    new = new.drop_duplicates(KEY, keep="first").reset_index(drop=True)
    _write(path, new)
    return {"date": str(signal_date), "new": int(len(new)), "kept": 0, "total": int(len(new)), "file": path.name}


def read_log(folder, since: str | None = None) -> pd.DataFrame:
    """Every logged signal, oldest date first. Unreadable files are skipped and reported in df.attrs['skipped']."""
    folder = Path(folder)
    frames, skipped = [], []
    for p in sorted(folder.glob("signals_*.parquet")) if folder.exists() else []:
        d = p.stem.replace("signals_", "")
        if since and d < since:
            continue
        try:
            frames.append(_coerce(pd.read_parquet(p)))
        except Exception:                                        # noqa: BLE001
            skipped.append(p.name)
    out = pd.concat(frames, ignore_index=True) if frames else _coerce(pd.DataFrame(columns=LOG_COLUMNS))
    out.attrs["skipped"] = skipped
    return out


def processed_dates(folder) -> list:
    """Every date that has a log file, including days on which no setup matched."""
    folder = Path(folder)
    return sorted(p.stem.replace("signals_", "") for p in folder.glob("signals_*.parquet")) if folder.exists() else []


def coverage(folder) -> pd.DataFrame:
    """One row per processed date: how many signals, how many long and short, and when the file was first written (blank for an empty day)."""
    cols = ["signal_date", "signals", "long", "short", "first_logged"]
    dates = processed_dates(folder)
    if not dates:
        return pd.DataFrame(columns=cols)
    log = read_log(folder)
    rows = []
    for d in dates:
        g = log[log["signal_date"] == d]
        rows.append((d, len(g), int((g["direction"] == "long").sum()), int((g["direction"] == "short").sum()), g["logged_at"].min() if len(g) else ""))
    return pd.DataFrame(rows, columns=cols)


def log_from_snapshot(snapshot_folder, log_folder, now: datetime | None = None) -> dict:
    """Evaluate the snapshot in `snapshot_folder` and log the result. Used by build_snapshot.py. Returns the append_day result plus 'signal_date'."""
    snap = Path(snapshot_folder)
    try:
        universe = pd.read_parquet(snap / "universe.parquet")
        history = pd.read_parquet(snap / "chart_history.parquet", columns=[c for c in ("stock_code", "ts", "high", "low", "seg")])
    except Exception as e:                                       # noqa: BLE001
        raise SignalLogError(f"The snapshot in {snap} cannot be read ({type(e).__name__}).") from e
    if universe.empty:
        raise SignalLogError("The snapshot has no instruments.")
    dates = sorted({pd.Timestamp(d).strftime("%Y-%m-%d") for d in universe["px_date"].dropna()})
    signal_date = dates[-1]
    sig = screener.evaluate(universe, screener.levels_from_history(history))
    current = sig["signal_date"] == signal_date                  # an instrument whose candle is older is left out: its signal would carry an older date
    res = append_day(log_folder, sig[current].reset_index(drop=True), signal_date, now)
    res["signal_date"] = signal_date
    res["skipped_lagging"] = int((~current).sum())
    return res
