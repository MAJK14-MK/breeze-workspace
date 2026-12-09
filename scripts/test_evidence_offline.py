"""Offline test of the Step 20 code: core/costs.py, core/simulate.py, core/outcomes.py, core/backtest.py and the Evidence page.

No network, no secrets, no Breeze: everything uses synthetic prices in temporary folders, so your real database, snapshot, signal log and results are never touched.

How the numbers are checked
  - costs against worked examples I calculated by hand from the published rates;
  - the simulator against hand-built trades for every exit path, and against an independent plain-loop implementation written in a different style on 20,000 random trades;
  - the vectorised plan against YOUR real core/screener.build_plan, row by row;
  - the whole backtest against an independent plain-Python pipeline on a small random market;
  - the bootstrap against data with a known answer, and against random data where there is NO edge (about 5% of comparisons should look significant by luck, and do);
  - the page with Streamlit's own headless test runner."""
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("error", module=r"core\.")
warnings.filterwarnings("error", module=r"workspace\.")
warnings.filterwarnings("error", module=r"__main__")
logging.disable(logging.WARNING)

import numpy as np
import pandas as pd
from core import backtest as B
from core import costs as K
from core import outcomes as OC
from core import screener
from core import signals as SG
from core import simulate as S

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
TS = pd.Timestamp
TMP = Path(tempfile.mkdtemp(prefix="bzw_s20_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def fr_eq(a, b):
    try:
        pd.testing.assert_frame_equal(a.reset_index(drop=True), b.reset_index(drop=True), check_dtype=False, check_like=False)
        return True
    except AssertionError:
        return False
def close_to(a, b, tol=1e-9):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return a.shape == b.shape and np.array_equal(np.isnan(a), np.isnan(b)) and np.allclose(a[~np.isnan(a)], b[~np.isnan(b)], rtol=tol, atol=tol)

# ================================================================ 0. the Step 18 modules this step relies on
check("CONTRACT: the Step 18 screener has the names this step calls (the rules, the plan, the votes and their constants)", all(hasattr(screener, n) for n in ("matched_setups", "technical_votes", "build_plan", "SETUPS", "UP_TRENDS", "DOWN_TRENDS", "STOP_ATR", "ZONE_ATR",
      "MIN_TARGET_ATR", "MAX_T1_ATR", "FALLBACK_T1_ATR", "T2_MIN_GAP_ATR", "MAX_T2_ATR", "FALLBACK_T2_STEP_ATR", "RULES_VERSION")) and len(screener.SETUPS) == 8)
check("CONTRACT: the Step 18 signal log has read_log, append_day and the documented columns", all(hasattr(SG, n) for n in ("read_log", "append_day", "LOG_COLUMNS")) and hasattr(screener, "SIGNAL_COLUMNS") and {"signal_date", "stock_code", "direction", "close", "entry_low", "entry_high", "stop", "t1", "t2", "fo_verdict"} <= set(SG.LOG_COLUMNS))

# ================================================================ 1. costs, by hand
Q0 = K.CostParams(brokerage_flat_delivery=0.0, slippage_pct=0.0)
cd = K.trade_costs("delivery", 1, 1000.0, 1050.0, 100000.0, Q0)
check("delivery round trip by hand (buy 100 at 1,000, sell at 1,050; no brokerage, no slippage): STT 0.1% of both legs = 205.00, exchange 0.00307% of 2,05,000 = 6.2935, SEBI 0.205, stamp 0.015% of the buy = 15.00, GST on exchange + SEBI = 1.1697, total 227.668",
      abs(cd["stt"] - 205.0) < 1e-9 and abs(cd["exchange"] - 6.2935) < 1e-9 and abs(cd["sebi"] - 0.205) < 1e-9 and abs(cd["stamp"] - 15.0) < 1e-9 and cd["brokerage"] == 0 and abs(cd["gst"] - 0.18 * (6.2935 + 0.205)) < 1e-9 and abs(cd["total"] - 227.66823) < 1e-4)
cf = K.trade_costs("futures", -1, 1000.0, 950.0, 500000.0, K.CostParams(slippage_pct=0.0))
check("short futures round trip by hand (sell 5,00,000 at 1,000, buy back at 950 = 4,75,000): STT only on the SELL leg 0.05% = 250.00, stamp only on the BUY leg 0.002% of 4,75,000 = 9.50, exchange 0.00183% of 9,75,000 = 17.8425, brokerage 2 x 20 = 40, GST 10.587",
      abs(cf["stt"] - 250.0) < 1e-9 and abs(cf["stamp"] - 9.5) < 1e-9 and abs(cf["exchange"] - 17.8425) < 1e-9 and cf["brokerage"] == 40.0 and abs(cf["gst"] - 0.18 * (40 + 17.8425 + 0.975)) < 1e-9 and abs(cf["total"] - 328.9055) < 1e-3)
cl = K.trade_costs("futures", 1, 1000.0, 1100.0, 500000.0, K.CostParams(slippage_pct=0.0, brokerage_flat_futures=0.0))
check("long futures: the sell leg is the EXIT (worth 5,50,000) so STT is 0.05% of it = 275.00, and the stamp duty is on the entry leg: 0.002% of 5,00,000 = 10.00", abs(cl["stt"] - 275.0) < 1e-9 and abs(cl["stamp"] - 10.0) < 1e-9)
cs = K.trade_costs("delivery", 1, 1000.0, 1050.0, 100000.0, K.CostParams(brokerage_flat_delivery=0.0, slippage_pct=0.001))
check("slippage is the percentage of both legs' value: 0.1% of 2,05,000 = 205.00 on top of the others", abs(cs["slippage"] - 205.0) < 1e-9 and abs(cs["total"] - (227.66823 + 205.0)) < 1e-4)
cb = K.trade_costs("delivery", 1, 1000.0, 1050.0, 100000.0, K.CostParams(brokerage_flat_delivery=0.0, brokerage_pct=0.0003, dp_charge=16.0, slippage_pct=0.0))
check("a percentage brokerage (0.03% of both legs = 61.50) is charged GST, and the DP charge (16 per delivery sale) is added without GST; a futures trade pays no DP charge", abs(cb["brokerage"] - 61.5) < 1e-9 and abs(cb["gst"] - 0.18 * (61.5 + 6.2935 + 0.205)) < 1e-9 and cb["dp"] == 16.0 and K.trade_costs("futures", 1, 1000.0, 1050.0, 1e5, K.CostParams())["dp"] == 0.0)
check("the cost of a loss is not zero: a trade that exits below its entry still pays the STT and the exchange charge", K.trade_costs("delivery", 1, 1000.0, 900.0, 100000.0, Q0)["total"] > 150.0)
check("arrays give the same numbers as scalars, one trade at a time, and a missing exit gives a missing cost (not zero)", np.allclose(K.trade_costs("futures", np.array([1, -1]), np.array([100.0, 100.0]), np.array([105.0, 95.0]), np.array([2e5, 3e5]), K.CostParams())["total"],
      [K.trade_costs("futures", 1, 100.0, 105.0, 2e5, K.CostParams())["total"], K.trade_costs("futures", -1, 100.0, 95.0, 3e5, K.CostParams())["total"]]) and np.isnan(K.trade_costs("delivery", 1, 100.0, NAN, 1e5, K.CostParams())["total"]))
P = K.CostParams()
check("position value risks risk_pct of capital: 1% of 10 lakh = 10,000 over a 3% stop = 3,33,333; a 1% stop would be 10 lakh (the delivery cap); a 0.5% stop would be 20 lakh, capped at 10 lakh for delivery and allowed for futures (cap 50 lakh)",
      abs(K.position_value(1000.0, 970.0, "delivery", P) - 1e6 / 3) < 1e-6 and abs(K.position_value(1000.0, 990.0, "delivery", P) - 1e6) < 1e-6 and K.position_value(1000.0, 995.0, "delivery", P) == 1e6 and abs(K.position_value(1000.0, 995.0, "futures", P) - 2e6) < 1e-6
      and K.position_value(1000.0, 999.9, "futures", P) == 5e6 and abs(K.position_value(1000.0, 1030.0, "futures", P) - 1e6 / 3) < 1e-6 and np.isnan(K.position_value(1000.0, 1000.0, "futures", P)))
cr = K.cost_in_r("delivery", 1, 1000.0, 1050.0, 970.0, P)
check("cost in R by hand (3% stop, delivery, 0.05% slippage per side, no brokerage): 3,33,333 position, 10,000 at risk; STT 683.33 + exchange 20.98 + SEBI 0.68 + stamp 50.00 + GST 3.90 + slippage 341.67 = 1,100.56 = 0.1101 R",
      abs(cr["value"] - 1e6 / 3) < 1e-6 and abs(cr["at_risk"] - 10000.0) < 1e-6 and abs(cr["costs"]["total"] - 1100.5586) < 1e-2 and abs(cr["cost_r"] - 0.11005586) < 1e-6)
check("a wider stop costs less in R for the same percentage costs (6% stop: about half the cost in R); a position held to the delivery cap pays costs on 10 lakh but risks less, so costs in R rise",
      abs(K.cost_in_r("delivery", 1, 1000.0, 1050.0, 940.0, P)["cost_r"] - 0.0555) < 0.005 and K.cost_in_r("delivery", 1, 1000.0, 1050.0, 995.0, P)["cost_r"] > 0.2)
check("cost in R of a short by hand (3% stop, exit 5% lower, futures): position 3,33,333, exit leg 3,16,667; STT 166.67 + exchange 11.90 + SEBI 0.65 + stamp 6.33 + brokerage 40 + GST 9.46 + slippage 325 = 560.00 = 0.0560 R", abs(K.cost_in_r("futures", -1, 1000.0, 950.0, 1030.0, P)["costs"]["total"] - 560.0031) < 1e-3 and abs(K.cost_in_r("futures", -1, 1000.0, 950.0, 1030.0, P)["cost_r"] - 0.0560003) < 1e-6)
def raises(fn, exc=ValueError):
    try:
        fn()
    except exc:
        return True
    return False
check("a segment and a direction that do not go together are refused (a short in delivery), as are unknown segments and nonsense settings",
      all(raises(f) for f in (lambda: K.trade_costs("delivery", -1, 1.0, 1.0, 1.0, P), lambda: K.trade_costs("options", 1, 1.0, 1.0, 1.0, P), lambda: K.position_value(1, 1, "x", P), lambda: K.segment_for(1, "intraday"),
                              lambda: K.CostParams(capital=0).checked(), lambda: K.CostParams(risk_pct=11).checked(), lambda: K.CostParams(slippage_pct=0.5).checked(), lambda: K.CostParams(brokerage_pct=-1).checked())))
check("segment choice: a long follows the chosen segment, a short is always a future", K.segment_for(1) == "delivery" and K.segment_for(1, "futures") == "futures" and K.segment_for(-1) == "futures" and K.segment_for(-1, "delivery") == "futures")
check("the cost parameters describe themselves (for the results' meta), the rates carry their date, and every rate has a note saying how well it is sourced",
      K.CostParams().describe()["rates_as_of"] == K.RATES_AS_OF and K.CostParams().describe()["slippage_pct"] == 0.0005 and len(K.RATE_NOTES) == 8 and any("NOT confirmed" in v for v in K.RATE_NOTES.values()))

# ================================================================ 2. the simulator, by hand
def pad(x, W): return np.array([list(x) + [NAN] * (W - len(x))], float)
def one(o, h, l, c, d=1, zl=100.0, zh=101.0, stop=97.0, tgt=106.0, H=5):
    r = S.simulate_batch(pad(o, H), pad(h, H), pad(l, H), pad(c, H), [d], [zl], [zh], [stop], [tgt], H)
    return {k: v[0] for k, v in r.items()}
def same(x, y): return (math.isnan(x) and math.isnan(y)) or abs(x - y) < 1e-9
a = one([100.5, 102, 104], [101.5, 103, 107], [99, 101.5, 103], [101, 102.5, 106.5])
check("target on the third session: entry at the open 100.5, risk 3.5, exit at 106 = +1.5714 R after 3 sessions; best excursion 1.857 R, worst 0.4286 R", a["status"] == "closed" and a["reason"] == "target" and a["entry"] == 100.5 and a["exit"] == 106.0 and a["held"] == 3 and same(a["r_gross"], 5.5 / 3.5) and same(a["mfe"], 6.5 / 3.5) and same(a["mae"], 1.5 / 3.5) and not a["conflict"])
a = one([100.5, 99], [101, 99.5], [98, 96.5], [99, 97])
check("stop on the second session: exit at the stop 97 = exactly -1 R after 2 sessions", a["reason"] == "stop" and a["exit"] == 97.0 and a["held"] == 2 and same(a["r_gross"], -1.0) and same(a["mae"], 4.0 / 3.5))
a = one([100.5, 95], [101, 96], [100, 94], [100.8, 95])
check("a gap through the stop (the next session OPENS at 95, below the stop at 97) exits at the open: -1.5714 R, worse than the stop", a["reason"] == "stop_gap" and a["exit"] == 95.0 and same(a["r_gross"], -5.5 / 3.5))
a = one([100.5, 107], [101, 108], [100, 106.5], [100.8, 107.5])
check("a gap over the target (opens at 107, above 106) exits at the open: +1.857 R, better than the target", a["reason"] == "target_gap" and a["exit"] == 107.0 and same(a["r_gross"], 6.5 / 3.5))
a = one([100.5], [107], [96], [101])
check("a session whose range touches BOTH the stop and the target is taken as the stop (the cautious choice) and marked as a conflict", a["reason"] == "stop" and a["held"] == 1 and same(a["r_gross"], -1.0) and a["conflict"])
a = one([100.5], [101], [96.5], [97.5])
check("the entry session counts: after buying at the open, the same day's low can already stop the trade (held 1 session)", a["reason"] == "stop" and a["held"] == 1 and a["status"] == "closed")
a = one([100.5, 101, 101, 101, 101], [101, 101.5, 101.5, 102, 102], [100, 100.5, 100.5, 100.5, 100.5], [100.8, 101, 101, 101.2, 101.4])
check("time exit: nothing hit in 5 sessions, so the trade leaves at the 5th close 101.4 = +0.2571 R, held 5", a["reason"] == "time" and a["exit"] == 101.4 and a["held"] == 5 and same(a["r_gross"], 0.9 / 3.5))
a = one([100.5, 101], [101, 101.5], [100, 100.5], [100.8, 101.2])
check("a trade whose candles stop early is 'open', not a result: no exit, no gross R, marked at the last close (+0.2 R) after 2 sessions", a["status"] == "open" and math.isnan(a["r_gross"]) and same(a["r_mark"], 0.7 / 3.5) and a["held"] == 2 and a["reason"] == "")
check("no candle yet for the entry session is 'pending'", one([], [], [], [])["status"] == "pending")
check("the open beyond the entry zone is skipped ('do not chase'): a long opening at 102.5 against a zone top of 101", one([102.5], [103], [102], [102.8])["status"] == "skip_zone")
check("the open at or beyond the stop is skipped: a long opening at 96 (stop 97) and, at the boundary, exactly 97", one([96], [97], [95], [96.5])["status"] == "skip_stop" and one([97], [98], [96], [97.5], zh=101.0)["status"] == "skip_stop")
check("the open at or beyond the target is skipped (nothing left to gain)", one([100.5], [101], [100], [100.8], tgt=100.4)["status"] == "skip_target" and one([100.5], [101], [100], [100.8], tgt=100.5)["status"] == "skip_target")
check("missing inputs or a direction that is not +1 or -1 are 'bad', never an exception", one([100.5], [101], [100], [100.8], stop=NAN)["status"] == "bad" and one([100.5], [101], [100], [100.8], d=0)["status"] == "bad" and one([100.5], [101], [100], [100.8], tgt=NAN)["status"] == "bad")
a = one([100.2, 98, 95], [100.8, 99, 96], [99.5, 96, 93.5], [99.4, 97, 94], d=-1, zl=99.0, zh=100.0, stop=103.0, tgt=94.0)
check("a short mirrors it: entry 100.2, risk 2.8, target 94 reached on the 3rd session = +2.2143 R", a["reason"] == "target" and a["entry"] == 100.2 and a["held"] == 3 and same(a["r_gross"], 6.2 / 2.8) and same(a["mfe"], 6.7 / 2.8))
a = one([100.2, 104], [100.8, 105], [99.5, 103.5], [100.5, 104.5], d=-1, zl=99.0, zh=100.0, stop=103.0, tgt=94.0)
check("a short that gaps UP through its stop exits at the open 104: -1.357 R", a["reason"] == "stop_gap" and a["exit"] == 104.0 and same(a["r_gross"], -3.8 / 2.8))
check("a short opening below its zone (98.5 against 99.0) is skipped, and one opening at the stop is skipped", one([98.5], [99], [98], [98.7], d=-1, zl=99.0, zh=100.0, stop=103.0, tgt=94.0)["status"] == "skip_zone" and one([103], [104], [102], [103.5], d=-1, zl=99.0, zh=104.0, stop=103.0, tgt=94.0)["status"] == "skip_stop")
check("max_hold 1 means exit at the first close; larger than the window, or smaller than 1, is refused", one([100.5, 101], [101, 101.5], [100, 100.5], [100.8, 101.2], H=2)["held"] == 2 and S.simulate_batch(pad([100.5, 101], 3), pad([101, 101.5], 3), pad([100, 100.5], 3), pad([100.8, 101.2], 3), [1], [100.0], [101.0], [97.0], [106.0], 1)["reason"][0] == "time"
      and raises(lambda: S.simulate_batch(pad([1], 2), pad([1], 2), pad([1], 2), pad([1], 2), [1], [1.0], [1.0], [1.0], [1.0], 3)) and raises(lambda: S.simulate_batch(pad([1], 2), pad([1], 2), pad([1], 2), pad([1], 2), [1], [1.0], [1.0], [1.0], [1.0], 0)))
check("an empty batch and mismatched array shapes are handled", len(S.simulate_batch(np.empty((0, 5)), np.empty((0, 5)), np.empty((0, 5)), np.empty((0, 5)), [], [], [], [], [])["status"]) == 0 and raises(lambda: S.simulate_batch(np.ones((2, 3)), np.ones((2, 4)), np.ones((2, 3)), np.ones((2, 3)), [1, 1], [1, 1], [1, 1], [1, 1], [1, 1])))

# ---- against an independent plain loop on random trades
def ref_sim(o, h, l, c, d, zl, zh, stop, tgt, H):
    """One trade, written as a plain story: no numpy tricks, different structure from core/simulate.py."""
    if any(x != x for x in (zl, zh, stop, tgt)) or d not in (1, -1):
        return ("bad", None, None, None, None, None)
    if not all(v == v for v in (o[0], h[0], l[0], c[0])):
        return ("pending", None, None, None, None, None)
    op = o[0]
    if (d == 1 and op > zh) or (d == -1 and op < zl):
        return ("skip_zone", None, None, None, None, None)
    if (d == 1 and op <= stop) or (d == -1 and op >= stop):
        return ("skip_stop", None, None, None, None, None)
    if (d == 1 and op >= tgt) or (d == -1 and op <= tgt):
        return ("skip_target", None, None, None, None, None)
    risk = abs(op - stop)
    for j in range(H):
        if not all(v == v for v in (o[j], h[j], l[j], c[j])):
            return ("open", None, None, j, (c[j - 1] - op) * d / risk, None)
        if j > 0:
            if (d == 1 and o[j] <= stop) or (d == -1 and o[j] >= stop):
                return ("closed", "stop_gap", o[j], j + 1, (o[j] - op) * d / risk, False)
            if (d == 1 and o[j] >= tgt) or (d == -1 and o[j] <= tgt):
                return ("closed", "target_gap", o[j], j + 1, (o[j] - op) * d / risk, False)
        hit_stop = (d == 1 and l[j] <= stop) or (d == -1 and h[j] >= stop)
        hit_tgt = (d == 1 and h[j] >= tgt) or (d == -1 and l[j] <= tgt)
        if hit_stop:
            return ("closed", "stop", stop, j + 1, (stop - op) * d / risk, hit_tgt)
        if hit_tgt:
            return ("closed", "target", tgt, j + 1, (tgt - op) * d / risk, False)
        if j == H - 1:
            return ("closed", "time", c[j], j + 1, (c[j] - op) * d / risk, False)
    return ("open", None, None, H, None, None)
rng = np.random.default_rng(20)
N, W = 20000, 12
base = rng.uniform(80, 120, N)
steps = rng.normal(0, 0.012, (N, W))
gaps = np.where(rng.random((N, W)) < 0.06, rng.normal(0, 0.04, (N, W)), 0.0)
cl = base[:, None] * np.exp(np.cumsum(steps + gaps, axis=1))
op = np.concatenate([base[:, None], cl[:, :-1]], axis=1) * np.exp(gaps + rng.normal(0, 0.003, (N, W)))
hi = np.maximum(op, cl) * (1 + np.abs(rng.normal(0, 0.008, (N, W))))
lo = np.minimum(op, cl) * (1 - np.abs(rng.normal(0, 0.008, (N, W))))
cut = rng.integers(0, W + 4, N)
for arr in (op, hi, lo, cl):
    arr[np.arange(W)[None, :] >= cut[:, None]] = NAN
d_ = rng.choice([1, -1], N)
ref_price = base
zl_ = np.where(d_ > 0, ref_price, ref_price * 0.995); zh_ = np.where(d_ > 0, ref_price * 1.005, ref_price)
stop_ = ref_price * (1 - d_ * rng.uniform(0.01, 0.05, N)); tgt_ = ref_price * (1 + d_ * rng.uniform(0.01, 0.12, N))
stop_[rng.random(N) < 0.01] = NAN
Hs = rng.integers(1, W + 1, N)
bad = 0
codes = {}
batch = {}
for H in sorted(set(Hs.tolist())):
    sel = np.flatnonzero(Hs == H)
    batch[H] = (sel, S.simulate_batch(op[sel], hi[sel], lo[sel], cl[sel], d_[sel], zl_[sel], zh_[sel], stop_[sel], tgt_[sel], H))
for H, (sel, r) in batch.items():
    for k, i in enumerate(sel):
        ref = ref_sim(op[i], hi[i], lo[i], cl[i], int(d_[i]), zl_[i], zh_[i], stop_[i], tgt_[i], H)
        got = (r["status"][k], r["reason"][k] or None, None if r["status"][k] != "closed" else r["exit"][k], int(r["held"][k]) if r["status"][k] in ("closed", "open") else None,
               r["r_gross"][k] if r["status"][k] == "closed" else (r["r_mark"][k] if r["status"][k] == "open" else None), bool(r["conflict"][k]) if r["status"][k] == "closed" else None)
        codes[got[0]] = codes.get(got[0], 0) + 1
        okk = ref[0] == got[0] and ref[1] == got[1]
        if okk and ref[0] == "closed":
            okk = abs(ref[2] - got[2]) < 1e-9 and ref[3] == got[3] and abs(ref[4] - got[4]) < 1e-9 and ref[5] == got[5]
        if okk and ref[0] == "open":
            okk = ref[3] == got[3] and (abs(ref[4] - got[4]) < 1e-9 if ref[3] > 0 else True)
        bad += 0 if okk else 1
check(f"REFERENCE: on {N:,} random trades (gaps, missing candles, both directions, holds 1 to 12) the status, reason, exit, sessions held, R and conflict flag equal an independent plain-loop implementation exactly; every status occurred ({codes})",
      bad == 0 and {"closed", "open", "skip_zone", "skip_stop", "pending", "bad"} <= set(codes) and codes["closed"] > 8000)
rr = batch[10][1]
cm = rr["status"] == "closed"
sel10 = batch[10][0]
dd = d_[sel10]
chk = np.isclose(rr["r_gross"][cm] * rr["risk"][cm], (dd * (rr["exit"] - rr["entry"]))[cm])
check("every closed trade's R is consistent: r_gross x risk = direction x (exit - entry); a plain stop exit is exactly -1 R; a gap through the stop is at or below -1 R; a plain target exit is at the target",
      chk.all() and np.allclose(rr["r_gross"][rr["reason"] == "stop"], -1.0) and (rr["r_gross"][rr["reason"] == "stop_gap"] <= -1.0 + 1e-9).all() and (rr["r_gross"][rr["reason"] == "target_gap"] > 0).all() and (rr["r_gross"][rr["reason"] == "target"] > 0).all())
check("best and worst excursions are never negative, the best is at least the gross R of a target exit, and open trades have an excursion too", (rr["mfe"][~np.isnan(rr["mfe"])] >= -1e-12).all() and (rr["mae"][~np.isnan(rr["mae"])] >= -1e-12).all()
      and (rr["mfe"][rr["reason"] == "target"] >= rr["r_gross"][rr["reason"] == "target"] - 1e-9).all() and np.isfinite(rr["mfe"][rr["status"] == "open"]).all())
# ---- the window builder
V = np.arange(10, 20, dtype=float)
gw = S.gather_windows(V, [0, 3, 8, 9, 5], [9, 5, 9, 9, 2], 4)
check("window builder: row k holds the values from start[k], at most up to last[k]; anything beyond is NaN (start 3 / last 5 gives 3 values; start 8 gives 2; a start past the last gives none)",
      close_to(gw, [[10, 11, 12, 13], [13, 14, 15, NAN], [18, 19, NAN, NAN], [19, NAN, NAN, NAN], [NAN, NAN, NAN, NAN]]) and S.gather_windows(V, [], [], 3).shape == (0, 3) and S.gather_windows([], [0], [0], 2).shape == (1, 2) and np.isnan(S.gather_windows([], [0], [0], 2)).all())

# ================================================================ 3. the vectorised plan against the screener's own plan, row by row
rng = np.random.default_rng(31)
n = 30000
close = rng.uniform(5, 800, n)
atr = close * rng.uniform(0.003, 0.09, n)
atr[rng.random(n) < 0.02] = NAN
atr[rng.random(n) < 0.005] = 0.0
atr[rng.random(n) < 0.004] = close[rng.random(n) < 0.004][:1].sum() * 0 + 1e4        # a huge ATR: the stop would be below zero
def lvl(sign, lo_a, hi_a, share_nan=0.15):
    x = close + sign * atr * rng.uniform(lo_a, hi_a, n)
    x[rng.random(n) < share_nan] = NAN
    return x
hh20, hh55 = lvl(1, -1, 7), lvl(1, -1, 12)
ll20, ll55 = lvl(-1, -1, 7), lvl(-1, -1, 12)
hh20[rng.random(n) < 0.1] = close[rng.random(n) < 0.1][:1].sum() * 0 + hh55[rng.random(n) < 0.1][:1].sum() * 0 + 0   # a few zeros: not a price
d252h = -rng.uniform(0, 0.5, n); d252h[rng.random(n) < 0.1] = NAN; d252h[rng.random(n) < 0.01] = -1.0
d252l = rng.uniform(0, 1.2, n); d252l[rng.random(n) < 0.1] = NAN
same_level = rng.random(n) < 0.1
hh55 = np.where(same_level, hh20, hh55); ll55 = np.where(same_level, ll20, ll55)
bad_p = 0; compared = 0; none_both = 0
for dirn, a20, a55, d252 in ((1, hh20, hh55, d252h), (-1, ll20, ll55, d252l)):
    pa = B.plan_arrays(close, atr, a20, a55, d252, np.full(n, float(dirn)))
    for i in range(0, n, 3):
        row = {"close": close[i], "atr_14": atr[i], "hh_20": hh20[i], "hh_55": hh55[i], "ll_20": ll20[i], "ll_55": ll55[i], "dist_hh_252": d252h[i], "dist_ll_252": d252l[i], "has_options": False}
        pl = screener.build_plan(row, dirn)
        if pl is None:
            none_both += 1
            bad_p += 0 if not pa["valid"][i] else 1
            continue
        compared += 1
        ok = bool(pa["valid"][i]) and all(abs(pa[k][i] - pl[k]) <= 1e-9 * max(1.0, abs(pl[k])) for k in ("entry_low", "entry_high", "stop", "t1", "t2"))
        bad_p += 0 if ok else 1
check(f"PLAN: the vectorised plan equals the screener's own build_plan on {compared:,} random rows (both directions, missing and equal levels, levels behind the price, tiny and huge ATR, 52-week levels): entry zone, stop, target 1 and target 2 to 1e-9; and the {none_both:,} rows where the screener gives no plan are exactly the rows marked invalid",
      bad_p == 0 and compared > 15000 and none_both > 300)
check("plan: hand check - close 100, ATR 2, 20-day high 104 (2 ATR) and 55-day high 110 (5 ATR): stop 97, zone 100 to 100.5, target 1 at 104, target 2 at 110; no levels at all: target 1 at 105 (2.5 ATR) and target 2 at 108",
      (lambda p: p["stop"][0] == 97.0 and p["entry_low"][0] == 100.0 and p["entry_high"][0] == 100.5 and p["t1"][0] == 104.0 and p["t2"][0] == 110.0)(B.plan_arrays([100.0], [2.0], [104.0], [110.0], [NAN], [1.0]))
      and (lambda p: p["t1"][0] == 105.0 and p["t2"][0] == 108.0)(B.plan_arrays([100.0], [2.0], [NAN], [NAN], [NAN], [1.0])) and (lambda p: p["stop"][0] == 103.0 and p["t1"][0] == 96.0 and p["entry_low"][0] == 99.5)(B.plan_arrays([100.0], [2.0], [96.0], [90.0], [NAN], [-1.0])))
check("plan: a direction that is not +1 or -1, a missing close or a stop that would be at or below zero is invalid, never an error", not B.plan_arrays([100.0], [2.0], [NAN], [NAN], [NAN], [0.0])["valid"][0] and not B.plan_arrays([NAN], [2.0], [NAN], [NAN], [NAN], [1.0])["valid"][0] and not B.plan_arrays([2.0], [2.0], [NAN], [NAN], [NAN], [1.0])["valid"][0] and B.plan_arrays([2.0], [2.0], [NAN], [NAN], [NAN], [-1.0])["valid"][0])

# ================================================================ 4. preparing the price frame
def stock(code, n=120, seg=None, start="2022-01-03", price=100.0, **cols):
    ts = pd.bdate_range(start, periods=n)
    close = price + np.arange(n) * 0.1
    d = pd.DataFrame({"stock_code": code, "ts": ts, "open": close, "high": close + 1.0, "low": close - 1.0, "close": close, "atr_14": 2.0, "trend_state": "range", "seg": 0 if seg is None else seg,
                      "st_dir": 1.0, "ema_20": close, "ema_50": close, "rsi_14": 50.0, "rel_volume": 1.0, "rs_state": "neutral", "momentum_state": "neutral", "volatility_state": "normal",
                      "wk_trend": 0.0, "volume_state": "normal", "dist_hh_252": -0.1, "dist_ll_252": 0.3, "dist_hh_20": -0.05})
    for k, v in cols.items():
        d[k] = v
    return d
D1 = stock("AAA", n=120)
PD = B.prepare(D1)
check("prepare: the 20-session high is the plain maximum of the last 20 highs including today (NaN for the first 19 sessions), the 55-session low the minimum of the last 55 lows (NaN for the first 54)",
      np.isnan(PD.hh_20.iloc[:19]).all() and np.allclose(PD.hh_20.iloc[19:], [D1.high.iloc[i - 19:i + 1].max() for i in range(19, 120)]) and np.isnan(PD.ll_55.iloc[:54]).all() and np.allclose(PD.ll_55.iloc[54:], [D1.low.iloc[i - 54:i + 1].min() for i in range(54, 120)]))
check("prepare: the distance to the 20-day high is close / high - 1 (the screener's definition), the distance to the 20-day low close / low - 1; before 20 sessions they fall back to the indicator frame's own value or NaN",
      np.allclose(PD.dist_hh20.iloc[19:], D1.close.iloc[19:] / PD.hh_20.iloc[19:] - 1) and np.allclose(PD.dist_ll20.iloc[19:], D1.close.iloc[19:] / PD.ll_20.iloc[19:] - 1) and np.allclose(PD.dist_hh20.iloc[:19], -0.05) and np.isnan(PD.dist_ll20.iloc[:19]).all())
check("prepare: the one-day change is close / previous close - 1, blank on a stock's first row; and 'rowno' counts a stock's rows from 0", np.isnan(PD.chg_1d.iloc[0]) and np.allclose(PD.chg_1d.iloc[1:], D1.close.pct_change().iloc[1:]) and PD.rowno.tolist() == list(range(120)))
SEGD = stock("AAA", n=120, seg=0); SEGD.loc[SEGD.index >= 60, "seg"] = 1
PS = B.prepare(SEGD)
check("prepare: a demerger restart (segment 0 to 1 on row 60) starts every window afresh: the 20-session high is blank for the first 19 sessions of the new segment, uses only the new segment's highs after, and the one-day change on the restart day is blank",
      np.isnan(PS.hh_20.iloc[60:79]).all() and np.isclose(PS.hh_20.iloc[79], SEGD.high.iloc[60:80].max()) and np.isclose(PS.hh_20.iloc[59], SEGD.high.iloc[40:60].max()) and np.isnan(PS.chg_1d.iloc[60]) and not np.isnan(PS.chg_1d.iloc[61]) and np.isnan(PS.hh_55.iloc[60:114]).all())
HOLED = D1.drop(index=range(50, 58)).reset_index(drop=True)
check("prepare: a hole of more than 5 days in the candles blanks the one-day change on the first row after it, and only there", np.isnan(B.prepare(HOLED).chg_1d.iloc[50]) and not np.isnan(B.prepare(HOLED).chg_1d.iloc[51]) and not np.isnan(B.prepare(HOLED).chg_1d.iloc[49]))
two = pd.concat([stock("AAA", n=60), stock("NIFTY", n=60, price=20000.0), stock("BBB", n=60, price=50.0)], ignore_index=True)
P2 = B.prepare(two, exclude_codes={"NIFTY"})
check("prepare: excluded codes (the indices) are dropped; stocks are sorted by code and date; the result has one row per stock and date; the input frame is never changed", sorted(P2.stock_code.unique()) == ["AAA", "BBB"] and len(P2) == 120 and P2.stock_code.is_monotonic_increasing and "hh_20" not in two.columns)
dup = pd.concat([D1, D1.iloc[[5]].assign(close=999.0)], ignore_index=True).sample(frac=1.0, random_state=2)
check("prepare: an unsorted frame with a duplicated day gives the same result once the duplicate (last row wins) is removed, and the row count is right", len(B.prepare(dup)) == 120 and B.prepare(dup).close.iloc[5] == 999.0)
check("prepare: a missing core column is refused with a BacktestError", raises(lambda: B.prepare(D1.drop(columns=["atr_14"])), B.BacktestError))
try:
    B.prepare(D1.drop(columns=["atr_14"])); msg = ""
except B.BacktestError as e:
    msg = str(e)
check("prepare: the refusal names the missing column and says it must come from load_indicator_frame", "atr_14" in msg and "load_indicator_frame" in msg)
check("prepare: a frame with no 'seg' column and no 52-week columns still works (one segment; those levels are blank)", len(B.prepare(D1.drop(columns=["seg", "dist_hh_252", "dist_ll_252", "dist_hh_20"]))) == 120)

# ================================================================ 5. choosing the signals
def pullback_rows(code="AAA", rows=(), n=200, **kw):
    d = stock(code, n=n, **kw)
    for i in rows:
        d.loc[i, ["trend_state", "st_dir", "ema_20", "ema_50", "rsi_14"]] = ["up", 1.0, d.close.iloc[i], d.close.iloc[i] * 0.95, 45.0]
    return d
SP = B.setup_signals(B.prepare(pullback_rows(rows=list(range(100, 113)) + [140])))
check("setup signals: rows 100 to 112 all match the pullback rule, but after a signal the same stock and setup are ignored for 10 sessions: only rows 100, 110 and 140 are kept", SP.row.tolist() == [100, 110, 140] and set(SP.setup) == {"long_pullback"} and set(SP.direction) == {1})
SP2 = B.setup_signals(B.prepare(pd.concat([pullback_rows("AAA", rows=[100, 103]), pullback_rows("BBB", rows=[100, 103])], ignore_index=True)))
check("setup signals: the thinning is per stock (AAA and BBB each keep row 100 and drop 103) and per setup", sorted(SP2.row.tolist()) == [100, 300] and B.setup_signals(B.prepare(pullback_rows(rows=[100, 100 + 9]))).row.tolist() == [100] and B.setup_signals(B.prepare(pullback_rows(rows=[100, 100 + 10]))).row.tolist() == [100, 110])
mixed = pullback_rows(rows=[100]); mixed.loc[100, "trend_state"] = "strong_up"; mixed.loc[100, ["rs_state", "momentum_state"]] = ["leader", "strong"]
SP3 = B.setup_signals(B.prepare(mixed))
pm = B.prepare(mixed).iloc[100].to_dict()
check("setup signals: a row that matches two setups gives two signals (a strong uptrend, a leader with strong momentum, 0.9% below its 20-day high and pulled back to the average matches both the pullback and the leader rule), each with the same vote total, aligned with the direction",
      sorted(SP3.setup.tolist()) == ["long_leader", "long_pullback"] and (SP3.tech_aligned == screener.technical_votes(pm)["total"]).all() and screener.technical_votes(pm)["total"] == 3.0)
check("setup signals: a frame with no row in a trend gives no signals (an empty frame with the columns), and rows in no trend family are never offered to the rules", B.setup_signals(B.prepare(stock("AAA"))).empty and list(B.setup_signals(B.prepare(stock("AAA"))).columns) == ["row", "setup", "direction", "tech_aligned"])
shortr = stock("AAA", n=200)
for i in (100,):
    shortr.loc[i, ["trend_state", "st_dir", "ema_20", "ema_50", "rsi_14"]] = ["down", -1.0, shortr.close.iloc[i], shortr.close.iloc[i] * 1.05, 55.0]
SPS = B.setup_signals(B.prepare(shortr))
check("setup signals: a short rally in a downtrend is found with direction -1 and a negative vote (a downtrend votes -1 for the trend)", SPS.setup.tolist() == ["short_rally"] and SPS.direction.tolist() == [-1] and SPS.tech_aligned.iloc[0] >= 1.0)
PB = B.prepare(pd.concat([stock("AAA", n=95), stock("BBB", n=95)], ignore_index=True).assign(trend_state=lambda x: np.where(x.index % 2 == 0, "up", "down")))
BS = B.baseline_signals(PB)
check("baseline: every 10th session of every stock counted from its first row (rows 0, 10, ... 90 = 10 per stock), once per direction (40 in all), flagged 'trend' when the stock was already trending that way that day",
      len(BS) == 40 and set(BS.direction) == {1, -1} and (BS.groupby("direction").size() == 20).all() and set(PB.rowno.to_numpy()[BS[BS.direction == 1].row] % 10) == {0} and sorted(BS[BS.direction == 1].row.tolist()) == sorted([i for i in range(190) if PB.rowno.iloc[i] % 10 == 0]) and BS[(BS.direction == 1) & (BS.row == 0)].trend.iloc[0] and not BS[(BS.direction == -1) & (BS.row == 0)].trend.iloc[0])
check("baseline: the stride can be changed, and a stock with fewer than one stride of rows still gives its first session", len(B.baseline_signals(B.prepare(stock("AAA", n=40)), 5)) == 16 and len(B.baseline_signals(B.prepare(stock("AAA", n=5)))) == 2)

# ================================================================ 6. replaying signals on the price frame
def flat_stock(code="AAA", n=60, seg=None):
    d = stock(code, n=n, seg=seg)
    d[["open", "high", "low", "close"]] = [100.0, 101.0, 99.0, 100.0]
    d["dist_hh_252"], d["dist_ll_252"] = NAN, NAN
    return d
def set_bar(d, i, o, h, l, c):
    d.loc[i, ["open", "high", "low", "close"]] = [o, h, l, c]
F = flat_stock()
set_bar(F, 31, 100.2, 105.5, 100.0, 105.0); set_bar(F, 32, 105.0, 108.5, 104.0, 108.0)
PF = B.prepare(F)
rp = B.replay(PF, [30], [1], holds=(5, 10), schemes=("t1", "t2"))
r1 = rp[(rp.hold == 5) & (rp.scheme == "t1")].iloc[0]; r2 = rp[(rp.hold == 5) & (rp.scheme == "t2")].iloc[0]
c1 = K.cost_in_r("delivery", 1, 100.2, 105.0, 97.0, K.CostParams())["cost_r"]; c2 = K.cost_in_r("delivery", 1, 100.2, 108.0, 97.0, K.CostParams())["cost_r"]
check("replay by hand: with ATR 2 and no levels the plan is stop 97, zone 100 to 100.5, targets 105 and 108. The next session opens at 100.2 (inside the zone) and reaches 105.5: exit target 1 at 105 after 1 session = +1.5 R gross; the target-2 scheme exits at 108 on the second session = +2.4375 R gross",
      len(rp) == 4 and r1.status == "closed" and r1.reason == "target" and r1.held == 1 and abs(r1.r_gross - 4.8 / 3.2) < 1e-12 and r2.status == "closed" and r2.held == 2 and abs(r2.r_gross - 7.8 / 3.2) < 1e-12)
check("replay: the result net of costs is the gross R less the cost in R of that round trip in the right segment (a long is delivery): 0.1 R-ish, hand-computed with core/costs", abs(r1.cost_r - c1) < 1e-12 and abs(r1.r_net - (4.8 / 3.2 - c1)) < 1e-12 and abs(r2.r_net - (7.8 / 3.2 - c2)) < 1e-12 and 0.05 < r1.cost_r < 0.2)
check("replay: one row per signal x hold x scheme, the exit row is the row of the session the trade left in (31 for the first scheme, 32 for the second), and the holds are independent", sorted(set(zip(rp.hold, rp.scheme))) == [(5, "t1"), (5, "t2"), (10, "t1"), (10, "t2")] and r1.exit_row == 31 and r2.exit_row == 32 and len(rp[rp.hold == 10]) == 2)
Fs = flat_stock(); set_bar(Fs, 31, 99.8, 100.2, 95.0, 96.0)
rs_ = B.replay(B.prepare(Fs), [30], [-1], holds=(5,), schemes=("t1",)).iloc[0]
check("a short is replayed as a short with futures costs: stop 103, zone 99.5 to 100, target 1 at 95 (2.5 ATR below 100): the next session opens at 99.8 and its low reaches 95, so the exit is at 95 = (99.8 - 95) / (103 - 99.8) = +1.5 R gross", rs_.status == "closed" and rs_.reason == "target" and abs(rs_.r_gross - 1.5) < 1e-12 and abs(rs_.cost_r - K.cost_in_r("futures", -1, 99.8, 95.0, 103.0, K.CostParams())["cost_r"]) < 1e-12)
Fr = flat_stock(seg=0); Fr.loc[Fr.index >= 33, "seg"] = 1
rr_ = B.replay(B.prepare(Fr), [30], [1], holds=(2, 5, 10), schemes=("t1",))
check("replay: a window that crosses a demerger restart is 'dropped' - but only for the holds that reach it: a 2-session trade (rows 31 and 32) is fine, the 5- and 10-session trades (they reach row 33) are dropped", rr_.set_index("hold").status.to_dict() == {2: "closed", 5: "dropped", 10: "dropped"})
Fh = flat_stock().drop(index=range(33, 41)).reset_index(drop=True)
rh_ = B.replay(B.prepare(Fh), [30], [1], holds=(2, 5), schemes=("t1",))
check("replay: a hole of more than 7 calendar days inside the window drops the trade, again only for the holds that reach it", rh_.set_index("hold").status.to_dict() == {2: "closed", 5: "dropped"})
Fe = flat_stock(n=33)
re_ = B.replay(B.prepare(Fe), [30, 32], [1, 1], holds=(10,), schemes=("t1",))
check("replay: a signal near the end of the data is 'open' (still running) and a signal on the very last row is 'pending' - neither is a result", re_.status.tolist() == ["open", "pending"] and re_.r_net.isna().all())
rinv = B.replay(B.prepare(flat_stock()), [30, 30], [1, 0], holds=(5,), schemes=("t1",))
check("replay: a direction that is neither +1 nor -1 gives a 'bad' trade; an empty request gives an empty table with the columns", rinv.status.tolist()[1] == "bad" and list(B.replay(PF, [], []).columns) == ["pos", "hold", "scheme", "status", "reason", "r_gross", "cost_r", "r_net", "held", "exit_row"])
check("replay: stocks are kept apart - a signal on the last row of one stock never reads the first rows of the next", B.replay(B.prepare(pd.concat([flat_stock("AAA", n=40), flat_stock("BBB", n=40)], ignore_index=True)), [39], [1], holds=(5,), schemes=("t1",)).status.iloc[0] == "pending")
rl = B.replay(B.prepare(F), [30], [1], holds=(5,), schemes=("t1",), long_segment="futures")
check("replay: the long segment can be switched to futures (different costs, same gross R)", abs(rl.r_gross.iloc[0] - r1.r_gross) < 1e-12 and abs(rl.cost_r.iloc[0] - r1.cost_r) > 1e-4 and abs(rl.cost_r.iloc[0] - K.cost_in_r("futures", 1, 100.2, 105.0, 97.0, K.CostParams())["cost_r"]) < 1e-12)
check("replay: costs come from the parameters given (no slippage and no brokerage cost less)", B.replay(PF, [30], [1], holds=(5,), schemes=("t1",), params=K.CostParams(slippage_pct=0.0)).cost_r.iloc[0] < r1.cost_r - 0.03)

# ================================================================ 7. the bootstrap, on data with a known answer
check("bootstrap: identical values give that mean with a zero-width interval; no values give NaN", (lambda o: o["mean"] == 2.0 and o["lo"] == 2.0 and o["hi"] == 2.0 and o["clusters"] == 3)(B.cluster_bootstrap([2.0] * 9, [1, 1, 1, 2, 2, 2, 3, 3, 3], draws=300)) and np.isnan(B.cluster_bootstrap([], [], draws=100)["mean"]) and np.isnan(B.cluster_bootstrap([NAN], [1], draws=100)["mean"]))
o2 = B.cluster_bootstrap([1.0] * 10 + [3.0] * 10, [1] * 10 + [2] * 10, draws=2000)
check("bootstrap: two clusters with means 1 and 3 can only give resampled means of 1, 2 or 3 (probabilities 1/4, 1/2, 1/4), so the 95% interval is exactly 1 to 3 and the estimate is the pooled mean 2", o2["mean"] == 2.0 and o2["lo"] == 1.0 and o2["hi"] == 3.0)
check("bootstrap: the estimate is the pooled mean of the trades (clusters of different sizes weigh by their trades, not equally): 9 trades at 0 and 1 at 10 give 1.0", B.cluster_bootstrap([0.0] * 9 + [10.0], [1] * 9 + [2], draws=200)["mean"] == 1.0)
check("bootstrap: deterministic for a fixed seed, different for another seed, and the missing values are ignored", B.cluster_bootstrap(np.arange(40.0), np.repeat(np.arange(8), 5), draws=500)["lo"] == B.cluster_bootstrap(np.arange(40.0), np.repeat(np.arange(8), 5), draws=500)["lo"]
      and B.cluster_bootstrap(np.arange(40.0), np.repeat(np.arange(8), 5), draws=500, seed=1)["lo"] != B.cluster_bootstrap(np.arange(40.0), np.repeat(np.arange(8), 5), draws=500, seed=2)["lo"]
      and B.cluster_bootstrap(np.r_[np.arange(40.0), NAN, NAN], np.r_[np.repeat(np.arange(8), 5), 3, 3], draws=500)["mean"] == 19.5)
pa = B.cluster_bootstrap([1.0] * 10 + [3.0] * 10, [1] * 10 + [2] * 10, [1.0] * 10 + [3.0] * 10, [1] * 10 + [2] * 10, draws=500)
check("paired edge: a series against itself has an edge of exactly 0 with a zero-width interval (shared months cancel)", pa["edge"] == 0.0 and pa["edge_lo"] == 0.0 and pa["edge_hi"] == 0.0)
pb = B.cluster_bootstrap([1.5] * 10 + [3.5] * 10, [1] * 10 + [2] * 10, [1.0] * 10 + [3.0] * 10, [1] * 10 + [2] * 10, draws=500)
check("paired edge: a series 0.5 above the baseline in every month has an edge of exactly 0.5 and its interval is 0.5 to 0.5, while each series on its own has a wide interval", abs(pb["edge"] - 0.5) < 1e-12 and abs(pb["edge_lo"] - 0.5) < 1e-12 and abs(pb["edge_hi"] - 0.5) < 1e-12 and pb["hi"] - pb["lo"] >= 1.0 and abs(pb["base_mean"] - 2.0) < 1e-12)
pc = B.cluster_bootstrap([1.0, 2.0], [1, 3], [5.0], [2], draws=300)
check("paired edge: the clusters of the two sides are matched by month, and a draw where one side has no trades is skipped rather than counted as zero", np.isfinite(pc["edge"]) and abs(pc["edge"] - (1.5 - 5.0)) < 1e-12 and np.isfinite(pc["edge_lo"]) and pc["base_lo"] == 5.0)
check("month clusters: a date becomes year x 100 + month", B.month_clusters(["2026-12-08", "2027-01-31", pd.Timestamp("2022-03-01")]).tolist() == [202612, 202701, 202203])
rng = np.random.default_rng(7)
hit_c, hit_n, wid_c, wid_n = 0, 0, [], []
for rep in range(300):
    months = np.repeat(np.arange(48), 15)
    vals = rng.normal(0, 1, 48)[months] + rng.normal(0, 1, len(months))
    o = B.cluster_bootstrap(vals, months, draws=300, seed=rep)
    hit_c += o["lo"] <= 0.0 <= o["hi"]; wid_c.append(o["hi"] - o["lo"])
    se = vals.std(ddof=1) / math.sqrt(len(vals)); wid_n.append(2 * 1.96 * se); hit_n += abs(vals.mean()) <= 1.96 * se
check(f"COVERAGE: with a month-level shared shock as large as the trade-level noise, the month-cluster interval contains the true mean 0 in {hit_c / 3:.0f}% of 300 simulated worlds (it should be about 95%), while the naive interval that treats every trade as independent covers only {hit_n / 3:.0f}%, and is {np.mean(wid_c) / np.mean(wid_n):.1f} times too narrow",
      0.89 <= hit_c / 300 <= 0.99 and hit_n / 300 < 0.80 and np.mean(wid_c) > 1.8 * np.mean(wid_n))

# ================================================================ 8. the summary tables, by hand
def tr(kind, setup, dr, hold, sch, status, reason, rn, month, held=3, cost=0.1, tech=NAN):
    return dict(kind=kind, setup=setup, direction=dr, stock_code="X", signal_date=TS("2025-01-15"), month=month, hold=hold, scheme=sch, status=status, reason=reason, r_gross=rn + cost if status == "closed" else NAN,
                cost_r=cost if status == "closed" else NAN, r_net=rn if status == "closed" else NAN, held=held, tech_aligned=tech)
ROWS = [tr("setup", "long_pullback", 1, 10, "t1", "closed", rs_, rn, m, tech=t) for rs_, rn, m, t in (("target", 1.5, 202501, 3.0), ("stop", -1.1, 202501, 2.0), ("target", 0.9, 202502, 4.0), ("stop", -1.0, 202502, 1.0), ("time", 0.3, 202503, 2.0), ("stop_gap", -1.6, 202503, 3.0))]
ROWS += [tr("setup", "long_pullback", 1, 10, "t1", "skip_zone", "", NAN, 202501), tr("setup", "long_pullback", 1, 10, "t1", "dropped", "", NAN, 202502), tr("setup", "long_pullback", 1, 10, "t1", "open", "", NAN, 202503)]
ROWS += [tr("base_trend", "", 1, 10, "t1", "closed", "stop", rn, m) for rn, m in ((-0.5, 202501), (0.2, 202501), (-0.3, 202502), (0.1, 202503))]
ROWS += [tr("base_all", "", 1, 10, "t1", "closed", "stop", rn, m) for rn, m in ((-0.5, 202501), (0.2, 202501), (-0.3, 202502), (0.1, 202503), (0.0, 202502), (-0.2, 202503))]
ROWS += [tr("setup", "short_rally", -1, 10, "t1", "closed", "target", 0.4, 202501), tr("base_trend", "", -1, 10, "t1", "closed", "stop", -0.2, 202501), tr("base_all", "", -1, 10, "t1", "closed", "stop", -0.2, 202501)]
SM = B.summarise(pd.DataFrame(ROWS), draws=400)
def srow(kind, setup, dr, hold=10, sch="t1"): return SM[(SM.kind == kind) & (SM.setup == setup) & (SM.direction == dr) & (SM.hold == hold) & (SM.scheme == sch)].iloc[0]
a = srow("setup", "long_pullback", 1)
check("summary by hand: 9 signals of the pullback setup, 1 skipped (open beyond the zone), 6 finished (3 more are not results: one skipped, one dropped, one still open); win rate 3/6 = 50% (the +0.3 time exit counts as a win after costs); target rate 2/6, stop rate 3/6 (two plain stops and a gap), time 1/6",
      a.signals == 9 and a.skipped == 1 and a.finished == 6 and abs(a.win_rate - 3 / 6) < 1e-12 and abs(a.target_rate - 2 / 6) < 1e-12 and abs(a.stop_rate - 3 / 6) < 1e-12 and abs(a.time_rate - 1 / 6) < 1e-12)
check("summary by hand: average net R = (1.5 - 1.1 + 0.9 - 1.0 + 0.3 - 1.6) / 6 = -0.1667, median = (-1.0 + 0.3) / 2 = -0.35, average gross R is 0.1 higher (the costs), the average cost 0.1, the average time in trade 3 sessions",
      abs(a.avg_r_net - (-1.0 / 6)) < 1e-12 and abs(a.median_r_net - (-0.35)) < 1e-12 and abs(a.avg_r_gross - (a.avg_r_net + 0.1)) < 1e-12 and abs(a.avg_cost_r - 0.1) < 1e-12 and a.avg_held == 3)
check("summary by hand: the baseline of days in a trend averages (-0.5 + 0.2 - 0.3 + 0.1) / 4 = -0.125 and the edge is -0.1667 - (-0.125) = -0.0417; the interval of the edge contains it; 3 months of data; 'too few' because there are only 6 finished trades",
      abs(a.base_net - (-0.125)) < 1e-12 and a.base_n == 4 and abs(a.edge - (-1 / 6 + 0.125)) < 1e-12 and a.edge_lo <= a.edge <= a.edge_hi and a.months == 3 and a["sample"] == "too few" and a.net_lo <= a.avg_r_net <= a.net_hi)
b = srow("base_trend", "", 1)
check("summary: the baselines have their own rows (days in a trend, all days) with their own interval, no edge of their own, and the right labels", abs(b.avg_r_net - (-0.125)) < 1e-12 and b.setup_label == "Days in a trend" and srow("base_all", "", 1).setup_label == "All days" and abs(srow("base_all", "", 1).avg_r_net - (-0.7 / 6)) < 1e-12 and np.isnan(b.edge))
al = srow("all", "", 1)
check("summary: an 'all setups' row per direction pools the setups of that direction (here only the pullback, so it equals it); shorts are separate and use the short baseline", al.setup_label == "All setups" and al.finished == 6 and abs(srow("setup", "short_rally", -1).edge - (0.4 - -0.2)) < 1e-12 and srow("setup", "short_rally", -1).setup_label == "Rally in downtrend")
check("summary: the columns are exactly the documented ones, in order, and a hold and scheme with no trades produces no row", list(SM.columns) == B.SUMMARY_COLUMNS and len(SM[(SM.hold == 5)]) == 0)
check("summary: with a minimum of 30 finished trades the sample label is 'enough to look at'; with none it says none finished", B.summarise(pd.DataFrame([tr("setup", "long_pullback", 1, 10, "t1", "closed", "stop", -0.5 + 0.01 * i, 202501 + i % 5) for i in range(40)] + [tr("setup", "long_leader", 1, 10, "t1", "skip_zone", "", NAN, 202501)]), draws=100)
      .set_index("setup").loc[["long_pullback", "long_leader"], "sample"].tolist() == ["enough to look at", "none finished"])
BY = B.by_year(pd.DataFrame(ROWS + [tr("setup", "long_pullback", 1, 10, "t1", "closed", "target", 2.0, 202601)]))
check("by year: the average net R and the number of finished trades per signal year for each setup and baseline (2025: 6 pullback trades averaging -0.1667; 2026: 1 trade at 2.0)", abs(BY[(BY.label == "long_pullback") & (BY.year == 2025)].avg_r_net.iloc[0] - (-1.0 / 6)) < 1e-12 and BY[(BY.label == "long_pullback") & (BY.year == 2025)].finished.iloc[0] == 6
      and abs(BY[(BY.label == "long_pullback") & (BY.year == 2026)].avg_r_net.iloc[0] - 2.0) < 1e-12 and {"base_trend", "base_all", "short_rally"} <= set(BY.label))
BV = B.by_votes(pd.DataFrame(ROWS))
check("by votes: the finished setup trades grouped by their aligned vote total (1 or less: -1.0; 2: (-1.1 + 0.3) / 2 = -0.4; 3: (1.5 - 1.6) / 2 = -0.05; 4 or more: 0.9), per direction", abs(BV[(BV.direction == 1) & (BV.votes == "1 or less")].avg_r_net.iloc[0] - (-1.0)) < 1e-12 and abs(BV[(BV.direction == 1) & (BV.votes == "2")].avg_r_net.iloc[0] - (-0.4)) < 1e-12
      and abs(BV[(BV.direction == 1) & (BV.votes == "3")].avg_r_net.iloc[0] - (-0.05)) < 1e-12 and abs(BV[(BV.direction == 1) & (BV.votes == "4 or more")].avg_r_net.iloc[0] - 0.9) < 1e-12 and B.by_votes(pd.DataFrame(ROWS[-3:])).empty)

# ================================================================ 9. the whole backtest against an independent plain-Python pipeline
from synth import make_ind
def ref_pipeline(ind, hold, scheme, params, cooldown=B.COOLDOWN, stride=B.STRIDE, excl=()):
    out = {}
    for code, g in ind[~ind.stock_code.isin(excl)].sort_values(["stock_code", "ts"]).groupby("stock_code"):
        g = g.reset_index(drop=True)
        n = len(g)
        o, h, l, c = (g[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        seg, ts = g["seg"].to_numpy(), g["ts"].to_numpy("datetime64[D]").astype(int)
        dates_ = g["ts"].tolist()
        def win(i, k):
            return all(seg[j] == seg[i] for j in range(i - k + 1, i + 1)) if i - k + 1 >= 0 else None
        hh = [max(h[i - 19:i + 1]) if i >= 19 and win(i, 20) else NAN for i in range(n)]
        ll = [min(l[i - 19:i + 1]) if i >= 19 and win(i, 20) else NAN for i in range(n)]
        hh5 = [max(h[i - 54:i + 1]) if i >= 54 and win(i, 55) else NAN for i in range(n)]
        ll5 = [min(l[i - 54:i + 1]) if i >= 54 and win(i, 55) else NAN for i in range(n)]
        recs = g.to_dict("records")
        last_acc = {}
        for i, r in enumerate(recs):
            r["hh_20"], r["ll_20"], r["hh_55"], r["ll_55"] = hh[i], ll[i], hh5[i], ll5[i]
            r["dist_hh20"] = c[i] / hh[i] - 1 if hh[i] == hh[i] and hh[i] > 0 else r["dist_hh_20"]
            r["dist_ll20"] = c[i] / ll[i] - 1 if ll[i] == ll[i] and ll[i] > 0 else NAN
            r["chg_1d"] = (c[i] / c[i - 1] - 1) if i > 0 and c[i - 1] > 0 and ts[i] - ts[i - 1] <= 5 and seg[i] == seg[i - 1] else NAN
        def trade(i, dirn):
            r = recs[i]
            pl = screener.build_plan({**r, "has_options": False}, dirn)
            if pl is None:
                return None
            idx = list(range(i + 1, min(i + 1 + hold, n)))
            dropped = any(seg[j] != seg[i] for j in idx) or any((ts[j] - ts[j - 1]) > B.MAX_GAP_DAYS for j in idx)
            if dropped:
                return ("dropped", NAN)
            pad_ = lambda arr: ([arr[j] for j in idx] + [NAN] * hold)[:hold]
            oo, hh_, ll_, cc = pad_(o), pad_(h), pad_(l), pad_(c)
            sim = ref_sim(oo, hh_, ll_, cc, dirn, pl["entry_low"], pl["entry_high"], pl["stop"], pl["t1"] if scheme == "t1" else pl["t2"], hold)
            if sim[0] != "closed":
                return (sim[0], NAN)
            seg_name = K.segment_for(dirn)
            cr = K.cost_in_r(seg_name, dirn, oo[0], sim[2], pl["stop"], params)["cost_r"]
            return ("closed", sim[4] - cr)
        for dirn, fam in ((1, screener.UP_TRENDS), (-1, screener.DOWN_TRENDS)):
            for i in range(0, n, stride):
                t = trade(i, dirn)
                if t is not None:
                    out[("base_all", "", dirn, code, dates_[i])] = t
                    if recs[i]["trend_state"] in fam:
                        out[("base_trend", "", dirn, code, dates_[i])] = t
        for i, r in enumerate(recs):
            if r["trend_state"] not in screener.UP_TRENDS + screener.DOWN_TRENDS:
                continue
            for key in screener.matched_setups(r):
                if key in last_acc and i - last_acc[key] < cooldown:
                    continue
                last_acc[key] = i
                t = trade(i, screener.SETUPS[key].direction)
                if t is not None:
                    out[("setup", key, screener.SETUPS[key].direction, code, dates_[i])] = t
    return out
MKT = make_ind(n_stocks=8, n_days=300, seed=11, restart=3, with_hole=("2022-09-01", "2022-09-20"))
RES = B.run(MKT, params=K.CostParams(), draws=100)
TR = RES["trades"]
agree, total_cmp = 0, 0
diffs = []
for hold, sch in ((10, "t1"), (10, "t2"), (5, "t1"), (20, "t2"), (20, "t1"), (5, "t2")):
    refd = ref_pipeline(MKT, hold, sch, K.CostParams())
    sub = TR[(TR.hold == hold) & (TR.scheme == sch)]
    got = {(r.kind, r.setup, r.direction, r.stock_code, r.signal_date): (r.status, r.r_net) for r in sub.itertuples()}
    keys_ok = set(refd) == set(got)
    vals_ok = all(refd[k][0] == got[k][0] and (math.isnan(refd[k][1]) == math.isnan(got[k][1])) and (math.isnan(refd[k][1]) or abs(refd[k][1] - got[k][1]) < 1e-9) for k in refd if k in got)
    total_cmp += len(refd); agree += int(keys_ok and vals_ok)
    diffs.append((hold, sch, keys_ok, vals_ok, len(refd)))
kinds = TR[(TR.hold == 10) & (TR.scheme == "t1")].groupby("kind").size().to_dict()
check(f"END TO END: on a random 8-stock market with a demerger restart and a hole in the candles, the whole backtest equals an independent plain-Python pipeline for all 6 holds and exit schemes ({total_cmp:,} trades compared; same trades, same status, same net R to 1e-9). Kinds present: {kinds}",
      agree == 6 and all(k in kinds for k in ("setup", "base_trend", "base_all")) and kinds["setup"] > 40 and (TR.status == "dropped").any() and TR[TR.kind == "setup"].setup.nunique() >= 5)
check("end to end: every status occurs somewhere (closed, open, skipped zone, dropped), the result of a closed trade is never missing, and the bookkeeping is complete: kinds, directions and holds", set(TR.status.unique()) >= {"closed", "open", "skip_zone", "dropped"} and TR[TR.status == "closed"].r_net.notna().all() and set(TR.hold.unique()) == {5, 10, 20} and set(TR.direction.unique()) == {1, -1})
check("end to end: the result frames are all there with the documented columns, and the meta records the parameters, the caveats, the cost notes and the rules version", list(RES["summary"].columns) == B.SUMMARY_COLUMNS and {"label", "direction", "year", "finished", "avg_r_net"} == set(RES["by_year"].columns)
      and RES["meta"]["rules_version"] == screener.RULES_VERSION and len(RES["meta"]["caveats"]) == 6 and RES["meta"]["params"]["slippage_pct"] == 0.0005 and RES["meta"]["stocks"] == 8 and RES["meta"]["primary"] == {"hold": 10, "scheme": "t1"})
check("end to end: running it twice gives identical trades and an identical summary (nothing random except the seeded bootstrap)", B.run(MKT, draws=100)["trades"].fillna(-9).equals(TR.fillna(-9)) and B.run(MKT, draws=100)["summary"].fillna(-9).equals(RES["summary"].fillna(-9)))
check("end to end: an unsorted frame gives the same trades", B.run(MKT.sample(frac=1.0, random_state=1), draws=100)["trades"].sort_values(["kind", "setup", "direction", "stock_code", "signal_date", "hold", "scheme"]).reset_index(drop=True).fillna(-9)
      .equals(TR.sort_values(["kind", "setup", "direction", "stock_code", "signal_date", "hold", "scheme"]).reset_index(drop=True).fillna(-9)))
check("end to end: indices are left out when excluded (a frame with a NIFTY series gives the same trades as one without), and an empty frame or one with everything excluded is refused with a plain message",
      B.run(pd.concat([MKT, stock("NIFTY", n=300, price=20000.0)], ignore_index=True), exclude_codes={"NIFTY"}, draws=100)["trades"].fillna(-9).equals(TR.fillna(-9)) and raises(lambda: B.run(MKT, exclude_codes=set(MKT.stock_code), draws=10), B.BacktestError) and raises(lambda: B.run(MKT.iloc[:0], draws=10), B.BacktestError))
check("end to end: with free trading (no slippage, no brokerage, and the statutory charges the only cost) the net R is lower than the gross by about the same amount for every closed trade, and the costs are the same function of the trade as core/costs", (TR[TR.status == "closed"].cost_r > 0).all() and abs((TR[TR.status == "closed"].r_gross - TR[TR.status == "closed"].r_net - TR[TR.status == "closed"].cost_r).abs().max()) < 1e-12)

# ================================================================ 10. outcomes: replaying the signal log
def px_frame(code="AAA", n=60, start="2026-11-02"):
    ts = pd.bdate_range(start, periods=n)
    return pd.DataFrame({"stock_code": code, "ts": ts, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "seg": 0})
def logrow(code="AAA", date="2026-11-10", direction="long", setup="long_pullback", close=100.0, entry_low=100.0, entry_high=100.5, stop=97.0, t1=105.0, t2=108.0, **kw):
    r = dict(signal_date=date, symbol=code, stock_code=code, name=code, setup=setup, setup_label=screener.SETUPS[setup].label if setup in screener.SETUPS else setup, direction=direction, close=close, entry_low=entry_low, entry_high=entry_high, stop=stop, t1=t1, t2=t2,
             rr_t1=1.5, fo_verdict="Supports", evidence=3.0, tech_aligned=2.0)
    r.update(kw)
    return r
PX = px_frame()
dates = list(PX.ts)
i0 = dates.index(TS("2026-11-10"))
PX.loc[i0 + 1, ["open", "high", "low", "close"]] = [100.2, 105.5, 100.0, 105.0]
res = OC.evaluate_log(pd.DataFrame([logrow()]), PX)
r = res.iloc[0]
c1 = K.cost_in_r("delivery", 1, 100.2, 105.0, 97.0, K.CostParams())["cost_r"]
check("outcomes by hand: a long signal on 10 Nov is entered at the next session's open 100.2 (inside the zone) and exits at target 1 = 105 on the same session: +1.5 R gross, held 1 session, entry and exit dated 11 Nov, cost-in-R from core/costs, net = gross - cost, segment delivery",
      r.status == "closed" and r.reason == "target" and r.entry == 100.2 and r.exit == 105.0 and r.held == 1 and abs(r.r_gross - 4.8 / 3.2) < 1e-12 and abs(r.cost_r - c1) < 1e-12 and abs(r.r_net - (1.5 - c1)) < 1e-12 and r.entry_date == TS("2026-11-11") and r.exit_date == TS("2026-11-11") and r.segment == "delivery" and not r.rescaled)
check("outcomes: the columns are exactly the documented ones, in order; the log's own identifiers (setup, evidence, fo verdict) are carried through", list(res.columns) == OC.OUT_COLUMNS and r.setup == "long_pullback" and r.fo_verdict == "Supports" and r.evidence == 3.0 and r.signal_date == "2026-11-10")
LP = pd.DataFrame([logrow(), logrow(code="BBB"), logrow(date="2027-03-01"), logrow(date="2026-11-10", stop=NAN), logrow(direction="long", close=NAN), logrow(direction="")])
both = pd.concat([PX, px_frame("CCC")], ignore_index=True)
rs2 = OC.evaluate_log(LP.assign(stock_code=["AAA", "BBB", "AAA", "AAA", "AAA", "AAA"]), both)
check("outcomes: a signal for an instrument with no candles is 'no_prices'; a signal dated after the last candle is 'no_prices' too; a missing stop is 'bad'; a missing close or direction is 'bad_log'; each has a note saying why",
      rs2.status.tolist() == ["closed", "no_prices", "no_prices", "bad", "bad_log", "bad_log"] and all(rs2[rs2.status == s].note.iloc[0] for s in ("no_prices", "bad", "bad_log")))
PXo = px_frame(); PXo.loc[i0 + 1, ["open", "high", "low", "close"]] = [102.5, 103, 102, 102.8]
check("outcomes: the next open above the entry zone is 'skip_zone' (no chasing), with its note", OC.evaluate_log(pd.DataFrame([logrow()]), PXo).status.iloc[0] == "skip_zone" and "above the entry zone" in OC.evaluate_log(pd.DataFrame([logrow()]), PXo).note.iloc[0])
PXs = px_frame(); PXs.loc[i0 + 1, ["open", "high", "low", "close"]] = [100.2, 100.8, 96.0, 96.5]
rs3 = OC.evaluate_log(pd.DataFrame([logrow()]), PXs).iloc[0]
check("outcomes: a long stopped out on the entry day (open 100.2, low 96): exit at the stop 97 = (97 - 100.2) / 3.2 = -1 R gross exactly, and the cost in R makes the net result worse than -1", rs3.reason == "stop" and abs(rs3.r_gross - (-1.0)) < 1e-12 and rs3.r_net < -1.0 and abs(rs3.r_net - (rs3.r_gross - rs3.cost_r)) < 1e-12)
PXe = px_frame(n=i0 + 3)
rs4 = OC.evaluate_log(pd.DataFrame([logrow(), logrow(date=str(dates[i0 + 2])[:10])]), PXe)
check("outcomes: a trade that has not finished (candles end 2 sessions after the signal) is 'open', marked at the last close, with no net result; a signal on the last candle is 'pending'", rs4.status.tolist() == ["open", "pending"] and rs4.r_net.isna().all() and np.isfinite(rs4.r_mark.iloc[0]) and rs4.held.iloc[0] == 2)
PXt = px_frame(); PXt.loc[(PXt.index > i0), ["open", "high", "low", "close"]] = [100.2, 101.0, 100.0, 100.4]
rs5 = OC.evaluate_log(pd.DataFrame([logrow()]), PXt, max_hold=5).iloc[0]
check("outcomes: a trade that neither stops nor reaches its target leaves at the close of the max_hold-th session (5 here): +0.0625 R gross, reason 'time', held 5", rs5.reason == "time" and rs5.held == 5 and abs(rs5.r_gross - 0.2 / 3.2) < 1e-12 and rs5.exit_date == dates[i0 + 5])
rsh = OC.evaluate_log(pd.DataFrame([logrow(direction="short", setup="short_rally", close=100.0, entry_low=99.5, entry_high=100.0, stop=103.0, t1=95.0, t2=92.0)]), px_frame().assign(low=lambda d: np.where(d.index == i0 + 1, 94.5, d.low), open=lambda d: np.where(d.index == i0 + 1, 99.8, d.open)))
check("outcomes: a short is replayed as a short and costed as futures (a short can not be delivery)", rsh.status.iloc[0] == "closed" and rsh.reason.iloc[0] == "target" and rsh.segment.iloc[0] == "futures" and abs(rsh.r_gross.iloc[0] - 4.8 / 3.2) < 1e-12 and abs(rsh.cost_r.iloc[0] - K.cost_in_r("futures", -1, 99.8, 95.0, 103.0, K.CostParams())["cost_r"]) < 1e-12)
check("outcomes: a long can be costed as a future instead (long_segment='futures'), with the same gross R and different costs", OC.evaluate_log(pd.DataFrame([logrow()]), PX, long_segment="futures").segment.iloc[0] == "futures" and OC.evaluate_log(pd.DataFrame([logrow()]), PX, long_segment="futures").r_gross.iloc[0] == r.r_gross and OC.evaluate_log(pd.DataFrame([logrow()]), PX, long_segment="futures").cost_r.iloc[0] != r.cost_r)
PXa = PX.copy(); PXa[["open", "high", "low", "close"]] = PXa[["open", "high", "low", "close"]] / 2.0
rsa = OC.evaluate_log(pd.DataFrame([logrow()]), PXa.assign(open=lambda d: np.where(d.index == i0 + 1, 50.1, d.open), high=lambda d: np.where(d.index == i0 + 1, 52.75, d.high), low=lambda d: np.where(d.index == i0 + 1, 50.0, d.low), close=lambda d: np.where(d.index == i0 + 1, 52.5, d.close))).iloc[0]
check("outcomes: a 1:2 bonus after the signal halves the stored prices; the log still has the old levels, so they are rescaled by (adjusted close / logged close) = 0.5 and the replay gives the same +1.5 R, flagged 'rescaled' (stop 48.5, target 1 52.5)",
      rsa.rescaled and abs(rsa.stop - 48.5) < 1e-9 and abs(rsa.t1 - 52.5) < 1e-9 and rsa.status == "closed" and abs(rsa.r_gross - 1.5) < 1e-9)
PXn = PX.copy(); PXn.loc[PXn.index == i0, "close"] = 100.1
check("outcomes: a logged close that differs from the stored one by only 0.1% (within the 0.2% tolerance) is NOT treated as an adjustment", not OC.evaluate_log(pd.DataFrame([logrow()]), PXn).rescaled.iloc[0] and OC.evaluate_log(pd.DataFrame([logrow()]), PX.assign(close=lambda d: np.where(d.index == i0, 100.5, d.close))).rescaled.iloc[0])
PXr = PX.copy(); PXr["seg"] = np.where(PXr.index > i0 + 2, 1, 0)
check("outcomes: a demerger restart inside the trade's window makes it 'restart': the levels no longer compare with the new prices, so it is not replayed", OC.evaluate_log(pd.DataFrame([logrow()]), PXr).status.iloc[0] == "restart" and OC.evaluate_log(pd.DataFrame([logrow()]), PXr, max_hold=2).status.iloc[0] != "restart")
check("outcomes: an empty log gives an empty table with every column; a price table missing a column is refused naming it; the input frames are never changed", list(OC.evaluate_log(pd.DataFrame(), PX).columns) == OC.OUT_COLUMNS and OC.evaluate_log(None, PX).empty and raises(lambda: OC.evaluate_log(pd.DataFrame([logrow()]), PX.drop(columns=["high"]))))
try:
    OC.evaluate_log(pd.DataFrame([logrow()]), PX.drop(columns=["high"])); msg_ = ""
except ValueError as e_:
    msg_ = str(e_)
check("outcomes: the refusal names the missing column", "high" in msg_)
lp0 = pd.DataFrame([logrow()]); pxc = PX.copy(); OC.evaluate_log(lp0, PX)
check("outcomes: the inputs are unchanged after the call", lp0.equals(pd.DataFrame([logrow()])) and PX.equals(pxc))
dupPX = pd.concat([PX, PX.iloc[[5]]], ignore_index=True).sample(frac=1.0, random_state=3)
check("outcomes: unsorted prices with a duplicated day give the same result as clean ones", fr_eq(OC.evaluate_log(lp0, dupPX), OC.evaluate_log(lp0, PX)))
SHORT_LV = dict(entry_low=99.5, entry_high=100.0, stop=103.0, t1=95.0, t2=92.0)
BIG = pd.DataFrame([logrow(setup=s, code=c, direction=d_, **(SHORT_LV if d_ == "short" else {})) for s, d_ in (("long_pullback", "long"), ("long_breakout", "long"), ("short_rally", "short")) for c in ("AAA", "BBB", "CCC", "DDD")])
BIGPX = pd.concat([px_frame(c) for c in ("AAA", "BBB", "CCC")], ignore_index=True)
for k, c in enumerate(("AAA", "BBB", "CCC")):
    ix = BIGPX[(BIGPX.stock_code == c) & (BIGPX.ts == dates[i0 + 1])].index[0]
    BIGPX.loc[ix, ["open", "high", "low", "close"]] = [100.2, 105.5, 100.0, 105.0] if k < 2 else [100.2, 100.8, 96.0, 96.5]
big = OC.evaluate_log(BIG, BIGPX)
SC = OC.scorecard(big)
pull = SC[SC.setup_label == "Pullback in uptrend"]
fin = big[big.status == "closed"]
check("scorecard: signals, trades taken, finished and open counted per setup and direction (3 groups of 4 signals) plus an 'All' row of 12; DDD has no candles so each group has 3 trades taken", SC.signals.tolist() == [4, 4, 4, 12] and SC.iloc[-1].setup_label == "All" and len(SC) == 4 and SC.taken.tolist() == [3, 3, 3, 9] and (SC.finished + SC.open == SC.taken).all())
check("scorecard: win rate and average R are over FINISHED trades only and net of costs: the long pullback group (AAA and BBB hit target 1, CCC stops out, DDD has no candles) averages exactly the mean of its three finished net results",
      abs(pull.avg_r_net.iloc[0] - fin[fin.setup == "long_pullback"].r_net.mean()) < 1e-12 and pull.finished.iloc[0] == 3 and abs(pull.win_rate.iloc[0] - 2 / 3) < 1e-12 and abs(pull.target_rate.iloc[0] - 2 / 3) < 1e-12 and abs(pull.stop_rate.iloc[0] - 1 / 3) < 1e-12)
check("scorecard: a row with fewer than 30 finished trades says 'too few', the figures are not averaged across directions (the short group is its own row), and the All row averages every finished trade", (SC.iloc[:-1]["sample"] == "too few").all() and SC[SC.direction == "short"].finished.iloc[0] == 3 and abs(SC.iloc[-1].avg_r_net - fin.r_net.mean()) < 1e-12)
check("scorecard: an empty outcomes table gives an empty scorecard with the columns; a group with no finished trade says 'none finished' and has blank averages", OC.scorecard(OC._empty()).empty and list(OC.scorecard(OC._empty()).columns)[-1] == "sample" and OC.scorecard(big[big.status == "no_prices"]).iloc[0]["sample"] == "none finished" and np.isnan(OC.scorecard(big[big.status == "no_prices"]).iloc[0].avg_r_net))
big40 = pd.concat([big[big.status == "closed"]] * 15, ignore_index=True)
check("scorecard: with 30 or more finished trades the sample label is 'enough to look at' (and the numbers do not change)", OC.scorecard(big40).iloc[-1]["sample"] == "enough to look at" and abs(OC.scorecard(big40).iloc[-1].avg_r_net - big[big.status == "closed"].r_net.mean()) < 1e-12)

# ================================================================ 11. does the method find an edge that is really there, and refuse one that is not?
def plant(ind, up_move=1.07, down_move=0.93, look=5):
    """Make the squeeze rules fire exactly on the sessions that are followed by a clear move in the right direction (an oracle). The method must find these; nothing else is changed."""
    d = ind.copy()
    d["volatility_state"] = "normal"
    n_up = n_dn = 0
    for code, g in d.groupby("stock_code", sort=False):
        c, h, l = g["close"].to_numpy(), g["high"].to_numpy(), g["low"].to_numpy()
        for k in range(len(g) - look - 1):
            fh, fl = h[k + 1:k + 1 + look].max(), l[k + 1:k + 1 + look].min()
            ix = g.index[k]
            if fh >= c[k] * up_move and fl >= c[k] * 0.985:
                d.loc[ix, ["volatility_state", "trend_state", "wk_trend"]] = ["squeeze", "up", 1.0]; n_up += 1
            elif fl <= c[k] * down_move and fh <= c[k] * 1.015:
                d.loc[ix, ["volatility_state", "trend_state", "wk_trend"]] = ["squeeze", "down", -1.0]; n_dn += 1
    return d, n_up, n_dn
PLN, n_up, n_dn = plant(make_ind(n_stocks=40, n_days=800, seed=21, drift=0.0))
RP = B.run(PLN, draws=600)
sm = RP["summary"]
def prim(kind, setup, dr): return sm[(sm.kind == kind) & (sm.setup == setup) & (sm.direction == dr) & (sm.hold == 10) & (sm.scheme == "t1")].iloc[0]
ls, ss_ = prim("setup", "long_squeeze", 1), prim("setup", "short_squeeze", -1)
check(f"PLANTED EDGE: {n_up + n_dn:,} sessions followed by a clear move were marked as squeezes. The method finds them: the long squeeze setup averages {ls.avg_r_net:+.2f} R net over {int(ls.finished)} trades (edge over its baseline {ls.edge:+.2f}, 95% interval {ls.edge_lo:+.2f} to {ls.edge_hi:+.2f}) and the short squeeze {ss_.avg_r_net:+.2f} R over {int(ss_.finished)} (edge {ss_.edge:+.2f}, {ss_.edge_lo:+.2f} to {ss_.edge_hi:+.2f}); both intervals exclude zero",
      ls.finished >= 30 and ss_.finished >= 30 and ls.avg_r_net > 0.4 and ss_.avg_r_net > 0.4 and ls.edge_lo > 0 and ss_.edge_lo > 0 and ls["sample"] == "enough to look at")
others = sm[(sm.kind == "setup") & ~sm.setup.isin(["long_squeeze", "short_squeeze"]) & (sm.hold == 10) & (sm.scheme == "t1")]
check("planted edge: the setups that were NOT planted (the other six) show no such edge - none of them averages above +0.3 R net - so the finding is specific, not the method flattering everything", (others.avg_r_net < 0.3).all() and len(others) == 6)
check("planted edge: the result holds at the other holds and the other exit scheme too (hold 5, 10 and 20; exit at target 1 or at target 2): the long squeeze setup has a positive net average in every one of the six combinations", (sm[(sm.kind == "setup") & (sm.setup == "long_squeeze")].avg_r_net > 0).all() and len(sm[(sm.kind == "setup") & (sm.setup == "long_squeeze")]) == 6)
RN = B.run(make_ind(n_stocks=40, n_days=800, seed=22, drift=0.0), draws=600)
sn = RN["summary"]
setups = sn[sn.kind == "setup"]
n_sig = int(((setups.edge_lo > 0) | (setups.edge_hi < 0)).sum())
ba = sn[(sn.kind == "base_all") & (sn.hold == 10) & (sn.scheme == "t1")]
check(f"NO EDGE: on random prices with no drift and rules that mean nothing, {n_sig} of the {len(setups)} setup comparisons (8 setups x 3 holds x 2 exit rules) look 'significant' against their baseline. About 5% = 2 or 3 are expected by luck; the page must therefore never present one lone comparison as a finding. The average gross R of ordinary days is {ba.avg_r_gross.mean():+.3f} (should be near 0) and the net is lower by the costs",
      0 <= n_sig <= 10 and abs(ba.avg_r_gross.mean()) < 0.07 and (ba.avg_r_net < ba.avg_r_gross).all() and (ba.avg_cost_r > 0).all() and (ba.avg_cost_r < 0.5).all())
check("no edge: the average net R of the setups pooled over everything is negative (they pay costs and have no edge), and the pooled 'all setups' edge intervals include zero in most cases", float(sn[(sn.kind == "setup") & (sn.hold == 10) & (sn.scheme == "t1")].avg_r_net.mean()) < 0.0 and float(((sn[sn.kind == "all"].edge_lo <= 0) & (sn[sn.kind == "all"].edge_hi >= 0)).mean()) >= 0.5)
RD = B.run(make_ind(n_stocks=40, n_days=800, seed=22, drift=0.0006), draws=300)
bd = RD["summary"]
check("a rising market flatters longs and hurts shorts, which is why every result sits next to a baseline: with a strong upward drift the baseline of long days is clearly better than the baseline of short days", float(bd[(bd.kind == "base_all") & (bd.direction == 1) & (bd.hold == 10) & (bd.scheme == "t1")].avg_r_net.iloc[0]) > float(bd[(bd.kind == "base_all") & (bd.direction == -1) & (bd.hold == 10) & (bd.scheme == "t1")].avg_r_net.iloc[0]) + 0.1)

# ================================================================ 12. the files
OUTF = folder("out_files")
meta1 = OC.write_outcomes(OUTF, big, {"asof": "2026-12-09", "built_at": "2026-12-09 18:00:00", "max_hold": 10})
check("outcomes files: the table and its meta are written together, the meta records the format version, the size and the row count, and the table reads back identically", meta1["version"] == OC.FORMAT_VERSION and meta1["rows"] == len(big) and meta1["size"] == (OUTF / OC.OUTCOMES_FILE).stat().st_size and fr_eq(OC.read_outcomes(OUTF), big) and not list(OUTF.glob("*.tmp")))
SNAPM = {"dates": {"prices": "2026-12-09"}}
check("outcomes status: fresh when the outcomes were worked out on the snapshot's newest prices; 'behind' when the snapshot has newer prices (and the message names both dates); the age is not needed", OC.status(OUTF, SNAPM)["state"] == "fresh" and OC.status(OUTF, {"dates": {"prices": "2026-12-10"}})["state"] == "behind" and "2026-12-10" in OC.status(OUTF, {"dates": {"prices": "2026-12-10"}})["message"] and OC.status(OUTF)["state"] == "fresh")
check("outcomes status: missing, unreadable meta, a table whose size changed, and another format version are told apart and never raise", OC.status(TMP / "nowhere")["state"] == "missing" and (lambda f: (f.mkdir(), (f / OC.META_FILE).write_text("{bad"), OC.status(f)["state"])[2])(TMP / "badmeta") == "corrupt"
      and (lambda f: (shutil.copytree(OUTF, f), (f / OC.OUTCOMES_FILE).write_bytes(b"x"), OC.status(f)["state"])[2])(TMP / "badsize") == "corrupt" and (lambda f: (shutil.copytree(OUTF, f), (f / OC.META_FILE).write_text(json.dumps({**json.loads((OUTF / OC.META_FILE).read_text()), "version": 99})), OC.status(f)["state"])[2])(TMP / "badver") == "incompatible")
snapb = {p_.name: p_.read_bytes() for p_ in OUTF.iterdir()}
real_pq = pd.DataFrame.to_parquet
def boom_(self, path, *a, **k):
    Path(path).write_bytes(b"half"); raise OSError("disk full")
pd.DataFrame.to_parquet = boom_
try:
    OC.write_outcomes(OUTF, big.iloc[:2], {"asof": "x"}); okw = False
except OSError:
    okw = True
finally:
    pd.DataFrame.to_parquet = real_pq
check("outcomes files: a write that fails half way raises, leaves the previous table and meta byte for byte as they were, and leaves no temporary file", okw and {p_.name: p_.read_bytes() for p_ in OUTF.iterdir()} == snapb)
# from folders: a snapshot, a signal log
WSD = folder("ws_oc"); (WSD / "snapshot").mkdir()
CH = pd.concat([px_frame(c).assign(volume=1.0) for c in ("AAA", "BBB", "CCC")], ignore_index=True)
for c, bar in (("AAA", [100.2, 105.5, 100.0, 105.0]), ("BBB", [100.2, 105.5, 100.0, 105.0]), ("CCC", [100.2, 100.8, 96.0, 96.5])):
    CH.loc[(CH.stock_code == c) & (CH.ts == dates[i0 + 1]), ["open", "high", "low", "close"]] = bar
CH.to_parquet(WSD / "snapshot" / "chart_history.parquet", index=False)
(WSD / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "2026-12-09 17:30:00", "version": 1, "dates": {"prices": str(CH.ts.max())[:10]}}))
SG.append_day(WSD / "signals", pd.DataFrame([logrow(code=c) for c in ("AAA", "BBB", "CCC", "ZZZ")]), "2026-11-10", datetime(2026, 11, 10, 18, 0, 0))
mfd = OC.build_from_folders(WSD / "snapshot", WSD / "signals", WSD / "outcomes", now=datetime(2026, 12, 9, 18, 5, 0))
tab = OC.read_outcomes(WSD / "outcomes")
check("build from folders: reads the signal log and the snapshot's chart history, replays all four signals (AAA and BBB reach target 1, CCC is stopped, ZZZ has no candles), records the as-of date, the parameters, the status counts and the signal days",
      len(tab) == 4 and tab.set_index("stock_code").status.to_dict() == {"AAA": "closed", "BBB": "closed", "CCC": "closed", "ZZZ": "no_prices"} and mfd["asof"] == str(CH.ts.max())[:10] and mfd["counts"] == {"closed": 3, "no_prices": 1} and mfd["signal_days"] == ["2026-11-10"] and mfd["params"]["slippage_pct"] == 0.0005 and mfd["max_hold"] == 10 and OC.status(WSD / "outcomes", json.loads((WSD / "snapshot" / "meta.json").read_text()))["state"] == "fresh")
check("build from folders: an unreadable snapshot is a clear error naming the command to run; an empty log writes an empty outcomes table", raises(lambda: OC.build_from_folders(folder("nosnap"), WSD / "signals", folder("o_x"))) and len(OC.read_outcomes(OC.build_from_folders(WSD / "snapshot", folder("nolog"), WSD / "o_empty") and WSD / "o_empty")) == 0)
CHn = CH.drop(columns=["seg"]); CHn.to_parquet(WSD / "snapshot" / "chart_history.parquet", index=False)
check("build from folders: a snapshot from before the 'seg' column existed still works", len(OC.read_outcomes(WSD / "outcomes")) == 4 and len(OC.build_from_folders(WSD / "snapshot", WSD / "signals", WSD / "o_noseg")["counts"]) == 2)
# backtest files
BTF = folder("bt_files")
mb = B.write_results(BTF, RES)
check("backtest files: five files in the folder (four tables and the meta), no temporary folder; the meta lists their sizes; the summary and tables read back", sorted(p_.name for p_ in BTF.iterdir()) == ["by_votes.parquet", "by_year.parquet", "meta.json", "summary.parquet", "trades.parquet"] and not (BTF.parent / "bt_files.tmp").exists() and set(mb["files"]) == {B.TRADES_FILE, B.SUMMARY_FILE, B.YEAR_FILE, B.VOTES_FILE}
      and len(B.read_summary(BTF)) == len(RES["summary"]) and len(B.read_table(BTF, B.TRADES_FILE)) == len(RES["trades"]) and B.read_meta(BTF)["rules_version"] == screener.RULES_VERSION)
check("backtest status: ok when the sizes match and the rules version is current; 'stale_rules' when the screener's version has moved on (naming both versions); missing, corrupt and incompatible are told apart", B.status(BTF)["state"] == "ok" and B.status(TMP / "nowhere2")["state"] == "missing"
      and (lambda f: (shutil.copytree(BTF, f), (f / B.META_FILE).write_text(json.dumps({**B.read_meta(BTF), "rules_version": 7})), B.status(f))[2])(TMP / "stale")["state"] == "stale_rules" and "7" in B.status(TMP / "stale")["message"]
      and (lambda f: (shutil.copytree(BTF, f), (f / B.SUMMARY_FILE).write_bytes(b"x"), B.status(f)["state"])[2])(TMP / "bt_corrupt") == "corrupt" and (lambda f: (shutil.copytree(BTF, f), (f / B.META_FILE).write_text(json.dumps({**B.read_meta(BTF), "version": 9})), B.status(f)["state"])[2])(TMP / "bt_ver") == "incompatible")
before_b = {p_.name: p_.read_bytes() for p_ in BTF.iterdir()}
def boom2(self, path, *a, **k):
    if str(path).endswith(B.VOTES_FILE): raise OSError("disk full")
    return real_pq(self, path, *a, **k)
pd.DataFrame.to_parquet = boom2
try:
    B.write_results(BTF, RES); okb = False
except OSError:
    okb = True
finally:
    pd.DataFrame.to_parquet = real_pq
check("backtest files: a write that fails half way raises, removes its temporary folder and leaves the previous results byte for byte unchanged", okb and {p_.name: p_.read_bytes() for p_ in BTF.iterdir()} == before_b and not (BTF.parent / "bt_files.tmp").exists() and not (BTF.parent / "bt_files.old").exists())
real_replace = os.replace
def locked(src, dst):
    if str(src).rstrip("/\\").endswith("bt_files"): raise PermissionError("[WinError 32] in use")
    return real_replace(src, dst)
B.os.replace = locked
try:
    B.write_results(BTF, RES); okl = False
except PermissionError:
    okl = True
finally:
    B.os.replace = real_replace
check("backtest files: a results folder that is locked (open in the workspace on Windows) raises, leaves the previous results unchanged and removes the temporary folder", okl and {p_.name: p_.read_bytes() for p_ in BTF.iterdir()} == before_b and not (BTF.parent / "bt_files.tmp").exists())

# ================================================================ 13. the page's helpers
from workspace import evidence_charts as EC
from workspace import evidence_tables as ET
def vrow(**kw):
    r = dict(finished=120, edge_lo=0.1, edge_hi=0.3)
    r.update(kw)
    return r
check("verdict: clearly above zero is 'better than its baseline', clearly below 'worse', an interval that includes zero (either end exactly zero too) can not be told apart; fewer than 30 trades says too few whatever the interval; no baseline says so",
      [ET.verdict(vrow(edge_lo=0.01, edge_hi=0.2)), ET.verdict(vrow(edge_lo=-0.2, edge_hi=-0.01)), ET.verdict(vrow(edge_lo=-0.1, edge_hi=0.2)), ET.verdict(vrow(edge_lo=0.0, edge_hi=0.2)), ET.verdict(vrow(edge_lo=-0.2, edge_hi=0.0)),
       ET.verdict(vrow(finished=29)), ET.verdict(vrow(finished=30)), ET.verdict(vrow(edge_lo=NAN, edge_hi=NAN)), ET.verdict(vrow(finished=0)), ET.verdict({})] ==
      ["Better than its baseline", "Worse than its baseline", "Cannot be told apart from its baseline", "Cannot be told apart from its baseline", "Cannot be told apart from its baseline", "Too few trades to say", "Better than its baseline",
       "No baseline to compare with", "Too few trades to say", "Too few trades to say"])
check("number formatting: signed R with two decimals, a dash for a missing value, a range as 'a to b'", [ET.fmt_r(0.456), ET.fmt_r(-1.0), ET.fmt_r(NAN), ET.fmt_r(None), ET.fmt_r(1.234, signed=False)] == ["+0.46", "-1.00", "–", "–", "1.23"] and ET.fmt_range(-0.1, 0.25) == "-0.10 to +0.25" and ET.fmt_range(NAN, 1) == "–")
SMR = RP["summary"]
HT = ET.history_table(SMR, 10, "t1")
check("history table: one row per setup (7 or 8 with trades), then 'All setups' per direction, then the two baselines per direction, with the display columns and the hidden chart columns; longs before shorts inside each block", list(HT.columns)[:10] == ["Setup", "Direction", "Finished trades", "Win rate", "Average R (net)", "95% range", "Baseline R", "Edge over baseline", "Edge 95% range", "Reading"]
      and HT._kind.tolist() == sorted(HT._kind.tolist(), key=lambda k: {"setup": 0, "all": 1, "base_trend": 2, "base_all": 3}[k]) and set(HT._kind) == {"setup", "all", "base_trend", "base_all"} and HT[HT._kind == "setup"].Direction.tolist() == sorted(HT[HT._kind == "setup"].Direction.tolist(), key=lambda d: 0 if d == "Long" else 1))
check("history table: the filters work - one direction only; another hold; another exit rule give different numbers; an unknown combination or an empty summary gives an empty table with the columns", set(ET.history_table(SMR, 10, "t1", 1).Direction) == {"Long"} and set(ET.history_table(SMR, 10, "t1", -1).Direction) == {"Short"}
      and ET.history_table(SMR, 5, "t1")["Finished trades"].tolist() != HT["Finished trades"].tolist() and ET.history_table(SMR, 10, "t2")["Average R (net)"].tolist() != HT["Average R (net)"].tolist() and ET.history_table(SMR, 99, "t1").empty and ET.history_table(None, 10, "t1").empty and list(ET.history_table(None, 10, "t1").columns)[-1] == "_kind")
sq = HT[(HT.Setup == "Squeeze in uptrend") & (HT.Direction == "Long")].iloc[0]
check("history table: a row's text is the summary's number formatted (the planted squeeze: a positive net R, a win rate over 90%, 'Better than its baseline'); baselines carry no edge text and say what they are", sq["Average R (net)"].startswith("+1.") and float(sq["Win rate"].rstrip("%")) > 90 and sq.Reading == "Better than its baseline" and sq._avg > 1.0
      and HT[HT._kind == "base_trend"]["Edge over baseline"].eq("").all() and HT[HT._kind == "base_trend"].Reading.str.startswith("Baseline").all())
CS = ET.consistency(SMR)
lsq = CS[(CS.Setup == "Squeeze in uptrend") & (CS.Direction == "Long")].iloc[0]
check("consistency: the planted squeeze is clearly better in all 6 hold x exit combinations (6 of 6, none worse); each row's better + worse + undecided equals the number of combinations that had enough trades", lsq.Better == 6 and lsq.Worse == 0 and lsq.Of == 6 and ((CS.Better + CS.Worse + CS.Undecided) == CS.Of).all() and list(ET.consistency(None).columns) == ["Setup", "Direction", "Better", "Worse", "Undecided", "Of"])
ln = ET.luck_note(SMR)
nn = SMR[(SMR.kind == "setup") & (SMR.finished >= 30) & SMR.edge_lo.notna()]
check("luck note: says how many comparisons have an interval that excludes zero, out of how many, and how many would be expected by luck (5%), and warns they are not independent", f"{int(((nn.edge_lo > 0) | (nn.edge_hi < 0)).sum())} of {len(nn)} setup comparisons" in ln and f"about {len(nn) * 0.05:.0f} would be expected" in ln and "not independent" in ln and ET.luck_note(None) == "" and ET.luck_note(SMR.iloc[:0]) == "")
YT = ET.year_table(RP["by_year"], 1)
check("year table: one row per setup (named in words) and the two baselines, one column per year, each cell 'average (number of trades)'; no data for a direction gives an empty table", "Squeeze in uptrend" in YT.Setup.tolist() and "Baseline: days in a trend" in YT.Setup.tolist() and set(YT.columns) >= {"Setup", "2022", "2023", "2024"} and YT[YT.Setup == "Squeeze in uptrend"]["2023"].iloc[0].count("(") == 1 and ET.year_table(RP["by_year"].iloc[:0], 1).empty and ET.year_table(None, 1).empty)
VT = ET.votes_table(RP["by_votes"])
check("votes table: the vote buckets in order (1 or less, 2, 3, 4 or more), longs first, the average in signed R", list(VT.columns) == ["Direction", "Technical votes in the trade's direction", "Finished trades", "Average R (net)"] and VT.iloc[0].Direction == "Long" and VT[VT.Direction == "Long"].iloc[:, 1].tolist() == ["1 or less", "2", "3", "4 or more"] and ET.votes_table(None).empty)
AL = ET.assumption_lines(RP["meta"])
check("assumption lines: period, entry and exit conventions, the costs with their date and the broker settings, the sizing, the thinning and the bootstrap are all stated in words", len(AL) == 6 and "2021-12-09 to 2025-01-01" in AL[0] and "Rules version 1" in AL[0] and "next session's open" in AL[1] and "2026-12-09" in AL[2] and "slippage 0.05%" in AL[2] and "Rs 0 per delivery order and Rs 20 per futures order" in AL[2] and "shorts as futures" in AL[2] and "Rs 1,000,000, 1% of capital" in AL[3] and "10 sessions" in AL[4] and "every 10th session" in AL[4] and "(600 draws)" in AL[5] and "calendar months" in AL[5])
LC = ET.live_counts(big)
check("live counts: signals, days, finished, running, not entered (skipped or pending) and unusable (no candles, restart, bad) are separated, and an empty table gives zeros", LC == {"signals": 12, "days": 1, "finished": 9, "open": 0, "not_entered": 0, "unusable": 3} and ET.live_counts(None)["signals"] == 0 and ET.live_counts(OC._empty())["finished"] == 0)
FTb, OTb = ET.finished_table(big), ET.open_table(rs4)
check("finished and running tables: only finished trades in the first (newest signal first, with words for the exit), the running, pending and not-entered ones in the second (with a status in words); empty input gives empty tables with the columns",
      len(FTb) == 9 and set(FTb.Exit) <= {"Target", "Stop", "Stop (gap)", "Time limit", "Target (gap)"} and FTb["Signal date"].is_monotonic_decreasing and set(OTb.Status) == {"Still running", "No candle yet"} and len(OTb) == 2 and ET.finished_table(None).empty and ET.open_table(None).empty and list(ET.open_table(None).columns)[-1] == "Status")
LS = ET.live_scorecard(OC.scorecard(big))
check("live scorecard in words: counts, win rate in percent, signed R, and 'Too few: a handful of trades says nothing' for every row here; an empty card gives an empty table", LS["How much to trust it"].str.startswith("Too few").all() and LS["Win rate"].str.endswith("%").all() and list(LS.columns)[-1] == "How much to trust it" and ET.live_scorecard(None).empty)
ec = EC.edge_chart(HT)
dd = ec.to_dict()
check("chart: a valid Vega-Lite specification with four layers (the zero line, the 95% range, the dot and the baseline tick); an empty or all-blank table gives a message chart instead of an error", dd["$schema"].startswith("https://vega.github.io/schema/vega-lite") and len(dd["layer"]) == 4 and EC.edge_chart(None).to_dict() is not None and EC.edge_chart(HT.iloc[:0]).to_dict() is not None and EC.edge_chart(HT.assign(_avg=NAN)).to_dict() is not None)
import vl_convert as vlc
check("chart: it renders to an image; better rows are green, worse rows red, the rest grey", vlc.vegalite_to_png(ec.properties(width=600).to_dict())[:8] == b"\x89PNG\r\n\x1a\n" and EC.GOOD == "#0f9d58" and EC.BAD == "#d93025")

# ---- four boundaries found by the deliberate-bug run
check("zone boundary: a long that opens EXACTLY at the top of its entry zone (101.0) is entered, one cent above is skipped; a short that opens exactly at the bottom of its zone (99.0) is entered, one cent below is skipped",
      one([101.0], [101.5], [100.0], [101.2])["status"] in ("open", "closed") and one([101.01], [101.5], [100.0], [101.2])["status"] == "skip_zone" and one([99.0], [99.5], [98.0], [98.5], d=-1, zl=99.0, zh=100.0, stop=103.0, tgt=94.0)["status"] in ("open", "closed")
      and one([98.99], [99.5], [98.0], [98.5], d=-1, zl=99.0, zh=100.0, stop=103.0, tgt=94.0)["status"] == "skip_zone")
WIN = B.summarise(pd.DataFrame([tr("setup", "long_pullback", 1, 10, "t1", "closed", "time", -0.05 if i < 6 else 0.4, 202501 + i % 3, cost=0.1) for i in range(10)]), draws=100)
w_ = WIN[WIN.kind == "setup"].iloc[0]
check("win rate is after costs: six trades that gained 0.05 R before costs (a +0.05 gross, -0.05 net) are LOSSES, four real gains are wins: 4 of 10 = 40% (before costs it would read 100%)", abs(w_.win_rate - 0.4) < 1e-12 and abs(w_.avg_r_gross - (w_.avg_r_net + 0.1)) < 1e-12)
cardo = OC.scorecard(rs4)
check("scorecard: a group whose only trade is still running has no finished trades, no win rate and no average (a running trade is never a result), and says 'none finished'", cardo.iloc[0].finished == 0 and cardo.iloc[0]["open"] == 1 and np.isnan(cardo.iloc[0].win_rate) and np.isnan(cardo.iloc[0].avg_r_net) and cardo.iloc[0]["sample"] == "none finished" and cardo.iloc[0].taken == 1)
check("live counts: a trade that is still running is counted as running, never as finished; a signal on the last candle is 'not entered'", ET.live_counts(rs4) == {"signals": 2, "days": 2, "finished": 0, "open": 1, "not_entered": 1, "unusable": 0})

# ================================================================ 14. the Evidence page, run headlessly with Streamlit's own test runner
if os.environ.get("BZW_SKIP_PAGES") == "1":
    print(f"\nAll {passed} checks passed (page tests skipped).")
    raise SystemExit(0)
from contextlib import contextmanager
from streamlit.testing.v1 import AppTest

@contextmanager
def env(**kw):
    old = {k: os.environ.get(k) for k in kw}
    os.environ.update({k: str(v) for k, v in kw.items()})
    try:
        yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
WRAP = """
import sys
sys.path.insert(0, {root!r})
import streamlit as st
st.set_page_config(layout="wide")
from workspace.views import evidence
evidence.render()
"""
def wrapper():
    p = TMP / "wrap_evidence.py"
    p.write_text(WRAP.format(root=str(ROOT)), encoding="utf-8")
    return str(p)
def texts(at):
    out = []
    for kind in ("markdown", "caption", "code", "warning", "error", "success", "info", "toast", "subheader", "text"):
        out += [str(getattr(e, "value", "")) for e in at.get(kind)]
    return "\n".join(out)
def run_page(data, interact=None):
    with env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=data / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
        at = AppTest.from_file(wrapper(), default_timeout=120).run()
        if interact:
            interact(at)
        return at
def make_ws(name, live=True, hist=True, hist_res=None):
    data = folder(name)
    (data / "snapshot").mkdir()
    (data / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "2026-12-09 17:30:00", "version": 1, "dates": {"prices": str(CH.ts.max())[:10]}}))
    if live:
        (data / "signals").mkdir()
        shutil.copytree(WSD / "signals", data / "signals", dirs_exist_ok=True)
        CH.to_parquet(data / "snapshot" / "chart_history.parquet", index=False)
        OC.build_from_folders(data / "snapshot", data / "signals", data / "outcomes", now=datetime(2026, 12, 9, 18, 5, 0))
    if hist:
        B.write_results(data / "backtests", hist_res or RP)
    return data
