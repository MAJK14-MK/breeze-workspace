"""Offline test of core/signal_lab.py (the Signal Lab's machinery). No network, no Breeze, no database.

THE TWO WORLDS. A synthetic market is built in which a hidden trend state (up or down, flipping now and then) drives each stock's returns. In the EDGE world the state is real, and the features (the recent
returns) reveal it: a correct walk-forward must find it. In the NOISE world the returns are pure chance: a correct walk-forward must NOT find an edge, and the verdict must say 'no_edge' every time. A test
that only proved the machinery works when there is an edge would prove nothing about the danger that matters most, which is believing an edge that is not there.

THE LABELS are checked on hand-built candles, one case per rule (target, stop, both in one bar, a gap through the stop, timeout, not yet known, a short, an invalid signal). THE LEAKAGE is checked directly:
flipping the labels of future signals must not change the scores of folds that were trained before them, and changing the candles after a signal day must not change its features."""
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import signal_lab as L

missing = []
for module_name, pip_name in (("lightgbm", "lightgbm"), ("xgboost", "xgboost"), ("sklearn", "scikit-learn")):
    try:
        __import__(module_name)
    except ImportError:
        missing.append(pip_name)
if missing:
    raise SystemExit("STOP: this test needs " + ", ".join(missing) + " (the Signal Lab can train with any one of them, but the test checks all three). Run:  pip install " + " ".join(missing))

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1
def close(a, b, tol=1e-9): return abs(a - b) <= tol
def raises(fn, exc, text=""):
    try:
        fn()
    except exc as e:
        return text in str(e)
    return False
def D(s): return pd.Timestamp(s)

# ================================================================ 1. the regime
idx = pd.bdate_range("2025-01-01", periods=400)
line = pd.Series(100.0 + np.arange(400), index=idx)
alt = pd.Series([100.0, 101.0] * 200, index=idx)
check("THE EFFICIENCY RATIO: a straight line is exactly 1.0 (the change over 20 days equals the distance travelled), a series that goes up and down by the same amount is 0.0 (20 days later it is back where it was), the first 20 values are empty, and a flat series (no distance travelled) is empty, not a division by zero",
      lambda: close(L.efficiency_ratio(line, 20).iloc[50], 1.0) and close(L.efficiency_ratio(alt, 20).iloc[50], 0.0) and L.efficiency_ratio(line, 20).iloc[:20].isna().all() and L.efficiency_ratio(line, 20).iloc[20:].notna().all() and math.isnan(L.efficiency_ratio(pd.Series(100.0, index=idx), 20).iloc[50]))
rng = np.random.default_rng(1)
noisy = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 6000))), index=pd.bdate_range("2000-01-03", periods=6000))
check("REALISED VOLATILITY: a series growing at a constant rate has volatility 0; a random walk with a daily standard deviation of 1% has an annualised volatility near 0.01 x sqrt(252) = 0.1587 (measured over 5,000 days: within 0.01)", lambda: close(L.realised_vol(pd.Series(100 * 1.01 ** np.arange(60), index=idx[:60]), 10).iloc[-1], 0.0, 1e-12) and abs(L.realised_vol(noisy, 5000).iloc[-1] - 0.01 * math.sqrt(252)) < 0.01 and L.realised_vol(noisy, 10).iloc[:10].isna().all())
r2 = np.random.default_rng(7)
base = 100 * np.exp(np.cumsum(r2.normal(0.0, 0.012, 300)))
def tail(kind):
    last = base[-1]
    if kind == "trend": add = last * np.exp(np.cumsum(r2.normal(0.004, 0.0015, 40)))
    elif kind == "range": add = last * (1 + 0.003 * np.tile([1, -1], 20) * r2.uniform(0.9, 1.1, 40))
    else: add = last * np.exp(np.cumsum(r2.normal(0.0, 0.06, 40)))
    return pd.Series(np.concatenate([base, add]), index=pd.bdate_range("2024-01-01", periods=340))
rg_t, rg_r, rg_v = (L.classify_regime(tail(k)) for k in ("trend", "range", "vol"))
check("THE REGIME, in three constructed markets: after 300 ordinary days, 40 days of a calm steady climb are 'trending'; 40 days of calm back-and-forth are 'range_bound'; 40 days of wild swings are 'volatile'; the early days (not enough history) are 'unknown'",
      lambda: rg_t["regime"].iloc[-1] == "trending" and rg_r["regime"].iloc[-1] == "range_bound" and rg_v["regime"].iloc[-1] == "volatile" and (rg_t["regime"].iloc[:30] == "unknown").all() and set(rg_t["regime"].unique()) <= {"trending", "range_bound", "volatile", "unknown"})
mixed = tail("trend")
check("THE THRESHOLDS ARE REAL PARAMETERS: requiring an efficiency ratio above 1.0 (never met) turns the climb into 'range_bound'; a volatility rank threshold of 0 makes every known day 'volatile'; above 1 none is; the columns er, rv and rv_pct are returned",
      lambda: L.classify_regime(mixed, er_trend=1.01)["regime"].iloc[-1] == "range_bound" and L.classify_regime(mixed, er_trend=0.35)["regime"].iloc[-1] == "trending" and (L.classify_regime(mixed, vol_pct_hi=0.0)["regime"].iloc[100:] == "volatile").all() and (L.classify_regime(mixed, vol_pct_hi=1.01)["regime"] != "volatile").all() and set(rg_t.columns) == {"er", "rv", "rv_pct", "regime"})
wide = pd.DataFrame({"a": [1.0, 2, 3, 4, 5, 6], "b": [6.0, 5, 4, 3, 2, 1], "c": [1.0, 1, 1, 1, 1, 9]}, index=pd.bdate_range("2026-01-05", periods=6))
check("BREADTH, by hand: with a 3-day average, on the last day a (6 > 5) is above its average, b (1 < 2) is not, c (9 > 3.67) is above: 2 of 3 = 0.6667; the first days (no average yet) are empty; on day 3, a (3 > 2) above, b (4 > 5) not, c (1 > 1) not: 1/3", lambda: close(L.breadth_above_ma(wide, 3).iloc[-1], 2 / 3, 1e-12) and close(L.breadth_above_ma(wide, 3).iloc[2], 1 / 3, 1e-12) and L.breadth_above_ma(wide, 3).iloc[:2].isna().all())

