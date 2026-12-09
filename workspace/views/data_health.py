"""The Data Health page: what is stored, how fresh it is, and the commands to run next."""
from __future__ import annotations

from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

from core import health, snapshot
from workspace import ui

BADGE = {"ok": ("OK", "green"), "warn": ("Check", "orange"), "fail": ("Act now", "red"), "info": ("Info", "gray")}


def collect(now: datetime):
    """(raw facts, where they came from, a note). Tries the database live; falls back to the facts saved at the last snapshot build."""
    saved = health.load_health(ui.snapshot_dir())
    path = ui.db_path()
    if not path.exists():
        return saved, "saved", f"The database file was not found at {path}. Showing the figures saved at the last snapshot build." if saved else f"The database file was not found at {path}."
    try:
        import duckdb
        con = duckdb.connect(str(path), read_only=True)
    except Exception as e:                                   # noqa: BLE001
        busy = "lock" in str(e).lower() or "busy" in str(e).lower() or "conflicting" in str(e).lower()
        why = "Another script is using the database (a collector, probably)" if busy else f"The database could not be opened ({type(e).__name__})"
        return saved, "saved", why + (". Showing the figures saved at the last snapshot build." if saved else ". Try again in a minute.")
    try:
        return health.collect_health(con, now, path), "live", ""
    finally:
        con.close()


def _calls_chart(raw):
    c = raw.get("calls")
    if not isinstance(c, dict) or not c.get("days"):
        return None
    d = pd.DataFrame(c["days"]).sort_values("day")
    bars = alt.Chart(d).mark_bar(color="#1a73e8", opacity=0.8).encode(x=alt.X("day:O", title=None, axis=alt.Axis(labelAngle=-45)), y=alt.Y("calls:Q", title="Breeze calls"),
                                                                     tooltip=["day", "calls"])
    cap = alt.Chart(pd.DataFrame({"y": [health.API_CAP]})).mark_rule(color="#d93025", strokeDash=[4, 3]).encode(y="y:Q")
    return (bars + cap).properties(height=180)


def _chain_chart(raw):
    c = raw.get("chains")
    if not isinstance(c, dict) or not c.get("days"):
        return None
    d = pd.DataFrame(c["days"])
    d = d[d["label"] == "eod"]
    if d.empty:
        return None
    return alt.Chart(d).mark_bar(color="#0f9d58", opacity=0.8).encode(x=alt.X("date:O", title=None, axis=alt.Axis(labelAngle=-45)), y=alt.Y("chains:Q", title="Chains stored"),
                                                                     tooltip=["date", "chains", "underlyings", "rows"]).properties(height=180)


def render():
    now = ui.now()
    raw, source, note = collect(now)
    if raw is None:
        st.error(note or "No database and no saved figures were found.")
        st.markdown("Build the snapshot once; it also saves the data-health figures:")
        st.code("python scripts/build_snapshot.py", language="powershell")
        return
    snap = snapshot.snapshot_status(ui.snapshot_dir(), ui.db_path(), now)
    report = health.evaluate_health(raw, now, snap)
    label, colour = BADGE[report["overall"]]
    head = st.columns([5, 2, 1.2])
    with head[0]:
        st.subheader("Data health")
        st.caption(f"Expected newest session: {report['expected_session']} (weekday rule; market holidays are not known). "
                   f"Figures {'read from the database just now' if source == 'live' else 'saved at ' + str(raw.get('generated_at'))}.")
    with head[1]:
        st.badge(f"Overall: {label}", color=colour)
    with head[2]:
        st.button("Refresh", key="hh_refresh")
    if note:
        st.warning(note)

    cols = st.columns(4)
    for i, c in enumerate(report["checks"]):
        text, colr = BADGE[c["status"]]
        with cols[i % 4].container(border=True):
            st.markdown(f"**{c['title']}**")
            st.badge(text, color=colr)
            st.write(c["headline"])
            if c["details"]:
                st.caption(c["details"][0])

    st.markdown("#### What to do next")
    if report["actions"]:
        for a in report["actions"]:
            st.markdown(f"{'🔴' if a['level'] == 'fail' else '🟠' if a['level'] == 'warn' else '⚪'} **{a['because']}**")
            st.code(a["command"], language="powershell")
        st.caption("Run them in this order, one at a time, with no other script using the database.")
    else:
        st.success("Nothing to do. Everything stored is up to date.")

    st.markdown("#### Details")
    for c in report["checks"]:
        text, _ = BADGE[c["status"]]
        with st.expander(f"{c['title']} — {c['headline']}", expanded=c["status"] in ("fail",)):
            for line in c["details"]:
                st.markdown("- " + line)
            for a in c["actions"]:
                st.code(a, language="powershell")

    left, right = st.columns(2)
    with left:
        st.markdown("##### Breeze calls per day")
        ch = _calls_chart(raw)
        st.altair_chart(ch, **ui.stretch(st.altair_chart)) if ch is not None else st.caption("No call counts stored yet.")
    with right:
        st.markdown("##### Option chains stored per day")
        ch = _chain_chart(raw)
        st.altair_chart(ch, **ui.stretch(st.altair_chart)) if ch is not None else st.caption("No option-chain snapshots stored yet.")
    runs = (raw.get("runs") or {}).get("recent") if isinstance(raw.get("runs"), dict) else None
    if runs:
        st.markdown("##### Recent collection runs")
        st.dataframe(pd.DataFrame(runs)[["started_at", "job", "status", "rows", "calls", "message"]].head(15), hide_index=True, **ui.stretch(st.dataframe))
