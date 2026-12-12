"""Workspace page: Strategy Desk (roadmap Phase 6). Which kind of position suits the situation (your roadmap's table), and what it would look like on the latest option chain: the legs and their prices, the
net cash, the largest profit and loss, the break-evens, the model probability of profit, the charges, a margin guide and the payoff at expiry. Or, without a chain, the same figures for legs you type.

ADVISORY ONLY. It never places an order. The picker's rules have not been walk-forward tested (roadmap principle 4); the probability of profit is a model figure; the charges and the margin are estimates. The
mathematics is in core/opt_greeks.py and core/opt_strategy.py, which say what each figure means and what it ignores."""
from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd
import streamlit as st

from core import opt_greeks as G
from core import opt_strategy as S
from workspace.views import _support as sp

K = "ws_"
DISCLAIMER = ("Advisory only: this page never places an order. The picker's rules are untested assumptions (roadmap principle 4), the probability of profit is a model figure, and the charges and margin are estimates - "
              "check them against your contract note and your broker's margin calculator.")


def money(v) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "-"
    if isinstance(v, float) and math.isinf(v):
        return "unlimited" if v > 0 else "unlimited loss"
    return f"{'-' if v < 0 else ''}Rs {abs(v):,.0f}"


def chain_from_files(C, data, day, underlying, expiry):
    """(chain table, spot, time of the poll) for the latest poll of one underlying and expiry, from the files scripts/intraday.py writes."""
    chains, _ = C.load_day(data, day)
    c = chains[(chains["underlying"] == underlying) & (chains["expiry"] == expiry)]
    if not len(c):
        raise S.StrategyError("no chain is stored for that underlying and expiry")
    last = c["polled_at"].max()
    c = c[c["polled_at"] == last]
    spots = c["n_spot"].dropna()
    spots = spots[spots > 0]
    if not len(spots):
        raise S.StrategyError("the stored chain has no spot price, so a position can not be priced from it")
    return pd.DataFrame({"strike": c["n_strike"], "side": c["side"], "ltp": c["n_ltp"]}).reset_index(drop=True), float(spots.median()), pd.Timestamp(last).to_pydatetime()


def payoff_chart(legs, spot, iv, T):
    em = G.expected_move(spot, iv, T * 365.0) if (iv and T > 0) else spot * 0.05
    em = em if em > 0 else spot * 0.05
    lo, hi = max(spot - 4 * em, 1.0), spot + 4 * em
    xs = np.linspace(lo, hi, 241)
    return pd.DataFrame({"Profit or loss at expiry (Rs)": G.strategy_payoff(legs, xs)}, index=pd.Index(np.round(xs, 2), name="Spot at expiry"))


def legs_table(legs, sources=None) -> pd.DataFrame:
    return pd.DataFrame([{"leg": f"{'BUY' if l.side == 1 else 'SELL'} {l.k}" + (f" {l.strike:g}" if l.k != "FUT" else ""), "price": round(l.price, 2), "units": int(l.qty), "price from": (sources[i] if sources else "typed")} for i, l in enumerate(legs)])


def show_option_position(pos, spot, T, iv):
    m = pos["metrics"]
    st.markdown("**Legs**")
    sp.show_table(st, legs_table(pos["legs"], pos["sources"]))
    a = st.columns(4)
    a[0].metric("Net cash at the start", ("credit " if m["net_cash"] >= 0 else "debit ") + money(abs(m["net_cash"])))
    a[1].metric("Largest profit", money(m["max_profit"]))
    a[2].metric("Largest loss", money(m["max_loss"]))
    a[3].metric("Probability of profit (model)", "-" if m["pop"] is None else f"{m['pop'] * 100:.0f}%")
    b = st.columns(4)
    b[0].metric("Break-even(s)", ", ".join(f"{x:,.0f}" for x in m["break_evens"]) or "none")
    b[1].metric("Risk : reward", "-" if m["risk_reward"] is None else f"1 : {m['risk_reward']:.2f}")
    b[2].metric("Charges (estimate)", money(m["charges"]))
    b[3].metric("Margin guide", "ask your broker" if m["margin"]["amount"] is None else money(m["margin"]["amount"]))
    st.caption(f"After charges: largest profit {money(m['max_profit_after_charges'])}, largest loss {money(m['max_loss_after_charges'])}. Margin: {m['margin']['basis']}.")
    st.line_chart(payoff_chart(pos["legs"], spot, iv, T))