# ================================================================ 2. the labels, one case per rule
dates = pd.bdate_range("2026-01-05", periods=10)
def candles(bars, sym="A", start=0):
    return pd.DataFrame([{"symbol": sym, "date": dates[start + i], "open": o, "high": h, "low": l_, "close": c} for i, (o, h, l_, c) in enumerate(bars)])
def label_one(bars, sig, horizon=5, sym="A", date=None):
    s = pd.DataFrame([{"symbol": sym, "date": date or dates[0], **sig}])
    r = L.build_labels(s, candles([(100, 101, 99, 100)] + bars), horizon).iloc[0]
    return r["outcome"], r["label"], r["r_multiple"], r["days_to_exit"]
LONG = {"close": 100.0, "stop": 95.0, "t1": 110.0}
SHORT = {"close": 100.0, "stop": 105.0, "t1": 90.0}
check("LONG, THE TARGET IS HIT on day 1 (high 111): outcome 'target', label 1, reward over risk = (110 - 100) / (100 - 95) = 2.0 R, 1 day; on day 2 with a high of exactly 110 (touching counts): the same, 2 days", lambda: label_one([(100, 111, 99, 105)], LONG) == ("target", 1.0, 2.0, 1.0) and label_one([(100, 105, 98, 102), (102, 110, 100, 108)], LONG) == ("target", 1.0, 2.0, 2.0))
check("LONG, THE STOP IS HIT on day 1 (low 94): 'stop', label 0, -1.0 R; a low of exactly 95 counts as hit; a low of 95.01 does not", lambda: label_one([(100, 102, 94, 96)], LONG) == ("stop", 0.0, -1.0, 1.0) and label_one([(100, 102, 95, 96)], LONG)[0] == "stop" and label_one([(100, 102, 95.01, 96)] * 5, LONG)[0] == "timeout")
check("BOTH IN ONE BAR (high 111 and low 94 on the same day) counts as the STOP, the unflattering reading, because the order inside a day is not known", lambda: label_one([(100, 111, 94, 100)], LONG) == ("stop", 0.0, -1.0, 1.0))
check("A GAP THROUGH THE STOP fills at the OPEN, not at the stop: the next day opens at 92 (below the 95 stop): the loss is (92 - 100) / 5 = -1.6 R, not -1; a gap UP through the target fills at the target (2.0 R), never better", lambda: label_one([(92, 93, 90, 91)], LONG) == ("stop", 0.0, -1.6, 1.0) and label_one([(115, 118, 114, 116)], LONG) == ("target", 1.0, 2.0, 1.0))
check("TIMEOUT: nothing hit in the 3 days of a 3-day horizon: 'timeout', label 0, valued at the last close: (103 - 100) / 5 = 0.6 R, 3 days; a day beyond the horizon is not looked at (a target on day 4 of a 3-day horizon does not count)", lambda: label_one([(100, 104, 98, 101), (101, 105, 99, 102), (102, 106, 100, 103)], LONG, horizon=3) == ("timeout", 0.0, 0.6, 3.0) and label_one([(100, 104, 98, 101), (101, 105, 99, 102), (102, 106, 100, 103), (103, 120, 100, 119)], LONG, horizon=3)[0] == "timeout")
check("NOT YET KNOWN: only 2 of the 3 days exist and nothing was hit: 'open', no label, no R (the signal is too recent to label); but a target already hit within those 2 days IS a label", lambda: (lambda r: r[0] == "open" and math.isnan(r[1]) and math.isnan(r[2]) and math.isnan(r[3]))(label_one([(100, 104, 98, 101), (101, 105, 99, 102)], LONG, horizon=3)) and label_one([(100, 104, 98, 101), (101, 111, 99, 102)], LONG, horizon=3)[0] == "target")
check("A SHORT mirrors it: target 90 hit by a low of 89: 'target' +2.0 R; the stop 105 hit by a high of 106: 'stop' -1.0 R; both in one bar: stop; a gap UP through the stop opens at 108: (100 - 108) / 5 = -1.6 R; a timeout is valued as (100 - last close) / 5",
      lambda: label_one([(100, 101, 89, 92)], SHORT) == ("target", 1.0, 2.0, 1.0) and label_one([(100, 106, 98, 104)], SHORT) == ("stop", 0.0, -1.0, 1.0) and label_one([(100, 106, 89, 100)], SHORT)[0] == "stop" and label_one([(108, 110, 107, 109)], SHORT) == ("stop", 0.0, -1.6, 1.0)
      and label_one([(100, 101, 99, 99)] * 3, SHORT, horizon=3) == ("timeout", 0.0, 0.2, 3.0))
check("INVALID SIGNALS get no label: a long whose stop is ABOVE the close, a zero risk (stop = close), a target equal to the close, a symbol with no candles, a missing price (NaN) - each 'invalid' with label NaN",
      lambda: all(label_one([(100, 120, 80, 100)], s_)[0] == "invalid" and math.isnan(label_one([(100, 120, 80, 100)], s_)[1]) for s_ in ({"close": 100.0, "stop": 105.0, "t1": 110.0}, {"close": 100.0, "stop": 100.0, "t1": 110.0}, {"close": 100.0, "stop": 95.0, "t1": 100.0}, {"close": 100.0, "stop": float("nan"), "t1": 110.0}))
      and label_one([(100, 120, 80, 100)], LONG, sym="ZZZ")[0] == "invalid")
def label_custom(first_bar, bars, sig, horizon=5, date=None):
    s = pd.DataFrame([{"symbol": "A", "date": date or dates[0], **sig}])
    r = L.build_labels(s, candles([first_bar] + bars), horizon).iloc[0]
    return r["outcome"], r["label"], r["r_multiple"], r["days_to_exit"]
