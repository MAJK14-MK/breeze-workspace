"""The price chart for Stock 360: candles, the chosen overlays and, when there is a plan, the entry zone, stop and targets drawn on it.

Self-contained on purpose: it only reads a few constants from workspace.charts (the up and down colours and the width of the y-axis labels) so
that it lines up with the volume, RSI and MACD panels stacked under it. The y range is widened to include the stop and the targets, otherwise a
level outside the candles would be invisible.
"""
from __future__ import annotations

import altair as alt
import numpy as np
import pandas as pd

from workspace import charts

UP, DOWN = getattr(charts, "UP", "#0f9d58"), getattr(charts, "DOWN", "#d93025")
Y_EXTENT = getattr(charts, "Y_EXTENT", 56)
EMA_COLUMNS = {"EMA 20": "ema_20", "EMA 50": "ema_50", "EMA 200": "ema_200"}
EMA_COLOURS = {"EMA 20": "#1a73e8", "EMA 50": "#f29900", "EMA 200": "#8e24aa"}
STOP_COLOUR, T1_COLOUR, T2_COLOUR, ZONE_COLOUR = "#d93025", "#0f9d58", "#5bb98b", "#1a73e8"


def plan_lines(plan) -> list:
    """(label, price, colour) for every line of the plan, nearest the price first. Empty when there is no plan."""
    if not plan:
        return []
    return [("Stop", plan["stop"], STOP_COLOUR), ("Target 1", plan["t1"], T1_COLOUR), ("Target 2", plan["t2"], T2_COLOUR)]


def y_domain(h: pd.DataFrame, plan, overlays) -> tuple:
    """The price range to show: all candles, the Bollinger band when it is on, and every plan line, with 4% padding."""
    lo, hi = float(np.nanmin(h["low"])), float(np.nanmax(h["high"]))
    if "Bollinger" in overlays and {"bb_lower", "bb_upper"} <= set(h.columns) and h["bb_lower"].notna().any():
        lo, hi = min(lo, float(np.nanmin(h["bb_lower"]))), max(hi, float(np.nanmax(h["bb_upper"])))
    for _, price, _ in plan_lines(plan):
        lo, hi = min(lo, price), max(hi, price)
    if plan:
        lo, hi = min(lo, plan["entry_low"]), max(hi, plan["entry_high"])
    pad = (hi - lo) * 0.04 or hi * 0.02
    return lo - pad * 2, hi + pad * 2          # room for the labels above and below the outermost lines


def price_chart(h: pd.DataFrame, plan=None, overlays=("EMA 20", "EMA 50", "EMA 200"), height: int = 360):
    """h is already cut to the window. Returns an Altair chart."""
    if h is None or len(h) == 0:
        return alt.Chart(pd.DataFrame({"x": [0]})).mark_text(text="No price history", size=14).properties(height=height)
    d = h.copy()
    d["date"] = pd.to_datetime(d["ts"]).dt.strftime("%Y-%m-%d")
    d["label"] = pd.to_datetime(d["ts"]).dt.strftime("%d %b %y")
    lo, hi = y_domain(d, plan, overlays)
    yscale = alt.Scale(domain=[lo, hi], zero=False, nice=False)
    step = max(1, len(d) // 7)
    xenc = alt.X("date:O", axis=alt.Axis(values=d["date"].iloc[::step].tolist(), labelAngle=0, title=None), scale=alt.Scale(domain=d["date"].tolist(), paddingInner=0.2))
    yaxis = alt.Axis(title=None, minExtent=Y_EXTENT, maxExtent=Y_EXTENT, grid=True, gridOpacity=0.25)
    colour = alt.condition("datum.close >= datum.open", alt.value(UP), alt.value(DOWN))
    tip = [alt.Tooltip("label:N", title="Date"), alt.Tooltip("open:Q", format=",.2f"), alt.Tooltip("high:Q", format=",.2f"), alt.Tooltip("low:Q", format=",.2f"), alt.Tooltip("close:Q", format=",.2f")]
    base = alt.Chart(d)
    layers = []
    if plan:                                                    # the entry zone is a band across the whole chart, drawn first so it sits behind the candles
        zone = pd.DataFrame({"lo": [plan["entry_low"]], "hi": [plan["entry_high"]]})
        layers.append(alt.Chart(zone).mark_rect(color=ZONE_COLOUR, opacity=0.14).encode(y=alt.Y("lo:Q", scale=yscale, axis=yaxis), y2="hi:Q"))
    if "Bollinger" in overlays and {"bb_upper", "bb_lower"} <= set(d.columns):
        layers.append(base.mark_area(opacity=0.08, color="#1a73e8").encode(x=xenc, y=alt.Y("bb_lower:Q", scale=yscale), y2="bb_upper:Q"))
    layers.append(base.mark_rule().encode(x=xenc, y=alt.Y("low:Q", scale=yscale, axis=yaxis), y2="high:Q", color=colour, tooltip=tip))
    layers.append(base.mark_bar().encode(x=xenc, y=alt.Y("open:Q", scale=yscale), y2="close:Q", color=colour, tooltip=tip))
    lines = [(k, c) for k, c in EMA_COLUMNS.items() if k in overlays and c in d.columns and d[c].notna().any()]
    if lines:
        long = d.melt(id_vars=["date"], value_vars=[c for _, c in lines], var_name="col", value_name="value")
        long["series"] = long["col"].map({c: k for k, c in lines})
        layers.append(alt.Chart(long).mark_line(strokeWidth=1.3).encode(
            x=xenc, y=alt.Y("value:Q", scale=yscale),
            color=alt.Color("series:N", scale=alt.Scale(domain=[k for k, _ in lines], range=[EMA_COLOURS[k] for k, _ in lines]), legend=alt.Legend(title=None, orient="top-left", direction="horizontal"))))
    if "Supertrend" in overlays and {"supertrend", "st_dir"} <= set(d.columns) and d["supertrend"].notna().any():
        s = d[["date", "supertrend", "st_dir"]].copy()
        s["st_up"], s["st_dn"] = s["supertrend"].where(s["st_dir"] > 0), s["supertrend"].where(s["st_dir"] < 0)
        for col, colr in (("st_up", UP), ("st_dn", DOWN)):
            layers.append(alt.Chart(s).mark_line(strokeWidth=1.1, strokeDash=[4, 3], color=colr).encode(x=xenc, y=alt.Y(f"{col}:Q", scale=yscale)))
    pl = plan_lines(plan)
    if pl:
        rules = pd.DataFrame({"label": [f"{n} {p:,.2f}" for n, p, _ in pl], "price": [p for _, p, _ in pl], "colour": [c for _, _, c in pl], "last": d["date"].iloc[-1]})
        layers.append(alt.Chart(rules).mark_rule(strokeWidth=1.4, strokeDash=[6, 4]).encode(y=alt.Y("price:Q", scale=yscale), color=alt.Color("colour:N", scale=None)))
        layers.append(alt.Chart(rules).mark_text(align="right", baseline="bottom", dy=-3, fontSize=11, fontWeight="bold").encode(
            x=alt.X("last:O", scale=alt.Scale(domain=d["date"].tolist())), y=alt.Y("price:Q", scale=yscale), text="label:N", color=alt.Color("colour:N", scale=None)))
    return alt.layer(*layers).properties(height=height)
