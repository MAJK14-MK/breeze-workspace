"""Synthetic indicator frames for scripts/test_evidence_offline.py. Test helper only: not used by the workspace.

make_ind builds random but reproducible daily candles with the indicator columns the backtest needs (the same columns core.indicators.load_indicator_frame returns).
The same seed always gives the same data, so the test results are repeatable. Keep this file next to test_evidence_offline.py in the scripts folder.
"""
import numpy as np, pandas as pd
TRENDS = ["strong_up", "up", "turning_up", "range", "turning_down", "down", "strong_down"]
def make_ind(n_stocks=12, n_days=400, seed=5, restart=None, with_hole=None, drift=0.0003):
    rng = np.random.default_rng(seed); parts = []
    for k in range(n_stocks):
        close = (200 + 40 * k) * np.exp(np.cumsum(rng.normal(drift, 0.014, n_days)))
        op = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.004, n_days))
        hi = np.maximum(op, close) * (1 + np.abs(rng.normal(0, 0.006, n_days))); lo = np.minimum(op, close) * (1 - np.abs(rng.normal(0, 0.006, n_days)))
        ts = pd.bdate_range("2021-12-09", periods=n_days)
        atr = pd.Series(hi - lo).rolling(14, min_periods=1).mean().to_numpy()
        trend = rng.choice(TRENDS, n_days, p=[0.15, 0.1, 0.08, 0.3, 0.08, 0.1, 0.19])
        d = pd.DataFrame({"stock_code": f"S{k:02d}", "ts": ts, "open": op, "high": hi, "low": lo, "close": close, "volume": 1e6, "seg": 0, "atr_14": atr, "trend_state": trend,
            "st_dir": rng.choice([1.0, -1.0], n_days), "ema_20": close * rng.uniform(0.97, 1.03, n_days), "ema_50": close * rng.uniform(0.94, 1.06, n_days), "rsi_14": rng.uniform(20, 80, n_days),
            "rel_volume": rng.uniform(0.5, 2.5, n_days), "rs_state": rng.choice(["leader", "neutral", "laggard"], n_days), "momentum_state": rng.choice(["strong", "neutral", "weak"], n_days),
            "volatility_state": rng.choice(["squeeze", "normal", "expanded"], n_days, p=[0.1, 0.6, 0.3]), "wk_trend": rng.choice([1.0, 0.0, -1.0], n_days), "volume_state": rng.choice(["surge", "normal", "low"], n_days),
            "dist_hh_252": -rng.uniform(0, 0.3, n_days), "dist_ll_252": rng.uniform(0, 0.6, n_days), "dist_hh_20": -rng.uniform(0, 0.08, n_days)})
        if restart == k: d.loc[d.index >= 250, "seg"] = 1; d.loc[d.index >= 250, ["open", "high", "low", "close", "atr_14"]] *= 0.5
        parts.append(d)
    out = pd.concat(parts, ignore_index=True)
    if with_hole:
        out = out[~((out.stock_code == "S01") & (out.ts >= pd.Timestamp(with_hole[0])) & (out.ts <= pd.Timestamp(with_hole[1])))]
    return out
