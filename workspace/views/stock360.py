"""The Stock 360 page: one instrument in full - chart with the plan drawn on it, every indicator, the F&O picture, the technical votes, the F&O verdict,
the trade plan and a position-size calculator. Everything describes today's data; the rules are unvalidated until Step 20.

Step 43 layout: one compact line on top (instrument, direction, price, F&O Move), a verdict bar under it, the chart moved up and made taller with
all chart controls on one toolbar row and a key-technicals grid under it, and a compact assessment/plan column on the right."""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from core import screener as engine
from workspace import charts, nav, plan_chart, screen_data, tables, ui

VOTE_NAMES = {"trend": "Trend", "weekly": "Weekly trend", "momentum": "Momentum", "strength": "Relative strength vs NIFTY", "volume": "Volume confirmation"}
VOTE_SHORT = {"trend": "Trend", "weekly": "Weekly", "momentum": "Momentum", "strength": "RS vs NIFTY", "volume": "Volume"}
VERDICT_TONE = {"Supports": "g", "Against": "r", "Neutral": "a"}
CHART_HEIGHT = 440                                                    # the price chart (was the chart module's default)


def _stretch(fn):
    return ui.stretch(fn)


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def _room_tone(room) -> str:
    t = str(room or "").lower()
    return "g" if t.startswith("good") else "a" if t.startswith("thin") else "r" if t.startswith("poor") else ""


def T_range(lo, hi) -> str:
    return f"{lo:,.2f} – {hi:,.2f}"


# ================================================================ top line and verdict bar
def _quote_html(sym, series) -> str:
    close, chg = _num(series.get("close")), _num(series.get("chg_1d"))
    px = "–" if not math.isfinite(close) else f"{close:,.2f}"
    ch = "" if not math.isfinite(chg) else ui.chip(f"{'▲' if chg >= 0 else '▼'} {chg * 100:+.2f}%", "g" if chg >= 0 else "r")
    fut = str(series.get("fut_date"))[:10] if series.get("has_futures") else "none"
    opt = str(series.get("opt_date"))[:10] if series.get("has_options") else "none"
    return (f"<div class='bzw-quote'><span class='sym'>{ui.esc(sym)}</span><span class='name'>{ui.esc(tables.display_name(sym, series.get('name')))}</span>"
            f"<span class='px'>{px}</span>{ch}<span class='asof'>close {ui.esc(str(series['px_date'])[:10])} · futures {ui.esc(fut)} · options {ui.esc(opt)}</span></div>")


def _verdict_bar(keys, tech, d, why, a) -> str:
    parts = []
    if a is None:
        parts.append(ui.chip("No plan", "", None))
        parts.append(f"<span class='bzw-note'>{ui.esc(why)}. Choose Long or Short to see one.</span>")
    else:
        long_ = a["direction"] == "long"
        parts.append(ui.chip(("▲ LONG" if long_ else "▼ SHORT"), "g" if long_ else "r"))
    for k in keys:
        s = engine.SETUPS[k]
        parts.append(ui.chip(("▲ " if s.direction > 0 else "▼ ") + s.label, "b"))
    parts.append(ui.chip(f"{tech['total']:+.1f}", ui.tone_of(tech["total"]), "Tech"))
    if a is not None:
        v = a["verdict"]
        parts.append(ui.chip(v["verdict"], VERDICT_TONE.get(v["verdict"], ""), "F&O"))
        parts.append(ui.chip(f"{a['evidence']:+.1f}", ui.tone_of(a["evidence"]), "Evidence"))
        p = a["plan"]
        if p is not None:
            parts.append(ui.chip(T_range(p["entry_low"], p["entry_high"]), "", "Entry"))
            parts.append(ui.chip(f"{p['stop']:,.2f} ({p['risk_pct'] * 100:.1f}%)", "r", "Stop"))
            parts.append(ui.chip(f"{p['t1']:,.2f}", "g", "T1"))
            parts.append(ui.chip(f"{p['t2']:,.2f}", "g", "T2"))
            parts.append(ui.chip(f"{p['rr_t1']:.2f} · {p['room']}", _room_tone(p["room"]), "R:R"))
    return "<div class='bzw-bar bzw-row'>" + "".join(parts) + "</div>"