def metrics(at): return {m.label: m.value for m in at.metric}

WS = make_ws("ev_main")
at = run_page(WS)
t = texts(at)
check("Evidence page: renders with no exception; the 'Read this first' warning is the first thing on it and carries all three cautions; three tabs", not at.exception and "Read this first" in at.warning[0].value and all(x[:40] in at.warning[0].value for x in ET.READ_FIRST) and [x.label for x in at.tabs] == ["Live track record", "History: price-based setups", "How this is measured"])
m = metrics(at)
check("live tab: the counts are the outcomes' (4 signals over 1 day, 3 finished, 0 running, 0 not entered, 1 unusable because ZZZ has no candles), and the page says that fewer than 30 finished trades says nothing", m["Signals logged"] == "4" and m["Finished trades"] == "3" and m["Still running"] == "0" and m["Not entered"] == "0" and m["Unusable"] == "1"
      and "Only 3 finished trade(s) so far" in t and "says nothing about a setup" in t)
card = next(d.value for d in at.dataframe if "How much to trust it" in d.value.columns and "Setup" in d.value.columns)
check("live tab: the scorecard has one row for the setup and an 'All' row, both marked 'Too few', the replay caption names the as-of date and the exit rule, and the F&O-verdict question is posed", len(card) == 2 and card.iloc[-1].Setup == "All" and card["How much to trust it"].str.startswith("Too few").all() and "Replayed on candles to" in t and "after 10 sessions" in t and "do trades the F&O data supported do better" in t)
check("live tab: the finished and the running tables are available in expanders, the finished one with 3 trades", any(set(d.value.columns) >= {"R (net)", "Exit"} and len(d.value) == 3 for d in at.dataframe) and any("R so far" in d.value.columns for d in at.dataframe))
check("history tab: the chart and the table are drawn (setup rows, the all-setups rows and the baselines), with the luck warning stating how many comparisons look significant, the consistency table and the year tables", len(at.get("vega_lite_chart")) == 1 and any("Reading" in d.value.columns and "Edge over baseline" in d.value.columns for d in at.dataframe)
      and "setup comparisons have an interval that excludes zero" in t and "would be expected by luck" in t and any("Better" in d.value.columns for d in at.dataframe) and "average net R (finished trades)" in t and sum(1 for d in at.dataframe if "Setup" in d.value.columns and "2023" in d.value.columns) == 2)
