"""The Stock 360 page: one instrument in full - chart with the plan drawn on it, every indicator, the F&O picture, the technical votes, the F&O verdict,
the trade plan and a position-size calculator. Everything describes today's data; the rules are unvalidated until Step 20."""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from core import screener as engine
from workspace import charts, nav, plan_chart, screen_data, tables, ui

VOTE_NAMES = {"trend": "Trend", "weekly": "Weekly trend", "momentum": "Momentum", "strength": "Relative strength vs NIFTY", "volume": "Volume confirmation"}
TONE_OK, TONE_BAD = "green", "red"


def _stretch(fn):
    return ui.stretch(fn)


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def _chart_tab(view, code, plan):
    h = ui.history_for(code, view)
    if h.empty:
        st.info("No chart history is stored for this instrument.")
        return
    c1, c2, c3 = st.columns([1.1, 1.6, 1.0])
    with c1:
        win = st.segmented_control("Window", list(charts.WINDOWS), default="6M", key="s360_window") or "6M"
    with c2:
        pan = st.pills("Panels", charts.PANELS, selection_mode="multi", default=["Volume", "RSI"], key="s360_panels") or []
    with c3:
        show = st.toggle("Show plan", value=True, key="s360_showplan", disabled=plan is None)
    over = st.pills("Overlays", charts.OVERLAYS, selection_mode="multi", default=["EMA 20", "EMA 50", "EMA 200"], key="s360_overlays") or []
    w = charts.window(h, win)
    st.altair_chart(plan_chart.price_chart(w, plan if show else None, tuple(over)), **_stretch(st.altair_chart))
    for name, ch in charts.build_panels(h, win, (), tuple(pan))[1:]:
        st.altair_chart(ch, **_stretch(st.altair_chart))
    st.caption("Prices are split- and bonus-adjusted. The shaded band is the entry zone; dashed lines are the stop and the two targets.")


def _votes_table(tech):
    rows = [(VOTE_NAMES[k], f"{v:+.1f}") for k, v in tech.items() if k in VOTE_NAMES]
    rows.append(("Technical score (long is positive)", f"{tech['total']:+.1f}"))
    st.dataframe(pd.DataFrame(rows, columns=["Vote", "Value"]), hide_index=True, **_stretch(st.dataframe))


def _assessment(r, row_series, choice):
    keys = engine.matched_setups(r)
    tech = engine.technical_votes(r)
    d, why = engine.pick_direction(keys, tech["total"], choice)
    st.markdown("##### Assessment")
    bias = engine.bias_of(tech["total"])
    st.markdown(f"**Technical bias:** {bias} (score {tech['total']:+.1f})")
    _votes_table(tech)
    if keys:
        st.markdown("**Setups today:** " + ", ".join(f"{'▲' if engine.SETUPS[k].direction > 0 else '▼'} {engine.SETUPS[k].label}" for k in keys))
    else:
        st.markdown("**Setups today:** none")
    if d is None:
        st.info(f"No plan yet: {why}. Choose Long or Short above to see one.")
        return None, None
    a = engine.analyse(r, d)
    st.markdown(f"**Direction shown:** {a['direction']} ({why})")
    v = a["verdict"]
    colour = {"Supports": "green", "Against": "red", "Neutral": "orange"}.get(v["verdict"], "gray")
    c = st.columns([1.2, 3])
    with c[0]:
        st.badge(f"F&O: {v['verdict']}", color=colour)
    with c[1]:
        st.caption("score " + ("–" if not v["used"] else f"{v['score']:+.1f}") + f" · evidence {a['evidence']:+.1f}")
    for _, val, text in v["votes"]:
        st.markdown(f"- {val:+.2f} · {text}")
    for n in v["notes"]:
        st.caption("• " + n)
    for fl in a["flags"]:
        st.markdown("⚠ " + fl)
    return d, a