def show_futures_position(plan):
    m = plan["metrics"]
    st.markdown("**Position**")
    sp.show_table(st, legs_table(plan["legs"], plan["sources"]))
    a = st.columns(4)
    a[0].metric("Stop", f"{plan['stop']:,.1f}")
    a[1].metric("Target", f"{plan['target']:,.1f}")
    a[2].metric("Loss at the stop", money(m["loss_at_stop"]))
    a[3].metric("Profit at the target", money(m["profit_at_target"]))
    st.caption(f"Expected move over the holding period: {plan['expected_move']:,.1f}. After charges (estimate {money(m['charges'])}): loss at the stop {money(m['loss_at_stop_after_charges'])}, profit at the target {money(m['profit_at_target_after_charges'])}. "
               f"Margin: {m['margin']['basis']} (about {money(m['margin']['amount'])}). The stop is mandatory.")


def _stored_vix():
    """The newest India VIX saved by scripts/market_eod.py vix, as (value, date), or None."""
    try:
        from core import market_eod
        return market_eod.latest_vix(sp.data_dir())
    except Exception:                                                # noqa: BLE001
        return None


def render():
    sp.use_scripts_path()
    st.subheader("Strategy Desk")
    st.caption(DISCLAIMER)
    mode = st.radio("Where do the prices come from?", ["Latest intraday chain", "I type the legs myself"], horizontal=True, key=K + "mode")
    if mode == "I type the legs myself":
        manual()
        return
    import intraday_calc as C
    data = sp.data_dir()
    days = C.list_days(data)
    if not days:
        st.info(f"No intraday chain is stored yet in {data / 'intraday'}, so there is nothing to price from. Start the poller (python scripts/intraday.py run) or choose 'I type the legs myself' above.")
        return
    c = st.columns(3)
    day = c[0].selectbox("Day", days, format_func=lambda d: f"{d:%a %d %b %Y}", key=K + "day")
    _, summary = C.load_day(data, day)
    inst = C.instruments(summary)
    if not inst:
        st.warning("The files of that day hold no readable polls yet.")
        return
    underlying = c[1].selectbox("Underlying", sorted(inst), key=K + "u")
    expiry = c[2].selectbox("Expiry", inst[underlying], key=K + "e")
    try:
        chain, spot, polled = chain_from_files(C, data, day, underlying, expiry)
    except S.StrategyError as e:
        st.error(str(e))
        return
    exp_date = date.fromisoformat(expiry)
    d = st.columns(5)
    r = d[0].number_input("Interest rate %", 0.0, 20.0, G.RATE * 100, 0.1, key=K + "r") / 100.0
    lot_default = G.LOT_SIZES.get(str(underlying).upper(), 1)
    lot = int(d[1].number_input("Lot size", 1, 100000, int(lot_default), 1, key=K + f"lot_{underlying}"))
    lots = int(d[2].number_input("Lots", 1, 500, 1, 1, key=K + "lots"))
    width = int(d[3].selectbox("Spread width (strikes)", [1, 2, 3, 4, 5], index=1, key=K + "width"))
    short_delta = d[4].slider("Short strike delta", 0.10, 0.40, S.SHORT_DELTA, 0.01, key=K + "delta")
    if str(underlying).upper() not in G.LOT_SIZES:
        st.warning(f"The lot size of {underlying} is not known to this page (stock lot sizes differ and change): type it above and check it against the exchange's contract list.")
    T = G.years_to_expiry(polled, exp_date)
    st.write(f"{underlying} spot {spot:,.1f} at {polled:%a %d %b %H:%M}; expiry {exp_date:%a %d %b %Y} ({T * 365:.1f} days left).")
    if T <= 0:
        st.error("That expiry has already passed at the time of this chain.")
        return
    iv = S.atm_iv(chain, spot, T, r)
    with st.expander("Implied volatility and Greeks around the money", expanded=False):
        tab = S.chain_table(chain, spot, T, r, fallback_iv=iv)
        step = S.strike_step(sorted(set(tab["strike"]))) if tab["strike"].nunique() > 1 else 50.0
        near = tab[(tab["strike"] - spot).abs() <= 5 * step][["strike", "side", "ltp", "iv", "delta", "gamma", "theta", "vega"]].round(4)
        sp.show_table(st, near)
    st.markdown("**The situation** (the picker follows your roadmap's table)")
    e = st.columns(4)
    use_rank = e[0].checkbox("I know the IV rank", key=K + "userank")
    rank = e[0].number_input("IV rank (0-100)", 0.0, 100.0, 50.0, 1.0, key=K + "rank", disabled=not use_rank)
    rv = e[1].number_input("Realised volatility % (0 = unknown)", 0.0, 200.0, 0.0, 0.5, key=K + "rv")
    stored = _stored_vix()
    vix = e[2].number_input("India VIX (0 = unknown)", 0.0, 100.0, float(stored[0]) if stored else 0.0, 0.5, key=K + "vix",
                            help=(f"Stored: {stored[0]:.2f} on {stored[1]:%d %b %Y}" if stored else "Run  python scripts/market_eod.py vix  to store India VIX"))
    iv_state = S.pick_iv_state(iv, iv_rank=rank if use_rank else None, vix=vix if vix > 0 else None, realised_vol=rv / 100.0 if rv > 0 else None)
    e[3].metric("IV level", f"{iv_state}" + ("" if iv is None else f" (ATM {iv * 100:.1f}%)"))
    f = st.columns(5)
    regime = f[0].selectbox("Regime", list(S.REGIMES), index=list(S.REGIMES).index("unknown"), key=K + "regime")
    signal = f[1].selectbox("Signal", list(S.SIGNALS), index=list(S.SIGNALS).index("neutral"), format_func=lambda x: x.replace("_", " "), key=K + "signal")
    buildup = f[2].selectbox("OI buildup", list(S.BUILDUPS), index=len(S.BUILDUPS) - 1, format_func=lambda x: x.replace("_", " "), key=K + "buildup")
    streak = int(f[3].number_input("Buildup streak (days)", 0, 60, 0, 1, key=K + "streak"))
    conflict = f[4].checkbox("The signals conflict", key=K + "conflict")
    decision = S.pick_strategy(S.Context(iv_state=iv_state, regime=regime, signal=signal, buildup=buildup, streak=streak, conflict=conflict))
    st.markdown(f"### Suggestion: {'NO TRADE' if decision.name == 'no_trade' else decision.name.replace('_', ' ').upper()}  <small>(rule {decision.rule})</small>", unsafe_allow_html=True)
    for x in decision.reasons:
        st.markdown("- " + x)
    for x in decision.cautions:
        st.caption(x)
    options = ["Follow the suggestion"] + list(S.STRATEGIES)
    choice = st.selectbox("Or look at another position on this chain", options, format_func=lambda x: x.replace("_", " "), key=K + "override")
    name = decision.name if choice == "Follow the suggestion" else choice
    if name == "no_trade":
        st.info("No position is shown because the rules say no trade. Pick one above to look at it anyway.")
        return
    try:
        if name.startswith("futures"):
            if iv is None:
                raise S.StrategyError("a futures plan needs a volatility and the chain gave none")
            days_hold = st.number_input("Days you intend to hold", 1.0, 30.0, 5.0, 1.0, key=K + "hold")
            plan = S.futures_plan(1 if name == "futures_long" else -1, spot, iv, days_hold, lots, lot)
            show_futures_position(plan)
        else:
            pos = S.build(name, chain, spot, T, lots, lot, width_steps=width, r=r, iv=iv, short_delta=short_delta)
            show_option_position(pos, spot, T, iv)
    except (S.StrategyError, ValueError) as ex:
        st.error(f"This position could not be built: {ex}")