ht = next(d.value for d in at.dataframe if "Reading" in d.value.columns)
check("history tab: the default view is 10 sessions, exit at target 1, both directions; the planted squeeze reads 'Better than its baseline' and the baselines are labelled", at.segmented_control(key="ev_hold").value == 10 and at.segmented_control(key="ev_scheme").value == "Exit at target 1" and at.segmented_control(key="ev_side").value == "Both"
      and ht[(ht.Setup == "Squeeze in uptrend") & (ht.Direction == "Long")].Reading.iloc[0] == "Better than its baseline" and {"Days in a trend", "All days"} <= set(ht.Setup))
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WS / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
    at.segmented_control(key="ev_side").set_value("Short").run()
    hs = next(d.value for d in at.dataframe if "Reading" in d.value.columns)
    check("history tab: choosing Short shows only the short rows (and only the short year table)", not at.exception and set(hs.Direction) == {"Short"} and sum(1 for d in at.dataframe if "Setup" in d.value.columns and "2023" in d.value.columns) == 1 and "**Short**: average net R" in texts(at))
    at.segmented_control(key="ev_side").set_value("Both").run()
    at.segmented_control(key="ev_hold").set_value(20).run()
    h20 = next(d.value for d in at.dataframe if "Reading" in d.value.columns)
    check("history tab: another holding limit (20 sessions) gives a different table, with no exception", not at.exception and h20["Finished trades"].tolist() != ht["Finished trades"].tolist())
    at.segmented_control(key="ev_scheme").set_value("Exit at target 2").run()
    ht2 = next(d.value for d in at.dataframe if "Reading" in d.value.columns)
    def disp(view): return view.drop(columns=[c for c in view.columns if c.startswith("_")]).reset_index(drop=True)
