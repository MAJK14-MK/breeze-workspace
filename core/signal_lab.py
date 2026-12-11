"""The Signal Lab's machinery (roadmap Phase 5): the market regime, the label 'did the trade hit T1 before its stop within N days?', the features known at the close of the signal day, a walk-forward test with
no leakage, a calibration check, the top reasons for a score, and a verdict that REFUSES to claim an edge unless every test is passed. Pure functions on DataFrames: no screen, no database, no Breeze.

WHY IT IS BUILT TO SAY 'NOT YET'. Your own roadmap says the AI score comes only after about three months of saved data, and your backtest of the price-only setups found no edge over a baseline. So:
  * READINESS (below) must be met before anything is trained: at least 60 trading days of signals, 300 labelled signals and 40 of each outcome.
  * THE VERDICT is 'edge_candidate' only if ALL of these hold on out-of-sample folds: the mean AUC is at least 0.55; at least 70% of the folds beat 0.5; the model beats the rules-only baseline's AUC by at
    least 0.02; the best-scoring 30% of signals earn a positive expectancy after an assumed cost AND more than the baseline's best 30%; the calibration error (ECE) is at most 0.10. Anything less is 'no_edge'.
    Even then the roadmap's last step stands: 4 to 8 weeks of paper trading before it influences a real trade. THESE THRESHOLDS ARE ASSUMPTIONS made before seeing your data.
  * NO LEAKAGE. A feature uses only candles up to and including the signal day. A label looks only at the candles AFTER it. A fold trains only on signals whose labels were already known before the test
    block starts (a gap of `purge_days` trading days). The model is scored on data it never saw.

LABEL RULES. The signal is taken at its day's close. A long has stop < close < T1 (a short the reverse); anything else is 'invalid'. The next `horizon` trading days are walked in order. If a day's range
touches both the stop and the target, the STOP counts (the order inside a day is unknown, so the unflattering reading is used). A gap through the stop fills at the open (a loss bigger than 1R); a target
fills at T1, never better. Nothing hit by the end of the horizon: 'timeout', valued at the last close; fewer days than the horizon exist yet and nothing hit: 'open' (no label yet).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

MIN_DAYS, MIN_LABELLED, MIN_PER_CLASS = 60, 300, 40
HORIZONS = {"intraday": 1, "swing": 5, "short_term": 10}
AUC_MIN, FOLDS_ABOVE_HALF_MIN, AUC_LIFT_MIN, ECE_MAX = 0.55, 0.70, 0.02, 0.10
TOP_QUANTILE, COST_R = 0.70, 0.05
ER_TREND, VOL_PCT_HI = 0.35, 0.80
REGIME_CODE = {"trending": 1, "range_bound": 0, "volatile": -1}
FO_CODE = {"supports": 1, "neutral": 0, "against": -1}
FEATURES = ["ret_1", "ret_5", "ret_20", "atr_pct", "dist_ma20_atr", "vol_ratio", "risk_pct", "reward_risk", "direction", "setup_code", "fo_code", "regime_code", "market_ret_5", "market_breadth"]


# ================================================================ regime
def efficiency_ratio(close: pd.Series, n: int = 20) -> pd.Series:
    """Kaufman's efficiency ratio: the straight-line change over n days divided by the total distance travelled. 1 = a straight line, 0 = no progress at all."""
    change = (close - close.shift(n)).abs()
    path = close.diff().abs().rolling(n).sum()
    return change / path.where(path > 0)


def realised_vol(close: pd.Series, n: int = 10) -> pd.Series:
    """The annualised standard deviation of the last n daily log returns."""
    return np.log(close).diff().rolling(n).std() * math.sqrt(252)


