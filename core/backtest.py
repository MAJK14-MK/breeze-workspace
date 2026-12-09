"""Replay the screener's technical setups on the whole price history, and compare them with what the same trade mechanics earn on ordinary days.

WHAT THIS CAN AND CAN NOT TELL YOU
  It tests the PRICE-BASED setups only. Option chains exist only since 8 Dec 2026, so the F&O verdict and the option walls can not be tested yet: every result here uses the
  technical votes and price levels alone. The live log (core/outcomes.py) is where the F&O part will be measured, once it has weeks of data.

  It is NOT an out-of-sample test. The thresholds are my choices, made before this code ran and not fitted to these results; but they were chosen with ordinary market
  knowledge, and the 5 years tested are the only history there is. Treat a good result as 'not obviously wrong', not as proof. The protection against fooling ourselves is the
  rules_version: change a rule and the version changes; results are only comparable within a version; and the forward log is the real out-of-sample test.

  THE UNIVERSE IS TODAY'S F&O LIST. Stocks that entered the F&O segment because they had done well are in the test for years when they were not tradeable that way, and stocks
  that fell out are missing. That favours long setups in a rising market. The 2021-2026 market also rose, which flatters longs and hurts shorts: that is why every result
  is shown next to a BASELINE, not only on its own.

THE BASELINE. For each direction, every 10th session of every stock gets the same plan (stop 1.5 ATR, targets from the same levels) and the same replay, with no setup condition.
  'base_trend' keeps only the days when the stock was already in a trend of that direction, so the difference between a setup and its baseline is what the setup's
  extra conditions (a breakout on volume, a pullback to the average, a squeeze ...) added beyond 'the stock was trending'.

HOW ESTIMATES ARE MADE
  - Setup signals of one stock and setup are thinned: after a signal, the next 10 sessions of that stock and setup are ignored (the trades would overlap).
  - Results are averaged in R (the money risked) AFTER costs (core/costs.py).
  - Confidence intervals resample whole calendar MONTHS with replacement (a cluster bootstrap, 2000 draws, seed fixed): trades in the same month share one market, so counting them
    as independent would make the intervals far too narrow. A month with no trades simply does not appear.
  - 'edge' is the setup's average net R minus its baseline's, with its own interval from the same month draws. An interval that includes zero means 'cannot tell it from the baseline'.

Every function here is pure (arrays and frames in, frames out). The simulation itself is core/simulate.py and the costs core/costs.py.
"""
from __future__ import annotations

import json
import math
import os
import shutil
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core import costs, screener, simulate

FORMAT_VERSION = 1
TRADES_FILE, SUMMARY_FILE, YEAR_FILE, VOTES_FILE, META_FILE = "trades.parquet", "summary.parquet", "by_year.parquet", "by_votes.parquet", "meta.json"
HOLDS = (5, 10, 20)
SCHEMES = ("t1", "t2")
PRIMARY = (10, "t1")
COOLDOWN = 10
STRIDE = 10
BOOTSTRAP = 2000
MAX_GAP_DAYS = 7
MIN_RESULT = 30
REQUIRED = ["stock_code", "ts", "open", "high", "low", "close", "atr_14", "trend_state"]
STATE_NEEDED = ["trend_state", "st_dir", "ema_20", "ema_50", "rsi_14", "rel_volume", "rs_state", "momentum_state", "volatility_state", "wk_trend", "volume_state", "close", "chg_1d",
                "dist_hh20", "dist_ll20"]
SUMMARY_COLUMNS = ["kind", "setup", "setup_label", "direction", "hold", "scheme", "signals", "skipped", "finished", "win_rate", "target_rate", "stop_rate", "time_rate", "avg_r_gross", "avg_r_net",
                   "median_r_net", "avg_held", "avg_cost_r", "net_lo", "net_hi", "months", "base_net", "base_lo", "base_hi", "base_n", "edge", "edge_lo", "edge_hi", "sample"]