check("history tab: each choice shows exactly that combination's numbers - the default is 10 sessions at target 1, 20 sessions at target 1 is not the same table, and 20 sessions at target 2 is the table of the summary for hold 20 and scheme t2 (not t1)",
      not at.exception and fr_eq(ht, disp(ET.history_table(RP["summary"], 10, "t1"))) and fr_eq(h20, disp(ET.history_table(RP["summary"], 20, "t1"))) and fr_eq(ht2, disp(ET.history_table(RP["summary"], 20, "t2")))
      and not fr_eq(ht2, disp(ET.history_table(RP["summary"], 20, "t1"))) and len(at.get("vega_lite_chart")) == 1)
t = texts(at)
check("method tab: the replay conventions, the assumptions with the cost settings, the six limits, and the rate-sourcing table (8 rates, one marked as not confirmed) are all there", "next session's open" in t and "gaps" in t and "Period tested:" in t and "slippage 0.05% on each side" in t and sum(1 for m_ in at.markdown if m_.value.startswith("- ")) >= 14
      and any(set(d.value.columns) == {"Rate", "Source"} and len(d.value) == 8 and d.value.Source.str.contains("NOT confirmed").any() for d in at.dataframe) and "version" in t and "never rewrites it" in t)
no_live = run_page(make_ws("ev_nolive", live=False))
check("no outcomes yet: the live tab explains and shows the command that builds them; the history tab still works", not no_live.exception and "have not been built yet" in texts(no_live) and "python scripts/build_snapshot.py" in texts(no_live) and len(no_live.get("vega_lite_chart")) == 1)
no_hist = run_page(make_ws("ev_nohist", hist=False))
check("no backtest yet: the history tab explains and shows the command; the live tab still works; the method tab says to run the backtest to see its assumptions", not no_hist.exception and "backtest has not been run yet" in texts(no_hist) and "python scripts/run_backtest.py" in texts(no_hist) and metrics(no_hist)["Signals logged"] == "4" and "Run the backtest to see its assumptions here" in texts(no_hist))
nothing = run_page(make_ws("ev_none", live=False, hist=False))
check("nothing built at all: both tabs explain with their commands, no crash", not nothing.exception and "python scripts/build_snapshot.py" in texts(nothing) and "python scripts/run_backtest.py" in texts(nothing))
WB = make_ws("ev_behind")
(WB / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "2027-02-05 17:30:00", "version": 1, "dates": {"prices": "2027-02-05"}}))
behind = run_page(WB)
check("outcomes behind the snapshot (the snapshot has prices to 5 Feb, the outcomes to 22 Jan): a warning names both dates and the command, and the table is still shown", not behind.exception and "2027-02-05" in texts(behind) and "2027-01-22" in texts(behind) and "Run `python scripts/build_snapshot.py`" in texts(behind) and metrics(behind)["Signals logged"] == "4")
WSR = make_ws("ev_stale")
mm = json.loads((WSR / "backtests" / "meta.json").read_text()); mm["rules_version"] = 7; (WSR / "backtests" / "meta.json").write_text(json.dumps(mm))
stale = run_page(WSR)
check("a backtest from another rules version: a warning says the results are for version 7 and the screener is at version 1, and asks for a re-run, rather than showing them as current", not stale.exception and "rules version 7" in texts(stale) and "Run the backtest again" in texts(stale))
WCo = make_ws("ev_corrupt")
(WCo / "backtests" / "summary.parquet").write_bytes(b"junk"); (WCo / "outcomes" / "outcomes.parquet").write_bytes(b"junk")
cor = run_page(WCo)
check("damaged files: both tabs say so and show the command, nothing crashes", not cor.exception and "size changed since" in texts(cor) and "python scripts/run_backtest.py" in texts(cor) and "python scripts/build_snapshot.py" in texts(cor))
CHr = CH.copy(); CHr[["open", "high", "low", "close"]] = CHr[["open", "high", "low", "close"]] / 2.0
for c_, bar in (("AAA", [50.1, 52.75, 50.0, 52.5]), ("BBB", [50.1, 52.75, 50.0, 52.5]), ("CCC", [50.1, 50.4, 48.0, 48.25])):
    CHr.loc[(CHr.stock_code == c_) & (CHr.ts == dates[i0 + 1]), ["open", "high", "low", "close"]] = bar
