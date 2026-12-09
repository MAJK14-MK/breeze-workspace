"""Altair charts for one instrument: candles with overlays, volume, RSI and MACD. Pure functions (no Streamlit), returning Altair charts.

The x axis is ordinal (one slot per trading day) so candles have equal width and weekends leave no gaps. Every panel pins the width of its
y-axis labels (minExtent) so the panels line up when they are stacked one under the other.
"""
from __future__ import annotations

import altair as alt
import numpy as np
import pandas as pd

UP, DOWN = "#0f9d58", "#d93025"
LINE_COLOURS = {"EMA 20": "#1a73e8", "EMA 50": "#f29900", "EMA 200": "#8e24aa"}
WINDOWS = {"3M": 63, "6M": 126, "1Y": 252, "2Y": 504}
OVERLAYS = ["EMA 20", "EMA 50", "EMA 200", "Supertrend", "Bollinger"]
PANELS = ["Volume", "RSI", "MACD"]
EMA_COLUMNS = {"EMA 20": "ema_20", "EMA 50": "ema_50", "EMA 200": "ema_200"}
Y_EXTENT = 56


def window(h: pd.DataFrame, name: str) -> pd.DataFrame:
    """The last N sessions of a history frame (N from WINDOWS; an unknown name means 6M)."""
    return h.tail(WINDOWS.get(name, WINDOWS["6M"])).reset_index(drop=True)


def _prep(h: pd.DataFrame) -> pd.DataFrame:
    d = h.copy()
    d["date"] = pd.to_datetime(d["ts"]).dt.strftime("%Y-%m-%d")
    d["label"] = pd.to_datetime(d["ts"]).dt.strftime("%d %b %y")
    return d


