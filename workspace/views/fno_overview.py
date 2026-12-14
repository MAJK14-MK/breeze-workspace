"""Workspace page: F&O Overview (roadmap Phase 2). Today's F&O picture for every symbol that has a stored end-of-day option chain, in one sortable table: the open-interest buildup and its streak, the put/call ratio,
the OI walls (support and resistance) and whether the floor is rising, the max-pain strike, the at-the-money implied volatility and its rank (empty until 20 days exist), the basis and the expected move to expiry.
Pick a symbol to see its days one by one.

It describes the market; it does not say buy or sell. The figures come from your own stored chains and futures, read by core/fno_data.py (which looks up what your columns are called instead of assuming) and worked
out by core/fno_metrics.py. It sits BESIDE your F&O Move page and changes nothing. It only reads."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import fno_data as FD
from core import fno_metrics as E
from workspace.views import _fno as F
from workspace.views import _support as sp

K = "wf_"
SORTS = {"Longest buildup run": ("streak", False), "Open interest change": ("oi_chg_pct", False), "Price change": ("price_chg_pct", False), "Put/call ratio (high first)": ("pcr", False), "IV rank (high first)": ("iv_rank", False),
         "Expected move to expiry": ("em_pct", False), "Symbol": ("symbol", True)}
DISCLAIMER = ("A description of today's open-interest picture, not buy or sell advice. The IV rank stays empty until 20 days of chains are saved. The buildup compares the near-month future with its own previous day: "
              "on the day the contract rolls to the next month it is empty.")
SHOW = {"symbol": "Symbol", "price_chg_pct": "Price %", "oi_chg_pct": "OI %", "buildup": "Buildup", "streak": "Days", "pcr": "PCR", "support": "Support", "resistance": "Resistance", "max_pain": "Max pain", "floor": "Floor",
        "ceiling": "Ceiling", "atm_iv": "ATM IV %", "iv_rank": "IV rank", "basis_pct": "Basis %", "basis_trend": "Basis", "days_to_expiry": "Expiry (days)", "em_pct": "Move to expiry %"}


def display(df: pd.DataFrame) -> pd.DataFrame:
    s = df[list(SHOW)].copy()
    s["buildup"] = s["buildup"].astype(str).str.replace("_", " ")
    for c, nd in (("price_chg_pct", 2), ("oi_chg_pct", 2), ("pcr", 2), ("iv_rank", 0), ("em_pct", 1)):
        s[c] = s[c].round(nd)
    s["atm_iv"] = (s["atm_iv"] * 100).round(1)
    s["basis_pct"] = (s["basis_pct"] * 100).round(2)
    return s.rename(columns=SHOW)


def render():
    sp.use_scripts_path()
    st.subheader("F&O Overview")
    st.caption(DISCLAIMER)
    db, mtime = F.database()
    if not db.exists():
        st.warning(f"There is no database at {db}, so there are no option chains to read.")
        return
    data = F.load(str(db), mtime)
    if data["error"]:
        st.error(data["error"])
        return
    with st.expander("What was read from your database, and what is missing", expanded=False):
        st.code("\n".join(FD.describe(data["report"])) or "(nothing)", language=None)
    chains, futures = data["chains"], data["futures"]
    if not len(chains):
        problem = F.missing_text(data["report"])
        st.info("No end-of-day option chains could be read" + (f": {problem}." if problem else " (the table holds none yet: run the evening routine).") + " Run  python scripts/fno_tools.py describe  in a terminal and paste what it says if this is unexpected.")
        return
    dates = sorted(pd.to_datetime(chains["date"].unique()), reverse=True)
    c = st.columns([2, 3, 2, 3, 3])
    day = c[0].selectbox("Day", [d.date() for d in dates], format_func=lambda d: f"{d:%a %d %b %Y}", key=K + "day")
    kinds = c[1].multiselect("Buildup", list(E.BUILDUPS[:4]), format_func=lambda x: x.replace("_", " "), key=K + "kinds")
    min_streak = int(c[2].number_input("Run of at least (days)", 0, 60, 0, 1, key=K + "streak"))
    search = c[3].text_input("Symbol contains", key=K + "search").strip().upper()
    order = c[4].selectbox("Sort by", list(SORTS), key=K + "sort")
    df, notes = F.overview(str(db), mtime, pd.Timestamp(day).strftime("%Y-%m-%d"))
    if not len(df):
        st.info(" ".join(notes) or "Nothing could be worked out for that day.")
        return
    counts = df["buildup"].value_counts()
    m = st.columns(5)
    m[0].metric("Symbols", len(df))
    for i, kind in enumerate(E.BUILDUPS[:4], 1):
        m[i].metric(kind.replace("_", " ").capitalize(), int(counts.get(kind, 0)))
    view = df
    if kinds:
        view = view[view["buildup"].isin(kinds)]
    if min_streak:
        view = view[view["streak"] >= min_streak]
    if search:
        view = view[view["symbol"].str.upper().str.contains(search, regex=False)]
    col, asc = SORTS[order]
    view = view.sort_values([col, "symbol"], ascending=[asc, True], na_position="last")
    st.write(f"{len(view)} of {len(df)} symbols shown for {pd.Timestamp(day):%a %d %b %Y}.")
    if len(view):
        sp.show_table(st, display(view))
    else:
        st.write("No symbol matches these filters.")
    for n in notes:
        st.caption(n)

    st.markdown("**One symbol, day by day**")
    pick = st.selectbox("Symbol", sorted(df["symbol"]), key=K + "symbol")
    hist = E.symbol_history(chains, futures, pick)
    if not len(hist):
        st.write("No chain history for that symbol.")
        return
    h = hist.copy()
    h["buildup"] = h["buildup"].astype(object).where(h["buildup"].notna(), "").astype(str).str.replace("_", " ")
    h["atm_iv"] = (h["atm_iv"] * 100).round(1)
    for cc in ("price_chg_pct", "oi_chg_pct", "pcr"):
        h[cc] = h[cc].round(2)
    h["date"] = pd.to_datetime(h["date"]).dt.strftime("%a %d %b")
    sp.show_table(st, h[["date", "spot", "fut_close", "price_chg_pct", "oi_chg_pct", "buildup", "pcr", "support", "resistance", "max_pain", "atm_iv"]].rename(columns={
        "date": "Day", "spot": "Spot", "fut_close": "Future", "price_chg_pct": "Price %", "oi_chg_pct": "OI %", "buildup": "Buildup", "pcr": "PCR", "support": "Support", "resistance": "Resistance", "max_pain": "Max pain", "atm_iv": "ATM IV %"}))
    if len(hist) >= 2:
        st.line_chart(hist.set_index("date")[["spot", "support", "resistance"]])