# ================================================================ chart (left)
def _chart_tab(view, code, plan, series):
    h = ui.history_for(code, view)
    if h.empty:
        st.info("No chart history is stored for this instrument.")
        return
    c1, c2, c3, c4 = st.columns([1.15, 1.45, 3.4, 0.95], vertical_alignment="center")
    with c1:
        win = st.segmented_control("Window", list(charts.WINDOWS), default="6M", key="s360_window", label_visibility="collapsed") or "6M"
    with c2:
        pan = st.pills("Panels", charts.PANELS, selection_mode="multi", default=["Volume", "RSI"], key="s360_panels", label_visibility="collapsed") or []
    with c3:
        over = st.pills("Overlays", charts.OVERLAYS, selection_mode="multi", default=["EMA 20", "EMA 50", "EMA 200"], key="s360_overlays",
                        label_visibility="collapsed") or []
    with c4:
        show = st.toggle("Plan", value=True, key="s360_showplan", disabled=plan is None, help="Draw the entry zone, stop and targets on the chart.")
    w = charts.window(h, win)
    ch = plan_chart.price_chart(w, plan if show else None, tuple(over))
    try:
        ch = ch.properties(height=CHART_HEIGHT)
    except Exception:                                                 # noqa: BLE001  a chart type that does not take a height: keep its own
        pass
    st.altair_chart(ch, **_stretch(st.altair_chart))
    for name, pch in charts.build_panels(h, win, (), tuple(pan))[1:]:
        st.altair_chart(pch, **_stretch(st.altair_chart))
    st.markdown("<div class='bzw-note'>Prices are split- and bonus-adjusted. Shaded band: entry zone; dashed lines: stop and the two targets.</div>",
                unsafe_allow_html=True)
    _key_technicals(series)


def _key_technicals(series):
    """Every indicator of the Indicators tab as a compact grid under the chart, so the readings are visible next to the chart."""
    try:
        rows = list(tables.indicator_rows(series))
    except Exception:                                                 # noqa: BLE001
        return
    if not rows:
        return
    cells = []
    for row in rows:
        group, name, value, reading = (list(row) + ["", "", "", ""])[:4]
        cells.append(f"<div class='bzw-cell' title='{ui.esc(group)}'><div class='k'>{ui.esc(name)}</div><div class='v'>{ui.esc(value)}</div>"
                     f"<div class='n'>{ui.esc(reading)}</div></div>")
    st.markdown("<div class='bzw-h'>Key technicals</div><div class='bzw-grid'>" + "".join(cells) + "</div>", unsafe_allow_html=True)


# ================================================================ assessment and plan (right)
def _assessment_panel(keys, tech, d, why, a):
    st.markdown("<div class='bzw-h'>Technical votes</div>", unsafe_allow_html=True)
    votes = [ui.chip(f"{v:+.1f}", ui.tone_of(v), VOTE_SHORT[k]) for k, v in tech.items() if k in VOTE_SHORT]
    votes.append(ui.chip(f"{tech['total']:+.1f} · {engine.bias_of(tech['total'])}", ui.tone_of(tech["total"]), "Score"))
    st.markdown("<div class='bzw-row'>" + "".join(votes) + "</div>", unsafe_allow_html=True)
    setups = ", ".join(f"{'▲' if engine.SETUPS[k].direction > 0 else '▼'} {engine.SETUPS[k].label}" for k in keys) if keys else "none"
    st.markdown(f"<div class='bzw-note' style='margin-top:0.3rem'>Setups today: <b>{ui.esc(setups)}</b>"
                + ("" if a is None else f" · direction shown: <b>{ui.esc(a['direction'])}</b> ({ui.esc(why)})") + "</div>", unsafe_allow_html=True)
    if a is None:
        return
    v = a["verdict"]
    score = "–" if not v["used"] else f"{v['score']:+.1f}"
    ev = f"{a['evidence']:+.1f}"
    st.markdown(f"<div class='bzw-h'>F&amp;O verdict</div><div class='bzw-row'>{ui.chip(v['verdict'], VERDICT_TONE.get(v['verdict'], ''), 'F&O')}"
                f"{ui.chip(score, '', 'score')}{ui.chip(ev, '', 'evidence')}</div>",
                unsafe_allow_html=True)
    items = [f"<li>{val:+.2f} · {ui.esc(text)}</li>" for _, val, text in v["votes"]]
    items += [f"<li class='bzw-note'>{ui.esc(n)}</li>" for n in v["notes"]]
    items += [f"<li>⚠ {ui.esc(fl)}</li>" for fl in a["flags"]]
    if items:
        st.markdown("<ul class='bzw-list'>" + "".join(items) + "</ul>", unsafe_allow_html=True)