def _plan_panel(r, a):
    plan = a["plan"]
    st.markdown("##### Plan")
    if plan is None:
        st.info("No plan: the price or the average true range is missing, or the stop would fall to zero.")
        return
    rows = [("Entry zone", T_range(plan["entry_low"], plan["entry_high"])), ("Stop", f"{plan['stop']:,.2f}  ({plan['risk_pct'] * 100:.1f}% from the price)"),
            ("Target 1", f"{plan['t1']:,.2f}  ({plan['t1_source']})"), ("Target 2", f"{plan['t2']:,.2f}  ({plan['t2_source']})"),
            ("Risk/reward to target 1", f"{plan['rr_t1']:.2f}  ({plan['room']})"), ("Risk/reward to target 2", f"{plan['rr_t2']:.2f}")]
    st.dataframe(pd.DataFrame(rows, columns=["", "Value"]), hide_index=True, **_stretch(st.dataframe))
    if plan["levels"]:
        lv = pd.DataFrame([(x["name"], x["price"], x["atr_away"], x["pct_away"] * 100) for x in plan["levels"]], columns=["Level in the way", "Price", "ATR away", "% away"])
        st.dataframe(lv, hide_index=True, column_config={"Price": st.column_config.NumberColumn(format="%.2f"), "ATR away": st.column_config.NumberColumn(format="%.1f"),
                                                          "% away": st.column_config.NumberColumn(format="%.1f%%")}, **_stretch(st.dataframe))
    if plan["direction"] == "short":
        st.caption("A short can only be taken through futures or options, or as an intraday cash trade: delivery shares cannot be sold short.")
    st.markdown("##### Position size")
    c = st.columns(2)
    with c[0]:
        capital = st.number_input("Capital (₹)", min_value=0.0, value=1_000_000.0, step=100_000.0, key="s360_capital")
    with c[1]:
        risk = st.number_input("Risk per trade (% of capital)", min_value=0.0, max_value=10.0, value=1.0, step=0.25, key="s360_risk")
    sz = engine.size_position(capital, risk, plan["entry_ref"], plan["stop"], r.get("lot_size"))
    if not sz["ok"]:
        st.warning(sz["reason"])
        return
    m = st.columns(3)
    m[0].metric("Risk budget", f"₹{sz['risk_budget']:,.0f}")
    m[1].metric("Shares", f"{sz['qty']:,}", help="Rounded down. Entry used: the last close.")
    m[2].metric("Position value", f"₹{sz['value']:,.0f}", f"{sz['value_pct']:.0f}% of capital", delta_color="off")
    if sz["lots"] is not None:
        st.caption(f"Futures: {sz['lots']} lot(s) of {int(_num(r.get('lot_size')))} = {sz['lot_qty']:,} shares.")
    for n in sz["notes"]:
        st.caption("• " + n)
    st.caption("Arithmetic on the plan's stop. It is not advice, and it ignores charges, slippage and gaps through the stop.")


def T_range(lo, hi) -> str:
    return f"{lo:,.2f} – {hi:,.2f}"


def render():
    view = ui.load_snapshot()
    if view.universe is None:
        ui.show_snapshot_problem(view.status)
        return
    u = view.universe
    symbols = sorted(u["symbol"])
    req = st.session_state.pop("s360_request", None)
    if req in symbols:
        st.session_state["s360_symbol"] = req
    if st.session_state.get("s360_symbol") not in symbols:
        st.session_state["s360_symbol"] = st.session_state.get("wl_symbol") if st.session_state.get("wl_symbol") in symbols else symbols[0]
    top = st.columns([2.2, 2.0, 5])
    with top[0]:
        st.selectbox("Instrument", symbols, key="s360_symbol")
    with top[1]:
        choice = st.segmented_control("Direction", ["Auto", "Long", "Short"], default="Auto", key="s360_dir") or "Auto"
    sym = st.session_state["s360_symbol"]
    series = u[u["symbol"] == sym].iloc[0]
    lv = screen_data.levels(str(ui.snapshot_dir()), view.meta["built_at"])
    r = engine.prepare(u[u["symbol"] == sym], lv).to_dict("records")[0]
    chg = _num(series.get("chg_1d"))
    st.metric(label=f"{sym} · {tables.display_name(sym, series.get('name'))}", value="–" if not math.isfinite(_num(series["close"])) else f"{series['close']:,.2f}",
              delta=None if not math.isfinite(chg) else f"{chg * 100:+.2f}%")
    st.caption(f"Close of {str(series['px_date'])[:10]} · futures {str(series.get('fut_date'))[:10] if series.get('has_futures') else 'none'} · options {str(series.get('opt_date'))[:10] if series.get('has_options') else 'none'}")
    if bool(series.get("has_options")):
        nav.open_button("fno_move", "Open F&O Move", "s360_open_fno", fm_request=sym)
    left, right = st.columns([7, 5], gap="medium")
    with right:
        d, a = _assessment(r, series, choice)
        if a is not None:
            _plan_panel(r, a)
    with left:
        tabs = st.tabs(["Chart", "Indicators", "F&O"])
        with tabs[0]:
            _chart_tab(view, series["stock_code"], a["plan"] if a is not None else None)
        with tabs[1]:
            rows = pd.DataFrame(tables.indicator_rows(series), columns=["Group", "Indicator", "Value", "Reading"])
            st.dataframe(rows, hide_index=True, height=min(38 * len(rows) + 40, 700), **_stretch(st.dataframe))
        with tabs[2]:
            rows = pd.DataFrame(tables.fno_rows(series), columns=["Section", "Metric", "Value", "Note"])
            st.dataframe(rows, hide_index=True, height=min(38 * len(rows) + 40, 700), **_stretch(st.dataframe))
        for w in tables.data_warnings(series):
            st.caption("⚠ " + w)
    st.caption(f"Rules version {engine.RULES_VERSION}: unvalidated. This describes today's data; it is not a forecast or advice.")
