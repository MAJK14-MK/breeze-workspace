"""The F&O Move page: for one instrument, day and expiry - what the options imply about the size of the move, where open interest sits, how it changed since
the previous snapshot, the volatility smile, the expiries side by side, the futures, and the strikes that actually trade. Everything describes the chain as
it was stored. Nothing here is a forecast or advice."""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from core import fno_files
from core import fno_move as M
from workspace import fno_data, move_charts as C, move_tables as T, nav, tables, ui

BUILD_CMD = "python scripts/build_snapshot.py"
QUALITY_COLOUR = {"good": "green", "thin": "orange", "approx": "red", "stale": "red", "none": "gray"}


def _stretch(fn):
    return ui.stretch(fn)


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def _problem(stt: dict):
    title = {"missing": "The F&O files have not been built yet.", "corrupt": "The F&O files cannot be read.", "incompatible": "The F&O files were built by another version."}.get(stt["state"], "The F&O files are not usable.")
    st.error(title + " " + (stt.get("message") or ""))
    st.markdown("They are built with the snapshot (about a minute the first time, then only new days). Run this and reload the page:")
    st.code(BUILD_CMD, language="powershell")
    st.caption("Needs at least one end-of-day option-chain snapshot in the database. Run it again after each evening's collection.")


def _tab_levels(ctx):
    st.altair_chart(C.oi_ladder_chart(ctx["win"], ctx["refs"]), **_stretch(st.altair_chart))
    n_all, n_win = len(ctx["lad"]), len(ctx["win"])
    st.caption(f"Showing {n_win} of {n_all} strikes (about {M.WINDOW_EM:g} expected moves either side of the forward). Levels beyond the axis are marked with an arrow. Open interest is shown exactly as stored: Breeze may report units rather than lots, so divide by the lot size to compare with NSE's page (scripts/check_fno_move.py tells you which it is).")
    lt = T.level_table(ctx)
    st.dataframe(lt, hide_index=True, column_config={"Price": st.column_config.NumberColumn(format="%.2f"), "From spot %": st.column_config.NumberColumn(format="%+.2f%%")}, **_stretch(st.dataframe))
    with st.expander("All strikes in the chain"):
        lad = ctx["lad"][["strike", "call_oi", "call_d_oi", "call_ltp", "call_iv", "put_iv", "put_ltp", "put_d_oi", "put_oi"]].copy()
        lad["call_iv"], lad["put_iv"] = lad["call_iv"] * 100, lad["put_iv"] * 100
        lad.columns = ["Strike", "Call OI", "Call change", "Call LTP", "Call IV %", "Put IV %", "Put LTP", "Put change", "Put OI"]
        st.dataframe(lad.iloc[::-1], hide_index=True, **_stretch(st.dataframe))


def _tab_change(ctx):
    level, text = T.change_message(ctx["status"], ctx["prev_date"])
    if level == "info":
        st.info(text)
        return
    t = ctx["totals"]
    m = st.columns(4)
    m[0].metric("Call open interest", f"{t['call_oi']:,.0f}", None if not math.isfinite(_num(t["d_call"])) else f"{t['d_call']:+,.0f} ({t['d_call_pct'] * 100:+.1f}%)" if math.isfinite(_num(t["d_call_pct"])) else f"{t['d_call']:+,.0f}", delta_color="off")
    m[1].metric("Put open interest", f"{t['put_oi']:,.0f}", None if not math.isfinite(_num(t["d_put"])) else f"{t['d_put']:+,.0f} ({t['d_put_pct'] * 100:+.1f}%)" if math.isfinite(_num(t["d_put_pct"])) else f"{t['d_put']:+,.0f}", delta_color="off")
    m[2].metric("Put/call ratio", "–" if not math.isfinite(_num(t["pcr"])) else f"{t['pcr']:.2f}")
    m[3].metric("Strikes compared", f"{ctx['status']['comparable']} of {ctx['status']['total']}")
    st.altair_chart(C.doi_chart(ctx["win"], ctx["refs"]), **_stretch(st.altair_chart))
    getattr(st, level)(text)
    ch = ctx["changes"]
    if len(ch):
        show = ch.rename(columns={"side": "Side", "kind": "Kind", "strike": "Strike", "d_oi": "Change", "oi": "Open interest now", "pct": "Change %"}).copy()
        show["Change %"] = show["Change %"] * 100
        st.dataframe(show, hide_index=True, column_config={"Strike": st.column_config.NumberColumn(format="%.2f"), "Change": st.column_config.NumberColumn(format="%+,.0f"),
                                                            "Open interest now": st.column_config.NumberColumn(format="%,.0f"), "Change %": st.column_config.NumberColumn(format="%+.1f%%")}, **_stretch(st.dataframe))
    st.caption("Open interest rises when contracts are opened by buyers or by writers, and falls when they are closed. The chain does not show which, so a rise is not a signal of direction.")


