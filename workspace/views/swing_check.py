"""Workspace page: Swing F&O Check (roadmap Phase 3). For each of your logged signals, does the open-interest picture SUPPORT the trade, stay NEUTRAL, or go AGAINST it? Four things are scored, each +1, 0 or -1: the
open-interest buildup; the rising floor (or falling ceiling for a short); whether an OI wall stands between the entry and target 1; and whether target 1 is within the expected move. A total of +2 or more is 'supports',
-2 or less 'against'. Or type one idea yourself.

THESE RULES ARE UNTESTED ASSUMPTIONS (roadmap principle 4). Every morning the verdicts are saved next to the signals (scripts/fno_tools.py log, run after the morning routine), and the 'Track record' section sets
them against what actually happened, so that after 4 weeks next to your Pick Tracker you can see whether 'supports' did better than 'against'. Until a row of that record has 30 outcomes it is noise. This page
describes; it never places an order. It only reads."""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from core import fno_data as FD
from core import fno_metrics as E
from core import swing_log as SL
from workspace.views import _fno as F
from workspace.views import _support as sp

K = "wc_"
DISCLAIMER = ("Untested rules (roadmap principle 4): a verdict says how the open-interest picture lines up with the trade, not that it will work. Read the Track record before trusting it, and never trade on it alone.")
ICON = {"supports": "SUPPORTS", "neutral": "NEUTRAL", "against": "AGAINST", "no_data": "NO DATA", "invalid": "INVALID IDEA"}


def verdict_banner(res: dict):
    text = f"{ICON.get(res['verdict'], res['verdict'])} (score {res['score']:+d})"
    {"supports": st.success, "against": st.error}.get(res["verdict"], st.info)(text)


def factor_table(res: dict) -> pd.DataFrame:
    return pd.DataFrame([{"factor": n, "points": p, "why": t} for n, p, t in res["factors"]])


def record_section(data, hold_days: int):
    with st.expander("Track record: the verdicts so far against what happened", expanded=False):
        checks = SL.load_checks(sp.data_dir())
        if not len(checks):
            st.write("No verdicts have been logged yet. They are saved after each morning routine; or run  python scripts/fno_tools.py log  in a terminal.")
            return
        rep = E.verdict_report(SL.label_checks(checks, data["candles"], hold_days))
        shown = rep.copy()
        shown["hit_rate"] = (shown["hit_rate"] * 100).round(1)
        shown["mean_r_after_cost"] = shown["mean_r_after_cost"].round(3)
        st.write(f"{checks['date'].nunique()} signal day(s), {len(checks)} signals; outcomes within {hold_days} trading days (target 1 reached before the stop).")
        sp.show_table(st, shown.rename(columns={"verdict": "Verdict", "signals": "Signals", "with_outcome": "With outcome", "hit_rate": "Hit %", "mean_r_after_cost": "Mean R after cost", "enough": "30+ outcomes"}))
        st.caption("Read a row only if '30+ outcomes' is True: below that the numbers are noise. The roadmap asks for 4 weeks of this next to your Pick Tracker.")


def logged(data, db, mtime, hold_days: int):
    signals = SL.read_signals(sp.data_dir())
    if signals.empty:
        st.info(f"No signals are logged yet in {sp.data_dir() / 'signals'}. The Screener's daily signal log (written by build_snapshot.py) is what this page checks.")
        return
    days = sorted(signals["date"].dt.normalize().unique(), reverse=True)
    day = st.selectbox("Signal day", [pd.Timestamp(d).date() for d in days], format_func=lambda d: f"{d:%a %d %b %Y}", key=K + "day")
    try:
        prepared, unmatched = SL.prepare_signals(signals[signals["date"].dt.normalize() == pd.Timestamp(day)], set(data["chains"]["symbol"]), data["symbols"])
    except SL.SwingLogError as e:
        st.error(str(e))
        return
    chain_days = sorted(d for d in pd.to_datetime(data["chains"]["date"].unique()) if d <= pd.Timestamp(day))
    if not chain_days:
        st.info(f"No option chain is stored on or before {day:%d %b %Y}, so these signals can not be checked yet.")
        return
    cday = chain_days[-1]
    if cday != pd.Timestamp(day):
        st.caption(f"No option chain is stored for {day:%d %b %Y}; the latest one before it ({cday:%d %b %Y}) is used here. (The saved record only ever uses the signal day's own chain.)")
    ov, _ = F.overview(str(db), mtime, cday.strftime("%Y-%m-%d"))
    checks = SL.build_checks(prepared, ov, cday, hold_days)
    counts = checks["swing_verdict"].value_counts()
    m = st.columns(5)
    for col, key in zip(m, ("supports", "neutral", "against", "no_data", "invalid")):
        col.metric(ICON[key].capitalize() if key != "no_data" else "No data", int(counts.get(key, 0)))
    if unmatched:
        st.caption(f"{unmatched} signal symbol(s) match no stored chain and show 'no data'.")
    view = checks[["symbol", "direction", "entry", "stop", "t1", "swing_verdict", "swing_score", "screener_verdict", "buildup", "streak", "support", "resistance", "reasons"]].copy()
    view["direction"] = view["direction"].map({1: "long", -1: "short", 0: "?"})
    view["buildup"] = view["buildup"].astype(object).where(view["buildup"].notna(), "").astype(str).str.replace("_", " ")
    sp.show_table(st, view.rename(columns={"symbol": "Symbol", "direction": "Side", "entry": "Entry", "stop": "Stop", "t1": "Target 1", "swing_verdict": "Verdict", "swing_score": "Score", "screener_verdict": "Screener's F&O verdict",
                                           "buildup": "Buildup", "streak": "Days", "support": "Support", "resistance": "Resistance", "reasons": "Points"}))
    pick = st.selectbox("Why? Pick a signal", list(checks["symbol"]), key=K + "why")
    r = checks[checks["symbol"] == pick].iloc[0]
    row = ov[ov["symbol"] == r["code"]]
    res = E.swing_verdict({"direction": int(r["direction"]) if r["direction"] else None, "entry": r["entry"], "stop": r["stop"], "t1": r["t1"], "t2": r["t2"]}, row.iloc[0] if len(row) else None, hold_days)
    verdict_banner(res)
    sp.show_table(st, factor_table(res))


