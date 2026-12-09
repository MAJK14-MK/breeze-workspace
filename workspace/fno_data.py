"""Cached loading of the F&O files for the page. Keyed by the build time, so a new build is picked up at once and nothing is read twice."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import fno_files


@st.cache_data(show_spinner=False, max_entries=2)
def history(folder: str, built_at: str) -> pd.DataFrame:
    return fno_files.read_history(folder)


@st.cache_data(show_spinner=False, max_entries=64)
def strikes(folder: str, built_at: str, code: str) -> pd.DataFrame:
    return fno_files.read_strikes(folder, code)


@st.cache_data(show_spinner=False, max_entries=64)
def futures(folder: str, built_at: str, code: str) -> pd.DataFrame:
    return fno_files.read_futures(folder, code)