CAVEATS = ["Only the price-based setups are tested: option chains exist only since 8 Dec 2026, so the F&O verdict is not in these numbers.",
           "Not an out-of-sample test: the thresholds were chosen before the run and not fitted to it, but with general market knowledge and on the only history there is.",
           "The universe is today's F&O list (survivorship): stocks that joined F&O after doing well are in for years they were not.",
           "The 2021-2026 market rose, which favours longs and hurts shorts: read every setup against its baseline, not alone.",
           "Daily candles can not show what happened inside a session: when a stop and a target were both touched in one session the stop is assumed.",
           "Costs, slippage and position sizing are assumptions (see the parameters); futures costs cover one contract month, and rolling is not charged."]


class BacktestError(Exception):
    """A problem the user must see. The message says what to do."""


# ================================================================ preparing the price frame
def prepare(ind: pd.DataFrame, exclude_codes=(), max_gap_days: int = MAX_GAP_DAYS) -> pd.DataFrame:
    """Sorted copy of the indicator frame with the columns the rules and the plan need: hh_20, ll_20, hh_55, ll_55 (rolling highs and lows inside the current segment), dist_hh20,
    dist_ll20 (the screener's own definition), chg_1d (blank across a restart or a hole), and 'rowno' (position within the stock). Excluded codes (indices) are dropped."""
    miss = [c for c in REQUIRED if c not in ind.columns]
    if miss:
        raise BacktestError(f"The indicator frame is missing columns {miss}. It must come from core.indicators.load_indicator_frame.")
    d = ind[~ind["stock_code"].astype(str).isin({str(x) for x in exclude_codes})].copy()
    d["stock_code"] = d["stock_code"].astype(str)
    d["ts"] = pd.to_datetime(d["ts"]).dt.normalize().astype("datetime64[ns]")
    for c in ("open", "high", "low", "close", "atr_14"):
        d[c] = pd.to_numeric(d[c], errors="coerce").astype(float)
    if "seg" not in d:
        d["seg"] = 0
    d = d.drop_duplicates(["stock_code", "ts"], keep="last").sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)
    g = d.groupby(["stock_code", "seg"], sort=False)
    for n in (20, 55):
        d[f"hh_{n}"] = g["high"].transform(lambda s, n=n: s.rolling(n, min_periods=n).max())
        d[f"ll_{n}"] = g["low"].transform(lambda s, n=n: s.rolling(n, min_periods=n).min())
    fb = pd.to_numeric(d["dist_hh_20"], errors="coerce") if "dist_hh_20" in d else pd.Series(np.nan, index=d.index)
    with np.errstate(divide="ignore", invalid="ignore"):
        d["dist_hh20"] = np.where(d["hh_20"] > 0, d["close"] / d["hh_20"] - 1.0, fb)
        d["dist_ll20"] = np.where(d["ll_20"] > 0, d["close"] / d["ll_20"] - 1.0, np.nan)
    sg = d.groupby("stock_code", sort=False)
    prev_close, prev_ts, prev_seg = sg["close"].shift(1), sg["ts"].shift(1), sg["seg"].shift(1)
    gap = (d["ts"] - prev_ts).dt.days
    ok = prev_close.notna() & (prev_close > 0) & gap.le(5).fillna(False) & (d["seg"] == prev_seg)
    with np.errstate(divide="ignore", invalid="ignore"):
        d["chg_1d"] = np.where(ok, d["close"] / prev_close - 1.0, np.nan)
    d["rowno"] = sg.cumcount().astype(np.int64)
    return d


