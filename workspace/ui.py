"""Shared pieces of the Streamlit workspace: where the files are, loading the snapshot, the page header and a few small helpers."""
from __future__ import annotations

import html
import inspect
import os
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import streamlit as st

from core import settings, snapshot

CSS = """
<style>
  .block-container {padding-top: 1.4rem; padding-bottom: 1.0rem; max-width: 1600px;}
  div[data-testid="stMetric"] {padding: 0.1rem 0;}
  div[data-testid="stMetricValue"] {font-size: 1.55rem;}
  div[data-testid="stCaptionContainer"] {line-height: 1.25;}
  .bzw-asof {font-size: 0.80rem; opacity: 0.8; margin: -0.5rem 0 0.35rem 0;}
  .bzw-stale {display: inline-block; margin-left: 0.5rem; padding: 0 0.45rem; border-radius: 0.6rem; font-size: 0.74rem;
              background: rgba(234, 179, 8, 0.18); color: #92400e; border: 1px solid rgba(234, 179, 8, 0.45);}
  .bzw-stale code {font-size: 0.72rem; background: transparent; padding: 0;}
  h1, h2, h3 {letter-spacing: -0.01em;}

  /* compact cards and chips shared by Stock 360 and the Screener */
  .bzw-row {display: flex; flex-wrap: wrap; align-items: center; gap: 0.35rem 0.5rem;}
  .bzw-quote {display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.2rem 0.6rem; padding-top: 0.15rem;}
  .bzw-quote .sym {font-weight: 700; font-size: 1.05rem;}
  .bzw-quote .name {font-size: 0.80rem; opacity: 0.7;}
  .bzw-quote .px {font-weight: 700; font-size: 1.35rem;}
  .bzw-quote .asof {font-size: 0.74rem; opacity: 0.65;}
  .bzw-chip {display: inline-flex; align-items: center; gap: 0.25rem; padding: 0.08rem 0.55rem; border-radius: 1rem; font-size: 0.78rem;
             line-height: 1.5; border: 1px solid rgba(128, 128, 128, 0.28); background: rgba(128, 128, 128, 0.07); white-space: nowrap;}
  .bzw-chip b {font-weight: 650;}
  .bzw-chip.g {color: #15803d; background: rgba(22, 163, 74, 0.10); border-color: rgba(22, 163, 74, 0.35);}
  .bzw-chip.r {color: #b91c1c; background: rgba(220, 38, 38, 0.09); border-color: rgba(220, 38, 38, 0.35);}
  .bzw-chip.a {color: #a16207; background: rgba(234, 179, 8, 0.12); border-color: rgba(234, 179, 8, 0.40);}
  .bzw-chip.b {color: #1d4ed8; background: rgba(37, 99, 235, 0.08); border-color: rgba(37, 99, 235, 0.32);}
  .bzw-bar {padding: 0.35rem 0.6rem; border-radius: 0.5rem; border: 1px solid rgba(128, 128, 128, 0.22); background: rgba(128, 128, 128, 0.04);
            margin: 0.1rem 0 0.45rem 0;}
  .bzw-h {font-size: 0.80rem; font-weight: 650; text-transform: uppercase; letter-spacing: 0.04em; opacity: 0.7; margin: 0.45rem 0 0.25rem 0;}
  .bzw-kv {display: grid; grid-template-columns: max-content 1fr; gap: 0.12rem 0.8rem; font-size: 0.84rem;}
  .bzw-kv .k {opacity: 0.7;}
  .bzw-grid {display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 0.35rem;}
  .bzw-cell {padding: 0.25rem 0.5rem; border-radius: 0.4rem; border: 1px solid rgba(128, 128, 128, 0.2); font-size: 0.78rem;}
  .bzw-cell .k {opacity: 0.65; font-size: 0.70rem;}
  .bzw-cell .v {font-weight: 650;}
  .bzw-cell .n {opacity: 0.7; font-size: 0.70rem;}
  .bzw-list {margin: 0.1rem 0 0.2rem 1.0rem; padding: 0; font-size: 0.82rem;}
  .bzw-note {font-size: 0.76rem; opacity: 0.7;}
  @media (prefers-color-scheme: dark) {
    .bzw-chip.g {color: #4ade80;} .bzw-chip.r {color: #f87171;} .bzw-chip.a {color: #facc15;} .bzw-chip.b {color: #93c5fd;}
    .bzw-stale {color: #facc15;}
  }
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


# ================================================================ small HTML helpers (compact chips and cards)
def esc(x) -> str:
    return html.escape("" if x is None else str(x))


def chip(text: str, tone: str = "", bold: str | None = None) -> str:
    """One rounded chip. tone: g (green), r (red), a (amber), b (blue) or '' (grey). `bold` is shown in bold before the text."""
    inner = (f"<b>{esc(bold)}</b> " if bold else "") + esc(text)
    return f"<span class='bzw-chip {tone}'>{inner}</span>"


def tone_of(value: float, good_if_positive: bool = True) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    if v != v or v == 0:
        return ""
    return "g" if (v > 0) == good_if_positive else "r"


def html_block(s: str):
    st.markdown(s, unsafe_allow_html=True)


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
    """One line saying how fresh the data is; when the snapshot is out of date a small amber chip is added to the same line
    (it used to be a large yellow banner)."""
    meta = view.meta or {}
    d = meta.get("dates") or {}
    stale = view.status.get("state") == "stale"
    note = ("<span class='bzw-stale' title='New data has been stored since this snapshot was built.'>"
            "new data stored · run <code>python scripts/build_snapshot.py</code></span>") if stale else ""
    if view.universe is not None:
        st.markdown(f"<div class='bzw-asof'>Prices to <b>{d.get('prices') or '–'}</b> · futures to <b>{d.get('futures') or '–'}</b> · "
                    f"option chains <b>{d.get('options') or '–'}</b> · snapshot built {view.built_at}{note}</div>", unsafe_allow_html=True)
    elif stale:
        st.warning("New data has been stored since this snapshot was built. Run `python scripts/build_snapshot.py` to refresh it.")