def classify_regime(close: pd.Series, er_n: int = 20, er_trend: float = ER_TREND, rv_n: int = 10, vol_window: int = 250, vol_pct_hi: float = VOL_PCT_HI, min_hist: int = 60) -> pd.DataFrame:
    """One row per day: er, rv, rv_pct (where today's realised volatility ranks within the last `vol_window` days) and regime. 'volatile' when rv_pct >= vol_pct_hi, else 'trending' when er >= er_trend, else
    'range_bound'; 'unknown' until there is enough history."""
    er, rv = efficiency_ratio(close, er_n), realised_vol(close, rv_n)
    rv_pct = rv.rolling(vol_window, min_periods=min_hist).apply(lambda x: float((x <= x[-1]).mean()), raw=True)
    regime = pd.Series("unknown", index=close.index, dtype=object)
    known = er.notna() & rv_pct.notna()
    regime[known & (rv_pct >= vol_pct_hi)] = "volatile"
    regime[known & (rv_pct < vol_pct_hi) & (er >= er_trend)] = "trending"
    regime[known & (rv_pct < vol_pct_hi) & (er < er_trend)] = "range_bound"
    return pd.DataFrame({"er": er, "rv": rv, "rv_pct": rv_pct, "regime": regime})


def breadth_above_ma(wide_close: pd.DataFrame, n: int = 20) -> pd.Series:
    """The share of instruments (columns) whose close is above their own n-day average, per day."""
    ma = wide_close.rolling(n).mean()
    ok = ma.notna() & wide_close.notna()
    return ((wide_close > ma) & ok).sum(axis=1) / ok.sum(axis=1).where(ok.sum(axis=1) > 0)


# ================================================================ labels
def build_labels(signals: pd.DataFrame, candles: pd.DataFrame, horizon: int) -> pd.DataFrame:
    """For each signal (columns symbol, date, close, stop, t1): outcome ('target', 'stop', 'timeout', 'open', 'invalid'), label (1 target, 0 stop or timeout, NaN open or invalid), r_multiple and days_to_exit.
    candles has symbol, date, open, high, low, close. See the module text for the rules."""
    out = pd.DataFrame({"outcome": "invalid", "label": np.nan, "r_multiple": np.nan, "days_to_exit": np.nan}, index=signals.index)
    by_sym = {s: g.sort_values("date").reset_index(drop=True) for s, g in candles.groupby("symbol")}
    for idx, sg in signals.iterrows():
        c = by_sym.get(sg["symbol"])
        close, stop, t1 = float(sg["close"]), float(sg["stop"]), float(sg["t1"])
        if c is None or not np.isfinite([close, stop, t1]).all() or t1 == close:
            continue
        d = 1 if t1 > close else -1
        risk = (close - stop) * d
        if risk <= 0:
            continue
        reward = abs(t1 - close)
        pos = int(np.searchsorted(c["date"].to_numpy(), np.datetime64(pd.Timestamp(sg["date"])), side="right"))
        win = c.iloc[pos: pos + horizon]
        res = None
        for k, bar in enumerate(win.itertuples(index=False), 1):
            stop_hit = (bar.low <= stop) if d == 1 else (bar.high >= stop)
            tgt_hit = (bar.high >= t1) if d == 1 else (bar.low <= t1)
            if stop_hit:
                fill = (bar.open if ((d == 1 and bar.open <= stop) or (d == -1 and bar.open >= stop)) else stop)
                res = ("stop", 0.0, (fill - close) * d / risk, k)
                break
            if tgt_hit:
                res = ("target", 1.0, reward / risk, k)
                break
        if res is None:
            if len(win) >= horizon:
                res = ("timeout", 0.0, (float(win["close"].iloc[-1]) - close) * d / risk, horizon)
            else:
                res = ("open", np.nan, np.nan, np.nan)
        out.loc[idx, ["outcome", "label", "r_multiple", "days_to_exit"]] = res
    return out


# ================================================================ features
def _asof(dates: pd.Series, series: pd.Series, name: str) -> np.ndarray:
    """The value of `series` (indexed by date) on the latest day at or before each date, as an array in the order of `dates`; NaN before the series starts."""
    s = series.rename(name).rename_axis("date").reset_index().sort_values("date")
    s["date"] = pd.to_datetime(s["date"])
    left = pd.DataFrame({"date": pd.to_datetime(dates).to_numpy()})
    order = np.argsort(left["date"].to_numpy(), kind="stable")
    got = pd.merge_asof(left.iloc[order].reset_index(drop=True), s, on="date", direction="backward")[name].to_numpy()
    out = np.empty(len(left))
    out[order] = got
    return out


