"""TEST HELPER (Step 37): stand-ins for the workspace modules the Watchlist page uses, and the user's ORIGINAL watchlist page (transcribed from the file the user attached on 13 Dec 2026).

The tests install these stand-ins in sys.modules (install_modules) so that they run the same on any machine, whatever the real tables, charts, store or snapshot look like; write_project() writes them as real
files into a temporary project. Each one is built ONLY from how the original page calls it. They are not the real modules and are never used by the workspace. scripts/check_watchlist_live.py is what runs the
new page on your real modules.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

SOURCES = {}

SOURCES['core/settings.py'] = r'''"""SANDBOX STAND-IN for core/settings.py: only what workspace/ui.py reads. NOT shipped."""
from pathlib import Path
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
DB_PATH = DATA_DIR / "bzw.duckdb"
'''

SOURCES['core/snapshot.py'] = r'''"""SANDBOX STAND-IN for core/snapshot.py: only the three functions workspace/ui.py calls, returning a small universe shaped like the one the user's Watchlist reads (columns taken from the page's own code:
symbol, name, stock_code, close, chg_1d, px_date, has_futures, has_options, has_fno). The closes and changes are the ones in the user's screenshot of 12 Dec 2026. NOT shipped."""
import os
from pathlib import Path
import numpy as np
import pandas as pd

ROWS = [("NIFTY", "Nifty 50", 25921.80, 0.0079), ("CNXBAN", "Nifty Bank", 64552.90, 0.0107), ("RELIANCE", "Reliance Industries", 1284.70, 0.0046), ("HDFCBANK", "HDFC Bank", 867.65, 0.0160),
        ("ICICIBANK", "ICICI Bank", 1674.00, 0.0084), ("TCS", "Tata Consultancy Services", 2646.60, -0.0088), ("INFY", "Infosys", 1204.00, -0.0195), ("SBIN", "State Bank of India", 1141.00, 0.0093),
        ("ITC", "ITC", 412.30, 0.0012), ("LT", "Larsen & Toubro", 3610.00, -0.0031), ("AXISBANK", "Axis Bank", 1180.20, 0.0050), ("KOTAKBANK", "Kotak Mahindra Bank", 1790.10, -0.0020),
        ("MARUTI", "Maruti Suzuki", 12450.00, 0.0000), ("WIPRO", "Wipro", 268.40, float("nan")), ("EVIL", "<b>Bold</b> & <script>x</script>", 10.0, 0.01)]


def snapshot_status(snapshot_dir, db_path):
    if os.environ.get("STUB_SNAPSHOT") == "missing":
        return {"state": "missing", "message": "no snapshot folder"}
    return {"state": "ok", "meta": {"built_at": "2026-12-12 09:15:00", "dates": {"prices": "2026-12-11", "futures": "2026-12-11", "options": "2026-12-11"}}, "built_at": "2026-12-12 09:15:00"}


def read_universe(folder):
    return pd.DataFrame({"symbol": [r[0] for r in ROWS], "name": [r[1] for r in ROWS], "stock_code": [r[0] for r in ROWS], "close": [r[2] for r in ROWS], "chg_1d": [r[3] for r in ROWS],
                         "px_date": pd.Timestamp("2026-12-11"), "has_futures": True, "has_options": True, "has_fno": True})


def read_history(folder, code):
    rng = np.random.default_rng(abs(hash(code)) % 1000)
    n = 260
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    return pd.DataFrame({"date": pd.bdate_range(end="2026-12-11", periods=n), "open": close - 0.3, "high": close + 1, "low": close - 1, "close": close, "volume": rng.integers(1000, 5000, n)})
'''

SOURCES['workspace/ui.py'] = r'''"""TEST STAND-IN: the user's workspace/ui.py (as attached on 13 Dec 2026) without its st.cache_data decorators. NOT the real file.

Shared pieces of the Streamlit workspace: where the files are, loading the snapshot, the page header and a few small helpers."""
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
def _read_universe(folder: str, built_at: str) -> pd.DataFrame:
    return snapshot.read_universe(folder)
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
'''

SOURCES['workspace/nav.py'] = r'''"""SANDBOX STAND-IN for workspace/nav.py: only open_button(key, label, button_key, **request), as the user's watchlist.py calls it. NOT shipped."""
import streamlit as st