check("THE SIGNAL DAY'S OWN CANDLE IS NEVER USED: even if the signal day's own bar ranges from 80 to 120 (touching both the stop and the target), the walk starts the NEXT day: five calm days after it give a 'timeout', not a stop or a target", lambda: label_custom((100, 120, 80, 100), [(100, 104, 98, 101)] * 5, LONG)[0] == "timeout")
sat = pd.Timestamp("2026-01-10")
check("A SIGNAL DATED ON A SATURDAY (no candle that day) uses the bars after it: the first bar after Friday 9 Jan is Monday 12 Jan (the 6th candle); a target in that bar is day 1; the bars before the signal are never looked at (a target-touching bar on the Friday is ignored)", lambda: label_custom((100, 101, 99, 100), [(100, 101, 99, 100)] * 3 + [(100, 111, 99, 100), (100, 111, 99, 105)], LONG, date=sat)[0] == "target" and label_custom((100, 101, 99, 100), [(100, 101, 99, 100)] * 3 + [(100, 111, 99, 100), (100, 111, 99, 105)], LONG, date=sat)[3] == 1.0)
sig_after = pd.DataFrame([{"symbol": "A", "date": dates[9], **LONG}])
check("a signal dated on or after the last candle has no future bars: 'open'", lambda: L.build_labels(sig_after, candles([(100, 101, 99, 100)] * 10), 5).iloc[0]["outcome"] == "open")
sigs = pd.DataFrame([{"symbol": "A", "date": dates[0], **LONG}, {"symbol": "B", "date": dates[0], **SHORT}], index=[10, 20])
cd2 = pd.concat([candles([(100, 101, 99, 100), (100, 111, 99, 105)], "A"), candles([(100, 101, 99, 100), (100, 101, 89, 92)], "B")])
lab2 = L.build_labels(sigs, cd2, 5)
check("SEVERAL SIGNALS, SEVERAL SYMBOLS: each is labelled against its own symbol's candles and the result keeps the signals' own index (10 and 20); the columns are outcome, label, r_multiple, days_to_exit", lambda: list(lab2.index) == [10, 20] and list(lab2["outcome"]) == ["target", "target"] and list(lab2.columns) == ["outcome", "label", "r_multiple", "days_to_exit"])

# ================================================================ 3. the features
n = 45
dts = pd.bdate_range("2025-11-03", periods=n)
cl = 100.0 + np.arange(n)
cdf = pd.DataFrame({"symbol": "A", "date": dts, "open": cl, "high": cl + 1, "low": cl - 1, "close": cl, "volume": 1000.0})
sg = pd.DataFrame([{"symbol": "A", "date": dts[30], "close": 130.0, "stop": 126.0, "t1": 138.0, "setup": "breakout", "fo_verdict": "Supports"}], index=[7])
reg = pd.DataFrame({"regime": ["range_bound"] * 25 + ["trending"] * 20}, index=dts)
mk = pd.Series(np.arange(n, dtype=float) + 1000.0, index=dts)
br = pd.Series(np.linspace(0.2, 0.8, n), index=dts)
feat, smap = L.build_features(sg, cdf, regime=reg, market_close=mk, breadth=br)
f = feat.iloc[0]
check("FEATURES, BY HAND, for a signal on day 30 of a line that rises by 1 a day (close 130, high = close + 1, low = close - 1): ret_1 = 130/129 - 1; ret_5 = 130/125 - 1 = 0.04; ret_20 = 130/110 - 1; ATR(14) = 2 so atr_pct = 2/130; the 20-day average of the closes is 120.5 so dist_ma20_atr = (130 - 120.5) / 2 = 4.75; constant volume gives a volume ratio of 1",
      lambda: close(f.ret_1, 130 / 129 - 1) and close(f.ret_5, 0.04) and close(f.ret_20, 130 / 110 - 1) and close(f.atr_pct, 2 / 130) and close(f.dist_ma20_atr, 4.75) and close(f.vol_ratio, 1.0))
check("THE SIGNAL'S OWN NUMBERS: a long (T1 138 above the close 130): direction +1; risk 4 = 3.08% of the close; reward 8 so reward:risk 2.0; the setup is encoded to a stable integer, the F&O verdict 'Supports' to +1; the regime of that day (day 30 is 'trending': days 25 and after) is +1; the market's 5-day return and the breadth are those of that day; the result keeps the signal's index (7)",
      lambda: f.direction == 1 and close(f.risk_pct, 4 / 130) and close(f.reward_risk, 2.0) and f.setup_code == 0 and smap == {"breakout": 0} and f.fo_code == 1 and f.regime_code == 1 and close(f.market_ret_5, mk.iloc[30] / mk.iloc[25] - 1) and close(f.market_breadth, br.iloc[30]) and list(feat.index) == [7] and set(L.FEATURES) <= set(feat.columns))
