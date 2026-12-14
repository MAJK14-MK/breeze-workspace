"""Shared, cached loaders of the two F&O pages (F&O Overview, Swing F&O Check). The data is read once per version of the database file (its modification time is part of the cache key), so a morning
routine's new data shows up by itself and nothing is re-read on every click. Read-only."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import fno_data as FD
from core import fno_metrics as E
from workspace.views import _support as sp

HISTORY_DAYS = 60


def database() -> tuple:
    """(path of the database, its modification time in nanoseconds or 0 when it does not exist)."""
    db = sp.db_path()
    return db, (db.stat().st_mtime_ns if db.exists() else 0)


@st.cache_data(show_spinner="Reading the option chains, futures and candles ...", max_entries=2)
def load(path: str, mtime_ns: int, history_days: int = HISTORY_DAYS) -> dict:
    return FD.load_all(path, history_days=history_days)


@st.cache_data(show_spinner="Working out the F&O figures ...", max_entries=8)
def overview(path: str, mtime_ns: int, asof_iso: str, history_days: int = HISTORY_DAYS) -> tuple:
    d = load(path, mtime_ns, history_days)
    return E.build_overview(d["chains"], d["futures"], asof=asof_iso, history_days=history_days)


def missing_text(report: dict) -> str:
    """One sentence about what the tables lack (empty when nothing required is missing)."""
    bits = []
    for key, label in (("chains", "option-chain table"), ("futures", "futures table")):
        r = report.get(key) or {}
        if not r.get("found", True):
            bits.append(f"the {label} ({r.get('table')}) does not exist")
        elif r.get("missing_required"):
            bits.append(f"the {label} has no column for: {', '.join(r['missing_required'])}")
    return "; ".join(bits)