# ================================================================ the plan, for every row at once
def plan_arrays(close, atr, lvl20, lvl55, dist252, d) -> dict:
    """The screener's trade plan (core.screener.build_plan without option levels) for arrays: close, atr, the 20- and 55-session high (long) or low (short), the distance to the
    52-week high (long) or low (short) as the indicator frame stores it, and the direction. Returns entry_low, entry_high, stop, t1, t2 and valid. Equal to build_plan row by row:
    the targets are the nearest levels 1 to 5 ATR away (2.5 ATR otherwise) and the next one 0.5 to 8 ATR beyond (1.5 ATR further otherwise)."""
    close, atr, lvl20, lvl55, dist252, d = (np.asarray(x, dtype=float) for x in (close, atr, lvl20, lvl55, dist252, d))
    with np.errstate(divide="ignore", invalid="ignore"):
        valid = (close > 0) & (atr > 0) & ((d == 1) | (d == -1))
        stop = close - d * screener.STOP_ATR * atr
        valid &= stop > 0
        lvl52 = np.where(dist252 > -1, close / (1 + dist252), np.nan)
        away = []
        for lv in (lvl20, lvl55, lvl52):
            a = (lv - close) * d / atr
            away.append(np.where(np.isfinite(lv) & (lv > 0) & ((lv - close) * d > 0), a, np.inf))
        A = np.stack(away, axis=1)
        in1 = (A >= screener.MIN_TARGET_ATR) & (A <= screener.MAX_T1_ATR)
        t1a = np.min(np.where(in1, A, np.inf), axis=1)
        t1a = np.where(np.isfinite(t1a), t1a, screener.FALLBACK_T1_ATR)
        in2 = (A >= (t1a[:, None] + screener.T2_MIN_GAP_ATR)) & (A <= screener.MAX_T2_ATR)
        t2a = np.min(np.where(in2, A, np.inf), axis=1)
        t2a = np.where(np.isfinite(t2a), t2a, t1a + screener.FALLBACK_T2_STEP_ATR)
        t1 = close + d * t1a * atr
        t2 = close + d * t2a * atr
        lo = np.where(d > 0, close, close - screener.ZONE_ATR * atr)
        hi = np.where(d > 0, close + screener.ZONE_ATR * atr, close)
    return {"entry_low": lo, "entry_high": hi, "stop": stop, "t1": t1, "t2": t2, "valid": valid}


# ================================================================ choosing the signals
def _records(d: pd.DataFrame, rows: np.ndarray) -> list:
    cols = [c for c in STATE_NEEDED if c in d.columns]
    return d.iloc[rows][cols].to_dict("records")


def setup_signals(d: pd.DataFrame, cooldown: int = COOLDOWN) -> pd.DataFrame:
    """Every (row, setup) the screener's rules match, thinned so that a stock's setup is not counted again for `cooldown` sessions after a signal. Columns: row (position in d),
    setup, direction, tech_aligned. Only rows whose trend is up, down or turning can match a rule, so the others are not looked at."""
    fam = d["trend_state"].isin(screener.UP_TRENDS + screener.DOWN_TRENDS).to_numpy()
    rows = np.flatnonzero(fam)
    recs = _records(d, rows)
    out_row, out_set, out_dir, out_votes = [], [], [], []
    for i, r in zip(rows, recs):
        for key in screener.matched_setups(r):
            out_row.append(int(i)); out_set.append(key); direction = screener.SETUPS[key].direction
            out_dir.append(direction); out_votes.append(float(direction * screener.technical_votes(r)["total"]))
    s = pd.DataFrame({"row": np.array(out_row, dtype=np.int64), "setup": out_set, "direction": np.array(out_dir, dtype=np.int64), "tech_aligned": np.array(out_votes, dtype=float)})
    if s.empty:
        return s
    code = d["stock_code"].to_numpy()[s["row"].to_numpy()]
    rowno = d["rowno"].to_numpy()[s["row"].to_numpy()]
    s["_code"], s["_rowno"] = code, rowno
    keep = np.zeros(len(s), dtype=bool)
    for (_, _), g in s.sort_values(["_code", "setup", "_rowno"], kind="stable").groupby(["_code", "setup"], sort=False):
        last = None
        for idx, rn in zip(g.index, g["_rowno"]):
            if last is None or rn - last >= cooldown:
                keep[s.index.get_loc(idx)] = True
                last = rn
    return s[keep].drop(columns=["_code", "_rowno"]).reset_index(drop=True)


