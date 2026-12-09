"""Shared pieces of the Streamlit workspace: where the files are, loading the snapshot, the page header and a few small helpers."""
from __future__ import annotations

import inspect
import os
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import streamlit as st

from core import settings, snapshot

CSS = """
<style>
  .block-container {padding-top: 2.2rem; padding-bottom: 1.2rem; max-width: 1500px;}
  div[data-testid="stMetric"] {padding: 0.1rem 0;}
  div[data-testid="stMetricValue"] {font-size: 1.55rem;}
  div[data-testid="stCaptionContainer"] {line-height: 1.25;}
  .bzw-asof {font-size: 0.82rem; opacity: 0.75; margin: -0.4rem 0 0.4rem 0;}
  h1, h2, h3 {letter-spacing: -0.01em;}
</style>
"""


# ================================================================ where things are
def data_dir() -> Path:
    return Path(os.environ.get("BZW_WORKSPACE_DATA") or settings.DATA_DIR)


def snapshot_dir() -> Path:
    return data_dir() / "snapshot"


def watchlist_path() -> Path:
    return data_dir() / "workspace" / "watchlists.json"


def db_path() -> Path:
    return Path(os.environ.get("BZW_WORKSPACE_DB") or settings.DB_PATH)


def now():
    """The current time. The tests set BZW_WORKSPACE_NOW (YYYY-MM-DD HH:MM:SS) so the pages do not depend on today's date."""
    from datetime import datetime
    raw = os.environ.get("BZW_WORKSPACE_NOW")
    return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S") if raw else datetime.now()


def stretch(fn) -> dict:
    """The keyword that makes a Streamlit element fill its column, whichever name this Streamlit version uses."""
    params = inspect.signature(fn).parameters
    if "width" in params:
        return {"width": "stretch"}
    return {"use_container_width": True} if "use_container_width" in params else {}


def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


# ================================================================ the snapshot
@dataclass
class SnapshotView:
    status: dict
    universe: pd.DataFrame | None

    @property
    def meta(self):
        return self.status.get("meta")

    @property
    def built_at(self):
        return self.status.get("built_at")


@st.cache_data(show_spinner=False, max_entries=4)
def _read_universe(folder: str, built_at: str) -> pd.DataFrame:
    return snapshot.read_universe(folder)


@st.cache_data(show_spinner=False, max_entries=128)
def _read_history(folder: str, built_at: str, code: str) -> pd.DataFrame:
    return snapshot.read_history(folder, code)


def load_snapshot() -> SnapshotView:
    """The snapshot status and, when it can be read, the universe table. Never raises."""
    status = snapshot.snapshot_status(snapshot_dir(), db_path())
    if status["state"] in ("missing", "corrupt", "incompatible"):
        return SnapshotView(status, None)
    try:
        return SnapshotView(status, _read_universe(str(snapshot_dir()), status["meta"]["built_at"]))
    except Exception as e:                                   # noqa: BLE001
        status = dict(status, state="corrupt", message=f"universe.parquet cannot be read ({type(e).__name__}).")
        return SnapshotView(status, None)


def history_for(code: str, view: SnapshotView) -> pd.DataFrame:
    try:
        return _read_history(str(snapshot_dir()), view.meta["built_at"], str(code))
    except Exception:                                        # noqa: BLE001
        return pd.DataFrame()


def show_snapshot_problem(status: dict):
    state = status.get("state")
    title = {"missing": "The workspace has no data yet.", "corrupt": "The snapshot cannot be read.", "incompatible": "The snapshot was built by another version."}.get(state, "The snapshot is not usable.")
    st.error(title + " " + (status.get("message") or ""))
    st.markdown("Build it once from your database (read-only, about a minute) and reload this page:")
    st.code("python scripts/build_snapshot.py", language="powershell")
    st.caption("Run it again after each evening's collection. Data Health shows when it is out of date.")


def render_header(view: SnapshotView):
    """One line saying how fresh the data is, and a banner when the snapshot is out of date."""
    meta = view.meta or {}
    d = meta.get("dates") or {}
    if view.universe is not None:
        st.markdown(f"<div class='bzw-asof'>Prices to <b>{d.get('prices') or '–'}</b> · futures to <b>{d.get('futures') or '–'}</b> · "
                    f"option chains <b>{d.get('options') or '–'}</b> · snapshot built {view.built_at}</div>", unsafe_allow_html=True)
    if view.status.get("state") == "stale":
        st.warning("New data has been stored since this snapshot was built. Run `python scripts/build_snapshot.py` to refresh it.")