def _tab_vol(ctx):
    left, right = st.columns([3, 2], gap="medium")
    with left:
        st.markdown("##### Volatility smile")
        st.altair_chart(C.smile_chart(ctx["rows"], ctx["forward"]), **_stretch(st.altair_chart))
        st.caption("Implied volatility of the strikes that traded: puts below the forward, calls above it.")
    with right:
        st.markdown("##### Expiries side by side")
        st.altair_chart(C.term_chart(ctx["term"]), **_stretch(st.altair_chart))
        st.caption("Each bar is the ±1 standard deviation range for that expiry; the tick is its forward.")
    tt = ctx["term"].copy()
    tt["expiry"] = [f"{pd.Timestamp(e):%d %b %Y}" for e in tt["expiry"]]
    tt["atm_iv"], tt["em_pct"] = tt["atm_iv"] * 100, tt["em_pct"] * 100
    tt = tt[["expiry", "dte", "atm_iv", "em_pct", "low", "high", "pairs", "quality", "pcr_oi"]]
    tt.columns = ["Expiry", "Days", "ATM IV %", "Expected move %", "Low", "High", "Call/put pairs", "IV quality", "Put/call"]
    st.dataframe(tt, hide_index=True, column_config={"ATM IV %": st.column_config.NumberColumn(format="%.1f"), "Expected move %": st.column_config.NumberColumn(format="±%.1f%%"),
                                                    "Low": st.column_config.NumberColumn(format="%.2f"), "High": st.column_config.NumberColumn(format="%.2f"), "Put/call": st.column_config.NumberColumn(format="%.2f")}, **_stretch(st.dataframe))
    st.markdown("##### How the front expiry looked on each stored day")
    fr = ctx["front"]
    if len(fr) >= 3:
        c1, c2 = st.columns(2)
        with c1:
            st.altair_chart(C.history_chart(fr, "atm_iv", "ATM IV %", scale=100), **_stretch(st.altair_chart))
        with c2:
            st.altair_chart(C.history_chart(fr, "pcr_oi", "Put/call (OI)", ".2f"), **_stretch(st.altair_chart))
    elif len(fr):
        show = fr[["snapshot_date", "expiry_date", "dte", "spot", "atm_iv", "expected_move_pct", "pcr_oi", "call_wall", "put_wall", "max_pain"]].copy()
        show["snapshot_date"], show["expiry_date"] = show["snapshot_date"].dt.strftime("%d %b"), show["expiry_date"].dt.strftime("%d %b")
        show["atm_iv"], show["expected_move_pct"] = show["atm_iv"] * 100, show["expected_move_pct"] * 100
        show.columns = ["Day", "Expiry", "Days", "Spot", "ATM IV %", "Expected move %", "Put/call", "Call wall", "Put wall", "Max pain"]
        st.dataframe(show, hide_index=True, **_stretch(st.dataframe))
        st.caption("Charts appear once three days are stored. The weekly index expiry changes from one week to the next, so a line over many days mixes different expiries.")
    else:
        st.caption("No expiry with 3 or more days to run is stored.")


