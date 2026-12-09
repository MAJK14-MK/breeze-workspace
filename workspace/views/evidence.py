"""The Evidence page: what the screener's setups actually did. Two parts - the live log (every setup shown since 8 Dec, replayed on the candles that came after) and the
history (the price-based setups replayed over five years, next to a baseline). Everything is net of costs and every number carries how few trades it rests on."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from core import backtest, costs, outcomes
from workspace import evidence_charts as ch
from workspace import evidence_data as data
from workspace import evidence_tables as T
from workspace import ui

BUILD_LIVE = "python scripts/build_snapshot.py"
BUILD_HISTORY = "python scripts/run_backtest.py"


def _stretch(fn):
    return ui.stretch(fn)


def _read_snapshot_meta() -> dict | None:
    p = ui.snapshot_dir() / "meta.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_first():
    st.warning("**Read this first**\n\n" + "\n".join(f"- {x}" for x in T.READ_FIRST))


def _live_tab():
    folder = ui.data_dir() / "outcomes"
    stt = outcomes.status(folder, _read_snapshot_meta())
    if stt["state"] in ("missing", "corrupt", "incompatible"):
        st.info(stt["message"] + " It is built with the snapshot, from the signal log and the stored candles.")
        st.code(BUILD_LIVE, language="powershell")
        return
    if stt["state"] == "behind":
        st.warning(stt["message"] + f" Run `{BUILD_LIVE}` to bring them up to date.")
    meta = stt["meta"]
    tab = data.live_outcomes(str(folder), meta["built_at"])
    c = T.live_counts(tab)
    m = st.columns(5)
    m[0].metric("Signals logged", c["signals"], f"over {c['days']} day(s)", delta_color="off")
    m[1].metric("Finished trades", c["finished"])
    m[2].metric("Still running", c["open"])
    m[3].metric("Not entered", c["not_entered"], help="The next session opened above the entry zone, at the stop or at the target, or has no candle yet.")
    m[4].metric("Unusable", c["unusable"], help="No candles for that instrument, a demerger restart, or a bad log row.")
    st.caption(f"Replayed on candles to {meta['asof']} · each trade enters at the next open, leaves at target 1, the stop, or after {meta['max_hold']} sessions · costs and slippage included.")
    if c["finished"] < T.MIN_RESULT:
        st.info(f"Only {c['finished']} finished trade(s) so far. Fewer than {T.MIN_RESULT} says nothing about a setup, and the signals of a few days all come from one market. "
                "Look at this again after a few weeks of logging.")
    card = outcomes.scorecard(tab)
    st.markdown("##### By setup")
    st.dataframe(T.live_scorecard(card), hide_index=True, **_stretch(st.dataframe))
    v = outcomes.scorecard(tab, by=("fo_verdict", "direction"))
    if len(v) > 1:
        st.markdown("##### By F&O verdict at the time of the signal")
        vv = T.live_scorecard(v).rename(columns={"Setup": "F&O verdict"})
        st.dataframe(vv, hide_index=True, **_stretch(st.dataframe))
        st.caption("This is the question the live log exists to answer: do trades the F&O data supported do better than those it went against? It needs many more trades than this before it can be answered.")
    with st.expander("Finished trades"):
        ft = T.finished_table(tab)
        st.dataframe(ft, hide_index=True, column_config={"R (gross)": st.column_config.NumberColumn(format="%+.2f"), "R (net)": st.column_config.NumberColumn(format="%+.2f")}, **_stretch(st.dataframe))
    with st.expander("Running and not entered"):
        st.dataframe(T.open_table(tab), hide_index=True, column_config={"R so far": st.column_config.NumberColumn(format="%+.2f"), "Entry": st.column_config.NumberColumn(format="%.2f"),
                                                                         "Stop": st.column_config.NumberColumn(format="%.2f"), "Target 1": st.column_config.NumberColumn(format="%.2f")}, **_stretch(st.dataframe))
    notes = tab[tab["rescaled"].astype(bool)]
    if len(notes):
        st.caption(f"{len(notes)} signal(s) had their levels rescaled because a bonus or split changed the stored prices after they were logged.")


def _history_tab():
    folder = ui.data_dir() / "backtests"
    stt = backtest.status(folder)
    if stt["state"] in ("missing", "corrupt", "incompatible"):
        st.info(stt["message"] + " It replays the price-based setups over the whole history (a few minutes).")
        st.code(BUILD_HISTORY, language="powershell")
        return
    if stt["state"] == "stale_rules":
        st.warning(stt["message"])
    meta = stt["meta"]
    built = meta["built_at"]
    summary = data.backtest_summary(str(folder), built)
    c = st.columns([1.4, 2.0, 2.0])
    with c[0]:
        hold = st.segmented_control("Holding limit (sessions)", [5, 10, 20], default=10, key="ev_hold") or 10
    with c[1]:
        scheme = st.segmented_control("Exit rule", list(T.SCHEME_NAMES.values()), default=T.SCHEME_NAMES["t1"], key="ev_scheme") or T.SCHEME_NAMES["t1"]
    with c[2]:
        side = st.segmented_control("Direction", ["Both", "Long", "Short"], default="Both", key="ev_side") or "Both"
    key = {v: k for k, v in T.SCHEME_NAMES.items()}[scheme]
    direction = {"Long": 1, "Short": -1}.get(side)
    view = T.history_table(summary, hold, key, direction)
    st.caption(f"{meta['first_day']} to {meta['last_day']} · {meta['stocks']} stocks · {meta['setup_signals']:,} setup signals · results in R after costs · the dark tick is the baseline "
               "(ordinary days in a trend, same trade mechanics, no setup condition).")
    st.altair_chart(ch.edge_chart(view), **_stretch(st.altair_chart))
    show = view.drop(columns=[c for c in view.columns if c.startswith("_")])
    st.dataframe(show, hide_index=True, **_stretch(st.dataframe))
    note = T.luck_note(summary)
    if note:
        st.warning(note)
    st.markdown("##### Does it hold up across holding periods and exit rules?")
    cons = T.consistency(summary)
    st.dataframe(cons, hide_index=True, **_stretch(st.dataframe))
    st.caption("'Better' counts the combinations (3 holding limits x 2 exit rules) where the edge over the baseline is clearly above zero. A real effect usually shows in most of them; luck usually in one or two.")
    st.markdown("##### Year by year")
    for dr, name in ((1, "Long"), (-1, "Short")):
        if direction in (None, dr):
            yt = T.year_table(data.backtest_table(str(folder), built, backtest.YEAR_FILE), dr)
            if not yt.empty:
                st.markdown(f"**{name}**: average net R (finished trades)")
                st.dataframe(yt, hide_index=True, **_stretch(st.dataframe))
    with st.expander("Do more technical votes go with better results?"):
        st.dataframe(T.votes_table(data.backtest_table(str(folder), built, backtest.VOTES_FILE)), hide_index=True, **_stretch(st.dataframe))
        st.caption("Finished trades of all setups at 10 sessions and exit at target 1, by how many of the five technical votes agreed with the trade.")


def _method_tab():
    folder = ui.data_dir() / "backtests"
    stt = backtest.status(folder)
    meta = stt.get("meta")
    st.markdown("##### How a trade is replayed")
    st.markdown("- The signal is known after the close. The trade is entered at the **next session's open**, and only if that open is inside the plan's entry zone (no chasing) and not already at the stop or the target.\n"
                "- It leaves at the **stop**, at **target 1** (or target 2 in the other exit rule), or at the close of the last allowed session.\n"
                "- A session that **gaps** through the stop exits at the open, which can be worse than 1 R. A session that touches **both** the stop and the target is counted as a stop.\n"
                "- Results are in **R**: one R is the money risked between entry and stop. Costs and slippage are subtracted.")
    if meta:
        st.markdown("##### What this history assumes")
        for line in T.assumption_lines(meta):
            st.markdown("- " + line)
        st.markdown("##### What it can not tell you")
        for line in meta.get("caveats", []):
            st.markdown("- " + line)
        st.markdown("##### How well the cost rates are sourced")
        rn = pd.DataFrame(list(meta.get("rate_notes", costs.RATE_NOTES).items()), columns=["Rate", "Source"])
        st.dataframe(rn, hide_index=True, **_stretch(st.dataframe))
        st.caption(f"Rates as of {meta.get('params', {}).get('rates_as_of')}. Statutory rates change; brokerage and slippage are yours to set.")
    else:
        st.info("Run the backtest to see its assumptions here.")
    st.markdown("##### How the rules are kept honest")
    st.markdown(f"- The rules have a **version** ({__import__('core.screener', fromlist=['x']).RULES_VERSION} now). If a threshold changes, the version changes, and old results are marked out of date rather than reused.\n"
                "- Results are only comparable within one version. The **live log** is the real out-of-sample test: it records each signal the evening it was shown and never rewrites it.\n"
                "- Intervals resample whole months, because trades in the same month share one market; counting them as independent would make every result look more certain than it is.")


def render():
    st.subheader("Evidence")
    _read_first()
    tabs = st.tabs(["Live track record", "History: price-based setups", "How this is measured"])
    with tabs[0]:
        _live_tab()
    with tabs[1]:
        _history_tab()
    with tabs[2]:
        _method_tab()