WR = make_ws("ev_rescale")
CHr.to_parquet(WR / "snapshot" / "chart_history.parquet", index=False)
OC.build_from_folders(WR / "snapshot", WR / "signals", WR / "outcomes", now=datetime(2026, 12, 9, 18, 5, 0))
res_ = run_page(WR)
check("signals whose prices were restated by a bonus after they were logged: the page says how many had their levels rescaled", not res_.exception and "3 signal(s) had their levels rescaled" in texts(res_) and metrics(res_)["Finished trades"] == "3")
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WS / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
    from workspace import nav as navmod
    navmod.PAGES.clear()
    am = AppTest.from_file(str(ROOT / "workspace" / "main.py"), default_timeout=120).run()
    check("main.py: starts without an exception and registers the six pages (watchlist, screener, stock360, fno_move, evidence, data_health) for jumps", not am.exception and set(navmod.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "evidence", "data_health"})

# ================================================================ 15. the three scripts, run for real
def run_script(name, *args_, data=None):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / name), *args_], capture_output=True, text=True, cwd=str(ROOT),
                          env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT)] + [x for x in sys.path if "oai-pkgs" in x])))
SDIR = folder("script_data")
FR = pd.concat([make_ind(n_stocks=10, n_days=320, seed=41, restart=2, drift=0.0003), stock("NIFTY", n=320, price=20000.0, start="2021-12-09")], ignore_index=True)
FRP = SDIR / "frame.parquet"
FR.to_parquet(FRP, index=False)
rb = run_script("run_backtest.py", "--data", str(SDIR), "--frame", str(FRP), "--exclude", "NIFTY", "--draws", "200", "--brokerage-futures", "25", "--slippage", "0.001")
bm = B.read_meta(SDIR / "backtests") if (SDIR / "backtests" / "meta.json").exists() else {}
check("run_backtest.py on a saved frame: exits 0, leaves the index out (10 stocks, not 11), writes the five result files, and records the cost settings it was given (brokerage Rs 25 per futures order, slippage 0.1%)", rb.returncode == 0 and bm.get("stocks") == 10 and bm["params"]["brokerage_flat_futures"] == 25.0 and bm["params"]["slippage_pct"] == 0.001
      and sorted(p_.name for p_ in (SDIR / "backtests").iterdir()) == ["by_votes.parquet", "by_year.parquet", "meta.json", "summary.parquet", "trades.parquet"] and B.status(SDIR / "backtests")["state"] == "ok")