def _tab_futures(view, folder, built, code):
    fut = fno_data.futures(folder, built, code)
    if fut.empty:
        st.info("No near-month futures series is stored for this instrument.")
        return
    last = fut.iloc[-1]
    m = st.columns(4)
    m[0].metric("Latest futures day", f"{pd.Timestamp(last['trade_date']):%d %b %Y}")
    m[1].metric("Buildup", {"long_buildup": "Long buildup", "short_covering": "Short covering", "short_buildup": "Short buildup", "long_unwinding": "Long unwinding"}.get(last["buildup"], "–"))
    m[2].metric("Streak", "–" if not (_num(last["streak"]) > 0) else f"{int(last['streak'])} day(s)")
    m[3].metric("Basis (annualised)", "–" if not math.isfinite(_num(last["basis_ann"])) else f"{last['basis_ann'] * 100:+.1f}%")
    for _, ch in C.futures_charts(fut.tail(90)):
        st.altair_chart(ch, **_stretch(st.altair_chart))
    st.caption("Near-month contract, with bonuses and splits already adjusted. Open interest is near plus next month, in shares. The futures candle for a day may not be published when that day's chain already is.")


def _tab_trades(ctx):
    tr = ctx["trades"]
    if tr.empty:
        st.info("No out-of-the-money strike near the money traded today with a price above the floor.")
        return
    st.dataframe(tr, hide_index=True, column_config={"Strike": st.column_config.NumberColumn(format="%.2f"), "LTP": st.column_config.NumberColumn(format="%.2f"), "IV %": st.column_config.NumberColumn(format="%.1f"),
                                                    "Delta": st.column_config.NumberColumn(format="%+.2f"), "OI": st.column_config.NumberColumn(format="%,.0f"), "Change in OI": st.column_config.NumberColumn(format="%+,.0f"),
                                                    "Volume": st.column_config.NumberColumn(format="%,.0f"), "From spot %": st.column_config.NumberColumn(format="%+.1f%%")}, **_stretch(st.dataframe))
    st.caption("Out-of-the-money calls (at or above the forward) and puts (at or below it) within one expected move, that traded today at a price of at least ₹0.15, ranked by volume. "
               "This shows where trading actually happens. It is not a suggestion to buy or sell anything.")