sg_short = pd.DataFrame([{"symbol": "A", "date": dts[30], "close": 130.0, "stop": 134.0, "t1": 122.0, "setup": "other", "fo_verdict": "against"}])
fs = L.build_features(sg_short, cdf)[0].iloc[0]
check("A SHORT: direction -1, risk (stop above) 4 and reward 8 so 2.0 again, 'against' (any case) is -1; with no regime, market or breadth given those features are empty (not zero)", lambda: fs.direction == -1 and close(fs.risk_pct, 4 / 130) and close(fs.reward_risk, 2.0) and fs.fo_code == -1 and math.isnan(fs.regime_code) and math.isnan(fs.market_ret_5) and math.isnan(fs.market_breadth))
cdf_future = cdf.copy(); cdf_future.loc[cdf_future.date > dts[30], ["open", "high", "low", "close", "volume"]] = [9999.0] * 5
mk_future = mk.copy(); mk_future.loc[mk_future.index > dts[30]] = 123456.0
f2 = L.build_features(sg, cdf_future, regime=reg, market_close=mk_future, breadth=br)[0].iloc[0]
check("NO LEAKAGE IN THE FEATURES: replacing every candle AFTER the signal day (and the market series after it) with absurd values changes none of the signal's features", lambda: all((f[c] == f2[c]) or (math.isnan(f[c]) and math.isnan(f2[c])) for c in L.FEATURES))
fri = dts[29]                                                        # Friday 12 Dec 2025: the next calendar day has no candle
def one_signal(d_): return pd.DataFrame([{"symbol": "A", "date": d_, "close": 129.0, "stop": 125.0, "t1": 137.0, "setup": "breakout", "fo_verdict": "Supports"}])
f_fri, f_sat = L.build_features(one_signal(fri), cdf)[0].iloc[0], L.build_features(one_signal(fri + pd.Timedelta(days=1)), cdf)[0].iloc[0]
check("A SIGNAL DATED ON A SATURDAY (no candle that day) uses the LATEST candle at or before it, Friday's, never Monday's: every price feature equals the Friday signal's", lambda: fri.weekday() == 4 and all((f_fri[c] == f_sat[c]) or (math.isnan(f_fri[c]) and math.isnan(f_sat[c])) for c in ("ret_1", "ret_5", "ret_20", "atr_pct", "dist_ma20_atr", "vol_ratio")) and close(f_sat.ret_5, cdf.set_index("date").loc[fri, "close"] / cdf.set_index("date").loc[dts[24], "close"] - 1))
f_sun = L.build_features(one_signal(fri + pd.Timedelta(days=2)), cdf)[0].iloc[0]
check("A SIGNAL DATED ON A SUNDAY (Friday is 2 days before, Monday 1 day AFTER it) still uses Friday's candle: the NEAREST candle would be Monday's, which does not exist yet at the time of the signal - every price feature equals the Friday signal's", lambda: all((f_fri[c] == f_sun[c]) or (math.isnan(f_fri[c]) and math.isnan(f_sun[c])) for c in ("ret_1", "ret_5", "ret_20", "atr_pct", "dist_ma20_atr", "vol_ratio")))
rr = np.arange(1, n + 1, dtype=float)
cdf_atr = pd.DataFrame({"symbol": "A", "date": dts, "open": 100.0, "high": 100.0 + rr, "low": 100.0 - rr, "close": 100.0, "volume": 1000.0})
f_atr = L.build_features(pd.DataFrame([{"symbol": "A", "date": dts[30], "close": 100.0, "stop": 95.0, "t1": 110.0, "setup": "x", "fo_verdict": "neutral"}]), cdf_atr)[0].iloc[0]
check("THE ATR IS THE 14-DAY AVERAGE of the true range, by hand: closes flat at 100 and ranges that widen by 1 a day (high 100 + k, low 100 - k for row k) give a true range of 2 x (k + 1) per row; on row 30 the last 14 rows (17 to 30) average 49, so atr_pct = 49 / 100 = 0.49 (a 10-day average would give 0.53); the close is exactly at its average so the distance in ATRs is 0",
      lambda: close(f_atr.atr_pct, 0.49) and close(f_atr.dist_ma20_atr, 0.0))
sg_two = pd.DataFrame([{"symbol": "A", "date": dts[35], "close": 135.0, "stop": 131.0, "t1": 143.0, "setup": "momentum", "fo_verdict": "neutral"}, {"symbol": "A", "date": dts[30], "close": 130.0, "stop": 126.0, "t1": 138.0, "setup": "breakout", "fo_verdict": "Supports"}], index=[1, 0])
f_two, map_two = L.build_features(sg_two, cdf)
check("SIGNALS IN ANY ORDER get their own features (the later one listed first): the result is in the order given, each row has its own day's values, and the setup mapping is sorted by name (breakout 0, momentum 1)", lambda: list(f_two.index) == [1, 0] and close(f_two.loc[0, "ret_5"], 0.04) and close(f_two.loc[1, "ret_5"], 135 / 130 - 1) and map_two == {"breakout": 0, "momentum": 1})
codes, m2 = L.encode_setups(pd.Series(["momentum", "never_seen", None]), {"breakout": 0, "momentum": 1})
check("SETUP ENCODING IS STABLE: a name that is in the saved mapping keeps its integer, one that was never seen becomes -1 (and the mapping is not changed), so later signals are scored with the same codes the model was trained on", lambda: list(codes) == [1, -1, -1] and m2 == {"breakout": 0, "momentum": 1})
extra = pd.DataFrame({"date": [dts[30]], "symbol": ["A"], "oi_change": [0.12]})
fx = L.build_features(sg, cdf, extra=extra)[0]
check("EXTRA FEATURES (open-interest features, available only from the day collection began) are joined on date and symbol: present on the day they exist, NaN otherwise", lambda: close(fx.iloc[0]["oi_change"], 0.12) and math.isnan(L.build_features(sg_two, cdf, extra=extra)[0].loc[1, "oi_change"]))

# ================================================================ 4. readiness
def ready_for(days, per_day, pos_rate=0.5):
    n = days * per_day
    lab = pd.Series([1.0 if i < n * pos_rate else 0.0 for i in range(n)])
    dts_ = pd.Series(pd.bdate_range("2025-01-01", periods=days).repeat(per_day))
    return L.readiness(lab, dts_)
check("READINESS BOUNDARIES: 60 trading days with 300 labelled (5 a day) and 150 of each is READY; 59 days is not; 299 labelled is not; 39 of one outcome is not (40 is); the sentence names exactly what is short",
      lambda: ready_for(60, 5)["ready"] and not ready_for(59, 5)["ready"] and "days: 59 of 60" in ready_for(59, 5)["text"] and not ready_for(100, 2)["ready"] and "labelled: 200 of 300" in ready_for(100, 2)["text"] and ready_for(60, 5, 40 / 300)["ready"] and not ready_for(60, 5, 39 / 300)["ready"]
      and "targets: 39 of 40" in ready_for(60, 5, 39 / 300)["text"] and ready_for(60, 5)["text"] == "Enough labelled data to train.")
