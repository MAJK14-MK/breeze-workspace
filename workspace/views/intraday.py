"""Workspace page: Intraday OI (roadmap Phase 4). The option chains taken every few minutes by scripts/intraday.py, shown as: the timeline of spot, put/call ratio and straddle; the support and resistance walls and
every time they moved; where open interest was added or removed between two polls; the opening range; how the day's collection went; and, at the top, what to run next (from scripts/schedule.py).

It DESCRIBES the session. It does not say buy or sell: your roadmap says a signal only influences a trade after walk-forward testing, charges and paper trading. Its controls are in the page, not in the sidebar
(the workspace keeps its sidebar collapsed). It only reads files."""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from workspace.views import _support as sp

K = "wi_"
RANGE_OPTIONS = [15, 30, 45, 60]


def _schedule_lines(data, db):
    """What to run next, from scripts/schedule.py (loaded under a private name). Returns (lines, error)."""
    try:
        sc = sp.load_script("schedule.py", "bzw_schedule")
        now = datetime.now()
        facts = sc.gather(data, db if db.exists() else None, now)
        learned = sc.learn(facts.runs, facts.n_inst)
        items = sc.build_items(now, facts, learned, set(), days_ahead=1)
        lines = []
        sc.cmd_now(items, now, facts, lambda s="": lines.append(s))
        return lines, None
    except Exception as e:                                           # noqa: BLE001 - the schedule is a convenience: its failure must never break the page
        return [], f"{type(e).__name__}: {str(e)[:120]}"


