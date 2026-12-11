"""Step 30: the Intraday OI Monitor screen (roadmap Phase 4), as its own small app so it can run beside your workspace without touching it.

  streamlit run scripts/intraday_monitor.py --server.port 8503

It reads the files scripts/intraday.py writes in data/intraday/<day>/ (the folder can be changed with the environment variable BZW_DATA) and shows, for any day collected and any underlying and expiry:
the timeline of spot, put/call ratio and straddle; the support and resistance walls and every time they moved; where open interest was added or removed between any two polls; the opening range and where
the spot is relative to it; and how the day's collection went (polls, gaps, calls, failed chains). It refreshes when you press 'Reload' (during a session the files grow every few minutes).

It describes the session. It does not say buy or sell: your roadmap says a signal only influences a trade after walk-forward testing, charges and paper trading. It can be opened while the poller is running.
To put it inside the workspace later, import render() from this file and call it from a page: it takes no arguments and does not set the page layout when the workspace has already done so.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import intraday_calc as C                                           # noqa: E402


def data_folder() -> Path:
    return Path(os.environ.get("BZW_DATA") or (HERE.parent / "data"))


def day_label(d) -> str:
    return f"{d:%a %d %b %Y}"


def show_table(df):
    """A table that fills the width: the newer Streamlit says width='stretch', older ones say use_container_width=True."""
    try:
        st.dataframe(df, width="stretch", hide_index=True)
    except TypeError:
        st.dataframe(df, use_container_width=True, hide_index=True)


def render():
    try:
        st.set_page_config(page_title="Intraday OI Monitor", layout="wide")
    except Exception:                                                # noqa: BLE001 - the workspace has already set the layout
        pass
    data = data_folder()
    st.title("Intraday OI Monitor")
    st.caption("Descriptions of the session from the option chains taken every few minutes - not buy or sell signals. A signal only influences a trade after walk-forward testing, charges and paper trading.")
    days = C.list_days(data)
    if not days:
        st.info(f"No intraday data yet in {data / 'intraday'}. Start the poller before the open with:  python scripts/intraday.py run   (and run  python scripts/intraday.py probe  once to see the real chain columns).")
        return

    with st.sidebar:
        st.header("Choose")
        day = st.selectbox("Day", days, format_func=day_label, key="im_day")
        if st.button("Reload", key="im_reload"):
            st.rerun()
        or_minutes = st.select_slider("Opening range (minutes)", options=[15, 30, 45, 60], value=C.OR_MINUTES, key="im_or")
        pcr_tol = st.number_input("PCR counts as moving at", min_value=0.01, max_value=0.50, value=C.PCR_TOL, step=0.01, key="im_tol")

    chains, summary = C.load_day(data, day)
    events = C.read_events(data, day)
    inst = C.instruments(summary)
    if not inst:
        st.warning(f"The files for {day_label(day)} hold no readable polls yet.")
        return
    with st.sidebar:
        underlying = st.selectbox("Underlying", sorted(inst), key="im_u")
        expiry = st.selectbox("Expiry", inst[underlying], key="im_e")
    ser = C.series(summary, underlying, expiry)
    health = C.day_health(events, summary)

    c = st.columns(6)
    c[0].metric("Polls stored", health["polls"])
    c[1].metric("Last poll", "-" if health["last"] is None else f"{health['last']:%H:%M}")
    c[2].metric("Gaps", len(health["gaps"]))
    c[3].metric("Calls used", f"{health['calls']:,}")
    c[4].metric("Failed chains", health["failed"])
    c[5].metric("Last run stopped", health["stop"] or ("running or interrupted" if health["polls"] else "-"))

    tab_over, tab_time, tab_shift, tab_walls, tab_coll = st.tabs(["Overview", "Timeline", "OI shift", "Wall moves", "Collection"])

    with tab_over:
        if not len(ser):
            st.write("No polls are stored for this underlying and expiry yet.")
        else:
            last = ser.iloc[-1]
            m = st.columns(5)
            m[0].metric("Spot", C.fmt(last.get("spot"), 1))
            m[1].metric("PCR", C.fmt(last.get("pcr"), 2))
            m[2].metric("Support (most put OI)", C.fmt(last.get("max_put_oi_strike")))
            m[3].metric("Resistance (most call OI)", C.fmt(last.get("max_call_oi_strike")))
            sp = C.straddle_pct(last)
            m[4].metric("Straddle % of spot", "?" if sp is None else f"{sp:.2f}%")
            for line in C.narrative(ser, or_minutes):
                st.markdown("- " + line)
            orr = C.opening_range(ser, or_minutes)
            if orr.get("status") in ("forming", "above", "below", "inside"):
                st.caption(f"Opening range {C.fmt(orr['low'], 1)} to {C.fmt(orr['high'], 1)} from {orr['polls']} polls.")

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
            a, b = st.select_slider("Compare the chain at", options=labels, value=(labels[0], labels[-1]), key="im_shift")
            t1, t2 = polls[labels.index(a)], polls[labels.index(b)]
            shift = C.oi_shift(chains, underlying, expiry, t1, t2)
            if not len(shift):
                st.write("No strike has open-interest figures at both times (the chain files may be missing, or the open-interest column was not recognised: see the Collection tab).")
            else:
                adds = C.biggest_adds(shift)
                lines = []
                for key, text in (("call_add", "Most call open interest ADDED at"), ("call_drop", "Most call open interest REMOVED at"), ("put_add", "Most put open interest ADDED at"), ("put_drop", "Most put open interest REMOVED at")):
                    if adds[key]:
                        lines.append(f"- {text} strike {C.fmt(adds[key][0])}: {adds[key][1]:+,.0f}")
                st.markdown(f"Between {a} and {b}:\n" + ("\n".join(lines) if lines else "- no strike changed"))
                st.bar_chart(shift.set_index("strike")[["call_change", "put_change"]])
                show_table(shift)

    with tab_walls:
        moves = C.wall_shifts(ser)
        if not moves:
            st.write("Neither wall has moved yet today for this expiry." if len(ser) else "No polls yet.")
        else:
            show_table(pd.DataFrame([{"time": f"{m['time']:%H:%M}", "wall": m["wall"], "from": m["from"], "to": m["to"], "direction": m["direction"]} for m in moves]))

    with tab_coll:
        st.write(f"Polls stored: {health['polls']}" + ("" if health["first"] is None else f", from {health['first']:%H:%M} to {health['last']:%H:%M}") + f". Calls used by the poller today: {health['calls']:,}. Failed chains: {health['failed']}.")
        if health["gaps"]:
            st.warning("Gaps (poll times that were missed and are not filled in):")
            show_table(pd.DataFrame(health["gaps"]))
        else:
            st.write("No gaps recorded.")
        if health["quality_notes"]:
            st.warning("Quality notes on stored chains (these are things this screen could not fully read):")
            for n in health["quality_notes"]:
                st.markdown("- " + n)
        else:
            st.write("Every stored chain was read cleanly.")
        stop_text = {"complete": "the session ended at 15:30", "frozen": "the market looked frozen (a holiday?)", "budget": "the call budget was used up", "session": "the Breeze session key expired",
                     "daily_limit": "Breeze's daily call limit was reached", "errors": "no chain could be stored several times in a row", "interrupted": "stopped with Ctrl+C"}
        if health["stop"]:
            st.write("The last run stopped because " + stop_text.get(health["stop"], str(health["stop"])) + ".")


if __name__ == "__main__":
    render()