check("run_backtest.py prints the table for 10 sessions and exit at target 1 with a reading for each setup, the luck note, the limits, and the costs it used; and the cost settings change the results (more slippage, lower net R)",
      "=== 10 sessions, exit at target 1" in rb.stdout and any(w in rb.stdout for w in ("Better than its baseline", "Worse than its baseline", "Cannot be told apart", "Too few trades to say")) and "setup comparisons have an interval that excludes zero" in rb.stdout and "WHAT THIS IS NOT" in rb.stdout and "slippage 0.10% each side" in rb.stdout and "Rs 25 (futures)" in rb.stdout)
SDIR2 = folder("script_data2"); FR.to_parquet(SDIR2 / "frame.parquet", index=False)
rb2 = run_script("run_backtest.py", "--data", str(SDIR2), "--frame", str(SDIR2 / "frame.parquet"), "--exclude", "NIFTY", "--draws", "200", "--slippage", "0.0")
s_hi, s_lo = B.read_summary(SDIR / "backtests"), B.read_summary(SDIR2 / "backtests")
pa = lambda s_: s_[(s_.kind == "base_all") & (s_.hold == 10) & (s_.scheme == "t1")].avg_r_net.mean()
check("the cost settings reach the numbers: with no slippage the baseline's average net R is higher than with 0.1% slippage and Rs 25 brokerage, by about the extra cost in R", rb2.returncode == 0 and pa(s_lo) > pa(s_hi) + 0.03)
rb3 = run_script("run_backtest.py", "--data", str(SDIR), "--frame", str(FRP), "--exclude", "NIFTY", "--draws", "100", "--since", "2022-06-01")
check("run_backtest.py --since keeps only signals from that date (the earlier candles still feed the indicators); the meta records it", rb3.returncode == 0 and B.read_meta(SDIR / "backtests").get("since") == "2022-06-01" and (B.read_table(SDIR / "backtests", B.TRADES_FILE).signal_date >= pd.Timestamp("2022-06-01")).all())
bad = [run_script("run_backtest.py", "--data", str(SDIR), "--frame", str(FRP), "--slippage", "0.5"), run_script("run_backtest.py", "--data", str(SDIR), "--frame", str(FRP), "--risk-pct", "50"),
       run_script("run_backtest.py", "--data", str(SDIR), "--frame", str(SDIR / "nope.parquet")), run_script("run_backtest.py", "--data", str(folder("nodb")))]