def baseline_signals(d: pd.DataFrame, stride: int = STRIDE) -> pd.DataFrame:
    """Rows for the baseline: every `stride`-th session of every stock (counting from its first row), once per direction. Columns: row, direction, trend (True when the stock
    was already in a trend of that direction that day)."""
    sel = np.flatnonzero((d["rowno"].to_numpy() % stride) == 0)
    st = d["trend_state"].to_numpy()[sel].astype(object)
    parts = []
    for direction, fam in ((1, screener.UP_TRENDS), (-1, screener.DOWN_TRENDS)):
        parts.append(pd.DataFrame({"row": sel.astype(np.int64), "direction": direction, "trend": np.isin(st, fam)}))
    return pd.concat(parts, ignore_index=True)


# ================================================================ replaying them
def replay(d: pd.DataFrame, rows: np.ndarray, direction: np.ndarray, holds=HOLDS, schemes=SCHEMES, params: costs.CostParams | None = None, long_segment: str = "delivery") -> pd.DataFrame:
    """Simulate a trade for each (row, direction) for every hold and scheme. Returns the long table: one row per signal x hold x scheme (position, hold, scheme, status, reason,
    r_gross, cost_r, r_net, held, exit_row). A trade whose window crosses a demerger restart or a hole of more than 7 calendar days is status 'dropped'."""
    p = (params or costs.CostParams()).checked()
    rows = np.asarray(rows, dtype=np.int64)
    direction = np.asarray(direction, dtype=float)
    n, W = len(rows), int(max(holds))
    if n == 0:
        return pd.DataFrame(columns=["pos", "hold", "scheme", "status", "reason", "r_gross", "cost_r", "r_net", "held", "exit_row"])
    g = lambda c: d[c].to_numpy(float)
    close, atr = g("close")[rows], g("atr_14")[rows]
    is_long = direction > 0
    pl = plan_arrays(close, atr, np.where(is_long, g("hh_20")[rows], g("ll_20")[rows]), np.where(is_long, g("hh_55")[rows], g("ll_55")[rows]),
                     np.where(is_long, g("dist_hh_252")[rows] if "dist_hh_252" in d else np.nan, g("dist_ll_252")[rows] if "dist_ll_252" in d else np.nan), direction)
    sc = d["stock_code"].to_numpy()
    last_of = pd.Series(np.arange(len(d), dtype=np.int64)).groupby(sc).max()
    last = pd.Series(sc[rows]).map(last_of).to_numpy(np.int64)
    start = rows + 1
    win = {k: simulate.gather_windows(g(k), start, last, W) for k in ("open", "high", "low", "close")}
    seg_w = simulate.gather_windows(g("seg"), start, last, W)
    day_w = simulate.gather_windows(d["ts"].to_numpy("datetime64[D]").astype("int64").astype(float), start, last, W)
    seg0 = g("seg")[rows]
    day0 = d["ts"].to_numpy("datetime64[D]").astype("int64").astype(float)[rows]
    with np.errstate(invalid="ignore"):
        changed = np.isfinite(seg_w) & (seg_w != seg0[:, None])
        gaps = np.diff(np.concatenate([day0[:, None], day_w], axis=1), axis=1)
        gap_big = np.where(np.isfinite(gaps), gaps, 0.0) > MAX_GAP_DAYS
    seg_name = np.array([costs.segment_for(int(x), long_segment) for x in direction], dtype=object)
    ts_days = d["ts"].to_numpy("datetime64[ns]")
    frames = []
    for hold in holds:
        for scheme in schemes:
            target = pl["t1"] if scheme == "t1" else pl["t2"]
            dropped = np.any(changed[:, :hold], axis=1) | np.any(gap_big[:, :hold], axis=1)      # only the sessions this hold could use are looked at
            res = simulate.simulate_batch(win["open"], win["high"], win["low"], win["close"], np.where(pl["valid"] & ~dropped, direction, np.nan), pl["entry_low"], pl["entry_high"], pl["stop"], target, hold)
            status = np.where(dropped & pl["valid"], "dropped", res["status"])
            closed = status == "closed"
            cost_r = np.full(n, np.nan)
            for sg in costs.SEGMENTS:
                sel = closed & (seg_name == sg)
                if sel.any():
                    cost_r[sel] = costs.cost_in_r(sg, direction[sel], res["entry"][sel], res["exit"][sel], pl["stop"][sel], p)["cost_r"]
            frames.append(pd.DataFrame({"pos": np.arange(n, dtype=np.int64), "hold": hold, "scheme": scheme, "status": status, "reason": res["reason"], "r_gross": res["r_gross"], "cost_r": cost_r,
                                        "r_net": np.where(closed, res["r_gross"] - cost_r, np.nan), "held": res["held"], "exit_row": np.where(closed, start + np.maximum(res["exit_col"], 0), -1)}))
    return pd.concat(frames, ignore_index=True)


