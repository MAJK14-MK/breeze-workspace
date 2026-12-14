"""The F&O features of the Signal Lab (roadmap Phase 5): the open-interest picture of each logged signal's day as model inputs, a fair test of whether they ADD anything to the price features, and a look at the
regimes one by one. Pure functions on clean tables (see core/fno_data.py) and the Signal Lab's own outputs (core/signal_lab.py). No screen, no database, no Breeze, no network.

THE FEATURES (roadmap: 'OI change, buildup type and streak, basis, PCR trend, IV rank, distance to OI walls, days to expiry'), all known at the CLOSE of the signal day:
  f_buildup_dir      +1 long buildup or short covering (the bullish pair), -1 short buildup or long unwinding, 0 none
  f_buildup_new      +1 a buildup (new positions opening), -1 covering or unwinding (positions closing), 0 none
  f_streak_signed    the run length of today's buildup type, times f_buildup_dir (empty when the future is not stored)
  f_oi_chg_pct, f_price_chg_pct    the near-month future's open-interest and price change against its own previous day (empty on a roll day)
  f_pcr, f_pcr_chg_3               put/call ratio of the nearest expiry, and its change over 3 days of the SAME expiry
  f_basis_pct, f_basis_chg_3       the future's premium over the spot (percent), and its change over 3 observations of the same contract
  f_atm_iv, f_iv_rank              at-the-money implied volatility, and its rank in its own saved history (EMPTY until 20 earlier days exist)
  f_floor, f_ceiling               the support strike and the resistance strike over 3 days of the same expiry: +1 rising, -1 falling, 0 flat or mixed
  f_support_dist_pct, f_resistance_dist_pct, f_max_pain_dist_pct     distance of each from the spot, in percent of the spot (support below the spot is positive)
  f_dte                            calendar days to the nearest expiry
  and four that depend on the trade (they need its entry, stop and target):
  f_buildup_agree    f_buildup_dir x the trade's direction: +1 the buildup agrees with the trade, -1 it points the other way
  f_trend_agree      the floor for a long (rising +1) or the ceiling for a short (falling +1)
  f_wall_ratio       how far the OI wall in the trade's way is, as a fraction of the distance to target 1: 0.5 means the wall stands half way; 1 or more means it is at or beyond the target; 0 or less means price
                     is already past it. For a long the resistance, for a short the support.
  f_gap_days         calendar days between the signal and the chain it used (0 when the chain is that day's own)

NO LOOK-AHEAD, BY CONSTRUCTION. Each day's row uses that day's chain, that day's future and EARLIER days only (shifts and trailing windows; the IV rank looks at strictly earlier days). A signal takes the chain of its own
day, or the latest earlier one within 3 calendar days (a Sunday signal takes Friday's), never a later one; beyond that the F&O features are empty. The tests change every chain and future AFTER a signal day and check that
nothing about that day moves.

THE FAIR TEST. fno_value() compares the walk-forward AUC of the price features alone with the price features plus these, on the SAME signals and the SAME folds. 'adds_value' needs a mean fold lift of at least 0.02,
a lift in at least 60% of the folds, AND a block-bootstrap lower bound on the pooled lift above zero (the fold test alone passed on pure noise about one time in three: see paired_lift). The Signal Lab's own verdict
(core/signal_lab.verdict) still decides whether the model has an edge at all. THESE THRESHOLDS ARE ASSUMPTIONS made before seeing your data.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np
import pandas as pd

from core import fno_metrics as E
from core import opt_greeks as G
from core import signal_lab as L

BUILDUP_DIR = {"long_buildup": 1, "short_covering": 1, "short_buildup": -1, "long_unwinding": -1, "none": 0}
BUILDUP_NEW = {"long_buildup": 1, "short_buildup": 1, "short_covering": -1, "long_unwinding": -1, "none": 0}
TREND_CODE = {"rising": 1.0, "falling": -1.0, "flat": 0.0, "mixed": 0.0}
DAILY_FEATURES = ["f_buildup_dir", "f_buildup_new", "f_streak_signed", "f_oi_chg_pct", "f_price_chg_pct", "f_pcr", "f_pcr_chg_3", "f_basis_pct", "f_basis_chg_3", "f_atm_iv", "f_iv_rank", "f_floor", "f_ceiling",
                  "f_support_dist_pct", "f_resistance_dist_pct", "f_max_pain_dist_pct", "f_dte"]
TRADE_FEATURES = ["f_buildup_agree", "f_trend_agree", "f_wall_ratio"]
FNO_FEATURES = DAILY_FEATURES + TRADE_FEATURES
DAILY_COLUMNS = ["symbol", "date", "expiry", "spot", "support", "resistance"] + DAILY_FEATURES
TOLERANCE_DAYS = 3
LIFT_MIN, LIFT_FOLDS_MIN = 0.02, 0.60
BOOT_N, BOOT_BLOCK, BOOT_ALPHA = 400, 5, 0.05
REGIME_MIN_N = 30


def _ns(x) -> pd.Series:
    """Dates as datetime64[ns] whatever resolution they were created in (a date made from a Timestamp can be seconds, one read from a file nanoseconds, and pandas refuses to join the two)."""
    return pd.to_datetime(x).astype("datetime64[ns]")


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


# ================================================================ the cache of each day's chain figures
CACHE_VERSION = 1
METRIC_COLUMNS = ["symbol", "date", "expiry", "spot", "support", "resistance", "support_oi", "resistance_oi", "pcr", "max_pain", "atm_iv"]


def _signatures(chains: pd.DataFrame) -> pd.DataFrame:
    """One row per symbol and day with a fingerprint of that day's chain rows (their count and the sums of open interest, price and spot): a re-collected or repaired day has a different one."""
    chains = chains.assign(date=_ns(chains["date"]))
    g = chains.groupby(["symbol", "date"]).agg(n=("oi", "size"), a=("oi", "sum"), b=("ltp", "sum"), c=("spot", "sum")).reset_index()
    g["sig"] = g["n"].astype(str) + "|" + g["a"].round(4).astype(str) + "|" + g["b"].round(6).astype(str) + "|" + g["c"].round(6).astype(str)
    return g[["symbol", "date", "sig"]]


