"""The Screener page: today's short-term setups across the whole universe, with an F&O verdict and a plan for each. Everything shown describes
today's data; the rules are unvalidated until Step 20 measures what happened after each signal."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import screener as engine
from core import signals as siglog
from workspace import nav, screen_data, screen_tables as T, ui, watchlist_store as store
from workspace import screen_history as H


def _stretch(fn):
    return ui.stretch(fn)


def _filters() -> dict:
    c = st.columns([1.3, 3.0, 2.4, 1.2, 1.6, 1.6])
    f = {}
    with c[0]:
        f["direction"] = st.segmented_control("Direction", T.DIRECTIONS, default="All", key="sc_dir") or "All"
    with c[1]:
        f["setups"] = st.multiselect("Setup", list(T.SETUP_LABELS.values()), key="sc_setups", placeholder="All setups")
    with c[2]:
        f["verdicts"] = st.multiselect("F&O verdict", T.VERDICTS, key="sc_verdicts", placeholder="Any")
    with c[3]:
        f["min_evidence"] = st.number_input("Min evidence", value=-99.0, step=0.5, key="sc_min_ev", help="Technical votes (aligned with the direction) plus the F&O score. -99 means no limit.")
    with c[4]:
        rr = st.selectbox("Risk/reward to target 1", list(T.RR_CHOICES), key="sc_rr")
        f["min_rr"] = T.RR_CHOICES[rr]
    with c[5]:
        f["min_turnover_cr"] = st.number_input("Min turnover (₹ cr/day)", min_value=0.0, value=0.0, step=10.0, key="sc_turn")
    c2 = st.columns([1.5, 1.5, 3])
    with c2[0]:
        f["fno_only"] = st.toggle("F&O stocks only", value=True, key="sc_fno")
    with c2[1]:
        f["best_only"] = st.toggle("One row per stock", value=True, key="sc_best", help="Keeps the most important setup of each stock: breakout, then pullback, then leader, then squeeze.")
    with c2[2]:
        f["search"] = st.text_input("Symbol or name contains", key="sc_search", label_visibility="visible", placeholder="e.g. BANK")
    return f


def _on_select():
    sel = T.row_from_selection(st.session_state.get("sc_table"), st.session_state.get("sc_order", []))
    if sel:
        st.session_state["sc_sel"] = sel


def _detail(row, valid, wl_path):
    st.markdown(f"#### {row['symbol']} · {row['setup_label']} ({row['direction']})")
    cols = st.columns([5, 4, 4])
    with cols[0]:
        st.markdown("**Why it matched**")
        for line in T.why_lines(row):
            st.markdown("- " + line)
    with cols[1]:
        st.markdown("**Plan**")
        plan = pd.DataFrame([("Entry zone", T._fmt_range(row["entry_low"], row["entry_high"])), ("Stop", f"{row['stop']:,.2f}  ({row['risk_pct'] * 100:.1f}% from the price)"),
                             ("Target 1", f"{row['t1']:,.2f}  ({row['t1_source']})"), ("Target 2", f"{row['t2']:,.2f}  ({row['t2_source']})"),
                             ("Risk/reward to target 1", f"{row['rr_t1']:.2f}  ({row['room']})")], columns=["", "Value"])
        st.dataframe(plan, hide_index=True, **_stretch(st.dataframe))
    with cols[2]:
        st.markdown("**Data and flags**")
        st.caption(f"Technical votes aligned: {row['tech_aligned']:+.1f} · F&O verdict: {row['fo_verdict']}" + ("" if pd.isna(row["fo_score"]) else f" ({row['fo_score']:+.1f})")
                   + f" · evidence {row['evidence']:+.1f}")
        st.caption(f"Futures data as of {row['fut_asof'] or 'not used'} · option data as of {row['opt_asof'] or 'not used'}")
        flags = T.flag_lines(row)
        for fl in flags:
            st.markdown("⚠ " + fl)
        if not flags:
            st.caption("No flags.")
    if row["direction"] == "short":
        st.caption("A short can only be taken through futures or options, or as an intraday cash trade: delivery shares cannot be sold short.")
    b = st.columns([1.6, 1.8, 6])
    with b[0]:
        nav.open_button("stock360", "Open in Stock 360", "sc_open_360", s360_request=row["symbol"])
    with b[1]:
        if st.button("Add to watchlist", key="sc_add_wl"):
            wl, _ = store.load(wl_path, valid)
            res = store.add_symbols(wl, row["symbol"], valid)
            store.save(wl_path, wl)
            st.toast(f"Added {row['symbol']} to '{wl.active}'." if res["added"] else f"{row['symbol']} is already in '{wl.active}'.")


def render():
    view = ui.load_snapshot()
    if view.universe is None:
        ui.show_snapshot_problem(view.status)
        return
    folder, built = str(ui.snapshot_dir()), view.meta["built_at"]
    allsig = screen_data.signals(folder, built)
    hist = H.load(ui.data_dir() / "backtests", engine.RULES_VERSION)
    H.render_banner(hist)
    st.caption(f"Rules version {engine.RULES_VERSION} · unvalidated: a setup says what today's data looks like, not what will happen. Step 20 will measure how each setup did afterwards.")
    cov = siglog.coverage(ui.data_dir() / "signals")
    if len(cov):
        last = cov.iloc[-1]
        st.caption(f"Signal log: {len(cov)} day(s) recorded, newest {last['signal_date']} ({int(last['signals'])} signals). Rows are never changed once written.")
    else:
        st.caption("Signal log: nothing recorded yet. It is written when you run build_snapshot.py.")
    with st.expander("How the setups and the F&O verdict are defined"):
        for k, s in engine.SETUPS.items():
            st.markdown(f"**{'▲' if s.direction > 0 else '▼'} {s.label}**: {s.rule}")
        st.markdown("**F&O verdict** (votes aligned with the direction):")
        for line in engine.VERDICT_RULES:
            st.markdown("- " + line)
        st.caption("Plan: stop 1.5 ATR from the price; entry zone from the close to 0.25 ATR beyond it; target 1 is the nearest price level 1 to 5 ATR away "
                   "(20- or 55-day high/low, 52-week high/low, option wall, 1 s.d. expected move), otherwise 2.5 ATR; target 2 is the next level.")
    if allsig.empty:
        st.info("No setup matches today. That is a normal outcome: the rules are strict, and a blank value never passes a rule.")
        return
    f = _filters()
    shown = T.apply_filters(allsig, f)
    shown = H.neutral_order(shown)
    st.caption(T.summary_text(allsig, shown))
    if shown.empty:
        st.info("No setup passes these filters. Loosen one of them (for example the verdict or the risk/reward).")
        return
    order = list(zip(shown["symbol"], shown["setup"]))
    st.session_state["sc_order"] = order
    if st.session_state.get("sc_sel") not in order:
        st.session_state["sc_sel"] = order[0]
    table = H.with_history(T.build_display(shown), shown, hist)
    cfg = {h: st.column_config.NumberColumn(h, format=fm) for h, fm in T.column_formats().items()}
    st.dataframe(T.style_display(table), hide_index=True, height=min(36 * len(table) + 40, 460), column_config=cfg, on_select=_on_select,
                 selection_mode="single-row", key="sc_table", **_stretch(st.dataframe))
    sym, setup = st.session_state["sc_sel"]
    row = shown[(shown["symbol"] == sym) & (shown["setup"] == setup)].iloc[0]
    st.divider()
    wl_path = ui.watchlist_path()
    _detail(row, set(view.universe["symbol"]), wl_path)