# ================================================================ statistics
def month_clusters(ts) -> np.ndarray:
    t = pd.to_datetime(pd.Series(ts))
    return (t.dt.year * 100 + t.dt.month).to_numpy(np.int64)


def _cluster_sums(values, clusters, labels):
    v = np.asarray(values, dtype=float)
    c = np.asarray(clusters)
    s = np.zeros(len(labels))
    k = np.zeros(len(labels))
    pos = np.searchsorted(labels, c)
    np.add.at(s, pos, v)
    np.add.at(k, pos, 1.0)
    return s, k


def cluster_bootstrap(values, clusters, base_values=None, base_clusters=None, draws: int = BOOTSTRAP, seed: int = 20261209) -> dict:
    """Mean of `values` with a 95% interval from resampling whole clusters (months). With base_values the difference mean(values) - mean(base_values) is estimated from the SAME
    cluster draws (paired), so shared market months cancel. Draws in which either side has no trade are skipped. Returns mean, lo, hi, clusters, and for the pair base_mean, base_lo,
    base_hi, edge, edge_lo, edge_hi (NaN without enough data)."""
    nan = float("nan")
    out = {"mean": nan, "lo": nan, "hi": nan, "clusters": 0, "base_mean": nan, "base_lo": nan, "base_hi": nan, "edge": nan, "edge_lo": nan, "edge_hi": nan}
    v = np.asarray(values, dtype=float)
    c = np.asarray(clusters)
    keep = np.isfinite(v)
    v, c = v[keep], c[keep]
    if len(v) == 0:
        return out
    has_b = base_values is not None
    if has_b:
        bv = np.asarray(base_values, dtype=float)
        bc = np.asarray(base_clusters)
        bk = np.isfinite(bv)
        bv, bc = bv[bk], bc[bk]
        labels = np.unique(np.concatenate([c, bc])) if len(bv) else np.unique(c)
    else:
        labels = np.unique(c)
    S, N = _cluster_sums(v, c, labels)
    out["mean"] = float(v.mean())
    out["clusters"] = int(len(np.unique(c)))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(labels), size=(draws, len(labels)))
    with np.errstate(invalid="ignore", divide="ignore"):
        m = np.where(N[idx].sum(1) > 0, S[idx].sum(1) / N[idx].sum(1), np.nan)
    out["lo"], out["hi"] = (float(x) for x in np.nanpercentile(m, [2.5, 97.5])) if np.isfinite(m).any() else (nan, nan)
    if has_b and len(bv):
        BS, BN = _cluster_sums(bv, bc, labels)
        out["base_mean"] = float(bv.mean())
        with np.errstate(invalid="ignore", divide="ignore"):
            bm = np.where(BN[idx].sum(1) > 0, BS[idx].sum(1) / BN[idx].sum(1), np.nan)
        diff = m - bm
        if np.isfinite(bm).any():
            out["base_lo"], out["base_hi"] = (float(x) for x in np.nanpercentile(bm, [2.5, 97.5]))
        if np.isfinite(diff).any():
            out["edge"] = out["mean"] - out["base_mean"]
            out["edge_lo"], out["edge_hi"] = (float(x) for x in np.nanpercentile(diff, [2.5, 97.5]))
    return out