def open_button(page_key, label, button_key, **request):
    if st.button(label, key=button_key):
        st.session_state["opened_" + page_key] = request
'''

SOURCES['workspace/tables.py'] = r'''"""SANDBOX STAND-IN for workspace/tables.py, built only from how the user's watchlist.py calls it:
  VIEWS (iterated for the view names), display_name(symbol, name), build_table(u, symbols, view) (a DataFrame whose rows follow `symbols`, invalid ones dropped, with a 'Symbol' column),
  column_formats(view) -> {header: format}, style_table(table), indicator_rows(r), fno_rows(r), data_warnings(r). NOT shipped."""
import math
import pandas as pd

VIEWS = {"Overview": None, "Swing": None, "Positional": None, "F&O": None}


def display_name(symbol, name):
    return name if isinstance(name, str) and name else symbol


def build_table(u, symbols, view):
    by = u.set_index("symbol")
    rows = []
    for s in symbols:
        if s in by.index:
            r = by.loc[s]
            rows.append({"Symbol": s, "Price": float(r["close"]), "1d %": float(r["chg_1d"]) * 100 if isinstance(r["chg_1d"], float) and math.isfinite(r["chg_1d"]) else float("nan"), "View": view})
    return pd.DataFrame(rows, columns=["Symbol", "Price", "1d %", "View"])


def column_formats(view):
    return {"Price": "%.2f", "1d %": "%+.2f%%"}


def style_table(table):
    return table


def indicator_rows(r):
    return [("Trend", "RSI (14)", 62, "Neutral"), ("Momentum", "MACD", 1.2, "Positive")]


def fno_rows(r):
    return [("Futures", "Open interest", 1000, "Rising"), ("Options", "PCR", 1.1, "Balanced")]


def data_warnings(r):
    return []
'''

SOURCES['workspace/charts.py'] = r'''"""SANDBOX STAND-IN for workspace/charts.py, built only from how the user's watchlist.py calls it: WINDOWS, PANELS, OVERLAYS (iterated for option names) and build_panels(history, window, overlays, panels)
returning (name, altair chart) pairs. NOT shipped."""
import altair as alt

WINDOWS = {"3M": 63, "6M": 126, "1Y": 252, "2Y": 504}
PANELS = ["Volume", "RSI", "MACD"]
OVERLAYS = ["EMA 20", "EMA 50", "EMA 200", "Supertrend", "Bollinger"]


def build_panels(h, window, overlays, panels):
    d = h.tail(WINDOWS[window])
    out = [("price", alt.Chart(d).mark_line().encode(x="date:T", y="close:Q"))]
    out += [(p, alt.Chart(d).mark_line().encode(x="date:T", y="volume:Q")) for p in panels]
    return out
'''

SOURCES['workspace/watchlist_store.py'] = r'''"""SANDBOX STAND-IN for workspace/watchlist_store.py, built ONLY from how the user's watchlist.py calls it:
  store.load(path, valid) -> (wl, warnings)       wl.lists (a dict: name -> list of symbols), wl.active, wl.symbols()
  store.save(path, wl)
  store.add_symbols(w, text, valid) -> {'added', 'present', 'unknown', 'full'}
  store.remove_symbols(w, symbols) -> the symbols removed
  store.create_list(w, name) -> (ok, text)        the page then reads w.active, so a new list becomes the active one
  store.delete_list(w, name) -> (ok, text)        refused for the last list
  store.MAX_SYMBOLS
The real file may differ in everything the page does not use (its JSON layout, its limits, how it validates). The environment variable STUB_CREATE_KEEPS_ACTIVE=1 makes create_list leave the active list alone, to
check that nothing in the new page relies on it. NOT shipped."""
import json
import os
import re
from pathlib import Path

MAX_SYMBOLS = 12
DEFAULT_NAME = "Default"


class WL:
    def __init__(self, lists, active):
        self.lists, self.active = lists, active

    def symbols(self):
        return list(self.lists[self.active])


