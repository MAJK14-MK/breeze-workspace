"""Cached loading of the screener's inputs: the price levels from the chart history and the evaluated signals. Both are keyed by the snapshot's build time,
so a new snapshot is picked up at once and nothing is recomputed otherwise."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from core import screener


@st.cache_data(show_spinner=False, max_entries=2)
def levels(folder: str, built_at: str) -> pd.DataFrame:
    p = Path(folder) / "chart_history.parquet"
    try:
        h = pd.read_parquet(p, columns=["stock_code", "ts", "high", "low", "seg"])
    except Exception:                                           # noqa: BLE001 - an older snapshot without the seg column
        h = pd.read_parquet(p, columns=["stock_code", "ts", "high", "low"])
    return screener.levels_from_history(h)


@st.cache_data(show_spinner=False, max_entries=2)
def signals(folder: str, built_at: str) -> pd.DataFrame:
    u = pd.read_parquet(Path(folder) / "universe.parquet")
    return screener.evaluate(u, levels(folder, built_at))
