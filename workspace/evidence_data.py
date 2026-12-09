"""Cached loading of the Evidence page's files, keyed by their build times so that a new build is picked up at once and nothing is read twice."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import backtest, outcomes


@st.cache_data(show_spinner=False, max_entries=2)
def live_outcomes(folder: str, built_at: str) -> pd.DataFrame:
    return outcomes.read_outcomes(folder)


@st.cache_data(show_spinner=False, max_entries=2)
def backtest_summary(folder: str, built_at: str) -> pd.DataFrame:
    return backtest.read_summary(folder)


@st.cache_data(show_spinner=False, max_entries=4)
def backtest_table(folder: str, built_at: str, name: str) -> pd.DataFrame:
    return backtest.read_table(folder, name)
