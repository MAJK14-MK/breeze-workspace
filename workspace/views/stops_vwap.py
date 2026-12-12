"""Workspace page: Stops & VWAP (roadmap Phases 4 and 6). A NEW page beside your others; it changes nothing in them. Two tabs.

STOP DISTANCE. Is my stop sensible for the volatility the options market is pricing? Pick a symbol (its at-the-money implied volatility is read from your stored option chains through the same loaders as the F&O
Overview), say how many days you expect to hold, and type your entry, stop and target 1 - or start from the suggested 0.75-expected-move stop. You get: one expected move in rupees, how many of them your stop and
target are away, the chance a random walk with that volatility touches each within the holding period, the chance of reaching the target before the stop, and a table of stops at 0.5, 0.75, 1.0 and 1.5 moves.
The verdict ('tight', 'within the usual range', 'wide') uses assumed thresholds (core/stops.py): it describes the stop, it does not say the trade is good.

VWAP. The volume-weighted average price of the near-month NIFTY and Bank Nifty futures for a day saved by  python scripts/vwap.py fetch  (after 15:40): the minute chart of the future's close against its running
VWAP, where the day closed against it, how many minutes it spent above it, and how many times it crossed. (Index spot and the option chains carry no volume, which is why a future is used.)

Neither tab says buy or sell and neither places an order. The page only reads files (and, for the implied volatility, the database through your existing read-only loaders)."""
from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import streamlit as st

from core import stops as ST
from core import vwap as V
from workspace.views import _fno as F
from workspace.views import _support as sp

K = "wv_"
DISCLAIMER = ("Descriptions, not buy or sell advice. The probabilities are a model (a random walk with the volatility the options imply), the thresholds for a tight or wide stop are assumptions, and nothing here has been "
              "tested against outcomes (roadmap principle 4).")
VERDICT_TEXT = {"tight": "TIGHT STOP", "ok": "WITHIN THE USUAL RANGE", "wide": "WIDE STOP"}
DEFAULT_IV_PCT = 15.0


def _overview() -> tuple:
    """(overview table or None, a sentence). The overview is the F&O Overview's own, for the newest day that has a stored chain. Any trouble (no database, no chains, a surprise) gives None and a plain sentence:
    the tab still works with a typed volatility."""
    try:
        db, mtime = F.database()
        if not Path(db).exists():
            return None, f"There is no database at {db}, so there is no implied volatility to start from: type it yourself."
        data = F.load(str(db), mtime)
        if data.get("error"):
            return None, f"{data['error']} Type the implied volatility yourself."
        chains = data["chains"]
        if not len(chains):
            return None, "No option chains are stored yet, so there is no implied volatility to start from: type it yourself."
        last = pd.to_datetime(chains["date"]).max()
        df, notes = F.overview(str(db), mtime, last.strftime("%Y-%m-%d"))
        if df is None or not len(df):
            return None, (" ".join(notes) or "The F&O overview is empty.") + " Type the implied volatility yourself."
        return df, f"Implied volatility and spot are those of {last:%a %d %b %Y}, the newest day with a stored option chain."
    except Exception as e:                                           # noqa: BLE001 - this tab is a convenience: its failure must never break the page
        return None, f"The F&O overview could not be read ({type(e).__name__}); type the implied volatility yourself."


def _fmt_prob(p) -> str:
    return "n/a" if p is None or (isinstance(p, float) and math.isnan(p)) else f"{p * 100:.0f}%"