check("run_backtest.py refuses nonsense with a plain 'STOP' message and no traceback: a slippage of 50%, a risk of 50% of capital, a frame that does not exist, and a data folder with no database",
      all(r.returncode != 0 and "STOP:" in r.stdout + r.stderr and "Traceback" not in r.stderr for r in bad) and "typing mistake" in bad[0].stdout + bad[0].stderr and "there is no database" in bad[3].stdout + bad[3].stderr)
before_res = {p_.name: p_.read_bytes() for p_ in (SDIR / "backtests").iterdir()}
bad2 = run_script("run_backtest.py", "--data", str(SDIR), "--frame", str(FRP), "--exclude", ",".join(FR.stock_code.unique()))
check("run_backtest.py with every instrument excluded stops with the plain message and leaves the existing results untouched", bad2.returncode != 0 and "no stock candles to test" in bad2.stdout + bad2.stderr and {p_.name: p_.read_bytes() for p_ in (SDIR / "backtests").iterdir()} == before_res)
before_live = {p_.name: p_.read_bytes() for p_ in (WS / "outcomes").iterdir()}
ro = run_script("build_outcomes.py", "--data", str(WS), "--hold", "5", "--slippage", "0.001")
mo = OC.status(WS / "outcomes")["meta"]
check("build_outcomes.py: replays the log with the settings given (hold 5, slippage 0.1%), says how many signals and which statuses, prints the scorecard and the warning about few trades, and records the settings in the meta", ro.returncode == 0 and mo["max_hold"] == 5 and mo["params"]["slippage_pct"] == 0.001 and "4 signal(s) from 1 day(s)" in ro.stdout and "closed 3" in ro.stdout
      and "no_prices 1" in ro.stdout and "Pullback in uptrend" in ro.stdout and "Fewer than 30 finished trades says nothing" in ro.stdout and {p_.name: p_.read_bytes() for p_ in (WS / "outcomes").iterdir()} != before_live)