def cached_daily_metrics(chains: pd.DataFrame, cache_file, window_pct=E.WALL_WINDOW_PCT, rate: float = G.RATE) -> tuple:
    """(core.fno_metrics.daily_metrics of `chains`, number of symbol-days that were worked out this time). With a cache file, only the symbol-days that are not in it (or whose chain rows changed, or that were
    stored with other settings) are worked out; the rest are read back. The file is replaced atomically and a damaged or foreign file is simply ignored and rebuilt. The result equals a fresh
    daily_metrics, row for row."""
    if cache_file is None or not len(chains):
        dm = E.daily_metrics(chains, window_pct, rate)
        return dm, int(len(dm))
    chains = chains.assign(date=_ns(chains["date"]))
    sig = _signatures(chains)
    store, stored_n, settings_ok = pd.DataFrame(columns=METRIC_COLUMNS + ["sig"]), -1, False
    try:
        old = pd.read_parquet(cache_file)
        stored_n = len(old)
        if (set(METRIC_COLUMNS + ["sig", "cache_version", "window_pct", "rate"]) <= set(old.columns) and (old["cache_version"] == CACHE_VERSION).all() and (old["window_pct"].astype(float) == float(window_pct or 0.0)).all()
                and (old["rate"].astype(float) == float(rate)).all()):
            old["date"] = _ns(old["date"])
            store, settings_ok = old[METRIC_COLUMNS + ["sig"]], True
    except Exception:                                                # noqa: BLE001 - a missing, damaged or foreign file is rebuilt
        pass
    m = store.merge(sig.rename(columns={"sig": "sig_req"}), on=["symbol", "date"], how="left")
    asked = m["sig_req"].notna()
    valid = asked & (m["sig"] == m["sig_req"])                       # asked for now, and the chain rows are the ones it was worked out from
    stale = asked & ~valid                                           # asked for now, but the chain rows changed since
    kept = m.loc[~stale, METRIC_COLUMNS + ["sig"]]                   # everything not stale stays in the file, including days that were not asked for this time
    todo = sig.merge(m.loc[valid, ["symbol", "date"]].assign(_done=True), on=["symbol", "date"], how="left")
    todo = todo[todo["_done"].isna()][["symbol", "date"]]
    fresh = pd.DataFrame(columns=METRIC_COLUMNS)
    if len(todo):
        sub = chains.merge(todo.assign(_k=True), on=["symbol", "date"], how="inner").drop(columns="_k")
        fresh = E.daily_metrics(sub, window_pct, rate)
    new_rows = fresh.merge(sig, on=["symbol", "date"], how="left")[METRIC_COLUMNS + ["sig"]] if len(fresh) else pd.DataFrame(columns=METRIC_COLUMNS + ["sig"])
    parts = [x for x in (kept, new_rows) if len(x)]
    everything = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=METRIC_COLUMNS + ["sig"])
    if len(fresh) or int(stale.sum()) or len(kept) != stored_n:     # something new, something replaced, or a file that could not be used: write the file again
        out = everything.assign(cache_version=CACHE_VERSION, window_pct=float(window_pct or 0.0), rate=float(rate))
        path = Path(cache_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        try:
            out.to_parquet(tmp, index=False)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()
    asked_now = everything.merge(sig[["symbol", "date"]], on=["symbol", "date"], how="inner")
    dm = asked_now[METRIC_COLUMNS].copy()
    dm["date"] = pd.to_datetime(dm["date"])
    for c in ("spot", "support", "resistance", "support_oi", "resistance_oi", "pcr", "max_pain", "atm_iv"):
        dm[c] = pd.to_numeric(dm[c], errors="coerce")
    return dm.sort_values(["symbol", "date"]).reset_index(drop=True), int(len(fresh))



# ================================================================ one row per symbol and day
def daily_table(chains: pd.DataFrame, futures: pd.DataFrame, window_pct=E.WALL_WINDOW_PCT, rate: float = G.RATE, iv_min_days: int = E.IV_RANK_MIN_DAYS, cache_file=None) -> pd.DataFrame:
    """The day-level F&O features of every symbol and day that has a stored end-of-day chain: the DAILY_COLUMNS. Everything uses that day and earlier days only. With `cache_file` the chain figures of days already
    worked out are read back instead of recomputed (see cached_daily_metrics)."""
    dm, _ = cached_daily_metrics(chains, cache_file, window_pct, rate)
    if not len(dm):
        return pd.DataFrame(columns=DAILY_COLUMNS)
    fs = E.near_futures_series(futures) if len(futures) else pd.DataFrame(columns=["symbol", "date", "expiry", "close", "oi", "price_chg_pct", "oi_chg_pct", "buildup"])
    fs = fs.copy()
    fs["streak"] = 0
    for _, idx in fs.groupby("symbol").groups.items():                   # the run length of the buildup type, computed day by day from the series' own history
        types, run = [], []
        for t in fs.loc[idx, "buildup"]:
            types.append(t)
            run.append(E.streak_of(types)[1])
        fs.loc[idx, "streak"] = run
    fs = fs.rename(columns={"expiry": "fut_expiry", "close": "fut_close"})
    d = dm.merge(fs[["symbol", "date", "fut_expiry", "fut_close", "price_chg_pct", "oi_chg_pct", "buildup", "streak"]], on=["symbol", "date"], how="left").sort_values(["symbol", "date"]).reset_index(drop=True)
    d["buildup"] = d["buildup"].fillna("none").where(d["fut_close"].notna(), None)
    bdir = d["buildup"].map(BUILDUP_DIR)
    d["f_buildup_dir"] = bdir.astype(float)
    d["f_buildup_new"] = d["buildup"].map(BUILDUP_NEW).astype(float)
    d["f_streak_signed"] = d["streak"].astype(float) * bdir
    d["f_oi_chg_pct"], d["f_price_chg_pct"] = d["oi_chg_pct"].astype(float), d["price_chg_pct"].astype(float)
    d["f_pcr"] = d["pcr"].astype(float)
    d["f_pcr_chg_3"] = d["pcr"].astype(float) - d.groupby(["symbol", "expiry"])["pcr"].shift(3).astype(float)
    spot = d["spot"].astype(float)
    d["f_basis_pct"] = (d["fut_close"].astype(float) - spot) / spot.where(spot > 0) * 100.0
    d["f_basis_chg_3"] = d["f_basis_pct"] - d.groupby(["symbol", "fut_expiry"])["f_basis_pct"].shift(3)
    d["f_atm_iv"] = d["atm_iv"].astype(float)
    ranks = np.full(len(d), np.nan)
    for _, idx in d.groupby("symbol").indices.items():                   # the rank looks at STRICTLY EARLIER days only
        ivs = d["atm_iv"].to_numpy(dtype=float)[idx]
        for k in range(len(idx)):
            r = E.iv_rank(ivs[k], ivs[:k], iv_min_days)
            if r is not None:
                ranks[idx[k]] = r["rank"]
    d["f_iv_rank"] = ranks
    for src, name in (("support", "f_floor"), ("resistance", "f_ceiling")):
        out = np.full(len(d), np.nan)
        for _, idx in d.groupby(["symbol", "expiry"]).indices.items():
            vals = d[src].to_numpy(dtype=float)[idx]
            for k in range(len(idx)):
                st = E.trend_state(vals[: k + 1])
                out[idx[k]] = TREND_CODE.get(st, np.nan)
        d[name] = out
    d["f_support_dist_pct"] = (spot - d["support"].astype(float)) / spot.where(spot > 0) * 100.0
    d["f_resistance_dist_pct"] = (d["resistance"].astype(float) - spot) / spot.where(spot > 0) * 100.0
    d["f_max_pain_dist_pct"] = (d["max_pain"].astype(float) - spot) / spot.where(spot > 0) * 100.0
    d["f_dte"] = (pd.to_datetime(d["expiry"]) - pd.to_datetime(d["date"])).dt.days.astype(float)
    out = d[DAILY_COLUMNS].reset_index(drop=True)
    for c in ("date", "expiry"):          # one resolution whatever the path: pandas 3 gives microseconds for dates read from text, a cache file gives nanoseconds
        out[c] = _ns(out[c])
    return out


# ================================================================ onto the signals
def attach(df: pd.DataFrame, daily: pd.DataFrame, code_col: str = "symbol", date_col: str = "date", tolerance_days: int = TOLERANCE_DAYS) -> pd.DataFrame:
    """`df` (one row per signal: the code, the date, close/stop/t1) with the FNO_FEATURES and f_gap_days added, in df's own row order. Each signal takes its own day's chain row, or the latest earlier one within
    `tolerance_days`; a signal with none (an unknown symbol, no chain that near) gets empty F&O features and an empty f_gap_days."""
    out = df.copy()
    for c in FNO_FEATURES + ["f_gap_days"]:
        out[c] = np.nan
    if not len(df) or not len(daily):
        return out
    left = pd.DataFrame({"_i": np.arange(len(df)), "_code": df[code_col].astype(str).to_numpy(), "_date": _ns(df[date_col]).dt.normalize().to_numpy()}).sort_values("_date")
    right = daily.rename(columns={"symbol": "_code", "date": "_cdate"}).assign(_cdate=lambda x: _ns(x["_cdate"]), _date=lambda x: _ns(x["_cdate"]).dt.normalize()).sort_values("_date")
    m = pd.merge_asof(left, right.drop(columns=["_cdate"]), on="_date", by="_code", direction="backward", tolerance=pd.Timedelta(days=tolerance_days))
    m2 = pd.merge_asof(left, right[["_code", "_date", "_cdate"]], on="_date", by="_code", direction="backward", tolerance=pd.Timedelta(days=tolerance_days))
    m = m.sort_values("_i").reset_index(drop=True)
    m2 = m2.sort_values("_i").reset_index(drop=True)
    has = m2["_cdate"].notna().to_numpy()
    for c in DAILY_FEATURES:
        out[c] = m[c].to_numpy(dtype=float)
    out["f_gap_days"] = np.where(has, (m2["_date"] - m2["_cdate"]).dt.days.to_numpy(dtype=float), np.nan)
    entry = pd.to_numeric(df["close"], errors="coerce").to_numpy(dtype=float)
    t1 = pd.to_numeric(df["t1"], errors="coerce").to_numpy(dtype=float)
    d = np.where(t1 > entry, 1.0, np.where(t1 < entry, -1.0, np.nan))
    out["f_buildup_agree"] = out["f_buildup_dir"].to_numpy(dtype=float) * d
    out["f_trend_agree"] = np.where(d == 1, out["f_floor"].to_numpy(dtype=float), np.where(d == -1, -out["f_ceiling"].to_numpy(dtype=float), np.nan))
    spot = m["spot"].to_numpy(dtype=float)
    res, sup = m["resistance"].to_numpy(dtype=float), m["support"].to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        long_ratio = (res - entry) / (t1 - entry)
        short_ratio = (entry - sup) / (entry - t1)
    out["f_wall_ratio"] = np.where(d == 1, long_ratio, np.where(d == -1, short_ratio, np.nan))
    return out


def coverage(df: pd.DataFrame) -> dict:
    """How many signals have F&O data: {'signals', 'with_fno', 'share', 'labelled_with_fno', 'first_day', 'last_day'} (days of the signals that have it)."""
    has = df["f_gap_days"].notna() if "f_gap_days" in df.columns else pd.Series(False, index=df.index)
    lab = df["label"].notna() if "label" in df.columns else pd.Series(False, index=df.index)
    dates = pd.to_datetime(df.loc[has, "date"]) if has.any() else pd.Series(dtype="datetime64[ns]")
    return {"signals": int(len(df)), "with_fno": int(has.sum()), "share": float(has.mean()) if len(df) else 0.0, "labelled_with_fno": int((has & lab).sum()),
            "first_day": dates.min() if len(dates) else None, "last_day": dates.max() if len(dates) else None}


# ================================================================ does it add anything?
def compare_models(df: pd.DataFrame, price_cols: list, fno_cols: list, **wf) -> tuple:
    """(walk-forward of the price features alone, walk-forward of price + F&O): the same signals, the same folds."""
    base = L.walk_forward(df, list(price_cols), **wf)
    both = L.walk_forward(df, list(price_cols) + [c for c in fno_cols if c not in price_cols], **wf)
    return base, both


def _auc_pooled(y: np.ndarray, p: np.ndarray) -> float:
    """The AUC of scores p against outcomes y (1 or 0), by ranks (ties share their average rank); NaN when only one outcome is present."""
    n1 = float(np.sum(y == 1))
    n0 = float(len(y)) - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    from scipy.stats import rankdata
    r = rankdata(p)
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2.0) / (n1 * n0))