def render():
    view = ui.load_snapshot()
    folder = ui.data_dir() / "fno"
    stt = fno_files.status(folder, view.meta, ui.db_path(), ui.now())
    if stt["state"] in ("missing", "corrupt", "incompatible"):
        _problem(stt)
        return
    if stt["state"] == "behind":
        st.warning(stt["message"] + " Run `" + BUILD_CMD + "` to refresh them.")
    built = stt["meta"]["built_at"]
    hist = fno_data.history(str(folder), built)
    universe = view.universe
    choices = T.instrument_choices(hist["stock_code"].unique(), universe, tables.display_name)
    by_symbol = {sym: (code, label) for code, sym, label in choices}
    symbols = [sym for _, sym, _ in choices]
    if not symbols:
        st.info("No option chain is stored yet.")
        return
    req = st.session_state.pop("fm_request", None)
    if req in by_symbol:
        st.session_state["fm_symbol"] = req
    if st.session_state.get("fm_symbol") not in by_symbol:
        st.session_state["fm_symbol"] = "NIFTY" if "NIFTY" in by_symbol else symbols[0]
    top = st.columns([3, 2.2, 2.6, 1.8])
    with top[0]:
        st.selectbox("Instrument", symbols, key="fm_symbol", format_func=lambda s: by_symbol.get(s, (None, str(s)))[1])
    sym = st.session_state["fm_symbol"]
    code = by_symbol[sym][0]
    strikes = fno_data.strikes(str(folder), built, code)
    if strikes.empty:
        st.info(f"No strike-level data is stored for {sym}: only its chain summaries are.")
        return
    days = sorted(pd.to_datetime(strikes["snapshot_date"]).dt.normalize().unique(), reverse=True)
    day_labels = {pd.Timestamp(d): f"{pd.Timestamp(d):%d %b %Y}" for d in days}
    if st.session_state.get("fm_day") not in day_labels:
        st.session_state["fm_day"] = pd.Timestamp(days[0])
    with top[1]:
        st.selectbox("Snapshot day", list(day_labels), key="fm_day", format_func=lambda d: day_labels.get(d, str(d)[:10]))
    day = st.session_state["fm_day"]
    summ = hist[(hist["stock_code"].astype(str) == code) & (pd.to_datetime(hist["snapshot_date"]).dt.normalize() == pd.Timestamp(day))]
    exps = T.expiry_choices(summ)
    elabels = dict(exps)
    if not exps:
        st.info("No chain is stored for this instrument on that day.")
        return
    if st.session_state.get("fm_expiry") not in elabels:
        st.session_state["fm_expiry"] = pd.Timestamp(M.default_expiry(summ))
    with top[2]:
        st.selectbox("Expiry", list(elabels), key="fm_expiry", format_func=lambda e: elabels.get(e, str(e)[:10]))
    with top[3]:
        st.write("")
        nav.open_button("stock360", "Open in Stock 360", "fm_open_360", s360_request=sym)
    ctx = T.build_context(hist, strikes, code, day, st.session_state["fm_expiry"])
    if ctx is None:
        st.info("No chain is stored for this selection.")
        return
    r = ctx["row"]
    for level, text in T.banners(ctx):
        getattr(st, level)(text)
    m = st.columns(6)
    m[0].metric("Spot", M.fmt_level(ctx["spot"]))
    m[1].metric("Forward", M.fmt_level(ctx["forward"]), f"{r['forward_basis_pct'] * 100:+.2f}% vs spot" if pd.notna(r["forward_basis_pct"]) else None, delta_color="off")
    m[2].metric("At-the-money volatility", "–" if pd.isna(r["atm_iv"]) else f"{r['atm_iv'] * 100:.1f}%")
    m[3].metric("Expected move (1 s.d.)", "–" if not math.isfinite(ctx["em_pct"]) else f"±{ctx['em_pct'] * 100:.1f}%")
    m[4].metric("Range implied by expiry", "–" if not math.isfinite(ctx["em_pct"]) else f"{M.fmt_level(ctx['forward'] * (1 - ctx['em_pct']))} – {M.fmt_level(ctx['forward'] * (1 + ctx['em_pct']))}")
    m[5].metric("Days to expiry", f"{int(r['dte'])}")
    st.badge(f"Volatility quality: {ctx['quality']}", color=QUALITY_COLOUR[ctx["quality"]])
    with st.container(border=True):
        st.markdown("**What the chain shows**")
        for line in ctx["facts"]:
            st.markdown("- " + line)
        if not ctx["facts"]:
            st.caption("Nothing to report for this chain.")
    tabs = st.tabs(["Levels and open interest", "Change in open interest", "Volatility", "Futures", "Strikes that trade"])
    with tabs[0]:
        _tab_levels(ctx)
    with tabs[1]:
        _tab_change(ctx)
    with tabs[2]:
        _tab_vol(ctx)
    with tabs[3]:
        _tab_futures(view, str(folder), built, code)
    with tabs[4]:
        _tab_trades(ctx)
    st.caption("The chain was read from the end-of-day snapshot stored on " + f"{pd.Timestamp(ctx['day']):%d %b %Y}. Nothing on this page is a forecast, a signal or advice; "
               "the expected move is the spread of outcomes the option prices imply, not a direction.")