def manual(data, db, mtime, hold_days: int):
    dates = sorted(pd.to_datetime(data["chains"]["date"].unique()))
    cday = dates[-1]
    ov, _ = F.overview(str(db), mtime, cday.strftime("%Y-%m-%d"))
    if not len(ov):
        st.info("No symbol has an overview to check against.")
        return
    c = st.columns(3)
    sym = c[0].selectbox("Symbol", list(ov["symbol"]), key=K + "m_sym")
    side = c[1].radio("Side", ["Long", "Short"], horizontal=True, key=K + "m_side")
    row = ov[ov["symbol"] == sym].iloc[0]
    d = 1 if side == "Long" else -1
    spot = float(row["spot"]) if pd.notna(row["spot"]) else 100.0
    c2 = st.columns(4)
    entry = c2[0].number_input("Entry", 0.01, 10000000.0, round(spot, 2), 0.05, key=f"{K}m_entry_{sym}")
    stop = c2[1].number_input("Stop", 0.01, 10000000.0, round(spot * (1 - 0.03 * d), 2), 0.05, key=f"{K}m_stop_{sym}_{side}")
    t1 = c2[2].number_input("Target 1", 0.01, 10000000.0, round(spot * (1 + 0.04 * d), 2), 0.05, key=f"{K}m_t1_{sym}_{side}")
    t2 = c2[3].number_input("Target 2 (0 = none)", 0.0, 10000000.0, 0.0, 0.05, key=f"{K}m_t2_{sym}_{side}")
    res = E.swing_verdict({"direction": d, "entry": entry, "stop": stop, "t1": t1, "t2": t2 if t2 > 0 else float("nan")}, row, hold_days)
    st.write(f"{sym} on {cday:%a %d %b %Y}: {str(row['buildup']).replace('_', ' ')} for {int(row['streak'])} day(s), support {fmt0(row['support'])}, resistance {fmt0(row['resistance'])}, floor {row['floor']}, ceiling {row['ceiling']}.")
    verdict_banner(res)
    sp.show_table(st, factor_table(res))


def fmt0(v) -> str:
    return "unknown" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:,.0f}"


def render():
    sp.use_scripts_path()
    st.subheader("Swing F&O Check")
    st.caption(DISCLAIMER)
    db, mtime = F.database()
    if not db.exists():
        st.warning(f"There is no database at {db}, so there are no option chains to check against.")
        return
    data = F.load(str(db), mtime)
    if data["error"]:
        st.error(data["error"])
        return
    if not len(data["chains"]):
        problem = F.missing_text(data["report"])
        st.info("No end-of-day option chains could be read" + (f": {problem}." if problem else " (the table holds none yet)") + ". Run  python scripts/fno_tools.py describe  in a terminal and paste what it says if this is unexpected.")
        return
    c = st.columns([3, 2])
    mode = c[0].radio("Which ideas?", ["My logged signals", "I type an idea"], horizontal=True, key=K + "mode")
    hold = int(c[1].number_input("Days you expect to hold", 1, 30, E.HOLD_DAYS, 1, key=K + "hold"))
    (logged if mode == "My logged signals" else manual)(data, db, mtime, hold)
    record_section(data, hold)
