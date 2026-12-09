"""The Evidence page's chart: the average net R of each setup with its 95% range, against the baseline of ordinary days in a trend. Pure Altair, no Streamlit."""
from __future__ import annotations

import altair as alt
import numpy as np
import pandas as pd

GOOD, BAD, GREY, BASE = "#0f9d58", "#d93025", "#8a8f98", "#202124"


def edge_chart(view: pd.DataFrame, height_per_row: int = 34):
    """view is workspace.evidence_tables.history_table (with its hidden columns). One row per setup: a dot at the average net R, a line for its 95% range, and a tick for the baseline."""
    if view is None or len(view) == 0:
        return alt.Chart(pd.DataFrame({"x": [0]})).mark_text(text="No results to draw", size=13, color=GREY).properties(height=80)
    d = view[view["_kind"].isin(["setup", "all"])].copy()
    d = d[np.isfinite(d["_avg"])]
    if d.empty:
        return alt.Chart(pd.DataFrame({"x": [0]})).mark_text(text="No finished trades to draw", size=13, color=GREY).properties(height=80)
    d["Label"] = d["Setup"] + " · " + d["Direction"]
    d["Colour"] = np.where(d["Reading"] == "Better than its baseline", GOOD, np.where(d["Reading"] == "Worse than its baseline", BAD, GREY))
    order = list(d["Label"])
    lo = float(np.nanmin(np.r_[d["_lo"].to_numpy(), d["_base"].to_numpy(), d["_avg"].to_numpy(), 0.0]))
    hi = float(np.nanmax(np.r_[d["_hi"].to_numpy(), d["_base"].to_numpy(), d["_avg"].to_numpy(), 0.0]))
    pad = (hi - lo) * 0.06 or 0.1
    xs = alt.Scale(domain=[lo - pad, hi + pad], nice=False)
    y = alt.Y("Label:N", sort=order, axis=alt.Axis(title=None, minExtent=170))
    rng = alt.Chart(d).mark_rule(strokeWidth=2).encode(y=y, x=alt.X("_lo:Q", scale=xs, axis=alt.Axis(title="Average result per trade in R, after costs")), x2="_hi:Q", color=alt.Color("Colour:N", scale=None))
    dot = alt.Chart(d).mark_point(filled=True, size=70, opacity=1).encode(y=y, x=alt.X("_avg:Q", scale=xs), color=alt.Color("Colour:N", scale=None),
                                                                          tooltip=[alt.Tooltip("Label:N"), alt.Tooltip("_avg:Q", format="+.2f", title="Average R"), alt.Tooltip("Finished trades:Q"), alt.Tooltip("Reading:N")])
    tick = alt.Chart(d[np.isfinite(d["_base"])]).mark_tick(color=BASE, thickness=2, height=18).encode(y=y, x=alt.X("_base:Q", scale=xs), tooltip=[alt.Tooltip("Label:N"), alt.Tooltip("_base:Q", format="+.2f", title="Baseline R")])
    zero = alt.Chart(pd.DataFrame({"x": [0.0]})).mark_rule(color=GREY, strokeDash=[3, 3]).encode(x=alt.X("x:Q", scale=xs))
    return alt.layer(zero, rng, dot, tick).properties(height=max(120, height_per_row * len(d) + 50))