check("READINESS COUNTS ONLY LABELLED SIGNALS and their distinct days: unlabelled (NaN) signals add nothing; the progress is the smallest fraction of any threshold (30 days of 60 is 0.5), capped at 1; with nothing labelled everything is 0", lambda: close(ready_for(30, 10)["progress"], 0.5) and ready_for(120, 5)["progress"] == 1.0 and (lambda r: r["n_labelled"] == 0 and not r["ready"] and r["progress"] == 0.0)(L.readiness(pd.Series([float("nan")] * 5), pd.Series(pd.bdate_range("2026-01-05", periods=5))))
      and ready_for(60, 5)["n_days"] == 60 and ready_for(60, 5)["thresholds"] == {"days": 60, "labelled": 300, "per_class": 40})

# ================================================================ 5. the two worlds
def make_world(seed, edge, n_sym=30, n_days=320, every=3):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2025-01-01", periods=n_days)
    rows, sigs = [], []
    for s in range(n_sym):
        state, px = 1, 100.0
        closes = []
        for t in range(n_days):
            if rng.random() < 0.04: state = -state
            mu = 0.004 * state if edge else 0.0
            ret = mu + 0.01 * rng.normal()
            o = px
            px = px * math.exp(ret)
            hi, lo = max(o, px) * (1 + abs(rng.normal(0, 0.004))), min(o, px) * (1 - abs(rng.normal(0, 0.004)))
            closes.append(px)
            rows.append({"symbol": f"S{s:02d}", "date": days[t], "open": o, "high": hi, "low": lo, "close": px, "volume": 1e5 * (1 + 0.1 * rng.normal())})
            if t >= 30 and (t + s) % every == 0:
                sigs.append({"symbol": f"S{s:02d}", "date": days[t], "close": px, "stop": px * 0.98, "t1": px * 1.03, "setup": ("a", "b", "c")[int(rng.integers(0, 3))], "fo_verdict": ("Supports", "Neutral", "Against")[int(rng.integers(0, 3))]})
    return pd.DataFrame(sigs), pd.DataFrame(rows)
def prepare(seed, edge, horizon=5, **kw):
    sg_, cd_ = make_world(seed, edge, **kw)
    lab = L.build_labels(sg_, cd_, horizon)
    ft, _ = L.build_features(sg_, cd_)
    df = pd.concat([sg_, lab, ft.drop(columns=["date", "symbol"])], axis=1)
    return df, cd_
DF_E, CD_E = prepare(11, True)
RDY_E = L.readiness(DF_E["label"], DF_E["date"])
check("THE EDGE WORLD HAS ENOUGH DATA: about 2,900 labelled signals over 288 trading days, both outcomes common (the +3% target is reached about a quarter of the time, a harder target than the -2% stop), and the last few days have no label yet because their 5 days have not all happened", lambda: RDY_E["ready"] and RDY_E["n_labelled"] > 2500 and RDY_E["n_days"] > 250 and (DF_E["outcome"] == "open").sum() > 0 and 0.15 < DF_E["label"].mean() < 0.5 and RDY_E["n_targets"] > 500)
WF_E = L.walk_forward(DF_E, L.FEATURES)
fo = WF_E["folds"]
dts_all = np.array(sorted(DF_E[DF_E["label"].notna()]["date"].unique()))
pos = {d: i for i, d in enumerate(dts_all)}
check("THE WALK-FORWARD STRUCTURE: 5 folds, the test blocks follow one another without overlap, every fold's training ends at least 5 trading days BEFORE its test block starts (so every training label was already known), and the training sets only grow",
      lambda: len(fo) == 5 and all(fo.loc[i, "test_end"] < fo.loc[i + 1, "test_start"] for i in range(4)) and all(pos[fo.loc[i, "test_start"]] - pos[fo.loc[i, "train_end"]] >= 5 for i in range(5)) and list(fo["n_train"]) == sorted(fo["n_train"]) and WF_E["model"] == "lightgbm")
check("EVERY SIGNAL IS SCORED OUT OF SAMPLE EXACTLY ONCE (no signal appears in two folds), by dates after the first half of the data, and the scores are probabilities strictly between 0 and 1", lambda: not WF_E["oof"].duplicated(["date", "symbol"]).any() and WF_E["oof"]["date"].min() >= dts_all[int(len(dts_all) * 0.5)] and WF_E["oof"]["p_model"].between(0, 1, inclusive="neither").all() and WF_E["oof"]["p_base"].between(0, 1, inclusive="neither").all())
check("IN THE EDGE WORLD THE MODEL FINDS THE EDGE: the mean out-of-sample AUC is above 0.58 (it is about 0.63 in this deliberately modest world), every fold beats 0.5, and it beats the rules-only baseline (which cannot see the hidden trend: about 0.5) by more than 0.1", lambda: fo["auc_model"].mean() > 0.58 and (fo["auc_model"] > 0.5).all() and fo["auc_model"].mean() - fo["auc_base"].mean() > 0.10 and abs(fo["auc_base"].mean() - 0.5) < 0.05)
V_E = L.verdict(WF_E, RDY_E)
check("...and the VERDICT is 'edge_candidate' with the figures and the roadmap's reminder that 4 to 8 weeks of paper trading must follow; every figure it reports is there", lambda: V_E["verdict"] == "edge_candidate" and V_E["failed"] == [] and "4 to 8 weeks of paper trading" in V_E["next_step"] and set(V_E["figures"]) == {"mean_auc", "share_of_folds_above_0.5", "auc_lift_over_baseline", "top_expectancy_model", "top_expectancy_baseline", "top_n", "ece"} and V_E["figures"]["top_expectancy_model"] > V_E["figures"]["top_expectancy_baseline"])
no_edge = []
for sd in (21, 22, 23, 24):
    d_n, _ = prepare(sd, False)
    w_n = L.walk_forward(d_n, L.FEATURES)
    no_edge.append((w_n["folds"]["auc_model"].mean(), L.verdict(w_n, L.readiness(d_n["label"], d_n["date"]))["verdict"]))