def manual():
    """Legs typed by hand: no chain needed."""
    c = st.columns(4)
    spot = c[0].number_input("Spot", 1.0, 1000000.0, 25800.0, 50.0, key=K + "m_spot")
    iv = c[1].number_input("Volatility % (for the probability of profit)", 1.0, 300.0, 15.0, 0.5, key=K + "m_iv") / 100.0
    days = c[2].number_input("Days to expiry", 0.1, 400.0, 7.0, 0.5, key=K + "m_days")
    lot = int(c[3].number_input("Lot size", 1, 100000, 65, 1, key=K + "m_lot"))
    default = pd.DataFrame({"kind": ["CE", "CE"], "side": ["BUY", "SELL"], "strike": [25800.0, 25900.0], "price": [150.0, 100.0], "lots": [1, 1]})
    edited = st.data_editor(default, num_rows="dynamic", key=K + "m_legs", column_config={"kind": st.column_config.SelectboxColumn("kind", options=["CE", "PE", "FUT"]), "side": st.column_config.SelectboxColumn("side", options=["BUY", "SELL"])})
    legs = []
    try:
        for _, x in edited.dropna(subset=["kind", "side", "price", "lots"]).iterrows():
            legs.append(G.Leg(str(x["kind"]), 1 if str(x["side"]).upper() == "BUY" else -1, 0.0 if str(x["kind"]) == "FUT" else float(x["strike"]), float(x["price"]), float(x["lots"]) * lot))
        if not legs:
            st.info("Add at least one leg above.")
            return
        T = days / 365.0
        pos = {"legs": legs, "sources": None, "metrics": S.evaluate(legs, spot, T, iv)}
        show_option_position(pos, spot, T, iv)
    except (ValueError, TypeError) as ex:
        st.error(f"A leg is not valid: {ex}")