def encode_setups(setups: pd.Series, mapping: dict | None = None):
    """Setup names as stable integers: the mapping is created from the names seen (sorted) and must be reused when scoring later signals; a name not in the mapping becomes -1."""
    m = mapping or {n: i for i, n in enumerate(sorted(setups.dropna().astype(str).unique()))}
    return setups.astype(str).map(m).fillna(-1).astype(int), m


def _indicators(g: pd.DataFrame) -> pd.DataFrame:
    g = g.sort_values("date")
    c, h, l = g["close"], g["high"], g["low"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    vol = g["volume"] if "volume" in g.columns else pd.Series(np.nan, index=g.index)
    ma = c.rolling(20).mean()
    return pd.DataFrame({"date": g["date"], "ret_1": c.pct_change(1), "ret_5": c.pct_change(5), "ret_20": c.pct_change(20), "atr_pct": atr / c, "dist_ma20_atr": (c - ma) / atr, "vol_ratio": vol / vol.rolling(20).mean()})


def build_features(signals: pd.DataFrame, candles: pd.DataFrame, regime: pd.DataFrame | None = None, market_close: pd.Series | None = None, breadth: pd.Series | None = None,
                   setup_map: dict | None = None, extra: pd.DataFrame | None = None):
    """The features of each signal, from candles up to and including the signal day only. Returns (features frame with the signal's date, symbol and the FEATURES columns, setup mapping).
    `extra` (optional) is joined on date and symbol (open-interest features, available only from the day they started to be collected: earlier days are NaN)."""
    ind = pd.concat([_indicators(g).assign(symbol=s) for s, g in candles.groupby("symbol")], ignore_index=True).sort_values("date")
    sig = signals.copy()
    sig["date"] = pd.to_datetime(sig["date"])
    sig = sig.sort_values("date")
    f = pd.merge_asof(sig[["date", "symbol"]], ind, on="date", by="symbol", direction="backward")
    f.index = sig.index
    d = np.where(sig["t1"] > sig["close"], 1, -1)
    f["direction"] = d
    f["risk_pct"] = ((sig["close"] - sig["stop"]) * d) / sig["close"]
    f["reward_risk"] = ((sig["t1"] - sig["close"]).abs()) / ((sig["close"] - sig["stop"]) * d).where(((sig["close"] - sig["stop"]) * d) > 0)
    f["setup_code"], m = encode_setups(sig["setup"], setup_map) if "setup" in sig.columns else (pd.Series(-1, index=sig.index), setup_map or {})
    f["fo_code"] = sig["fo_verdict"].astype(str).str.lower().map(FO_CODE) if "fo_verdict" in sig.columns else np.nan
    f["regime_code"] = _asof(sig["date"], regime["regime"].map(REGIME_CODE), "regime_code") if regime is not None else np.nan
    f["market_ret_5"] = _asof(sig["date"], market_close.pct_change(5), "market_ret_5") if market_close is not None else np.nan
    f["market_breadth"] = _asof(sig["date"], breadth, "market_breadth") if breadth is not None else np.nan
    if extra is not None:
        ex = extra.copy()
        ex["date"] = pd.to_datetime(ex["date"])
        cols = [c for c in ex.columns if c not in ("date", "symbol")]
        f = f.reset_index().merge(ex, on=["date", "symbol"], how="left").set_index("index").reindex(sig.index)
        f.attrs["extra_columns"] = cols
    return f.reindex(signals.index), m


# ================================================================ readiness
def readiness(labels: pd.Series, dates: pd.Series) -> dict:
    """Is there enough labelled data to train at all? Returns the counts, the thresholds, the progress towards each, and a plain sentence."""
    lab = labels.dropna()
    n_days = int(pd.to_datetime(dates[labels.notna()]).dt.normalize().nunique()) if len(lab) else 0
    n_pos, n_neg = int((lab == 1).sum()), int((lab == 0).sum())
    checks = {"days": (n_days, MIN_DAYS), "labelled": (len(lab), MIN_LABELLED), "targets": (n_pos, MIN_PER_CLASS), "non_targets": (n_neg, MIN_PER_CLASS)}
    ready = all(v >= m for v, m in checks.values())
    short = [f"{name.replace('_', ' ')}: {v} of {m}" for name, (v, m) in checks.items() if v < m]
    prog = min(v / m for v, m in checks.values())
    text = "Enough labelled data to train." if ready else "Not enough labelled data yet (" + "; ".join(short) + ")."
    return {"ready": ready, "n_days": n_days, "n_labelled": len(lab), "n_targets": n_pos, "n_non_targets": n_neg, "thresholds": {"days": MIN_DAYS, "labelled": MIN_LABELLED, "per_class": MIN_PER_CLASS}, "progress": min(prog, 1.0), "text": text}


# ================================================================ models
def make_model(kind: str = "auto", seed: int = 0, n_estimators: int = 150):
    """A gradient-boosted tree classifier with fit(X, y) and predict_proba(X). 'auto' prefers LightGBM, then XGBoost, then scikit-learn's HistGradientBoosting (all handle missing values)."""
    order = ["lightgbm", "xgboost", "sklearn"] if kind == "auto" else [kind]
    last = None
    for k in order:
        try:
            if k == "lightgbm":
                import lightgbm as lgb
                return lgb.LGBMClassifier(n_estimators=n_estimators, learning_rate=0.05, num_leaves=15, min_child_samples=20, subsample=0.8, subsample_freq=1, colsample_bytree=0.8, random_state=seed, verbose=-1, n_jobs=1), "lightgbm"
            if k == "xgboost":
                import xgboost as xgb
                return xgb.XGBClassifier(n_estimators=n_estimators, learning_rate=0.05, max_depth=4, subsample=0.8, colsample_bytree=0.8, random_state=seed, n_jobs=1, verbosity=0, eval_metric="logloss"), "xgboost"
            if k == "sklearn":
                from sklearn.ensemble import HistGradientBoostingClassifier
                return HistGradientBoostingClassifier(max_iter=n_estimators, learning_rate=0.05, max_leaf_nodes=15, random_state=seed), "sklearn"
            raise ValueError(f"unknown model kind '{kind}' (use auto, lightgbm, xgboost or sklearn)")
        except ImportError as e:
            last = e
    raise RuntimeError(f"no gradient-boosting library could be imported ({last}). Run:  pip install lightgbm")


def _auc(y, p):
    y = np.asarray(y)
    if len(set(y.tolist())) < 2:
        return float("nan")
    from sklearn.metrics import roc_auc_score
    return float(roc_auc_score(y, p))


def _baseline_scores(train: pd.DataFrame, test: pd.DataFrame, cols, label: str, prior_weight: float = 10.0) -> np.ndarray:
    """The rules-only score: the hit rate of the (setup, F&O verdict) group in the training signals, smoothed towards the overall hit rate; a group never seen gets the overall hit rate."""
    prior = float(train[label].mean())
    cols = [c for c in cols if c in train.columns]
    if not cols:
        return np.full(len(test), prior)
    g = train.groupby(cols, dropna=False)[label].agg(["sum", "count"])
    g["rate"] = (g["sum"] + prior_weight * prior) / (g["count"] + prior_weight)
    key = test[cols].apply(tuple, axis=1)
    lookup = {k if isinstance(k, tuple) else (k,): v for k, v in g["rate"].items()}
    return np.array([lookup.get(k, prior) for k in key])


def walk_forward(df: pd.DataFrame, feature_cols: list, label_col: str = "label", date_col: str = "date", n_folds: int = 5, min_train_frac: float = 0.5, purge_days: int = 5,
                 model_kind: str = "auto", seed: int = 0, baseline_cols=("setup_code", "fo_code"), min_train: int = 60) -> dict:
    """Expanding-window walk-forward. The labelled dates after the first `min_train_frac` are cut into `n_folds` blocks; each block is scored by a model trained only on signals dated at least
    `purge_days` trading days before the block starts (so every training label was already known). Returns {'oof': out-of-sample scores per signal, 'folds': per-fold metrics, 'model': name}."""
    d = df[df[label_col].notna()].copy()
    d[date_col] = pd.to_datetime(d[date_col])
    d = d.sort_values(date_col)
    dates = np.array(sorted(d[date_col].unique()))
    start = int(len(dates) * min_train_frac)
    blocks = [b for b in np.array_split(np.arange(start, len(dates)), n_folds) if len(b)]
    oof, folds, name = [], [], None
    for k, blk in enumerate(blocks):
        t0 = blk[0]
        cut = t0 - purge_days
        if cut <= 0:
            continue
        train = d[d[date_col] <= dates[cut - 1]]
        test = d[(d[date_col] >= dates[blk[0]]) & (d[date_col] <= dates[blk[-1]])]
        if len(train) < min_train or train[label_col].nunique() < 2 or not len(test):
            continue
        model, name = make_model(model_kind, seed)
        model.fit(train[feature_cols], train[label_col].astype(int))
        p = model.predict_proba(test[feature_cols])[:, 1]
        pb = _baseline_scores(train, test, baseline_cols, label_col)
        o = test[[date_col, "symbol"] + [c for c in ("r_multiple", label_col) if c in test.columns]].copy()
        o["p_model"], o["p_base"], o["fold"] = p, pb, k
        oof.append(o)
        folds.append({"fold": k, "train_end": dates[cut - 1], "test_start": dates[blk[0]], "test_end": dates[blk[-1]], "n_train": len(train), "n_test": len(test), "auc_model": _auc(test[label_col], p), "auc_base": _auc(test[label_col], pb),
                      "brier_model": float(np.mean((p - test[label_col].to_numpy()) ** 2)), "base_rate": float(test[label_col].mean())})
    return {"oof": pd.concat(oof, ignore_index=True) if oof else pd.DataFrame(), "folds": pd.DataFrame(folds), "model": name}


def top_quantile_expectancy(oof: pd.DataFrame, score_col: str, q: float = TOP_QUANTILE, cost_r: float = COST_R) -> dict:
    """Among the signals the score ranks in the top (1 - q) of their own fold, the average R multiple after an assumed round-trip cost of `cost_r` R, the hit rate and the count."""
    if not len(oof) or "r_multiple" not in oof.columns:
        return {"n": 0, "expectancy": float("nan"), "hit_rate": float("nan")}
    sel = []
    for _, g in oof.groupby("fold"):
        sel.append(g[g[score_col] >= g[score_col].quantile(q)])
    s = pd.concat(sel)
    s = s[s["r_multiple"].notna()]
    return {"n": int(len(s)), "expectancy": float(s["r_multiple"].mean() - cost_r) if len(s) else float("nan"), "hit_rate": float(s["label"].mean()) if len(s) and "label" in s.columns else float("nan")}


def calibration_table(y, p, bins: int = 10) -> dict:
    """Predicted probability against what happened, in equal-width bins: {'table', 'ece' (the average gap between prediction and hit rate, weighted by count), 'brier'}."""
    y, p = np.asarray(y, dtype=float), np.asarray(p, dtype=float)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges[1:-1], right=False), 0, bins - 1)
    rows = []
    for b in range(bins):
        m = idx == b
        if m.any():
            rows.append({"bin": f"{edges[b]:.1f}-{edges[b + 1]:.1f}", "n": int(m.sum()), "mean_predicted": float(p[m].mean()), "hit_rate": float(y[m].mean())})
    t = pd.DataFrame(rows)
    ece = float(((t["n"] / len(y)) * (t["mean_predicted"] - t["hit_rate"]).abs()).sum()) if len(t) else float("nan")
    return {"table": t, "ece": ece, "brier": float(np.mean((p - y) ** 2)) if len(y) else float("nan")}