check("IN THE NOISE WORLD NO EDGE IS EVER CLAIMED: over 4 different pure-chance markets the mean out-of-sample AUC stays between 0.45 and 0.56 and the verdict is 'no_edge' every single time (an edge claimed from noise is the failure this lab exists to prevent)", lambda: all(0.45 <= a <= 0.56 for a, _ in no_edge) and all(v == "no_edge" for _, v in no_edge))
d_perm = DF_E.copy(); rs = np.random.default_rng(5); lab_idx = d_perm.index[d_perm["label"].notna()]
d_perm.loc[lab_idx, "label"] = rs.permutation(d_perm.loc[lab_idx, "label"].to_numpy())
w_perm = L.walk_forward(d_perm, L.FEATURES)
check("A LABEL-SHUFFLE SANITY TEST: the edge world with its labels randomly shuffled (the features unchanged) loses the edge: mean AUC within 0.05 of 0.5 and the verdict 'no_edge' - so the AUC above was earned by the relationship, not by the pipeline", lambda: abs(w_perm["folds"]["auc_model"].mean() - 0.5) < 0.05 and L.verdict(w_perm, L.readiness(d_perm["label"], d_perm["date"]))["verdict"] == "no_edge")
# the leakage test: flip the labels of everything from fold 1's test start onwards
flip = DF_E.copy(); cut = fo.loc[1, "test_start"]
m_f = flip["date"] >= cut
flip.loc[m_f & flip["label"].notna(), "label"] = 1 - flip.loc[m_f & flip["label"].notna(), "label"]
WF_F = L.walk_forward(flip, L.FEATURES)
a, b = WF_E["oof"], WF_F["oof"]
check("NO LEAKAGE FROM THE FUTURE INTO A FOLD: flipping every label dated from fold 1's test start onwards leaves the scores of folds 0 AND 1 exactly unchanged (their models never saw those labels), the baseline too; and does change a later fold (the later models did train on the flipped labels, so the flip really reached them)",
      lambda: np.array_equal(a[a.fold <= 1]["p_model"].to_numpy(), b[b.fold <= 1]["p_model"].to_numpy()) and np.array_equal(a[a.fold <= 1]["p_base"].to_numpy(), b[b.fold <= 1]["p_base"].to_numpy()) and not np.array_equal(a[a.fold == 4]["p_model"].to_numpy(), b[b.fold == 4]["p_model"].to_numpy()))
def flipped(df_, date_):
    d_ = df_.copy(); m_ = (d_["date"] == date_) & d_["label"].notna()
    d_.loc[m_, "label"] = 1 - d_.loc[m_, "label"]
    return d_
gap_date = dts_all[pos[fo.loc[1, "test_start"]] - 5]                  # the first day inside fold 1's purge gap: its labels must NOT be used
w_gap, w_ok = L.walk_forward(flipped(DF_E, gap_date), L.FEATURES), L.walk_forward(flipped(DF_E, fo.loc[1, "train_end"]), L.FEATURES)
p1 = lambda w: w["oof"][w["oof"].fold == 1]["p_model"].to_numpy()
check("THE PURGE BOUNDARY IS EXACT: flipping the labels of the first day inside fold 1's 5-day gap changes nothing in fold 1's scores (those labels were not yet known, so they are not used), while flipping the labels of its last allowed training day (its train_end) does change them (so the boundary is not a day too early either)",
      lambda: fo.loc[1, "train_end"] == dts_all[pos[fo.loc[1, "test_start"]] - 6] and np.array_equal(p1(WF_E), p1(w_gap)) and not np.array_equal(p1(WF_E), p1(w_ok)))
WF_E2 = L.walk_forward(DF_E, L.FEATURES)
check("THE WALK-FORWARD IS REPRODUCIBLE: the same data and seed give exactly the same scores; a different seed gives different ones", lambda: np.array_equal(WF_E["oof"]["p_model"].to_numpy(), WF_E2["oof"]["p_model"].to_numpy()) and not np.array_equal(WF_E["oof"]["p_model"].to_numpy(), L.walk_forward(DF_E, L.FEATURES, seed=3)["oof"]["p_model"].to_numpy()))
check("THE PURGE IS A PARAMETER: with a purge of 20 days the gap between training and test grows to at least 20 (and the training sets are smaller); a fold that cannot be trained (too little data) is skipped, not faked", lambda: (lambda w: all(pos[w["folds"].loc[i, "test_start"]] - pos[w["folds"].loc[i, "train_end"]] >= 20 for i in range(len(w["folds"]))) and w["folds"]["n_train"].iloc[0] < fo["n_train"].iloc[0])(L.walk_forward(DF_E, L.FEATURES, purge_days=20))
      and len(L.walk_forward(DF_E.iloc[:40], L.FEATURES)["folds"]) == 0 and len(L.walk_forward(DF_E.iloc[:40], L.FEATURES)["oof"]) == 0)
TT = DF_E[DF_E.label.notna()]
kind_auc, kind_range = {}, {}
for k in ("lightgbm", "xgboost", "sklearn"):
    mdl_k, name_k = L.make_model(k)
    mdl_k.fit(TT.iloc[:1500][L.FEATURES], TT.iloc[:1500]["label"].astype(int))
    pk = mdl_k.predict_proba(TT.iloc[1500:][L.FEATURES])[:, 1]
    kind_auc[k], kind_range[k] = L._auc(TT.iloc[1500:]["label"], pk), (name_k == k and 0 < pk.min() and pk.max() < 1)
check("EVERY MODEL KIND WORKS THROUGH THE SAME INTERFACE: lightgbm, xgboost and scikit-learn each train on the edge world's first 1,500 labelled signals, say their own name, give scores strictly between 0 and 1, and reach an AUC above 0.6 on the rest; 'auto' picks lightgbm; an unknown kind is refused",
      lambda: all(kind_range.values()) and all(v > 0.6 for v in kind_auc.values()) and L.make_model("auto")[1] == "lightgbm" and raises(lambda: L.make_model("deeplearning"), ValueError, "unknown model kind"))

