"""The Watchlist page: a compact table on the left, the selected instrument's chart and numbers on the right."""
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