def verdict(result: dict, ready: dict, cost_r: float = COST_R) -> dict:
    """'not_enough_data', 'no_edge' or 'edge_candidate', with every test's figure and the list of tests that failed. See the module text for the tests."""
    if not ready["ready"]:
        return {"verdict": "not_enough_data", "failed": [ready["text"]], "figures": {}}
    folds, oof = result["folds"], result["oof"]
    if not len(folds):
        return {"verdict": "no_edge", "failed": ["no fold could be trained"], "figures": {}}
    auc_m, auc_b = folds["auc_model"].dropna(), folds["auc_base"].dropna()
    mean_auc = float(auc_m.mean()) if len(auc_m) else float("nan")
    above = float((auc_m > 0.5).mean()) if len(auc_m) else float("nan")
    lift = mean_auc - float(auc_b.mean()) if len(auc_b) else float("nan")
    em, eb = top_quantile_expectancy(oof, "p_model", cost_r=cost_r), top_quantile_expectancy(oof, "p_base", cost_r=cost_r)
    cal = calibration_table(oof["label"], oof["p_model"]) if "label" in oof.columns and len(oof) else {"ece": float("nan")}
    fig = {"mean_auc": mean_auc, "share_of_folds_above_0.5": above, "auc_lift_over_baseline": lift, "top_expectancy_model": em["expectancy"], "top_expectancy_baseline": eb["expectancy"], "top_n": em["n"], "ece": cal["ece"]}
    tests = [("mean AUC >= %.2f" % AUC_MIN, mean_auc >= AUC_MIN), ("at least %d%% of folds above 0.5" % (FOLDS_ABOVE_HALF_MIN * 100), above >= FOLDS_ABOVE_HALF_MIN), ("AUC lift over the rules-only baseline >= %.2f" % AUC_LIFT_MIN, lift >= AUC_LIFT_MIN),
             ("top-30% expectancy after costs is positive", em["expectancy"] > 0), ("top-30% expectancy beats the baseline's", em["expectancy"] > eb["expectancy"] if not math.isnan(eb["expectancy"]) else em["expectancy"] > 0), ("calibration error (ECE) <= %.2f" % ECE_MAX, cal["ece"] <= ECE_MAX)]
    failed = [n for n, ok in tests if not bool(ok)]
    return {"verdict": "no_edge" if failed else "edge_candidate", "failed": failed, "figures": fig,
            "next_step": None if failed else "Edge candidate only: the roadmap still requires 4 to 8 weeks of paper trading before this influences a real trade."}