def _x(d: pd.DataFrame, show_labels=True):
    n = len(d)
    step = max(1, n // 7)
    values = d["date"].iloc[::step].tolist()
    ax = alt.Axis(values=values, labelAngle=0, title=None, labels=show_labels, ticks=show_labels, minExtent=0)
    return alt.X("date:O", axis=ax, scale=alt.Scale(domain=d["date"].tolist(), paddingInner=0.2))


def _y_axis(title=None, fmt=None):
    kw = dict(title=title, minExtent=Y_EXTENT, maxExtent=Y_EXTENT, grid=True, gridOpacity=0.25)
    if fmt:
        kw["format"] = fmt
    return alt.Axis(**kw)


def candle_chart(h: pd.DataFrame, overlays=("EMA 20", "EMA 50", "EMA 200"), height: int = 340) -> alt.Chart:
    """Candles (low-high wick, open-close body) with the chosen overlays. h is already cut to the window."""
    d = _prep(h)
    if d.empty:
        return alt.Chart(pd.DataFrame({"x": [0]})).mark_text(text="No price history", size=14).properties(height=height)
    lo, hi = float(np.nanmin(d["low"])), float(np.nanmax(d["high"]))
    for col in ("bb_lower", "bb_upper"):
        if "Bollinger" in overlays and col in d:
            lo, hi = min(lo, float(np.nanmin(d[col]))), max(hi, float(np.nanmax(d[col])))
    pad = (hi - lo) * 0.04 or hi * 0.02
    yscale = alt.Scale(domain=[lo - pad, hi + pad], zero=False, nice=False)
    d["up"] = d["close"] >= d["open"]
    colour = alt.condition("datum.close >= datum.open", alt.value(UP), alt.value(DOWN))
    tip = [alt.Tooltip("label:N", title="Date"), alt.Tooltip("open:Q", format=",.2f"), alt.Tooltip("high:Q", format=",.2f"),
           alt.Tooltip("low:Q", format=",.2f"), alt.Tooltip("close:Q", format=",.2f")]
    base = alt.Chart(d)
    wick = base.mark_rule().encode(x=_x(d, show_labels=True), y=alt.Y("low:Q", scale=yscale, axis=_y_axis()), y2="high:Q", color=colour, tooltip=tip)
    body = base.mark_bar().encode(x=_x(d, show_labels=True), y=alt.Y("open:Q", scale=yscale), y2="close:Q", color=colour, tooltip=tip)
    layers = [wick, body]
    if "Bollinger" in overlays and {"bb_upper", "bb_lower"} <= set(d.columns):
        layers.insert(0, base.mark_area(opacity=0.08, color="#1a73e8").encode(x=_x(d), y=alt.Y("bb_lower:Q", scale=yscale), y2="bb_upper:Q"))
    lines = [(k, c) for k, c in EMA_COLUMNS.items() if k in overlays and c in d.columns and d[c].notna().any()]
    if lines:
        long = d.melt(id_vars=["date"], value_vars=[c for _, c in lines], var_name="col", value_name="value")
        long["series"] = long["col"].map({c: k for k, c in lines})
        layers.append(alt.Chart(long).mark_line(strokeWidth=1.4).encode(
            x=_x(d), y=alt.Y("value:Q", scale=yscale), color=alt.Color("series:N", scale=alt.Scale(domain=[k for k, _ in lines], range=[LINE_COLOURS[k] for k, _ in lines]),
                                                                       legend=alt.Legend(title=None, orient="top-left", direction="horizontal"))))
    if "Supertrend" in overlays and {"supertrend", "st_dir"} <= set(d.columns) and d["supertrend"].notna().any():
        s = d[["date", "supertrend", "st_dir"]].copy()
        s["st_up"] = s["supertrend"].where(s["st_dir"] > 0)
        s["st_dn"] = s["supertrend"].where(s["st_dir"] < 0)
        for col, colr in (("st_up", UP), ("st_dn", DOWN)):
            layers.append(alt.Chart(s).mark_line(strokeWidth=1.2, strokeDash=[4, 3], color=colr).encode(x=_x(d), y=alt.Y(f"{col}:Q", scale=yscale)))
    return alt.layer(*layers).properties(height=height)


def volume_chart(h: pd.DataFrame, height: int = 90):
    """Volume bars coloured by the day's direction, or None when there is no volume (indices)."""
    if "volume" not in h or not (pd.to_numeric(h["volume"], errors="coerce").fillna(0) > 0).any():
        return None
    d = _prep(h)
    d["up"] = d["close"] >= d["open"]
    return alt.Chart(d).mark_bar().encode(
        x=_x(d, show_labels=False), y=alt.Y("volume:Q", axis=_y_axis(fmt="~s")),
        color=alt.condition("datum.close >= datum.open", alt.value(UP), alt.value(DOWN)), opacity=alt.value(0.55),
        tooltip=[alt.Tooltip("label:N", title="Date"), alt.Tooltip("volume:Q", format=",.0f"), alt.Tooltip("rel_volume:Q", format=".1f", title="Relative")] if "rel_volume" in d else
                [alt.Tooltip("label:N", title="Date"), alt.Tooltip("volume:Q", format=",.0f")]).properties(height=height)


def rsi_chart(h: pd.DataFrame, height: int = 100):
    if "rsi_14" not in h or not h["rsi_14"].notna().any():
        return None
    d = _prep(h)
    line = alt.Chart(d).mark_line(color="#1a73e8", strokeWidth=1.4).encode(
        x=_x(d, show_labels=False), y=alt.Y("rsi_14:Q", scale=alt.Scale(domain=[0, 100], nice=False), axis=_y_axis(title="RSI")),
        tooltip=[alt.Tooltip("label:N", title="Date"), alt.Tooltip("rsi_14:Q", format=".1f", title="RSI")])
    rules = alt.Chart(pd.DataFrame({"y": [30, 70]})).mark_rule(strokeDash=[3, 3], opacity=0.6, color="#8a8f98").encode(y="y:Q")
    return (line + rules).properties(height=height)


def macd_chart(h: pd.DataFrame, height: int = 100):
    if "macd_hist" not in h or not h["macd_hist"].notna().any():
        return None
    d = _prep(h)
    bars = alt.Chart(d).mark_bar(opacity=0.5).encode(
        x=_x(d, show_labels=False), y=alt.Y("macd_hist:Q", axis=_y_axis(title="MACD")), color=alt.condition("datum.macd_hist >= 0", alt.value(UP), alt.value(DOWN)),
        tooltip=[alt.Tooltip("label:N", title="Date"), alt.Tooltip("macd_hist:Q", format=".2f", title="Histogram")])
    layers = [bars]
    if {"macd", "macd_signal"} <= set(d.columns):
        long = d.melt(id_vars=["date"], value_vars=["macd", "macd_signal"], var_name="series", value_name="value")
        layers.append(alt.Chart(long).mark_line(strokeWidth=1.2).encode(x=_x(d, show_labels=False), y=alt.Y("value:Q"),
                                                                       color=alt.Color("series:N", scale=alt.Scale(domain=["macd", "macd_signal"], range=["#1a73e8", "#f29900"]), legend=None)))
    return alt.layer(*layers).properties(height=height)


def build_panels(h: pd.DataFrame, window_name: str = "6M", overlays=("EMA 20", "EMA 50", "EMA 200"), panels=("Volume", "RSI")) -> list:
    """The list of charts to stack: price first, then the chosen panels that have data. Each item is (name, chart)."""
    w = window(h, window_name)
    out = [("Price", candle_chart(w, overlays))]
    for name, fn in (("Volume", volume_chart), ("RSI", rsi_chart), ("MACD", macd_chart)):
        if name in panels:
            c = fn(w)
            if c is not None:
                out.append((name, c))
    return out