def render():
    sp.use_scripts_path()
    import intraday_calc as C

    data, db = sp.data_dir(), sp.db_path()
    st.subheader("Intraday OI")
    st.caption("Descriptions of the session from the option chains taken every few minutes - not buy or sell signals. A signal only influences a trade after walk-forward testing, charges and paper trading.")
    with st.expander("What to run next (the schedule)", expanded=False):
        lines, err = _schedule_lines(data, db)
        if err:
            st.write(f"The schedule could not be read ({err}). Run  python scripts/schedule.py now  in a terminal.")
        else:
            st.code("\n".join(lines), language=None)
    days = C.list_days(data)
    if not days:
        st.info(f"No intraday data yet in {data / 'intraday'}. Start the poller before the open with:  python scripts/intraday.py run   (and run  python scripts/intraday.py probe  once to see the real chain columns).")
        return

    c = st.columns([2, 2, 2, 2, 1])
    day = c[0].selectbox("Day", days, format_func=lambda d: f"{d:%a %d %b %Y}", key=K + "day")
    chains, summary = C.load_day(data, day)
    events = C.read_events(data, day)
    inst = C.instruments(summary)
    if not inst:
        st.warning(f"The files for {day:%a %d %b %Y} hold no readable polls yet.")
        return
    underlying = c[1].selectbox("Underlying", sorted(inst), key=K + "u")
    expiry = c[2].selectbox("Expiry", inst[underlying], key=K + "e")
    or_minutes = c[3].selectbox("Opening range (minutes)", RANGE_OPTIONS, index=RANGE_OPTIONS.index(C.OR_MINUTES), key=K + "or")
    if c[4].button("Reload", key=K + "reload"):
        st.rerun()
    ser = C.series(summary, underlying, expiry)
    health = C.day_health(events, summary)

    m = st.columns(6)
    m[0].metric("Polls stored", health["polls"])
    m[1].metric("Last poll", "-" if health["last"] is None else f"{health['last']:%H:%M}")
    m[2].metric("Gaps", len(health["gaps"]))
    m[3].metric("Calls used", f"{health['calls']:,}")
    m[4].metric("Failed chains", health["failed"])
    m[5].metric("Last run stopped", health["stop"] or ("running or interrupted" if health["polls"] else "-"))

    tab_over, tab_time, tab_shift, tab_walls, tab_coll = st.tabs(["Overview", "Timeline", "OI shift", "Wall moves", "Collection"])
    with tab_over:
        if not len(ser):
            st.write("No polls are stored for this underlying and expiry yet.")
        else:
            last = ser.iloc[-1]
            o = st.columns(5)
            o[0].metric("Spot", C.fmt(last.get("spot"), 1))
            o[1].metric("PCR", C.fmt(last.get("pcr"), 2))
            o[2].metric("Support (most put OI)", C.fmt(last.get("max_put_oi_strike")))
            o[3].metric("Resistance (most call OI)", C.fmt(last.get("max_call_oi_strike")))
            sp_ = C.straddle_pct(last)
            o[4].metric("Straddle % of spot", "?" if sp_ is None else f"{sp_:.2f}%")
            for line in C.narrative(ser, or_minutes):
                st.markdown("- " + line)
    with tab_time:
        if len(ser) < 2:
            st.write("The timeline needs at least two polls.")
        else:
            st.subheader("Spot")
            st.line_chart(ser[["spot"]].dropna())
            st.subheader("Put/call ratio")
            st.line_chart(ser[["pcr"]].dropna())
            st.subheader("Support and resistance strikes against the spot")
            st.line_chart(ser[["spot", "max_put_oi_strike", "max_call_oi_strike"]].rename(columns={"max_put_oi_strike": "support", "max_call_oi_strike": "resistance"}))
            st.subheader("At-the-money straddle")
            st.line_chart(ser[["straddle"]].dropna())
    with tab_shift:
        polls = list(ser.index)
        if len(polls) < 2:
            st.write("Open-interest shift needs at least two polls.")
        else:
            labels = [f"{p:%H:%M}" for p in polls]
            a, b = st.select_slider("Compare the chain at", options=labels, value=(labels[0], labels[-1]), key=K + "shift")
            shift = C.oi_shift(chains, underlying, expiry, polls[labels.index(a)], polls[labels.index(b)])
            if not len(shift):
                st.write("No strike has open-interest figures at both times (the chain files may be missing, or the open-interest column was not recognised: see the Collection tab).")
            else:
                adds = C.biggest_adds(shift)
                lines = [f"- {text} strike {C.fmt(adds[key][0])}: {adds[key][1]:+,.0f}" for key, text in (("call_add", "Most call open interest ADDED at"), ("call_drop", "Most call open interest REMOVED at"),
                                                                                                          ("put_add", "Most put open interest ADDED at"), ("put_drop", "Most put open interest REMOVED at")) if adds[key]]
                st.markdown(f"Between {a} and {b}:\n" + ("\n".join(lines) if lines else "- no strike changed"))
                st.bar_chart(shift.set_index("strike")[["call_change", "put_change"]])
                sp.show_table(st, shift)
    with tab_walls:
        moves = C.wall_shifts(ser)
        if not moves:
            st.write("Neither wall has moved yet today for this expiry." if len(ser) else "No polls yet.")
        else:
            sp.show_table(st, pd.DataFrame([{"time": f"{x['time']:%H:%M}", "wall": x["wall"], "from": x["from"], "to": x["to"], "direction": x["direction"]} for x in moves]))
    with tab_coll:
        st.write(f"Polls stored: {health['polls']}" + ("" if health["first"] is None else f", from {health['first']:%H:%M} to {health['last']:%H:%M}") + f". Calls used by the poller today: {health['calls']:,}. Failed chains: {health['failed']}.")
        if health["gaps"]:
            st.warning("Gaps (poll times that were missed and are not filled in):")
            sp.show_table(st, pd.DataFrame(health["gaps"]))
        else:
            st.write("No gaps recorded.")
        if health["quality_notes"]:
            st.warning("Quality notes on stored chains (these are things this page could not fully read):")
            for n in health["quality_notes"]:
                st.markdown("- " + n)
        else:
            st.write("Every stored chain was read cleanly.")
        stop_text = {"complete": "the session ended at 15:30", "frozen": "the market looked frozen (a holiday?)", "budget": "the call budget was used up", "session": "the Breeze session key expired",
                     "daily_limit": "Breeze's daily call limit was reached", "errors": "no chain could be stored several times in a row", "interrupted": "stopped with Ctrl+C"}
        if health["stop"]:
            st.write("The last run stopped because " + stop_text.get(health["stop"], str(health["stop"])) + ".")