def paired_lift(oof_price: pd.DataFrame, oof_fno: pd.DataFrame, n_boot: int = BOOT_N, block: int = BOOT_BLOCK, seed: int = 0, alpha: float = BOOT_ALPHA) -> dict:
    """The AUC of the price+F&O model minus the price-only model on the SAME pooled out-of-sample signals, with a block-bootstrap lower bound. Consecutive signals share price bars, so they are not independent;
    the bootstrap therefore resamples whole stretches of `block` consecutive signal days, and 'lower' is its `alpha` quantile: the lift is believed only if even that is above zero.
    Returns {'lift', 'lower', 'n', 'aligned'}; the two frames must hold the same signals in the same order (they do when both came from walk_forward on the same table)."""
    nanres = {"lift": float("nan"), "lower": float("nan"), "n": 0, "aligned": False}
    if not len(oof_price) or len(oof_price) != len(oof_fno) or not {"date", "label", "p_model"} <= set(oof_price.columns) or not {"date", "label", "p_model"} <= set(oof_fno.columns):
        return nanres
    y = oof_price["label"].to_numpy(dtype=float).astype(int)
    d_p, d_f = _ns(oof_price["date"]).dt.normalize().to_numpy(), _ns(oof_fno["date"]).dt.normalize().to_numpy()
    if not (np.array_equal(y, oof_fno["label"].to_numpy(dtype=float).astype(int)) and np.array_equal(d_p, d_f)):
        return nanres
    sp, sf = oof_price["p_model"].to_numpy(dtype=float), oof_fno["p_model"].to_numpy(dtype=float)
    lift = _auc_pooled(y, sf) - _auc_pooled(y, sp)
    udates = np.unique(d_p)
    where = {d: np.flatnonzero(d_p == d) for d in udates}
    nb = len(udates)
    rng = np.random.default_rng(seed)
    k = int(math.ceil(nb / max(block, 1)))
    diffs = []
    for _ in range(n_boot):
        starts = rng.integers(0, max(nb - block + 1, 1), size=k)
        sel = np.concatenate([where[d] for st in starts for d in udates[st: st + block]])
        a, b = _auc_pooled(y[sel], sf[sel]), _auc_pooled(y[sel], sp[sel])
        if not (math.isnan(a) or math.isnan(b)):
            diffs.append(a - b)
    lower = float(np.quantile(diffs, alpha)) if len(diffs) >= max(20, n_boot // 4) else float("nan")
    return {"lift": float(lift), "lower": lower, "n": int(len(y)), "aligned": True}


def fno_value(res_price: dict, res_fno: dict, lift_min: float = LIFT_MIN, folds_min: float = LIFT_FOLDS_MIN, require_bootstrap: bool = True, **boot) -> dict:
    """Do the F&O features ADD anything? Two independent tests, both must pass:
      FOLDS      the F&O model's AUC against the price-only model's, fold by fold (only folds where both exist): a mean lift of at least `lift_min` AND a positive lift in at least `folds_min` of the folds.
      BOOTSTRAP  (paired_lift) the lift on the pooled out-of-sample signals, with a block-bootstrap lower bound that must itself reach `lift_min`: even the pessimistic end of the lift must be worth having.
                 This is what stops the fold test, which on its own passes on pure noise about 4 times in 10 (each fold has only a few hundred overlapping signals), from believing a lift that is chance.
                 The margin (rather than just 'above zero') is deliberate: the bootstrap covers the sampling noise of the TEST signals but not the variation from training a different model, and a plain
                 'above zero' still let through a lift in an edge world whose F&O columns had been shuffled into meaninglessness. On 23 null evaluations (pure-noise worlds and shuffled columns) this rule passed
                 once, on 3 edge worlds it passed every time. With `require_bootstrap` False the fold test alone decides (used to test the fold rule by itself).
    Returns {'adds_value', 'mean_lift', 'share_of_folds_with_lift', 'n_folds', 'table', 'lift_pooled', 'lift_lower', 'bootstrap_ok'}."""
    a, b = res_price["folds"], res_fno["folds"]
    empty = {"adds_value": False, "mean_lift": float("nan"), "share_of_folds_with_lift": float("nan"), "n_folds": 0, "table": pd.DataFrame(columns=["fold", "auc_price", "auc_fno", "lift"]), "lift_pooled": float("nan"), "lift_lower": float("nan"), "bootstrap_ok": False}
    if not len(a) or not len(b):
        return empty
    t = a[["fold", "auc_model"]].rename(columns={"auc_model": "auc_price"}).merge(b[["fold", "auc_model"]].rename(columns={"auc_model": "auc_fno"}), on="fold", how="inner").dropna()
    t["lift"] = t["auc_fno"] - t["auc_price"]
    if not len(t):
        return {**empty, "table": t}
    mean, share = float(t["lift"].mean()), float((t["lift"] > 0).mean())
    pl = paired_lift(res_price.get("oof", pd.DataFrame()), res_fno.get("oof", pd.DataFrame()), **boot)
    boot_ok = bool(pl["aligned"] and not math.isnan(pl["lower"]) and pl["lower"] >= lift_min)
    folds_ok = bool(mean >= lift_min and share >= folds_min)
    return {"adds_value": bool(folds_ok and (boot_ok or not require_bootstrap)), "mean_lift": mean, "share_of_folds_with_lift": share, "n_folds": int(len(t)), "table": t.reset_index(drop=True),
            "lift_pooled": pl["lift"], "lift_lower": pl["lower"], "bootstrap_ok": boot_ok}


def _gain(model, cols: list):
    """How much each feature improved the model (GAIN, not the number of splits: split counts reward noise features that are split on after the real ones are used up). LightGBM and XGBoost give it; any other
    model falls back to its own feature_importances_ if it has them, else None."""
    try:
        import lightgbm as lgb
        if isinstance(model, lgb.LGBMClassifier):
            return np.asarray(model.booster_.feature_importance(importance_type="gain"), dtype=float)
    except ImportError:
        pass
    try:
        import xgboost as xgb
        if isinstance(model, xgb.XGBClassifier):
            score = model.get_booster().get_score(importance_type="gain")
            return np.array([float(score.get(c, 0.0)) for c in cols])
    except ImportError:
        pass
    imp = getattr(model, "feature_importances_", None)
    return None if imp is None else np.asarray(imp, dtype=float)


def feature_importance(model, cols: list) -> pd.DataFrame:
    """The features ranked by how much the model used them, by gain (share of the total, summing to 1): columns feature, importance. Empty when the model offers none or the list does not match."""
    imp = _gain(model, cols)
    if imp is None or len(imp) != len(cols) or float(np.sum(imp)) <= 0:
        return pd.DataFrame(columns=["feature", "importance"])
    t = pd.DataFrame({"feature": cols, "importance": imp / float(np.sum(imp))})
    return t.sort_values(["importance", "feature"], ascending=[False, True]).reset_index(drop=True)


# ================================================================ regime by regime
def regime_breakdown(oof: pd.DataFrame, regimes: pd.Series, score_col: str = "p_model", min_n: int = REGIME_MIN_N, auc_min: float = L.AUC_MIN) -> dict:
    """The out-of-sample results split by the market regime of each signal's day (the regime frame of core/signal_lab.classify_regime, indexed by date; the latest day at or before the signal is used).
    Returns {'table': one row per regime with signals, hit_rate, auc, expectancy_top30 and a status, 'allowed': the regimes whose status is 'works'}. Status: 'works' = at least `min_n` signals and an AUC of at
    least `auc_min`; 'weak' = enough signals but a lower AUC; 'too_few' = fewer than `min_n`. THE ROADMAP: 'signals only show in regimes where testing proved they work'."""
    cols = ["regime", "signals", "hit_rate", "auc", "expectancy_top30", "status"]
    if not len(oof) or regimes is None or not len(regimes):
        return {"table": pd.DataFrame(columns=cols), "allowed": []}
    r = regimes.rename("regime").rename_axis("rdate").reset_index().sort_values("rdate")
    r["rdate"] = _ns(r["rdate"])
    o = oof.copy()
    o["_d"] = _ns(o["date"])
    o = pd.merge_asof(o.sort_values("_d"), r, left_on="_d", right_on="rdate", direction="backward").sort_index()
    rows = []
    for name, g in o.groupby(o["regime"].fillna("unknown")):
        n = int(len(g))
        auc = L._auc(g["label"], g[score_col]) if n else float("nan")
        exp = L.top_quantile_expectancy(g, score_col)["expectancy"] if n else float("nan")
        status = "too_few" if n < min_n else ("works" if (not math.isnan(auc) and auc >= auc_min) else "weak")
        rows.append({"regime": name, "signals": n, "hit_rate": float(g["label"].mean()), "auc": auc, "expectancy_top30": exp, "status": status})
    t = pd.DataFrame(rows, columns=cols).sort_values("regime").reset_index(drop=True)
    return {"table": t, "allowed": [x for x in t.loc[t["status"] == "works", "regime"] if x != "unknown"]}


# ================================================================ the verdict of this page
def fno_verdict(res_fno: dict, value: dict, ready: dict) -> dict:
    """{'verdict': 'not_enough_data' | 'no_edge' | 'edge_candidate', 'fno_adds_value', 'failed', 'message'}: the Signal Lab's verdict on the price + F&O model (every test of core/signal_lab.verdict must pass), together with
    whether the F&O features added anything over the price features. An edge candidate whose edge the price features already had says so."""
    v = L.verdict(res_fno, ready)
    if v["verdict"] == "not_enough_data":
        return {"verdict": "not_enough_data", "fno_adds_value": False, "failed": v["failed"], "message": v["failed"][0], "figures": v["figures"]}
    if v["verdict"] == "no_edge":
        return {"verdict": "no_edge", "fno_adds_value": bool(value["adds_value"]), "failed": v["failed"], "message": "No edge was found on data the model had not seen. Tests not passed: " + "; ".join(v["failed"]), "figures": v["figures"]}
    msg = (v["next_step"] + " The F&O features ADDED value over the price features." if value["adds_value"] else
           v["next_step"] + " But the F&O features did NOT add value: the price features alone already reach about the same result.")
    return {"verdict": "edge_candidate", "fno_adds_value": bool(value["adds_value"]), "failed": [], "message": msg, "figures": v["figures"]}
