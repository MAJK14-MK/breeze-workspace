"""Workspace page: Signal Lab (roadmap Phase 5). It answers one question honestly: is there enough logged and labelled data for a model to learn from, and if so, does a model that is tested only on data it
never saw beat your rules? It shows the market regime today, how many signals have a known outcome, how far that is from the thresholds (60 trading days, 300 labelled signals, 40 of each outcome), and - only
when the thresholds are met and you press the button - a walk-forward test with its verdict.

It will say 'not enough data' for weeks, by design (your roadmap: the AI score comes after about three months). Even an 'edge candidate' verdict is not permission to trade: the roadmap still requires 4 to 8
weeks of paper trading. No score is shown for any signal unless the test is passed. It only reads files and the database (read-only) and never places an order."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from workspace.views import _support as sp

K = "wl_"


@st.cache_data(show_spinner="Reading the daily candles ...", max_entries=2)
def _candles(path: str, mtime_ns: int) -> pd.DataFrame:
    """The daily candles, read once per version of the database file (the file's modification time is part of the cache key, so a new download refreshes it)."""
    return sp.read_candles(path)


DISCLAIMER = ("These are tests of whether a model has learned anything real, not trading advice. The thresholds are assumptions made before seeing your data; an 'edge candidate' still needs 4 to 8 weeks of paper "
              "trading (roadmap principle 4) before it may influence a real trade.")
REQUIRED = ["symbol", "close", "stop", "t1"]


def symbol_map(db) -> dict:
    """{NSE symbol: Breeze code} from the instruments table (read-only); empty when it can not be read."""
    try:
        import duckdb
        con = duckdb.connect(str(db), read_only=True)
        try:
            return {str(a): str(b) for a, b in con.execute("SELECT nse_symbol, breeze_code FROM instruments").fetchall() if a and b}
        finally:
            con.close()
    except Exception:                                                # noqa: BLE001
        return {}


def align_symbols(signals: pd.DataFrame, candle_symbols: set, mapping: dict):
    """Make the signals' symbols match the candles' codes. If most already match they are left alone; otherwise the NSE symbol is mapped to the Breeze code. Returns (signals, unmatched count)."""
    s = signals.copy()
    syms = set(s["symbol"].astype(str))
    if syms and len(syms & candle_symbols) >= 0.5 * len(syms):
        return s, len(syms - candle_symbols)
    s["symbol"] = s["symbol"].astype(str).map(lambda x: mapping.get(x, x))
    return s, len(set(s["symbol"]) - candle_symbols)


def prepare(signals: pd.DataFrame, candles: pd.DataFrame, horizon: int):
    """Everything the page needs from the logged signals and the daily candles: the labelled table (features and labels), the regime frame and the readiness. Pure: no screen."""
    from core import signal_lab as L
    labels = L.build_labels(signals, candles, horizon)
    nifty = candles[candles["symbol"] == "NIFTY"].sort_values("date").set_index("date")["close"] if "NIFTY" in set(candles["symbol"]) else None
    regime = L.classify_regime(nifty) if nifty is not None and len(nifty) > 30 else None
    wide = candles.pivot_table(index="date", columns="symbol", values="close")
    breadth = L.breadth_above_ma(wide, 20) if len(wide) else None
    feats, smap = L.build_features(signals, candles, regime=regime, market_close=nifty, breadth=breadth)
    df = pd.concat([signals.reset_index(drop=True), labels.reset_index(drop=True), feats.drop(columns=["date", "symbol"]).reset_index(drop=True)], axis=1)
    return {"df": df, "labels": labels, "regime": regime, "readiness": L.readiness(labels["label"], signals["date"]), "setup_map": smap, "nifty": nifty}


def render():
    sp.use_scripts_path()
    from core import signal_lab as L
    st.subheader("Signal Lab")
    st.caption(DISCLAIMER)
    data, db = sp.data_dir(), sp.db_path()
    signals = sp.read_signals(data)
    if signals.empty:
        st.info(f"No signals are logged yet in {data / 'signals'}. The Screener's daily signal log (written by build_snapshot.py) is what this page learns from.")
        return
    missing = [c for c in REQUIRED if c not in signals.columns]
    if missing:
        st.error(f"The signal log has no column {', '.join(missing)}, so outcomes can not be worked out. Columns found: {', '.join(map(str, signals.columns))}.")
        return
    if not db.exists():
        st.warning(f"There is no database at {db}, so the daily candles (needed for the outcomes) can not be read.")
        return
    try:
        candles = _candles(str(db), db.stat().st_mtime_ns)
    except Exception as e:                                           # noqa: BLE001
        st.error(f"The daily candles could not be read ({type(e).__name__}: {str(e)[:100]}). Close any script that has the database open and press R.")
        return
    if candles.empty:
        st.warning("The database holds no daily candles.")
        return
    signals, unmatched = align_symbols(signals, set(candles["symbol"].astype(str)), symbol_map(db))
    horizon_name = st.selectbox("How long a signal has to prove itself", list(L.HORIZONS), index=1, format_func=lambda k: f"{k.replace('_', ' ')} ({L.HORIZONS[k]} trading day{'s' if L.HORIZONS[k] > 1 else ''})", key=K + "horizon")
    horizon = L.HORIZONS[horizon_name]
    P = prepare(signals, candles, horizon)
    ready, labels = P["readiness"], P["labels"]
    if unmatched:
        st.caption(f"{unmatched} signal symbol(s) could not be matched to candles and are treated as unknown.")

    top = st.columns(5)
    top[0].metric("Days of signals", int(signals["date"].nunique()))
    top[1].metric("Signals logged", len(signals))
    top[2].metric("With a known outcome", ready["n_labelled"])
    top[3].metric("Hit the target", ready["n_targets"])
    top[4].metric("Did not", ready["n_non_targets"])
    st.progress(float(ready["progress"]), text=f"Progress towards the thresholds: {ready['progress'] * 100:.0f}%")
    th = ready["thresholds"]
    st.write(f"{ready['text']} Needed: {th['days']} trading days with a known outcome (have {ready['n_days']}), {th['labelled']} signals with a known outcome (have {ready['n_labelled']}), "
             f"{th['per_class']} that hit the target (have {ready['n_targets']}) and {th['per_class']} that did not (have {ready['n_non_targets']}).")
    if not ready["ready"] and ready["n_days"] > 0:
        st.caption(f"At one logged day per trading day, about {max(th['days'] - ready['n_days'], 0)} more trading days are needed for the days threshold alone.")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Market regime** (from the NIFTY daily candles)")
        reg = P["regime"]
        if reg is None:
            st.write("The regime can not be worked out: the NIFTY daily candles were not found or there are too few.")
        else:
            last = reg.iloc[-1]
            st.metric("Today's regime", str(last["regime"]).replace("_", " "))
            st.caption(f"Efficiency ratio {last['er']:.2f} (trending from {L.ER_TREND:.2f}); volatility rank {last['rv_pct'] * 100:.0f}% of the last year (volatile from {L.VOL_PCT_HI * 100:.0f}%)." if pd.notna(last["er"]) and pd.notna(last["rv_pct"]) else "Not enough history yet for the regime.")
    with c2:
        st.markdown("**Outcomes so far**")
        counts = labels["outcome"].value_counts().rename_axis("outcome").reset_index(name="signals")
        sp.show_table(st, counts)

    if not ready["ready"]:
        st.info("The walk-forward test is switched off until the thresholds above are met. Training a model on this little data would only find patterns that are not there.")
    if st.button("Run the walk-forward test", disabled=not ready["ready"], key=K + "run"):
        with st.spinner("Training and testing on data the model has never seen ..."):
            res = L.walk_forward(P["df"], [f for f in L.FEATURES if f in P["df"].columns])
            st.session_state[K + "result"] = {"res": res, "verdict": L.verdict(res, ready), "horizon": horizon_name}
    out = st.session_state.get(K + "result")
    if out and out["horizon"] == horizon_name and ready["ready"]:
        v, res = out["verdict"], out["res"]
        if v["verdict"] == "edge_candidate":
            st.success("EDGE CANDIDATE: every test was passed on data the model had not seen. " + v["next_step"])
        else:
            st.info("NO EDGE FOUND. Tests not passed: " + "; ".join(v["failed"]))
        fig = pd.DataFrame([{"test": k.replace("_", " "), "value": (round(x, 4) if isinstance(x, float) else x)} for k, x in v["figures"].items()])
        sp.show_table(st, fig)
        st.markdown("**The folds** (each is tested on dates after everything it was trained on)")
        sp.show_table(st, res["folds"].round(4))
        if len(res["oof"]):
            cal = L.calibration_table(res["oof"]["label"], res["oof"]["p_model"])
            st.markdown("**Calibration**: of the signals the model gave about 70%, about 70% should have hit the target")
            sp.show_table(st, cal["table"].round(4))
            st.bar_chart(cal["table"].set_index("bin")[["mean_predicted", "hit_rate"]])
        if v["verdict"] == "edge_candidate":
            df = P["df"]
            feats = [f for f in L.FEATURES if f in df.columns]
            model, _ = L.train_final(df, feats)
            latest = df[df["date"] == df["date"].max()]
            if len(latest):
                scores = model.predict_proba(latest[feats])[:, 1]
                why = L.top_reasons(model, latest[feats], 3)
                st.markdown(f"**Latest signals ({df['date'].max():%a %d %b}) - for the paper-trading log, not for real trades**")
                sp.show_table(st, pd.DataFrame({"symbol": latest["symbol"].to_numpy(), "score": scores.round(3), "top reasons": ["" if why is None else ", ".join(f"{f} ({c:+.2f})" for f, c in w) for w in (why or [[]] * len(latest))]}))
        else:
            st.caption("No score is shown for any signal because the test was not passed.")