# ================================================================ 6. the rules-only baseline
tr = pd.DataFrame({"setup_code": [0, 0, 0, 0, 1, 1], "fo_code": [1, 1, 1, 1, 0, 0], "label": [1, 1, 0, 0, 1, 0]})
te = pd.DataFrame({"setup_code": [0, 1, 2], "fo_code": [1, 0, 1]})
bs = L._baseline_scores(tr, te, ("setup_code", "fo_code"), "label")
prior = 3 / 6
check("THE RULES-ONLY BASELINE is the hit rate of the (setup, verdict) group in the training signals, smoothed towards the overall rate with a weight of 10: group (0, 1) has 2 hits in 4: (2 + 10 x 0.5) / (4 + 10) = 0.5; group (1, 0) has 1 in 2: (1 + 5) / 12 = 0.5; a group never seen (2, 1) gets the overall rate 0.5 - and a group with a real tilt shows it",
      lambda: close(bs[0], (2 + 10 * prior) / 14) and close(bs[1], (1 + 10 * prior) / 12) and close(bs[2], prior) and L._baseline_scores(pd.DataFrame({"setup_code": [0] * 20, "label": [1] * 18 + [0] * 2}), pd.DataFrame({"setup_code": [0]}), ("setup_code",), "label")[0] > 0.8 and len(L._baseline_scores(tr, te, ("nope",), "label")) == 3)

# ================================================================ 7. expectancy, calibration, the verdict
oof_h = pd.DataFrame({"fold": [0] * 10 + [1] * 10, "p_model": list(range(1, 11)) * 2, "label": [0] * 7 + [1] * 3 + [0] * 7 + [1] * 3, "r_multiple": [-1.0] * 7 + [2.0] * 3 + [-1.0] * 7 + [2.0] * 3})
te_h = L.top_quantile_expectancy(oof_h, "p_model")
check("THE TOP-30% EXPECTANCY, BY HAND: in each fold the scores are 1 to 10; the 70th percentile is 7.3 so the top signals are 8, 9 and 10 (3 per fold, 6 in all); their R multiples are +2 each, the average 2.0, minus the assumed 0.05 R cost = 1.95; their hit rate is 1.0", lambda: te_h["n"] == 6 and close(te_h["expectancy"], 1.95) and close(te_h["hit_rate"], 1.0) and close(L.top_quantile_expectancy(oof_h, "p_model", cost_r=0.5)["expectancy"], 1.5) and close(L.top_quantile_expectancy(oof_h, "p_model", q=0.0)["expectancy"], (2 * 6 - 14) / 20 - 0.05))
check("the quantile is taken WITHIN each fold (scores are not comparable across folds): a second fold whose scores are all 100 times larger gives the same selection - the same 6 signals and the same expectancy 1.95; an empty frame or no R column gives n = 0 and NaN", lambda: (lambda o: L.top_quantile_expectancy(o, "p_model")["n"] == 6 and close(L.top_quantile_expectancy(o, "p_model")["expectancy"], 1.95))(oof_h.assign(p_model=oof_h["p_model"] * np.where(oof_h["fold"] == 1, 100, 1))) and L.top_quantile_expectancy(pd.DataFrame(), "p_model")["n"] == 0 and math.isnan(L.top_quantile_expectancy(oof_h.drop(columns="r_multiple"), "p_model")["expectancy"]))
cal = L.calibration_table([0, 1, 0, 1], [0.05, 0.15, 0.15, 0.95])
check("CALIBRATION, BY HAND: predictions 0.05, 0.15, 0.15, 0.95 with outcomes 0, 1, 0, 1 fall in the bins 0.0-0.1 (1 signal, hit rate 0), 0.1-0.2 (2 signals, hit rate 0.5) and 0.9-1.0 (1 signal, hit rate 1); the ECE is (1/4) x 0.05 + (2/4) x 0.35 + (1/4) x 0.05 = 0.2; the Brier score is (0.0025 + 0.7225 + 0.0225 + 0.0025) / 4 = 0.1875",
      lambda: list(cal["table"]["n"]) == [1, 2, 1] and list(cal["table"]["bin"]) == ["0.0-0.1", "0.1-0.2", "0.9-1.0"] and list(cal["table"]["hit_rate"]) == [0.0, 0.5, 1.0] and close(cal["ece"], 0.2) and close(cal["brier"], 0.1875))
rs2 = np.random.default_rng(2); pp = rs2.uniform(0, 1, 40000); yy = (rs2.uniform(0, 1, 40000) < pp).astype(int)
check("A WELL-CALIBRATED SCORE has a small ECE (outcomes drawn with exactly the predicted probability: ECE under 0.01), a score that says 90% when 50% happens has a large one (0.4), the edges are handled (a prediction of exactly 1.0 lands in the last bin, exactly 0.0 in the first)", lambda: L.calibration_table(yy, pp)["ece"] < 0.01 and close(L.calibration_table([1, 0] * 500, [0.9] * 1000)["ece"], 0.4, 1e-9) and L.calibration_table([1], [1.0])["table"]["bin"].iloc[0] == "0.9-1.0" and L.calibration_table([0], [0.0])["table"]["bin"].iloc[0] == "0.0-0.1")
def synth(auc_m, auc_b, r_good_rows=True, p_model_const=0.5, hit=0.5, base_favours_good=False):
    k = len(auc_m)
    folds = pd.DataFrame({"fold": range(k), "auc_model": auc_m, "auc_base": auc_b})
    rows = []
    for f_ in range(k):
        r = [2.0] * 10 + [-1.0] * 10 if r_good_rows else [-1.0] * 20
        lab = [1] * round(20 * hit) + [0] * (20 - round(20 * hit))
        pb = ([0.9] * 10 + [0.1] * 10) if base_favours_good else ([0.1] * 10 + [0.9] * 10)
        rows.append(pd.DataFrame({"fold": f_, "p_model": p_model_const, "p_base": pb, "label": lab, "r_multiple": r}))
    return {"oof": pd.concat(rows, ignore_index=True), "folds": folds, "model": "lightgbm"}
