"""Shared helpers of the three Step 31 workspace pages (Intraday OI, Strategy Desk, Signal Lab): where the data is, how to import the scripts folder, and read-only readers for the database and the signal log.
Nothing here writes anything."""
from __future__ import annotations

import importlib.util
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def db_path() -> Path:
    """The database: the BZW_DB environment variable, else core.settings.DB_PATH, else <project>/data/bzw.duckdb."""
    env = os.environ.get("BZW_DB")
    if env:
        return Path(env)
    try:
        from core import settings
        return Path(settings.DB_PATH)
    except Exception:                                                # noqa: BLE001
        return project_root() / "data" / "bzw.duckdb"


def data_dir() -> Path:
    """The data folder: the BZW_DATA environment variable, else the folder of the database, else <project>/data."""
    env = os.environ.get("BZW_DATA")
    if env:
        return Path(env)
    p = db_path().parent
    return p if p.name else project_root() / "data"


def use_scripts_path() -> Path:
    """Make <project>/scripts and <project> importable (the pages use scripts/intraday_calc.py and core/)."""
    root = project_root()
    for p in (root / "scripts", root):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    return root / "scripts"


def load_script(filename: str, as_name: str):
    """Import scripts/<filename> under a private name, so that a package of the same name (for example PyPI's 'schedule') can never be picked up instead."""
    path = project_root() / "scripts" / filename
    spec = importlib.util.spec_from_file_location(as_name, path)
    if spec is None or spec.loader is None or not path.exists():
        raise ImportError(f"{path} was not found")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[as_name] = mod
    spec.loader.exec_module(mod)
    return mod


def show_table(st, df, **kw):
    """A table that fills the width on any Streamlit version (newer ones say width='stretch', older ones use_container_width=True)."""
    try:
        st.dataframe(df, width="stretch", hide_index=True, **kw)
    except TypeError:
        st.dataframe(df, use_container_width=True, hide_index=True, **kw)


def read_candles(db=None, days: int = 700) -> pd.DataFrame:
    """The daily candles of every instrument for the last `days` calendar days, read-only: symbol, date, open, high, low, close, volume. Empty when the database can not be read (the caller says why)."""
    import duckdb
    db = Path(db) if db else db_path()
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    con = duckdb.connect(str(db), read_only=True)
    try:
        rows = con.execute('SELECT stock_code, CAST(ts AS VARCHAR), open, high, low, close, volume FROM candles_cash WHERE CAST("interval" AS VARCHAR) = \'1day\' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) >= ?', [cutoff]).fetchall()
    finally:
        con.close()
    df = pd.DataFrame(rows, columns=["symbol", "date", "open", "high", "low", "close", "volume"])
    df["date"] = pd.to_datetime(df["date"].str[:10])
    return df.sort_values(["symbol", "date"]).reset_index(drop=True)


def read_signals(data=None) -> pd.DataFrame:
    """Every logged signal (data/signals/signals_YYYY-MM-DD.parquet) with its day as 'date'. Unreadable files are skipped."""
    folder = (Path(data) if data else data_dir()) / "signals"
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