def train_final(df: pd.DataFrame, feature_cols: list, label_col: str = "label", model_kind: str = "auto", seed: int = 0):
    """The model trained on every labelled signal (for scoring new ones). Returns (model, name)."""
    d = df[df[label_col].notna()]
    model, name = make_model(model_kind, seed)
    model.fit(d[feature_cols], d[label_col].astype(int))
    return model, name


def top_reasons(model, X: pd.DataFrame, n: int = 3):
    """For each row of X the n features that moved its score most: [[(feature, contribution), ...], ...] (contributions are in log-odds; positive pushes towards a target). None when the model type offers
    no per-row contributions (scikit-learn's)."""
    cols = list(X.columns)
    contrib = None
    try:
        import lightgbm as lgb
        if isinstance(model, lgb.LGBMClassifier):
            contrib = np.asarray(model.booster_.predict(X, pred_contrib=True))[:, :-1]
    except ImportError:
        pass
    if contrib is None:
        try:
            import xgboost as xgb
            if isinstance(model, xgb.XGBClassifier):
                contrib = np.asarray(model.get_booster().predict(xgb.DMatrix(X), pred_contribs=True))[:, :-1]
        except ImportError:
            pass
    if contrib is None:
        return None
    return [[(cols[j], float(row[j])) for j in np.argsort(-np.abs(row))[:n]] for row in contrib]
