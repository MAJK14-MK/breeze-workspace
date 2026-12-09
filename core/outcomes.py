"""What happened after each logged signal. The signal log (core/signals.py) records every setup the screener showed, the evening it was shown. This module replays each
of them on the candles that came afterwards, with the conventions of core/simulate.py and the costs of core/costs.py, and sums the results by setup.

THE EXIT RULE USED HERE is the simplest one: the whole position leaves at target 1, at the stop, or at the close of the max_hold-th session, whichever comes first.
(The backtest also tests exiting at target 2.) A signal is only a RESULT once its trade has finished: 'open' trades are shown but never averaged.

PRICES ARE ADJUSTED LATER. The log stores the prices of the day. If a bonus or split happens afterwards, the stored candles are restated but the log is not. So each
signal's levels are rescaled by (adjusted close on the signal date) / (the close the log recorded), and 'rescaled' says so. A signal whose candles restarted at a
demerger after the signal date is 'restart' and is not replayed: its levels no longer compare with the new prices.

HOW MUCH TO TRUST IT. A handful of trades says nothing. scorecard() always reports the number of finished trades and marks a row 'too few' below MIN_RESULT (30). Even
with many, the signals of one week are driven by one market: a hundred trades on the same few days are not a hundred independent observations.

STATUS values (besides those of simulate): no_prices (no candle for that instrument on the signal date), restart (see above), bad_log (no usable close).
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core import costs, simulate

FORMAT_VERSION = 1
OUTCOMES_FILE, META_FILE = "outcomes.parquet", "meta.json"
DEFAULT_HOLD = 10
MIN_RESULT = 30
RESCALE_TOL = 0.002
PRICE_COLUMNS = ["stock_code", "ts", "open", "high", "low", "close"]
OUT_COLUMNS = ["signal_date", "symbol", "stock_code", "setup", "setup_label", "direction", "fo_verdict", "evidence", "tech_aligned", "close", "stop", "t1", "t2", "rr_t1",
               "status", "reason", "entry_date", "exit_date", "entry", "exit", "held", "r_gross", "cost_r", "r_net", "mfe", "mae", "conflict", "r_mark", "rescaled", "segment", "note"]
NOTES = {"pending": "the first session after the signal has no candle yet", "skip_zone": "the next open was above the entry zone: no trade (no chasing)", "skip_stop": "the next open was already at or beyond the stop",
         "skip_target": "the next open was already at or beyond the target", "open": "still running: not counted as a result", "no_prices": "no candle for this instrument on the signal date",
         "restart": "the candles restarted at a demerger after the signal date", "bad_log": "the log row has no usable close or levels", "bad": "a level is missing or on the wrong side"}


def _day(s) -> pd.Series:
    return pd.to_datetime(s).dt.normalize().astype("datetime64[ns]")


def _empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="object") for c in OUT_COLUMNS})


def evaluate_log(log: pd.DataFrame, prices: pd.DataFrame, params: costs.CostParams | None = None, max_hold: int = DEFAULT_HOLD, long_segment: str = "delivery") -> pd.DataFrame:
    """One row per logged signal (OUT_COLUMNS), replayed on `prices` (stock_code, ts, open, high, low, close and optionally seg; split-adjusted)."""
    p = (params or costs.CostParams()).checked()
    if log is None or len(log) == 0:
        return _empty()
    missing = [c for c in PRICE_COLUMNS if c not in prices.columns]
    if missing:
        raise ValueError(f"The price table is missing columns {missing}.")
    pr = prices.copy()
    pr["stock_code"] = pr["stock_code"].astype(str)
    pr["ts"] = _day(pr["ts"])
    for c in ("open", "high", "low", "close"):
        pr[c] = pd.to_numeric(pr[c], errors="coerce").astype(float)
    if "seg" not in pr:
        pr["seg"] = 0
    pr = pr.drop_duplicates(["stock_code", "ts"], keep="last").sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)
    pr["gi"] = np.arange(len(pr), dtype=np.int64)
    last_of = pr.groupby("stock_code")["gi"].max()
    sig = log.copy().reset_index(drop=True)
    sig["stock_code"] = sig["stock_code"].astype(str)
    sig["_day"] = pd.to_datetime(sig["signal_date"]).dt.normalize().astype("datetime64[ns]")
    m = sig.merge(pr[["stock_code", "ts", "gi", "close", "seg"]].rename(columns={"ts": "_day", "close": "_adj_close", "seg": "_seg"}), how="left", on=["stock_code", "_day"])
    n = len(m)
    out = pd.DataFrame({c: m[c] if c in m else np.nan for c in ("signal_date", "symbol", "stock_code", "setup", "setup_label", "direction", "fo_verdict", "evidence", "tech_aligned", "close", "stop", "t1", "t2", "rr_t1")})
    status = np.full(n, "", dtype=object)
    logged_close = pd.to_numeric(m["close"], errors="coerce").to_numpy(float)
    levels = {k: pd.to_numeric(m[k], errors="coerce").to_numpy(float) for k in ("entry_low", "entry_high", "stop", "t1", "t2")}
    d = np.where(m["direction"].astype(str) == "long", 1.0, np.where(m["direction"].astype(str) == "short", -1.0, np.nan))
    has_px = m["gi"].notna().to_numpy()
    status[~has_px] = "no_prices"
    bad_log = has_px & ~(np.isfinite(logged_close) & (logged_close > 0) & np.isfinite(d))
    status[bad_log] = "bad_log"
    ok = has_px & ~bad_log
    pos = np.where(has_px, m["gi"].fillna(-1).to_numpy(np.int64), -1)
    last = np.where(has_px, m["stock_code"].map(last_of).fillna(-1).to_numpy(np.int64), -1)
    adj = pd.to_numeric(m["_adj_close"], errors="coerce").to_numpy(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(ok, adj / logged_close, 1.0)
    rescaled = ok & (np.abs(ratio - 1.0) > RESCALE_TOL)
    ratio = np.where(rescaled, ratio, 1.0)
    for k in levels:
        levels[k] = levels[k] * ratio
    arr = {k: pr[k].to_numpy(float) for k in ("open", "high", "low", "close")}
    seg = pr["seg"].to_numpy(float)
    start = np.where(ok, pos + 1, 0)
    lastv = np.where(ok, last, -1)
    win = {k: simulate.gather_windows(v, start, lastv, max_hold) for k, v in arr.items()}
    sw = simulate.gather_windows(seg, start, lastv, max_hold)
    seg0 = pd.to_numeric(m["_seg"], errors="coerce").to_numpy(float)
    with np.errstate(invalid="ignore"):
        restart = ok & np.any(np.isfinite(sw) & (sw != seg0[:, None]), axis=1)
    status[restart] = "restart"
    run = ok & ~restart
    res = simulate.simulate_batch(win["open"], win["high"], win["low"], win["close"], np.where(run, d, np.nan), levels["entry_low"], levels["entry_high"], levels["stop"], levels["t1"], max_hold)
    st = np.where(run, res["status"], status)
    segment = np.array([costs.segment_for(int(x), long_segment) if np.isfinite(x) else "" for x in d], dtype=object)
    closed = (st == "closed")
    r_gross = res["r_gross"]
    cost_r = np.full(n, np.nan)
    for sg in costs.SEGMENTS:
        sel = closed & (segment == sg)
        if sel.any():
            cost_r[sel] = costs.cost_in_r(sg, d[sel], res["entry"][sel], res["exit"][sel], levels["stop"][sel], p)["cost_r"]
    ts = pr["ts"].to_numpy("datetime64[ns]")
    ent_i, ex_i = start, start + np.maximum(res["exit_col"], 0)
    entered = np.isfinite(res["entry"])
    nat = np.datetime64("NaT", "ns")
    entry_date = np.where(entered, ts[np.clip(ent_i, 0, len(ts) - 1)], nat)
    exit_date = np.where(closed, ts[np.clip(ex_i, 0, len(ts) - 1)], nat)
    out["status"], out["reason"] = st, res["reason"]
    out["entry_date"], out["exit_date"] = pd.to_datetime(entry_date), pd.to_datetime(exit_date)
    out["entry"], out["exit"], out["held"] = res["entry"], res["exit"], np.where(closed | (st == "open"), res["held"], 0)
    out["r_gross"], out["cost_r"] = r_gross, cost_r
    out["r_net"] = np.where(closed, r_gross - cost_r, np.nan)
    out["mfe"], out["mae"], out["conflict"], out["r_mark"] = res["mfe"], res["mae"], res["conflict"], res["r_mark"]
    out["rescaled"], out["segment"] = rescaled, segment
    out["stop"], out["t1"], out["t2"] = levels["stop"], levels["t1"], levels["t2"]
    out["note"] = [NOTES.get(s, "") for s in st]
    out["signal_date"] = out["signal_date"].astype(str)
    return out[OUT_COLUMNS].reset_index(drop=True)


def scorecard(outcomes: pd.DataFrame, by=("setup_label", "direction")) -> pd.DataFrame:
    """Results by group, plus an 'All' row: signals, trades taken, finished and still open, win rate and average R (net of costs). Rows with fewer than MIN_RESULT
    finished trades say 'too few'. An empty table gives an empty table."""
    cols = list(by) + ["signals", "taken", "finished", "open", "skipped", "win_rate", "target_rate", "stop_rate", "time_rate", "avg_r_gross", "avg_r_net", "median_r_net", "avg_held", "sample"]
    if outcomes is None or len(outcomes) == 0:
        return pd.DataFrame(columns=cols)
    o = outcomes
    def agg(g: pd.DataFrame) -> dict:
        fin = g[g["status"] == "closed"]
        n = len(fin)
        r = fin["r_net"].astype(float)
        taken = int(g["status"].isin(["closed", "open"]).sum())
        return {"signals": len(g), "taken": taken, "finished": n, "open": int((g["status"] == "open").sum()), "skipped": int(g["status"].astype(str).str.startswith("skip").sum()),
                "win_rate": float((r > 0).mean()) if n else np.nan, "target_rate": float(fin["reason"].isin(["target", "target_gap"]).mean()) if n else np.nan,
                "stop_rate": float(fin["reason"].isin(["stop", "stop_gap"]).mean()) if n else np.nan, "time_rate": float((fin["reason"] == "time").mean()) if n else np.nan,
                "avg_r_gross": float(fin["r_gross"].mean()) if n else np.nan, "avg_r_net": float(r.mean()) if n else np.nan, "median_r_net": float(r.median()) if n else np.nan,
                "avg_held": float(fin["held"].mean()) if n else np.nan, "sample": "enough to look at" if n >= MIN_RESULT else ("too few" if n else "none finished")}
    rows = []
    for key, g in o.groupby(list(by), sort=True, dropna=False):
        key = key if isinstance(key, tuple) else (key,)
        rows.append({**dict(zip(by, key)), **agg(g)})
    rows.append({**{b: ("All" if i == 0 else "") for i, b in enumerate(by)}, **agg(o)})
    return pd.DataFrame(rows, columns=cols)


# ================================================================ files
def _meta_path(folder) -> Path:
    return Path(folder) / META_FILE


def write_outcomes(folder, outcomes: pd.DataFrame, meta: dict) -> dict:
    """Write the table and its meta.json together (the meta lists the file size). A failure leaves the old files untouched."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / (OUTCOMES_FILE + ".tmp")
    try:
        outcomes.to_parquet(tmp, index=False, compression="zstd")
        size = tmp.stat().st_size
        os.replace(tmp, folder / OUTCOMES_FILE)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    meta = dict(meta, version=FORMAT_VERSION, size=int(size), rows=int(len(outcomes)))
    mtmp = folder / (META_FILE + ".tmp")
    mtmp.write_text(json.dumps(meta, indent=1, default=str), encoding="utf-8")
    os.replace(mtmp, _meta_path(folder))
    return meta