def _stats(g: pd.DataFrame) -> dict:
    fin = g[g["status"] == "closed"]
    n = len(fin)
    r = fin["r_net"].astype(float)
    return {"signals": int(len(g)), "skipped": int(g["status"].astype(str).str.startswith("skip").sum()), "finished": int(n), "win_rate": float((r > 0).mean()) if n else np.nan,
            "target_rate": float(fin["reason"].isin(["target", "target_gap"]).mean()) if n else np.nan, "stop_rate": float(fin["reason"].isin(["stop", "stop_gap"]).mean()) if n else np.nan,
            "time_rate": float((fin["reason"] == "time").mean()) if n else np.nan, "avg_r_gross": float(fin["r_gross"].mean()) if n else np.nan, "avg_r_net": float(r.mean()) if n else np.nan,
            "median_r_net": float(r.median()) if n else np.nan, "avg_held": float(fin["held"].mean()) if n else np.nan, "avg_cost_r": float(fin["cost_r"].mean()) if n else np.nan}


def summarise(trades: pd.DataFrame, draws: int = BOOTSTRAP) -> pd.DataFrame:
    """One row per setup (and per direction overall) x hold x scheme, plus the baselines, with the month-cluster interval and the edge over base_trend (SUMMARY_COLUMNS).
    trades needs: kind (setup, base_all, base_trend), setup, direction, hold, scheme, status, reason, r_gross, cost_r, r_net, held and month."""
    rows = []
    base = {}
    for kind in ("base_all", "base_trend"):
        for (dr, hold, sch), g in trades[trades["kind"] == kind].groupby(["direction", "hold", "scheme"], sort=True):
            fin = g[g["status"] == "closed"]
            base[(kind, dr, hold, sch)] = (fin["r_net"].to_numpy(float), fin["month"].to_numpy())
            st = _stats(g)
            ci = cluster_bootstrap(*base[(kind, dr, hold, sch)], draws=draws)
            rows.append({"kind": kind, "setup": "", "setup_label": "All days" if kind == "base_all" else "Days in a trend", "direction": int(dr), "hold": int(hold), "scheme": sch, **st,
                         "net_lo": ci["lo"], "net_hi": ci["hi"], "months": ci["clusters"]})
    st_trades = trades[trades["kind"] == "setup"]
    groups = [(("setup", s, dr), g) for (s, dr), g in st_trades.groupby(["setup", "direction"], sort=True)] + [(("all", "", dr), g) for dr, g in st_trades.groupby("direction", sort=True)]
    for (kind, s, dr), gg in groups:
        for (hold, sch), g in gg.groupby(["hold", "scheme"], sort=True):
            fin = g[g["status"] == "closed"]
            bt = base.get(("base_trend", dr, hold, sch))
            ci = cluster_bootstrap(fin["r_net"].to_numpy(float), fin["month"].to_numpy(), *(bt if bt else (None, None)), draws=draws)
            rows.append({"kind": kind, "setup": s, "setup_label": (screener.SETUPS[s].label if s else "All setups"), "direction": int(dr), "hold": int(hold), "scheme": sch, **_stats(g),
                         "net_lo": ci["lo"], "net_hi": ci["hi"], "months": ci["clusters"], "base_net": ci["base_mean"], "base_lo": ci["base_lo"], "base_hi": ci["base_hi"],
                         "base_n": int(len(bt[0])) if bt else 0, "edge": ci["edge"], "edge_lo": ci["edge_lo"], "edge_hi": ci["edge_hi"]})
    out = pd.DataFrame(rows)
    for c in SUMMARY_COLUMNS:
        if c not in out:
            out[c] = np.nan
    out["sample"] = np.where(out["finished"] >= MIN_RESULT, "enough to look at", np.where(out["finished"] > 0, "too few", "none finished"))
    return out[SUMMARY_COLUMNS].reset_index(drop=True)