def _plan_panel(r, a):
    plan = a["plan"]
    st.markdown("<div class='bzw-h'>Plan</div>", unsafe_allow_html=True)
    if plan is None:
        st.info("No plan: the price or the average true range is missing, or the stop would fall to zero.")
        return
    kv = [("Entry zone", T_range(plan["entry_low"], plan["entry_high"])), ("Stop", f"{plan['stop']:,.2f}  ({plan['risk_pct'] * 100:.1f}% from the price)"),
          ("Target 1", f"{plan['t1']:,.2f}  ({plan['t1_source']})"), ("Target 2", f"{plan['t2']:,.2f}  ({plan['t2_source']})"),
          ("R:R to T1", f"{plan['rr_t1']:.2f}  ({plan['room']})"), ("R:R to T2", f"{plan['rr_t2']:.2f}")]
    st.markdown("<div class='bzw-kv'>" + "".join(f"<span class='k'>{ui.esc(k)}</span><span>{ui.esc(v)}</span>" for k, v in kv) + "</div>",
                unsafe_allow_html=True)
    if plan["direction"] == "short":
        st.caption("A short can only be taken through futures or options, or as an intraday cash trade: delivery shares cannot be sold short.")
    if plan["levels"]:
        with st.expander(f"Levels in the way ({len(plan['levels'])})"):
            lv = pd.DataFrame([(x["name"], x["price"], x["atr_away"], x["pct_away"] * 100) for x in plan["levels"]], columns=["Level", "Price", "ATR away", "% away"])
            st.dataframe(lv, hide_index=True, column_config={"Price": st.column_config.NumberColumn(format="%.2f"), "ATR away": st.column_config.NumberColumn(format="%.1f"),
                                                              "% away": st.column_config.NumberColumn(format="%.1f%%")}, **_stretch(st.dataframe))
    with st.expander("Position size"):
        c = st.columns(2)
        with c[0]:
            capital = st.number_input("Capital (₹)", min_value=0.0, value=1_000_000.0, step=100_000.0, key="s360_capital")
        with c[1]:
            risk = st.number_input("Risk per trade (%)", min_value=0.0, max_value=10.0, value=1.0, step=0.25, key="s360_risk")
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


# ================================================================ the page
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

    top = st.columns([1.5, 1.45, 6.0, 1.25], vertical_alignment="center")
    with top[0]:
        st.selectbox("Instrument", symbols, key="s360_symbol", label_visibility="collapsed")
    with top[1]:
        choice = st.segmented_control("Direction", ["Auto", "Long", "Short"], default="Auto", key="s360_dir", label_visibility="collapsed") or "Auto"
    sym = st.session_state["s360_symbol"]
    series = u[u["symbol"] == sym].iloc[0]
    with top[2]:
        st.markdown(_quote_html(sym, series), unsafe_allow_html=True)
    with top[3]:
        if bool(series.get("has_options")):
            nav.open_button("fno_move", "F&O Move", "s360_open_fno", fm_request=sym)

    lv = screen_data.levels(str(ui.snapshot_dir()), view.meta["built_at"])
    r = engine.prepare(u[u["symbol"] == sym], lv).to_dict("records")[0]
    keys = engine.matched_setups(r)
    tech = engine.technical_votes(r)
    d, why = engine.pick_direction(keys, tech["total"], choice)
    a = engine.analyse(r, d) if d is not None else None
    st.markdown(_verdict_bar(keys, tech, d, why, a), unsafe_allow_html=True)

    left, right = st.columns([8, 4], gap="medium")
    with left:
        tabs = st.tabs(["Chart", "Indicators", "F&O"])
        with tabs[0]:
            _chart_tab(view, series["stock_code"], a["plan"] if a is not None else None, series)
        with tabs[1]:
            rows = pd.DataFrame(tables.indicator_rows(series), columns=["Group", "Indicator", "Value", "Reading"])
            st.dataframe(rows, hide_index=True, height=min(35 * len(rows) + 40, 700), **_stretch(st.dataframe))
        with tabs[2]:
            rows = pd.DataFrame(tables.fno_rows(series), columns=["Section", "Metric", "Value", "Note"])
            st.dataframe(rows, hide_index=True, height=min(35 * len(rows) + 40, 700), **_stretch(st.dataframe))
        for w in tables.data_warnings(series):
            st.caption("⚠ " + w)
    with right:
        with st.container(border=True):
            _assessment_panel(keys, tech, d, why, a)
            if a is not None:
                _plan_panel(r, a)
    st.caption(f"Rules version {engine.RULES_VERSION}: unvalidated. This describes today's data; it is not a forecast or advice.")
