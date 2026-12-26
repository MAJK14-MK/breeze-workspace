"""The Screener page: today's short-term setups across the whole universe, with an F&O verdict and a plan for each. Everything shown describes
today's data; the rules are unvalidated until Step 20 measures what happened after each signal.

Step 43 layout: the history notice, rules version and signal-log lines fold into one compact line with expanders; all filters sit on one row;
summary chips and a sort choice sit above the table; the selected setup's detail is a compact card."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import screener as engine
from core import signals as siglog
from workspace import nav, screen_data, screen_tables as T, ui, watchlist_store as store
from workspace import screen_history as H

SORTS = ["A–Z (neutral)", "Evidence", "Risk/reward"]
VERDICT_TONE = {"Supports": "g", "Against": "r", "Neutral": "a"}


def _stretch(fn):
    return ui.stretch(fn)


def _filters() -> dict:
    c = st.columns([1.15, 2.2, 1.7, 1.05, 1.3, 1.2, 1.6], vertical_alignment="bottom")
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
        rr = st.selectbox("R:R to T1", list(T.RR_CHOICES), key="sc_rr")
        f["min_rr"] = T.RR_CHOICES[rr]
    with c[5]:
        f["min_turnover_cr"] = st.number_input("Turnover ₹cr", min_value=0.0, value=0.0, step=10.0, key="sc_turn", help="Minimum average turnover per day, in ₹ crore.")
    with c[6]:
        f["search"] = st.text_input("Search", key="sc_search", placeholder="Symbol or name, e.g. BANK")
    return f


def _on_select():
    sel = T.row_from_selection(st.session_state.get("sc_table"), st.session_state.get("sc_order", []))
    if sel:
        st.session_state["sc_sel"] = sel


def _sort(shown: pd.DataFrame, how: str) -> pd.DataFrame:
    if how == "Evidence" and "evidence" in shown:
        return shown.sort_values(["evidence", "symbol"], ascending=[False, True], kind="stable")
    if how == "Risk/reward" and "rr_t1" in shown:
        return shown.sort_values(["rr_t1", "symbol"], ascending=[False, True], kind="stable")
    return H.neutral_order(shown)


def _summary_chips(shown: pd.DataFrame) -> str:
    n = len(shown)
    longs = int((shown["direction"] == "long").sum()) if "direction" in shown else 0
    chips = [ui.chip(str(n), "", "Setups"), ui.chip(f"{longs}", "g", "▲ Long"), ui.chip(f"{n - longs}", "r", "▼ Short")]
    if "fo_verdict" in shown:
        for v in ("Supports", "Neutral", "Against"):
            k = int((shown["fo_verdict"] == v).sum())
            if k:
                chips.append(ui.chip(str(k), VERDICT_TONE[v], f"F&O {v.lower()}"))
    return "<div class='bzw-row'>" + "".join(chips) + "</div>"


def _detail(row, valid, wl_path):
    long_ = row["direction"] == "long"
    tone = VERDICT_TONE.get(row["fo_verdict"], "")
    fo = row["fo_verdict"] + ("" if pd.isna(row["fo_score"]) else f" ({row['fo_score']:+.1f})")
    head = [f"<span style='font-weight:700;font-size:1.05rem'>{ui.esc(row['symbol'])}</span>", ui.chip(row["setup_label"], "b"),
            ui.chip("▲ LONG" if long_ else "▼ SHORT", "g" if long_ else "r"), ui.chip(f"{row['tech_aligned']:+.1f}", ui.tone_of(row["tech_aligned"]), "Tech"),
            ui.chip(fo, tone, "F&O"), ui.chip(f"{row['evidence']:+.1f}", ui.tone_of(row["evidence"]), "Evidence")]
    with st.container(border=True):
        h = st.columns([7, 1.5, 1.5], vertical_alignment="center")
        with h[0]:
            st.markdown("<div class='bzw-row'>" + "".join(head) + "</div>", unsafe_allow_html=True)
        with h[1]:
            nav.open_button("stock360", "Open in Stock 360", "sc_open_360", s360_request=row["symbol"])
        with h[2]:
            if st.button("Add to watchlist", key="sc_add_wl", icon=":material/add:"):
                wl, _ = store.load(wl_path, valid)
                res = store.add_symbols(wl, row["symbol"], valid)
                store.save(wl_path, wl)
                st.toast(f"Added {row['symbol']} to '{wl.active}'." if res["added"] else f"{row['symbol']} is already in '{wl.active}'.")
        cols = st.columns([5, 4, 4])
        with cols[0]:
            st.markdown("<div class='bzw-h'>Why it matched</div><ul class='bzw-list'>" + "".join(f"<li>{ui.esc(x)}</li>" for x in T.why_lines(row)) + "</ul>",
                        unsafe_allow_html=True)
        with cols[1]:
            kv = [("Entry zone", T._fmt_range(row["entry_low"], row["entry_high"])), ("Stop", f"{row['stop']:,.2f}  ({row['risk_pct'] * 100:.1f}%)"),
                  ("Target 1", f"{row['t1']:,.2f}  ({row['t1_source']})"), ("Target 2", f"{row['t2']:,.2f}  ({row['t2_source']})"),
                  ("R:R to T1", f"{row['rr_t1']:.2f}  ({row['room']})")]
            st.markdown("<div class='bzw-h'>Plan</div><div class='bzw-kv'>" + "".join(f"<span class='k'>{ui.esc(k)}</span><span>{ui.esc(v)}</span>" for k, v in kv)
                        + "</div>", unsafe_allow_html=True)
        with cols[2]:
            flags = T.flag_lines(row)
            body = "".join(f"<li>⚠ {ui.esc(fl)}</li>" for fl in flags) if flags else "<li class='bzw-note'>No flags.</li>"
            st.markdown(f"<div class='bzw-h'>Data and flags</div><ul class='bzw-list'>{body}</ul>"
                        f"<div class='bzw-note'>Futures as of {ui.esc(row['fut_asof'] or 'not used')} · options as of {ui.esc(row['opt_asof'] or 'not used')}</div>",
                        unsafe_allow_html=True)
        if row["direction"] == "short":
            st.caption("A short can only be taken through futures or options, or as an intraday cash trade: delivery shares cannot be sold short.")


def render():
    view = ui.load_snapshot()
    if view.universe is None:
        ui.show_snapshot_problem(view.status)
        return
    folder, built = str(ui.snapshot_dir()), view.meta["built_at"]
    allsig = screen_data.signals(folder, built)
    hist = H.load(ui.data_dir() / "backtests", engine.RULES_VERSION)

    cov = siglog.coverage(ui.data_dir() / "signals")
    log = (f"signal log {len(cov)} day(s), newest {cov.iloc[-1]['signal_date']} ({int(cov.iloc[-1]['signals'])} signals)" if len(cov)
           else "signal log empty (written by build_snapshot.py)")
    st.markdown(f"<div class='bzw-note'>⚠ Rules version {engine.RULES_VERSION} · unvalidated: a setup describes today's data, not what will happen · "
                f"{ui.esc(log)} · open <b>Read this first</b> for the measured history.</div>", unsafe_allow_html=True)
    e1, e2 = st.columns(2)
    with e1:
        with st.expander("Read this first: how the setups did in the history"):
            H.render_banner(hist)
    with e2:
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
    t = st.columns([1.3, 1.5, 4.2, 2.0], vertical_alignment="center")
    with t[0]:
        f["fno_only"] = st.toggle("F&O stocks only", value=True, key="sc_fno")
    with t[1]:
        f["best_only"] = st.toggle("One row per stock", value=True, key="sc_best", help="Keeps the most important setup of each stock: breakout, then pullback, then leader, then squeeze.")
    shown = T.apply_filters(allsig, f)
    with t[3]:
        how = st.selectbox("Sort", SORTS, key="sc_sort", label_visibility="collapsed",
                           help="A–Z is the neutral order. Evidence counts agreeing indicators; it is not a measured edge.")
    shown = _sort(shown, how)
    with t[2]:
        st.markdown(_summary_chips(shown), unsafe_allow_html=True)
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
    st.dataframe(T.style_display(table), hide_index=True, height=min(35 * len(table) + 40, 520), column_config=cfg, on_select=_on_select,
                 selection_mode="single-row", key="sc_table", **_stretch(st.dataframe))
    sym, setup = st.session_state["sc_sel"]
    row = shown[(shown["symbol"] == sym) & (shown["setup"] == setup)].iloc[0]
    _detail(row, set(view.universe["symbol"]), ui.watchlist_path())
