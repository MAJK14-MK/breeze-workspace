"""The Phase 3 record: for each day's logged signals, the swing F&O verdict (core/fno_metrics.swing_verdict) saved next to the signal, so that after 4 weeks the verdicts can be set against what actually
happened (the roadmap's exit test for Phase 3: 'running alongside Pick Tracker for 4 weeks').

  data/fno_checks/checks_YYYY-MM-DD.parquet     one file per signal day, written once (never overwritten unless asked), atomically

A day is logged only when the option chain of THAT day is stored: the verdict is computed from what was known at that day's close, never from a later chain. The outcomes are worked out later, from candles
that came after, by the same rules as the Signal Lab (core/signal_lab.build_labels). Pure functions plus small file readers and one atomic writer.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd

from core import fno_metrics as E
from core import signal_lab as L

CHECK_DIR = "fno_checks"
REQUIRED = ["symbol", "close", "stop", "t1"]
COLUMNS = ["date", "symbol", "code", "direction", "entry", "stop", "t1", "t2", "swing_verdict", "swing_score", "reasons", "buildup", "streak", "floor", "ceiling", "support", "resistance", "atm_iv", "screener_verdict", "chain_day"]


class SwingLogError(Exception):
    """The signals could not be checked. The message says why."""


def prepare_signals(signals: pd.DataFrame, chain_symbols: set, symbol_map: dict) -> tuple:
    """(clean signals, number of symbols that match no chain). The signals need symbol, close, stop and t1 (SwingLogError names the columns found when one is missing). Each symbol is matched to the chains'
    code: as it is when the chains use it; otherwise through the NSE-symbol to Breeze-code map; otherwise left as it is (it will simply have no data). t2 and fo_verdict are carried if the log has them."""
    missing = [c for c in REQUIRED if c not in signals.columns]
    if missing:
        raise SwingLogError(f"the signal log has no column {', '.join(missing)}. Columns found: {', '.join(map(str, signals.columns))}.")
    s = signals.copy()
    sym = s["symbol"].astype(str).str.strip()
    code = sym.where(sym.isin(chain_symbols), sym.map(lambda x: symbol_map.get(x, x)))
    out = pd.DataFrame({"date": pd.to_datetime(s["date"]).dt.normalize(), "symbol": sym, "code": code, "entry": pd.to_numeric(s["close"], errors="coerce"), "stop": pd.to_numeric(s["stop"], errors="coerce"),
                        "t1": pd.to_numeric(s["t1"], errors="coerce"), "t2": pd.to_numeric(s["t2"], errors="coerce") if "t2" in s.columns else np.nan})
    fo = next((c for c in s.columns if str(c).lower() == "fo_verdict"), None)
    out["screener_verdict"] = s[fo].astype(str).str.lower() if fo else None
    out["direction"] = np.where(out["t1"] > out["entry"], 1, np.where(out["t1"] < out["entry"], -1, 0))
    return out.reset_index(drop=True), int((~out["code"].isin(chain_symbols)).sum())


def build_checks(signals: pd.DataFrame, overview: pd.DataFrame, chain_day, hold_days: int = E.HOLD_DAYS) -> pd.DataFrame:
    """The verdict of every prepared signal against the overview of `chain_day`: the COLUMNS above, one row per signal."""
    by_code = {r["symbol"]: r for _, r in overview.iterrows()} if len(overview) else {}
    rows = []
    for _, s in signals.iterrows():
        row = by_code.get(s["code"])
        res = E.swing_verdict({"direction": int(s["direction"]) if s["direction"] else None, "entry": s["entry"], "stop": s["stop"], "t1": s["t1"], "t2": s["t2"]}, row, hold_days)
        g = (lambda k: row[k] if row is not None else np.nan)
        rows.append({"date": s["date"], "symbol": s["symbol"], "code": s["code"], "direction": int(s["direction"]), "entry": s["entry"], "stop": s["stop"], "t1": s["t1"], "t2": s["t2"], "swing_verdict": res["verdict"],
                     "swing_score": res["score"], "reasons": "; ".join(f"{n} {p:+d}" for n, p, _ in res["factors"]), "buildup": g("buildup") if row is not None else None, "streak": g("streak"), "floor": g("floor") if row is not None else None,
                     "ceiling": g("ceiling") if row is not None else None, "support": g("support"), "resistance": g("resistance"), "atm_iv": g("atm_iv"), "screener_verdict": s["screener_verdict"], "chain_day": pd.Timestamp(chain_day)})
    return pd.DataFrame(rows, columns=COLUMNS)


def read_signals(data) -> pd.DataFrame:
    """Every logged signal (data/signals/signals_YYYY-MM-DD.parquet) with its day as 'date'; unreadable files are skipped."""
    folder = Path(data) / "signals"
    frames = []
    for p in sorted(folder.glob("signals_*.parquet")) if folder.is_dir() else []:
        try:
            df = pd.read_parquet(p)
        except Exception:                                            # noqa: BLE001
            continue
        df = df.copy()
        df["date"] = pd.to_datetime(p.stem.replace("signals_", ""), errors="coerce")
        frames.append(df)
    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return out.dropna(subset=["date"]) if len(out) else out


def check_path(data, day) -> Path:
    return Path(data) / CHECK_DIR / f"checks_{pd.Timestamp(day):%Y-%m-%d}.parquet"


def logged_days(data) -> set:
    folder = Path(data) / CHECK_DIR
    out = set()
    for p in folder.glob("checks_*.parquet") if folder.is_dir() else []:
        try:
            out.add(pd.Timestamp(p.stem.replace("checks_", "")).normalize())
        except ValueError:
            continue
    return out


def save_checks(data, day, df: pd.DataFrame, overwrite: bool = False):
    """Write one day's checks atomically. Returns the path, or None when the day is already logged and `overwrite` is false."""
    p = check_path(data, day)
    if p.exists() and not overwrite:
        return None
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return p


def load_checks(data) -> pd.DataFrame:
    """Every logged check, oldest first; unreadable files are skipped."""
    folder = Path(data) / CHECK_DIR
    frames = []
    for p in sorted(folder.glob("checks_*.parquet")) if folder.is_dir() else []:
        try:
            frames.append(pd.read_parquet(p))
        except Exception:                                            # noqa: BLE001
            continue
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)


def label_checks(checks: pd.DataFrame, candles: pd.DataFrame, horizon: int = 5) -> pd.DataFrame:
    """The checks with outcome, label (1 target, 0 not, NaN not known yet), r_multiple and days_to_exit, worked out on the candles that came AFTER each signal (the Signal Lab's rules)."""
    if not len(checks):
        return checks.assign(outcome=pd.Series(dtype=object), label=pd.Series(dtype=float), r_multiple=pd.Series(dtype=float), days_to_exit=pd.Series(dtype=float))
    sig = pd.DataFrame({"symbol": checks["code"], "date": pd.to_datetime(checks["date"]), "close": checks["entry"], "stop": checks["stop"], "t1": checks["t1"]}, index=checks.index)
    return pd.concat([checks, L.build_labels(sig, candles, horizon)], axis=1)