def stop_tab():
    df, note = _overview()
    st.caption(note)
    c = st.columns(5)
    iv0, spot0 = DEFAULT_IV_PCT, 100.0
    if df is not None:
        sym = c[0].selectbox("Symbol", sorted(df["symbol"]), key=K + "sym")
        row = df[df["symbol"] == sym].iloc[0]
        if pd.notna(row["atm_iv"]) and float(row["atm_iv"]) > 0:
            iv0 = round(float(row["atm_iv"]) * 100.0, 1)
        if pd.notna(row["spot"]) and float(row["spot"]) > 0:
            spot0 = round(float(row["spot"]), 2)
    else:
        sym = c[0].text_input("Symbol (a label only)", "NIFTY", key=K + "sym_text").strip().upper() or "SYMBOL"
    iv = c[1].number_input("Implied volatility %", 0.5, 400.0, iv0, 0.5, key=f"{K}iv_{sym}") / 100.0
    days = float(c[2].number_input("Days you expect to hold", 1.0, 90.0, 5.0, 1.0, key=K + "days"))
    side = c[3].radio("Side", ["Long", "Short"], horizontal=True, key=K + "side")
    d = 1 if side == "Long" else -1
    entry = float(c[4].number_input("Entry", 0.01, 10000000.0, spot0, 0.05, key=f"{K}entry_{sym}"))
    levels = ST.stop_levels(entry, d, iv, days)
    sugg = next((r for r in levels if abs(r["k"] - ST.DEFAULT_K) < 1e-9), None)
    stop0 = round(sugg["stop"], 2) if sugg and sugg["stop"] == sugg["stop"] else round(entry * (1 - 0.03 * d), 2)
    t10 = round(sugg["target"], 2) if sugg else round(entry * (1 + 0.04 * d), 2)
    c2 = st.columns(2)
    stop = float(c2[0].number_input("Stop", 0.01, 10000000.0, stop0, 0.05, key=f"{K}stop_{sym}_{side}"))
    t1 = float(c2[1].number_input("Target 1", 0.01, 10000000.0, t10, 0.05, key=f"{K}t1_{sym}_{side}"))
    j = ST.judge_stop(entry, stop, t1, d, iv, days)
    if j["status"] == "invalid":
        st.info("NOT SCORED. " + j["reason"])
    else:
        (st.info if j["status"] == "ok" else st.warning)(VERDICT_TEXT[j["status"]] + f" ({j['stop_moves']:.2f} expected moves)")
        m = st.columns(6)
        m[0].metric("Expected move", f"{j['expected_move']:,.1f}")
        m[1].metric("Stop (expected moves)", f"{j['stop_moves']:.2f}")
        m[2].metric("Target 1 (expected moves)", f"{j['t1_moves']:.2f}")
        m[3].metric("Stop touched (model)", _fmt_prob(j["touch_stop"]))
        m[4].metric("Reward : risk", f"1 : {j['reward_risk']:.2f}")
        m[5].metric("Target before stop (model)", _fmt_prob(j["target_first"]))
        st.write(j["text"])
    if levels:
        st.markdown("**Stops at several multiples of the expected move** (the target is 1.5 times as far as the stop)")
        tab = pd.DataFrame([{"Expected moves": r["k"], "Stop": round(r["stop"], 2) if r["stop"] == r["stop"] else float("nan"), "Target": round(r["target"], 2), "Risk (points)": round(r["risk_pts"], 2),
                             "Risk (% of entry)": round(r["risk_pct"], 2), "Chance the stop is touched": _fmt_prob(r["touch_prob"])} for r in levels])
        sp.show_table(st, tab)
    st.caption(f"The stop table and the verdict use {side.lower()} from {entry:,.2f}, an implied volatility of {iv * 100:.1f}% and {days:g} day(s). The chance of touching is for a random walk with no drift and that volatility; "
               "real prices gap, trend and cluster, so treat it as a guide to the scale of the numbers, not a forecast.")


def vwap_tab():
    data = sp.data_dir()
    days = V.list_days(data)
    if not days:
        st.info(f"No VWAP day is saved yet in {data / V.VWAP_DIR}. After 15:40 on a trading day run:  python scripts/vwap.py fetch  (3 Breeze calls: the login and one request for each of NIFTY and Bank Nifty).")
        return
    c = st.columns(2)
    day = c[0].selectbox("Day", [x.date() for x in days], format_func=lambda x: f"{x:%a %d %b %Y}", key=K + "day")
    syms = V.list_symbols(data, day)
    sym = c[1].selectbox("Future", syms, key=K + "fut")
    bars = V.read_bars(data, day, sym)
    if not len(bars):
        st.warning(f"The saved file for {sym} on {day:%d %b %Y} could not be read. Run  python scripts/vwap.py fetch --day {day:%Y-%m-%d}  to fetch it again.")
        return
    s = V.summarize(bars)
    if s["vwap"] != s["vwap"]:
        st.warning("None of the saved minutes has any volume, so there is no VWAP for this day.")
        return
    m = st.columns(6)
    m[0].metric("Minutes", s["bars"])
    m[1].metric("VWAP", f"{s['vwap']:,.2f}")
    m[2].metric("Last close", f"{s['close']:,.2f}")
    m[3].metric("Close vs VWAP", f"{s['close_vs_vwap_pct']:+.2f}%")
    m[4].metric("Minutes above VWAP", f"{s['above_share'] * 100:.0f}%")
    m[5].metric("Crossings", s["crosses"])
    word = {"above": "above", "below": "below", "at": "right at"}[s["position"]]
    st.write(f"The {sym} future closed {word} its VWAP ({s['close_vs_vwap_pct']:+.2f}%), spent {s['above_share'] * 100:.0f}% of the minutes above it and crossed it {s['crosses']} time(s); the day's range was {s['range_pct']:.2f}% of the open "
             f"and its volume was {s['volume']:,.0f} (in the unit Breeze reports)." + ("" if s["oi_change"] != s["oi_change"] else f" Open interest changed by {s['oi_change']:+,.0f}."))
    vs = V.vwap_series(bars)
    st.line_chart(pd.DataFrame({"Close": bars["close"].to_numpy(), "VWAP": vs["vwap"].to_numpy()}, index=pd.DatetimeIndex(bars["dt"], name="Time")))
    for n in V.quality(bars):
        st.caption(n)
    st.caption("The VWAP is that of the near-month future (an index has no volume of its own). It describes the session; it is not a signal.")


def render():
    sp.use_scripts_path()
    st.subheader("Stops & VWAP")
    st.caption(DISCLAIMER)
    t1, t2 = st.tabs(["Stop distance", "VWAP"])
    with t1:
        stop_tab()
    with t2:
        vwap_tab()