def by_year(trades: pd.DataFrame, hold: int = PRIMARY[0], scheme: str = PRIMARY[1]) -> pd.DataFrame:
    """Average net R and the number of finished trades per signal year for each setup (and the two baselines) at one hold and scheme."""
    t = trades[(trades["hold"] == hold) & (trades["scheme"] == scheme) & (trades["status"] == "closed")].copy()
    t["label"] = np.where(t["kind"] == "setup", t["setup"], t["kind"])
    t["year"] = (t["month"] // 100).astype(int)
    g = t.groupby(["label", "direction", "year"], sort=True)["r_net"].agg(["mean", "count"]).reset_index().rename(columns={"mean": "avg_r_net", "count": "finished"})
    return g[["label", "direction", "year", "finished", "avg_r_net"]]


def by_votes(trades: pd.DataFrame, hold: int = PRIMARY[0], scheme: str = PRIMARY[1]) -> pd.DataFrame:
    """Does a higher technical vote total (aligned with the trade direction) go with better results? Average net R of the setups' finished trades by vote bucket
    (1 or less, 2, 3, 4 or more) and direction."""
    t = trades[(trades["kind"] == "setup") & (trades["hold"] == hold) & (trades["scheme"] == scheme) & (trades["status"] == "closed")].copy()
    if t.empty:
        return pd.DataFrame(columns=["direction", "votes", "finished", "avg_r_net"])
    t["votes"] = pd.cut(t["tech_aligned"], [-99, 1, 2, 3, 99], labels=["1 or less", "2", "3", "4 or more"], right=True, ordered=False).astype(str)
    g = t.groupby(["direction", "votes"], sort=True)["r_net"].agg(["count", "mean"]).reset_index().rename(columns={"count": "finished", "mean": "avg_r_net"})
    return g[["direction", "votes", "finished", "avg_r_net"]]


# ================================================================ the whole run
def run(ind: pd.DataFrame, exclude_codes=(), params: costs.CostParams | None = None, holds=HOLDS, schemes=SCHEMES, stride: int = STRIDE, cooldown: int = COOLDOWN,
        draws: int = BOOTSTRAP, long_segment: str = "delivery", log=lambda *a: None) -> dict:
    """The complete backtest on an indicator frame (indices left out). Returns {'trades', 'summary', 'by_year', 'by_votes', 'meta'}."""
    p = (params or costs.CostParams()).checked()
    t0 = datetime.now()
    d = prepare(ind, exclude_codes)
    if d.empty:
        raise BacktestError("There are no stock candles to test (is the indicator frame empty, or were all instruments excluded?).")
    log(f"Prepared {len(d):,} stock-days of {d['stock_code'].nunique()} stocks, {d['ts'].min():%Y-%m-%d} to {d['ts'].max():%Y-%m-%d}.")
    ss = setup_signals(d, cooldown)
    bs = baseline_signals(d, stride)
    log(f"Setup signals after thinning: {len(ss):,}. Baseline sessions: {len(bs):,} (every {stride}th session of each stock, both directions).")
    rows = np.concatenate([ss["row"].to_numpy(), bs["row"].to_numpy()])
    direction = np.concatenate([ss["direction"].to_numpy(), bs["direction"].to_numpy()])
    meta_cols = pd.DataFrame({"kind": np.concatenate([np.full(len(ss), "setup", dtype=object), np.where(bs["trend"].to_numpy(), "base_trend", "base_all").astype(object)]),
                              "setup": np.concatenate([ss["setup"].to_numpy(dtype=object), np.full(len(bs), "", dtype=object)]), "tech_aligned": np.concatenate([ss["tech_aligned"].to_numpy(), np.full(len(bs), np.nan)]),
                              "direction": direction, "row": rows})
    log("Replaying the trades ...")
    rp = replay(d, rows, direction, holds, schemes, p, long_segment)
    rp = rp.join(meta_cols, on="pos")
    # the baseline of 'all days' includes the trend days too: base_trend rows count in both
    trend_rows = rp[rp["kind"] == "base_trend"].copy()
    trend_rows["kind"] = "base_all"
    rp = pd.concat([rp, trend_rows], ignore_index=True)
    rp["stock_code"] = d["stock_code"].to_numpy()[rp["row"].to_numpy()]
    rp["signal_date"] = d["ts"].to_numpy()[rp["row"].to_numpy()]
    rp["month"] = month_clusters(rp["signal_date"])
    rp["rr_t1"] = np.nan
    trades = rp[["kind", "setup", "direction", "stock_code", "signal_date", "month", "hold", "scheme", "status", "reason", "r_gross", "cost_r", "r_net", "held", "tech_aligned"]].reset_index(drop=True)
    log("Summarising (this includes the bootstrap) ...")
    summary = summarise(trades, draws)
    meta = {"built_at": t0.strftime("%Y-%m-%d %H:%M:%S"), "version": FORMAT_VERSION, "rules_version": screener.RULES_VERSION, "first_day": str(d["ts"].min())[:10], "last_day": str(d["ts"].max())[:10],
            "stocks": int(d["stock_code"].nunique()), "stock_days": int(len(d)), "setup_signals": int(len(ss)), "baseline_sessions": int(len(bs)), "holds": list(holds), "schemes": list(schemes),
            "primary": {"hold": PRIMARY[0], "scheme": PRIMARY[1]}, "stride": stride, "cooldown": cooldown, "bootstrap_draws": draws, "long_segment": long_segment, "params": p.describe(),
            "rate_notes": costs.RATE_NOTES, "caveats": CAVEATS, "seconds": round((datetime.now() - t0).total_seconds(), 1),
            "dropped": int(((trades["status"] == "dropped") & (trades["hold"] == holds[0]) & (trades["scheme"] == schemes[0])).sum())}
    return {"trades": trades, "summary": summary, "by_year": by_year(trades, *PRIMARY), "by_votes": by_votes(trades, *PRIMARY), "meta": meta}


# ================================================================ files
def write_results(folder, res: dict) -> dict:
    """Write the five files into a temporary folder and swap it in; a failure leaves the previous results untouched."""
    folder = Path(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    tmp, old = folder.with_name(folder.name + ".tmp"), folder.with_name(folder.name + ".old")
    for pth in (tmp, old):
        shutil.rmtree(pth, ignore_errors=True)
    tmp.mkdir()
    try:
        for name, key in ((TRADES_FILE, "trades"), (SUMMARY_FILE, "summary"), (YEAR_FILE, "by_year"), (VOTES_FILE, "by_votes")):
            res[key].to_parquet(tmp / name, index=False, compression="zstd")
        meta = dict(res["meta"], files={n: int((tmp / n).stat().st_size) for n in (TRADES_FILE, SUMMARY_FILE, YEAR_FILE, VOTES_FILE)})
        (tmp / META_FILE).write_text(json.dumps(meta, indent=1, default=str), encoding="utf-8")
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if folder.exists():
        try:
            os.replace(folder, old)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    try:
        os.replace(tmp, folder)
    except Exception:
        if old.exists() and not folder.exists():
            os.replace(old, folder)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return meta


def read_meta(folder) -> dict:
    return json.loads((Path(folder) / META_FILE).read_text(encoding="utf-8"))


def read_summary(folder) -> pd.DataFrame:
    return pd.read_parquet(Path(folder) / SUMMARY_FILE)


def read_table(folder, name: str) -> pd.DataFrame:
    return pd.read_parquet(Path(folder) / name)


def status(folder) -> dict:
    """{'state': ok|missing|corrupt|incompatible|stale_rules, 'message', 'meta'}. 'stale_rules' means the screener's rules_version changed since the run. Never raises."""
    folder = Path(folder)
    if not (folder / META_FILE).exists():
        return {"state": "missing", "message": "The backtest has not been run yet.", "meta": None}
    try:
        meta = read_meta(folder)
        meta["built_at"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {"state": "corrupt", "message": f"meta.json cannot be read ({type(e).__name__}).", "meta": None}
    if meta.get("version") != FORMAT_VERSION:
        return {"state": "incompatible", "message": f"Built with format {meta.get('version')}, this workspace reads format {FORMAT_VERSION}.", "meta": meta}
    for name, size in (meta.get("files") or {}).items():
        pth = folder / name
        if not pth.exists() or pth.stat().st_size != size:
            return {"state": "corrupt", "message": f"{name} is missing or its size changed since the run.", "meta": meta}
    if meta.get("rules_version") != screener.RULES_VERSION:
        return {"state": "stale_rules", "message": f"These results are for rules version {meta.get('rules_version')}; the screener is now at version {screener.RULES_VERSION}. Run the backtest again.", "meta": meta}
    return {"state": "ok", "message": "Matches the current rules.", "meta": meta}