RD = {"ready": True, "text": "Enough labelled data to train."}
GOOD = dict(auc_m=[0.62] * 10, auc_b=[0.55] * 10)
def vd(**kw): return L.verdict(synth(**{**GOOD, **kw}), RD)
check("THE VERDICT PASSES when every test is met (AUC 0.62 in all 10 folds, baseline 0.55, a calibrated score, a positive expectancy that beats the baseline's): 'edge_candidate', nothing failed", lambda: vd()["verdict"] == "edge_candidate" and vd()["failed"] == [])
check("THE MEAN-AUC TEST CAN FAIL ALONE: mean AUC 0.54 over a baseline of 0.50 (lift 0.04, every fold above 0.5) fails only 'mean AUC >= 0.55'", lambda: vd(auc_m=[0.54] * 10, auc_b=[0.50] * 10)["failed"] == ["mean AUC >= 0.55"])
check("THE FOLD-SHARE TEST CAN FAIL ALONE: 6 folds at 0.60 and 4 at 0.49 (mean 0.556, lift 0.106) fails only 'at least 70% of folds above 0.5'", lambda: vd(auc_m=[0.60] * 6 + [0.49] * 4, auc_b=[0.45] * 10)["failed"] == ["at least 70% of folds above 0.5"])
check("THE LIFT TEST CAN FAIL ALONE: a model at 0.62 over a baseline at 0.605 (lift 0.015) fails only 'AUC lift over the rules-only baseline >= 0.02'", lambda: vd(auc_m=[0.62] * 10, auc_b=[0.605] * 10)["failed"] == ["AUC lift over the rules-only baseline >= 0.02"])
check("THE EXPECTANCY TESTS: signals whose top-ranked trades all lose (R of -1 everywhere) fail the positive-expectancy test AND the beats-the-baseline test (both baselines lose the same); a baseline that favours the good trades makes the model fail 'beats the baseline's' alone", lambda: vd(r_good_rows=False)["failed"] == ["top-30% expectancy after costs is positive", "top-30% expectancy beats the baseline's"] and vd(base_favours_good=True)["failed"] == ["top-30% expectancy beats the baseline's"])
check("THE CALIBRATION TEST CAN FAIL ALONE: a score that says 90% when 50% happens (ECE 0.4) fails only 'calibration error (ECE) <= 0.10'", lambda: vd(p_model_const=0.9)["failed"] == ["calibration error (ECE) <= 0.10"])
check("THE FOLD-SHARE BOUNDARY: 7 of 10 folds above 0.5 passes, 6 of 10 fails", lambda: vd(auc_m=[0.60] * 7 + [0.49] * 3, auc_b=[0.45] * 10)["verdict"] == "edge_candidate" and vd(auc_m=[0.60] * 6 + [0.49] * 4, auc_b=[0.45] * 10)["verdict"] == "no_edge")
check("NO EDGE IS EVER CLAIMED WITHOUT ENOUGH DATA: not ready gives 'not_enough_data' with the readiness sentence, whatever the folds say; a run with no trainable fold gives 'no_edge' ('no fold could be trained')", lambda: (lambda v: v["verdict"] == "not_enough_data" and "Not enough labelled data" in v["failed"][0])(L.verdict(synth(**GOOD), {"ready": False, "text": "Not enough labelled data yet (days: 20 of 60)."})) and L.verdict({"oof": pd.DataFrame(), "folds": pd.DataFrame()}, RD) == {"verdict": "no_edge", "failed": ["no fold could be trained"], "figures": {}})
check("THE ASSUMED COST CAN FLIP THE VERDICT: with the same scores, a cost of 0.05 R leaves the expectancy positive and a cost of 5 R makes it negative: 'no_edge'", lambda: L.verdict(synth(**GOOD), RD, cost_r=0.05)["verdict"] == "edge_candidate" and L.verdict(synth(**GOOD), RD, cost_r=5.0)["verdict"] == "no_edge")

# ================================================================ 8. the reasons behind a score
DFL = DF_E[DF_E.label.notna()]
mdl, nm = L.train_final(DFL, L.FEATURES)
X = DFL.iloc[-6:][L.FEATURES]
rs_ = L.top_reasons(mdl, X, 3)
check("THE TOP 3 REASONS for each of 6 signals: three (feature, contribution) pairs each, ordered by the size of the contribution, and in the edge world the recent returns (ret_20, ret_5 or the distance from the average) are what drive the scores", lambda: len(rs_) == 6 and all(len(r_) == 3 and abs(r_[0][1]) >= abs(r_[1][1]) >= abs(r_[2][1]) for r_ in rs_) and sum(any(f_ in ("ret_20", "ret_5", "dist_ma20_atr", "ret_1") for f_, _ in r_) for r_ in rs_) == 6)
contrib = np.asarray(mdl.booster_.predict(X, pred_contrib=True))
check("THE CONTRIBUTIONS ADD UP: the contributions of every feature plus the base value equal the model's raw score (in log-odds), so the sigmoid of their sum is exactly the probability the model gives (to 1e-9)", lambda: np.allclose(1 / (1 + np.exp(-contrib.sum(axis=1))), mdl.predict_proba(X)[:, 1], atol=1e-9))
mx_, _ = L.make_model("xgboost"); mx_.fit(DFL[L.FEATURES], DFL["label"].astype(int)); ms_, _ = L.make_model("sklearn"); ms_.fit(DFL[L.FEATURES], DFL["label"].astype(int))
check("XGBOOST also gives reasons (three per signal); scikit-learn's model offers none and the function says so with None instead of inventing them", lambda: len(L.top_reasons(mx_, X, 3)) == 6 and L.top_reasons(ms_, X, 3) is None)
mf, nf = L.train_final(DF_E, L.FEATURES, model_kind="sklearn")
check("TRAIN_FINAL trains on every labelled signal and ignores unlabelled ones: it works with any model kind and returns the model's name", lambda: nf == "sklearn" and len(mf.predict_proba(DF_E.iloc[:5][L.FEATURES])) == 5)
src = (ROOT / "core" / "signal_lab.py").read_text(encoding="utf-8")
check("THE LAB PLACES NO ORDER AND TOUCHES NO DATABASE, FILE OR NETWORK: no order call, no Breeze library, no network library, no database, no file writes", lambda: all(w not in src for w in ("place_order", "breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "duckdb", "sqlite", "open(", "write_text", "to_parquet", "to_csv", "pickle")))
print(f"\nAll {passed} checks passed.")