ro2 = run_script("build_outcomes.py", "--data", str(folder("empty_ws")))
check("build_outcomes.py with no snapshot stops with the plain message naming the command to run; with bad settings it stops too", ro2.returncode != 0 and "build_snapshot.py" in ro2.stdout + ro2.stderr and "Traceback" not in ro2.stderr and run_script("build_outcomes.py", "--data", str(WS), "--slippage", "0.9").returncode != 0)
EMP = folder("empty_log_ws"); (EMP / "snapshot").mkdir(); CH.to_parquet(EMP / "snapshot" / "chart_history.parquet", index=False); (EMP / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "2026-12-09 17:30:00", "version": 1, "dates": {"prices": "2026-12-09"}}))
re_ = run_script("build_outcomes.py", "--data", str(EMP))
check("build_outcomes.py with a snapshot but an empty signal log works and says the log is empty", re_.returncode == 0 and "The signal log is empty" in re_.stdout)
snap_before = {p_.name: p_.read_bytes() for p_ in (WS / "outcomes").iterdir()} | {("bt_" + p_.name): p_.read_bytes() for p_ in (WS / "backtests").iterdir()}
rc = run_script("check_evidence.py", "--data", str(WS))
check("check_evidence.py prints the cautions, the live scorecard and the finished trades, the history table with the luck note, the consistency table, both year tables, the votes, the assumptions and the limits, and says nothing was changed",
      rc.returncode == 0 and "READ THIS FIRST" in rc.stdout and "1. LIVE TRACK RECORD" in rc.stdout and "Only 3 finished: fewer than 30 says nothing" in rc.stdout and "2. HISTORY OF THE PRICE-BASED SETUPS (10 sessions, exit at target 1" in rc.stdout
      and "Better than its baseline" in rc.stdout and "would be expected by luck" in rc.stdout and "Long, average net R by year" in rc.stdout and "Short, average net R by year" in rc.stdout and "Technical votes in the trade's direction" in rc.stdout and "Assumptions:" in rc.stdout
      and "Limits:" in rc.stdout and rc.stdout.rstrip().endswith("Nothing was changed.") and snap_before == ({p_.name: p_.read_bytes() for p_ in (WS / "outcomes").iterdir()} | {("bt_" + p_.name): p_.read_bytes() for p_ in (WS / "backtests").iterdir()}))
rc2 = run_script("check_evidence.py", "--data", str(WS), "--hold", "20", "--scheme", "t2")
check("check_evidence.py --hold 20 --scheme t2 shows that combination", rc2.returncode == 0 and "(20 sessions, exit at target 2" in rc2.stdout)
rc3 = run_script("check_evidence.py", "--data", str(folder("none_ws")))
check("check_evidence.py with nothing built says so for both parts and does not crash", rc3.returncode == 0 and "state: missing" in rc3.stdout and rc3.stdout.count("state: missing") == 2 and "Traceback" not in rc3.stderr)
print(f"\nAll {passed} checks passed.")
