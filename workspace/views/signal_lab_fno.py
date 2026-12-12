"""Workspace page: Signal Lab, F&O features (roadmap Phase 5). It sits BESIDE your Signal Lab page and changes nothing there. It answers three questions honestly:

  1. COVERAGE   how many of your logged signals fall on a day whose option chain is stored (the F&O features exist only from the first stored chain day, so older signals are left out), and is that enough
                to train on (the same thresholds as the Signal Lab: 60 trading days, 300 labelled signals, 40 of each outcome)?
  2. DO THE F&O FEATURES ADD ANYTHING?   Only when you press the button, and only when there is enough data: a walk-forward test of the price features alone against the price features plus the F&O features
                (open-interest buildup and streak, put/call ratio trend, basis, IV rank, distance to the OI walls, days to expiry), on the same signals and folds, with a bootstrap check that the difference is not chance.
  3. IN WHICH REGIMES?   the out-of-sample results split by trending, range-bound and volatile days (the roadmap: signals only show in regimes where testing proved they work), and which features the model used.

It will say 'not enough data' for weeks, by design. An 'edge candidate' is still not permission to trade: your roadmap requires 4 to 8 weeks of paper trading. This page scores no signal and places no order.
It only reads (files and the database, read-only); the one thing it writes is a cache of each day's chain figures in data/fno_cache/ so that later runs only work out the new days."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from workspace.views import _fno as F
from workspace.views import _support as sp

K = "wx_"
HISTORY_DAYS = 500
DISCLAIMER = ("Tests of whether the F&O features help a model beyond the price features, not trading advice. The thresholds are assumptions made before seeing your data. Even an 'edge candidate' needs "
              "4 to 8 weeks of paper trading (roadmap principle 4) before it may influence a real trade.")


@st.cache_data(show_spinner="Working out each day's F&O features (the first time takes a while; later runs only work out the new days) ...", max_entries=2)
def _daily(path: str, mtime_ns: int, cache_dir: str, history_days: int) -> pd.DataFrame:
    from core import fno_features as FF
    d = F.load(path, mtime_ns, history_days)
    return FF.daily_table(d["chains"], d["futures"], cache_file=Path(cache_dir) / "daily_metrics.parquet")


@st.cache_data(show_spinner="Working out the outcomes of your signals ...", max_entries=4)
def _prepared(path: str, mtime_ns: int, n_signal_files: int, horizon: int, history_days: int) -> dict:
    from workspace.views import signal_lab as SLV
    d = F.load(path, mtime_ns, history_days)
    signals = sp.read_signals(sp.data_dir())
    signals, unmatched = SLV.align_symbols(signals, set(d["candles"]["symbol"].astype(str)), d["symbols"])
    P = SLV.prepare(signals, d["candles"], horizon)
    P["unmatched"] = unmatched
    return P


def _count_signal_files() -> int:
    folder = sp.data_dir() / "signals"
    return len(list(folder.glob("signals_*.parquet"))) if folder.is_dir() else 0


def render():
    sp.use_scripts_path()
    from core import fno_features as FF
    from core import signal_lab as L
    from workspace.views import signal_lab as SLV
    st.subheader("Signal Lab: F&O features")
    st.caption(DISCLAIMER)
    signals = sp.read_signals(sp.data_dir())
    if signals.empty:
        st.info(f"No signals are logged yet in {sp.data_dir() / 'signals'}. The Screener's daily signal log (written by build_snapshot.py) is what this page learns from.")
        return
    missing = [c for c in SLV.REQUIRED if c not in signals.columns]
    if missing:
        st.error(f"The signal log has no column {', '.join(missing)}, so outcomes can not be worked out. Columns found: {', '.join(map(str, signals.columns))}.")
        return
    db, mtime = F.database()
    if not db.exists():
        st.warning(f"There is no database at {db}, so there are no option chains or candles to read.")
        return
    data = F.load(str(db), mtime, HISTORY_DAYS)
    if data["error"]:
        st.error(data["error"])
        return
    if not len(data["chains"]):
        problem = F.missing_text(data["report"])
        st.info("No end-of-day option chains could be read" + (f": {problem}." if problem else " (the table holds none yet).") + " Run  python scripts/fno_tools.py describe  in a terminal and paste what it says if this is unexpected.")
        return
    if data["candles"].empty:
        st.warning("The database holds no daily candles, so the outcomes of the signals can not be worked out.")
        return
    horizon_name = st.selectbox("How long a signal has to prove itself", list(L.HORIZONS), index=1, format_func=lambda k: f"{k.replace('_', ' ')} ({L.HORIZONS[k]} trading day{'s' if L.HORIZONS[k] > 1 else ''})", key=K + "horizon")
    horizon = L.HORIZONS[horizon_name]
    P = _prepared(str(db), mtime, _count_signal_files(), horizon, HISTORY_DAYS)
    daily = _daily(str(db), mtime, str(sp.data_dir() / "fno_cache"), HISTORY_DAYS)
    df = FF.attach(P["df"], daily)
    cov = FF.coverage(df)
    chain_days = pd.to_datetime(data["chains"]["date"]).dt.normalize().nunique()

    top = st.columns(5)
    top[0].metric("Signals logged", cov["signals"])
    top[1].metric("Days with a stored chain", chain_days)
    top[2].metric("Signals with F&O data", cov["with_fno"])
    top[3].metric("...of which have an outcome", cov["labelled_with_fno"])
    top[4].metric("Share with F&O data", f"{cov['share'] * 100:.0f}%")
    if P.get("unmatched"):
        st.caption(f"{P['unmatched']} signal symbol(s) match no candles and are treated as unknown.")
    c_first, c_last = pd.to_datetime(data["chains"]["date"]).min(), pd.to_datetime(data["chains"]["date"]).max()
    st.caption(f"Option chains are stored from {c_first:%d %b %Y} to {c_last:%d %b %Y}. The F&O features exist only from there, so earlier signals are left out of this page (the Signal Lab page still uses them).")
    if cov["with_fno"] == 0:
        st.info("None of your logged signals falls on a day with a stored option chain (or within 3 days after one), so there is nothing to test yet. It starts working by itself as signals and chains accumulate.")
        return
    sub = df[df["f_gap_days"].notna()].reset_index(drop=True)
    ready = L.readiness(sub["label"], sub["date"])
    st.progress(float(ready["progress"]), text=f"Progress towards the thresholds, counting only signals with F&O data: {ready['progress'] * 100:.0f}%")
    th = ready["thresholds"]
    st.write(f"{ready['text']} Needed: {th['days']} trading days with a known outcome (have {ready['n_days']}), {th['labelled']} signals with a known outcome (have {ready['n_labelled']}), "
             f"{th['per_class']} that hit the target (have {ready['n_targets']}) and {th['per_class']} that did not (have {ready['n_non_targets']}).")
    if not ready["ready"]:
        st.info("The comparison is switched off until the thresholds above are met. Training a model on this little data would only find patterns that are not there.")
    if st.button("Run the comparison", disabled=not ready["ready"], key=K + "run"):
        with st.spinner("Training and testing on data the models have never seen ..."):
            price_cols = [c for c in L.FEATURES if c in sub.columns]
            base, both = FF.compare_models(sub, price_cols, FF.FNO_FEATURES)
            value = FF.fno_value(base, both)
            verdict = FF.fno_verdict(both, value, ready)
            regime_frame = P["regime"]["regime"] if P.get("regime") is not None else None
            regimes = FF.regime_breakdown(both["oof"], regime_frame) if regime_frame is not None and len(both["oof"]) else None
            model, _ = L.train_final(sub, price_cols + FF.FNO_FEATURES)
            importance = FF.feature_importance(model, price_cols + FF.FNO_FEATURES)
            st.session_state[K + "result"] = {"value": value, "verdict": verdict, "regimes": regimes, "importance": importance, "horizon": horizon_name, "n": int(len(sub))}
    out = st.session_state.get(K + "result")
    if not (out and out["horizon"] == horizon_name and ready["ready"]):
        return
    value, verdict = out["value"], out["verdict"]
    if verdict["verdict"] == "edge_candidate" and verdict["fno_adds_value"]:
        st.success("EDGE CANDIDATE: every test was passed on data the model had not seen. " + verdict["message"])
    elif verdict["verdict"] == "edge_candidate":
        st.info("EDGE CANDIDATE, BUT NOT FROM THE F&O FEATURES. " + verdict["message"])
    else:
        st.info("NO EDGE FOUND. " + verdict["message"])
    lift_text = "n/a" if pd.isna(value["lift_pooled"]) else f"{value['lift_pooled']:+.3f}"
    low_text = "n/a" if pd.isna(value["lift_lower"]) else f"{value['lift_lower']:+.3f}"
    st.markdown(f"**Do the F&O features add anything? {'YES' if value['adds_value'] else 'NO'}.** Mean AUC lift over {value['n_folds']} folds: "
                f"{'n/a' if pd.isna(value['mean_lift']) else format(value['mean_lift'], '+.3f')}; lift in {'n/a' if pd.isna(value['share_of_folds_with_lift']) else format(value['share_of_folds_with_lift'] * 100, '.0f') + '%'} of the folds; "
                f"pooled lift {lift_text}, and its pessimistic end (a bootstrap over whole stretches of days) {low_text}. Both the folds and the pessimistic end must clear the minimum of {FF.LIFT_MIN:+.2f}.")
    if len(value["table"]):
        st.markdown("**AUC fold by fold** (each fold is tested on dates after everything it was trained on)")
        sp.show_table(st, value["table"].round(4).rename(columns={"fold": "Fold", "auc_price": "Price features only", "auc_fno": "Price + F&O", "lift": "Lift"}))
    if verdict["figures"]:
        sp.show_table(st, pd.DataFrame([{"test": k.replace("_", " "), "value": round(x, 4) if isinstance(x, float) else x} for k, x in verdict["figures"].items()]))
    st.markdown("**By market regime** (the roadmap: signals only show in regimes where testing proved they work)")
    if out["regimes"] is None:
        st.write("The regime can not be worked out: the NIFTY daily candles were not found or there are too few.")
    else:
        rb = out["regimes"]
        sp.show_table(st, rb["table"].round(4).rename(columns={"regime": "Regime", "signals": "Signals", "hit_rate": "Hit rate", "auc": "AUC", "expectancy_top30": "Top-30% expectancy (R)", "status": "Status"}))
        st.caption(f"'works' = at least {FF.REGIME_MIN_N} signals and an AUC of at least {L.AUC_MIN}; 'too_few' = fewer signals than that, so nothing can be said. Regimes that work: " + (", ".join(rb["allowed"]) if rb["allowed"] else "none yet") + ".")
    if len(out["importance"]):
        st.markdown("**Which features the model used most** (by how much each improved it)")
        sp.show_table(st, out["importance"].head(12).round(4).rename(columns={"feature": "Feature", "importance": "Share of the model's gain"}))
    st.caption("No score is shown for any signal on this page; the Signal Lab page shows scores only for a model that passed every test.")