def _seed(valid):
    return [s for s in ("NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "SBIN") if s in valid]


def load(path, valid):
    warnings = []
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        lists = {k: list(v) for k, v in raw["lists"].items()}
        active = raw.get("active") if raw.get("active") in lists else next(iter(lists))
    except (OSError, ValueError, KeyError, StopIteration):
        lists, active = {DEFAULT_NAME: _seed(valid)}, DEFAULT_NAME
    for name, syms in list(lists.items()):
        keep = [s for s in syms if s in valid]
        if len(keep) != len(syms):
            warnings.append(f"{', '.join(s for s in syms if s not in valid)} left the list '{name}': no daily candles.")
            lists[name] = keep
    return WL(lists, active), warnings


def save(path, wl):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"active": wl.active, "lists": wl.lists}, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def add_symbols(w, text, valid):
    res = {"added": [], "present": [], "unknown": [], "full": False}
    cur = w.lists[w.active]
    for s in [x.strip().upper() for x in re.split(r"[,\s;]+", text or "") if x.strip()]:
        if s in cur:
            res["present"].append(s)
        elif s not in valid:
            res["unknown"].append(s)
        elif len(cur) >= MAX_SYMBOLS:
            res["full"] = True
        else:
            cur.append(s)
            res["added"].append(s)
    return res


def remove_symbols(w, symbols):
    cur = w.lists[w.active]
    gone = [s for s in symbols if s in cur]
    w.lists[w.active] = [s for s in cur if s not in gone]
    return gone


def create_list(w, name):
    name = (name or "").strip()
    if not name:
        return False, "Give the list a name."
    if name.lower() in {k.lower() for k in w.lists}:
        return False, f"A list called {name} already exists."
    w.lists[name] = []
    if os.environ.get("STUB_CREATE_KEEPS_ACTIVE") != "1":
        w.active = name
    return True, f"Created {name}."


def delete_list(w, name):
    if len(w.lists) <= 1:
        return False, "The last list can not be deleted."
    if name == DEFAULT_NAME and os.environ.get("STUB_DEFAULT_PROTECTED") == "1":
        return False, "The default list can not be deleted."
    w.lists.pop(name, None)
    w.active = next(iter(w.lists))
    return True, f"Deleted {name}."
'''

ORIGINAL_WATCHLIST = r'''"""The Watchlist page: a compact table on the left, the selected instrument's chart and numbers on the right."""
from __future__ import annotations
import math
import pandas as pd
import streamlit as st
from workspace import charts, nav, tables, ui, watchlist_store as store
def _stretch(fn):
    return ui.stretch(fn)
def _msg(res: dict) -> str:
    parts = []
    if res["added"]:
        parts.append("Added " + ", ".join(res["added"]))
    if res["present"]:
        parts.append("already in the list: " + ", ".join(res["present"]))
    if res["unknown"]:
        parts.append("not found (no daily candles): " + ", ".join(res["unknown"]))
    if res["full"]:
        parts.append(f"the list is full ({store.MAX_SYMBOLS} symbols)")
    return "; ".join(parts) or "Nothing to add."
def _render_editor(path, valid, wl, symbols):
    """The Edit popover. Every action is a callback that reloads the file, changes it and saves it."""
    def _load():
        w, _ = store.load(path, valid)
        w.active = st.session_state.get("wl_list", w.active) if st.session_state.get("wl_list") in w.lists else w.active
        return w
    def _add():
        w = _load()
        res = store.add_symbols(w, st.session_state.get("wl_add", ""), valid)
        store.save(path, w)
        st.session_state["wl_add"] = ""
        st.session_state["wl_toast"] = _msg(res)
    def _remove():
        w = _load()
        gone = store.remove_symbols(w, st.session_state.get("wl_remove", []))
        store.save(path, w)
        st.session_state["wl_remove"] = []
        st.session_state["wl_toast"] = ("Removed " + ", ".join(gone)) if gone else "Nothing selected."
    def _create():
        w = _load()
        ok, text = store.create_list(w, st.session_state.get("wl_new", ""))
        if ok:
            store.save(path, w)
            st.session_state["wl_list"] = w.active
            st.session_state["wl_new"] = ""
        st.session_state["wl_toast"] = text
    def _delete():
        w = _load()
        ok, text = store.delete_list(w, w.active)
        if ok:
            store.save(path, w)
            st.session_state["wl_list"] = w.active
        st.session_state["wl_toast"] = text
    with st.popover("Edit list"):
        st.text_input("Add symbols", key="wl_add", placeholder="RELIANCE, TCS, SBIN")
        st.button("Add", key="wl_add_btn", on_click=_add)
        st.multiselect("Remove symbols", options=symbols, key="wl_remove")
        st.button("Remove selected", key="wl_remove_btn", on_click=_remove)
        st.divider()
        st.text_input("New list", key="wl_new", placeholder="Banks")
        c1, c2 = st.columns(2)
        c1.button("Create list", key="wl_create_btn", on_click=_create)
        c2.button("Delete this list", key="wl_delete_btn", on_click=_delete, disabled=len(wl.lists) <= 1)
def symbol_from_selection(selection, order):
    """The symbol of the clicked table row, or None. `selection` is Streamlit's dataframe state (rows are positions in the table as given)."""
    try:
        rows = list(selection["selection"]["rows"]) if selection else []
    except (KeyError, TypeError):
        return None
    if rows and isinstance(rows[0], int) and 0 <= rows[0] < len(order):
        return order[rows[0]]
    return None
def _on_table_select():
    sym = symbol_from_selection(st.session_state.get("wl_table"), st.session_state.get("wl_order", []))
    if sym:
        st.session_state["wl_symbol"] = sym
def _price_header(r):
    chg = r.get("chg_1d")
    close = r.get("close")
    name = tables.display_name(r["symbol"], r.get("name"))
    st.metric(label=f"{r['symbol']} · {name}", value="–" if not (isinstance(close, (int, float)) and math.isfinite(close)) else f"{close:,.2f}",
              delta=None if not (isinstance(chg, (int, float)) and math.isfinite(chg)) else f"{chg * 100:+.2f}%")
    st.caption(f"Close of {str(r['px_date'])[:10]}")
def _chart_tab(view, r):
    h = ui.history_for(r["stock_code"], view)
    if h.empty:
        st.info("No chart history is stored for this instrument.")
        return
    c1, c2 = st.columns([1, 1.6])
    with c1:
        win = st.segmented_control("Window", list(charts.WINDOWS), default="6M", key="wl_window") or "6M"
    with c2:
        pan = st.pills("Panels", charts.PANELS, selection_mode="multi", default=["Volume", "RSI"], key="wl_panels") or []
    over = st.pills("Overlays", charts.OVERLAYS, selection_mode="multi", default=["EMA 20", "EMA 50", "EMA 200"], key="wl_overlays") or []
    for name, ch in charts.build_panels(h, win, tuple(over), tuple(pan)):
        st.altair_chart(ch, **_stretch(st.altair_chart))
    st.caption("Prices are split- and bonus-adjusted. Candles: green closed above the open, red below.")
def _indicator_tab(r):
    rows = pd.DataFrame(tables.indicator_rows(r), columns=["Group", "Indicator", "Value", "Reading"])
    st.dataframe(rows, hide_index=True, height=min(38 * len(rows) + 40, 700), **_stretch(st.dataframe))
    for w in tables.data_warnings(r):
        st.caption("⚠ " + w)
    st.caption("States describe what the numbers show today. They are not forecasts, and their thresholds are untested until Step 20.")
def _fno_tab(r):
    if not (r.get("has_futures") or r.get("has_options")):
        st.info("No futures or option data for this instrument." if not r.get("has_fno") else "This instrument has F&O, but nothing is stored for it yet.")
    rows = pd.DataFrame(tables.fno_rows(r), columns=["Section", "Metric", "Value", "Note"])
    st.dataframe(rows, hide_index=True, height=min(38 * len(rows) + 40, 700), **_stretch(st.dataframe))
    for w in tables.data_warnings(r):
        st.caption("⚠ " + w)
def render():
    view = ui.load_snapshot()
    if view.universe is None:
        ui.show_snapshot_problem(view.status)
        return
    u = view.universe
    valid = set(u["symbol"])
    path = ui.watchlist_path()
    wl, warnings = store.load(path, valid)
    if warnings:
        for w in warnings:
            st.warning(w)
        store.save(path, wl)
    names = list(wl.lists)
    if st.session_state.get("wl_list") not in names:
        st.session_state["wl_list"] = wl.active if wl.active in names else names[0]
    wl.active = st.session_state["wl_list"]
    if st.session_state.get("wl_list_saved") != wl.active:
        store.save(path, wl)
        st.session_state["wl_list_saved"] = wl.active
    toast = st.session_state.pop("wl_toast", None)
    if toast:
        st.toast(toast)
    symbols = wl.symbols()
    top = st.columns([2.2, 3.2, 2.0, 1.4])
    with top[0]:
        st.selectbox("List", names, key="wl_list")
    with top[1]:
        table_view = st.segmented_control("View", list(tables.VIEWS), default="Overview", key="wl_view") or "Overview"
    with top[2]:
        layout = st.segmented_control("Layout", ["Split", "Wide", "Table"], default="Split", key="wl_layout") or "Split"
    with top[3]:
        st.write("")
        _render_editor(path, valid, wl, symbols)
    table = tables.build_table(u, symbols, table_view)
    if table.empty:
        st.info("This list is empty. Use **Edit list** to add symbols, for example RELIANCE, TCS, SBIN.")
        return
    order = [s for s in symbols if s in valid]
    st.session_state["wl_order"] = order
    if st.session_state.get("wl_symbol") not in order:
        st.session_state["wl_symbol"] = order[0]
    cfg = {h: st.column_config.NumberColumn(h, format=f) for h, f in tables.column_formats(table_view).items()}
    cfg["Symbol"] = st.column_config.TextColumn("Symbol", width="small")
    height = min(36 * len(table) + 40, 640)
    def _table(container):
        container.dataframe(tables.style_table(table), hide_index=True, height=height, column_config=cfg, on_select=_on_table_select,
                            selection_mode="single-row", key="wl_table", **_stretch(st.dataframe))
    if layout == "Table":
        _table(st)
        st.selectbox("Selected instrument", order, key="wl_symbol")
        detail = st.container()
    else:
        left, detail_col = st.columns([5, 7] if layout == "Split" else [8, 6], gap="medium")
        _table(left)
        with detail_col:
            st.selectbox("Selected instrument", order, key="wl_symbol")
            detail = st.container()
    sym = st.session_state["wl_symbol"]
    row = u[u["symbol"] == sym].iloc[0]
    with detail:
        _price_header(row)
        nav.open_button("stock360", "Open in Stock 360", "wl_open_360", s360_request=sym)
        tabs = st.tabs(["Chart", "Indicators", "F&O"])
        with tabs[0]:
            _chart_tab(view, row)
        with tabs[1]:
            _indicator_tab(row)
        with tabs[2]:
            _fno_tab(row)
'''



def install_modules():
    """Put the stand-ins into sys.modules under their real names (core.settings, core.snapshot, workspace.ui, workspace.nav, workspace.tables, workspace.charts, workspace.watchlist_store), so that
    the page's own imports find them. The packages `core` and `workspace` must be importable (they are, in the project)."""
    import importlib
    importlib.import_module("core")
    importlib.import_module("workspace")
    for modpath, src in SOURCES.items():
        name = modpath[:-3].replace("/", ".")
        mod = types.ModuleType(name)
        mod.__file__ = f"<stand-in {modpath}>"
        sys.modules[name] = mod                                      # registered BEFORE its code runs (a dataclass looks its own module up there)
        exec(compile(src, f"<stand-in {modpath}>", "exec"), mod.__dict__)
        setattr(sys.modules[name.rsplit(".", 1)[0]], name.rsplit(".", 1)[1], mod)


def write_project(root, with_original_watchlist=True):
    """Write the stand-ins (and the original page as workspace/views/watchlist.py) as real files under `root`, with the package __init__ files. Returns root."""
    root = Path(root)
    for modpath, src in SOURCES.items():
        p = root / modpath
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
    for rel in ("core/__init__.py", "workspace/__init__.py", "workspace/views/__init__.py"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")
    if with_original_watchlist:
        (root / "workspace" / "views" / "watchlist.py").write_text(ORIGINAL_WATCHLIST, encoding="utf-8")
    return root