def read_outcomes(folder) -> pd.DataFrame:
    return pd.read_parquet(Path(folder) / OUTCOMES_FILE)


def status(folder, snapshot_meta: dict | None = None) -> dict:
    """{'state': fresh|behind|missing|corrupt|incompatible, 'message', 'meta'}. Never raises. 'behind' means the snapshot has newer prices than the outcomes."""
    folder = Path(folder)
    if not _meta_path(folder).exists():
        return {"state": "missing", "message": "The outcomes have not been built yet.", "meta": None}
    try:
        meta = json.loads(_meta_path(folder).read_text(encoding="utf-8"))
        meta["asof"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {"state": "corrupt", "message": f"meta.json cannot be read ({type(e).__name__}).", "meta": None}
    if meta.get("version") != FORMAT_VERSION:
        return {"state": "incompatible", "message": f"Built with format {meta.get('version')}, this workspace reads format {FORMAT_VERSION}.", "meta": meta}
    p = folder / OUTCOMES_FILE
    if not p.exists() or p.stat().st_size != meta.get("size"):
        return {"state": "corrupt", "message": f"{OUTCOMES_FILE} is missing or its size changed since the build.", "meta": meta}
    snap = ((snapshot_meta or {}).get("dates") or {}).get("prices")
    if snap and str(snap)[:10] > str(meta["asof"])[:10]:
        return {"state": "behind", "message": f"The snapshot has prices to {str(snap)[:10]} but the outcomes were worked out on prices to {str(meta['asof'])[:10]}.", "meta": meta}
    return {"state": "fresh", "message": "Matches the snapshot it was built from.", "meta": meta}


def build_from_folders(snapshot_dir, signals_dir, out_dir, params: costs.CostParams | None = None, max_hold: int = DEFAULT_HOLD, long_segment: str = "delivery",
                       now: datetime | None = None) -> dict:
    """Read the signal log and the snapshot's chart history, replay every signal and write the outcomes. Returns the meta dictionary."""
    from core import signals
    p = (params or costs.CostParams()).checked()
    log = signals.read_log(signals_dir)
    snap = Path(snapshot_dir)
    cols = [c for c in ("stock_code", "ts", "open", "high", "low", "close", "seg") if True]
    try:
        try:
            prices = pd.read_parquet(snap / "chart_history.parquet", columns=cols)
        except Exception:                                       # noqa: BLE001 - an older snapshot without the seg column
            prices = pd.read_parquet(snap / "chart_history.parquet", columns=[c for c in cols if c != "seg"])
        smeta = json.loads((snap / "meta.json").read_text(encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        raise ValueError(f"The snapshot in {snap} cannot be read ({type(e).__name__}). Run build_snapshot.py first.") from e
    asof = str(pd.to_datetime(prices["ts"]).max())[:10] if len(prices) else None
    out = evaluate_log(log, prices, p, max_hold, long_segment)
    meta = {"built_at": (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"), "asof": asof, "max_hold": max_hold, "long_segment": long_segment, "params": p.describe(),
            "signal_days": sorted(log["signal_date"].unique().tolist()) if len(log) else [], "counts": {k: int(v) for k, v in out["status"].value_counts().items()},
            "snapshot_built_at": smeta.get("built_at"), "skipped_log_files": list(log.attrs.get("skipped", []))}
    return write_outcomes(out_dir, out, meta)
