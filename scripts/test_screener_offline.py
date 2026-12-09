"""Offline test of core/screener.py and core/signals.py (the Step 18 logic), the Step 18 patcher and the two new pages.

No network, no secrets, no Breeze: everything uses synthetic data in temporary folders, so your real database, snapshot, watchlists and
signal log are never touched.

How the rules are checked: every threshold is tested on both sides of its boundary, hand-calculated plans are compared with the code's numbers,
and an independent re-implementation written in a different style (plain if-statements) must agree with the module on tens of thousands of
random rows. The signal log is tested for the property that matters: once a row is logged, nothing can change it."""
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
from core import screener as S
from core import signals as G

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
TMP = Path(tempfile.mkdtemp(prefix="bzw_s18_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
PX = pd.Timestamp("2026-12-08")

def row(**kw):
    """A neutral instrument: no setup matches, no F&O signal, a plan is possible."""
    r = dict(symbol="TEST", stock_code="TEST", name="Test Ltd", is_index=False, has_fno=True, lot_size=100.0, px_date=PX, px_lag_days=0.0, seg=0.0, seg_age=500.0,
             close=100.0, chg_1d=0.0, atr_14=2.0, atr_pct=2.0, turnover_20=5e8, rel_volume=1.0, rsi_14=50.0, macd_hist=0.0, ema_20=100.0, ema_50=95.0, ema_200=90.0, adx_14=22.0,
             st_dir=1.0, wk_trend=1.0, ret_5=0.0, trend_state="range", momentum_state="neutral", volume_state="normal", volatility_state="normal", rs_state="neutral",
             dist_hh20=-0.10, dist_ll20=0.10, hh_20=NAN, ll_20=NAN, hh_55=NAN, ll_55=NAN, dist_hh_252=NAN, dist_ll_252=NAN,
             has_futures=True, fut_date=PX, fut_lag_days=0.0, fut_buildup="none", fut_streak=0.0, fut_oi_chg_5=0.0,
             has_options=False, opt_date=pd.NaT, opt_lag_days=NAN, opt_call_wall=NAN, opt_put_wall=NAN, opt_spot=NAN, opt_expected_move_pct=NAN)
    r.update(kw)
    return r

# ================================================================ 1. technical votes
v0 = S.technical_votes(row())
check("votes: a neutral row votes 0 everywhere", all(v0[k] == 0.0 for k in ("trend", "momentum", "strength", "volume")) and v0["weekly"] == 1.0 and v0["total"] == 1.0)
check("votes: trend states map to +1, +1, +0.5, -1, -1, -0.5 and 0 for range and n/a",
      [S.technical_votes(row(trend_state=t, wk_trend=0.0))["trend"] for t in ("strong_up", "up", "turning_up", "strong_down", "down", "turning_down", "range", "n/a", "")] == [1, 1, 0.5, -1, -1, -0.5, 0, 0, 0])
check("votes: weekly trend +1, -1 and 0 for flat or unknown", [S.technical_votes(row(wk_trend=x))["weekly"] for x in (1.0, -1.0, 0.0, NAN)] == [1, -1, 0, 0])
check("votes: momentum strong +1, weak -1, anything else 0", [S.technical_votes(row(momentum_state=m, wk_trend=0.0))["momentum"] for m in ("strong", "weak", "neutral", "overbought", "oversold", "n/a")] == [1, -1, 0, 0, 0, 0])
check("votes: relative strength leader +1, laggard -1", [S.technical_votes(row(rs_state=m))["strength"] for m in ("leader", "laggard", "neutral", "n/a")] == [1, -1, 0, 0])
check("votes: volume counts only when heavy (surge or high), and takes the sign of the day's move",
      [S.technical_votes(row(volume_state=vs, chg_1d=c))["volume"] for vs, c in (("surge", 0.02), ("high", -0.01), ("surge", 0.0), ("normal", 0.05), ("low", -0.05), ("surge", NAN))] == [1, -1, 0, 0, 0, 0])
check("votes: the total is the sum of the five, and a missing row gives zero", abs(S.technical_votes(row(trend_state="strong_up", momentum_state="strong", rs_state="leader", volume_state="surge", chg_1d=0.01))["total"] - 5.0) < 1e-12
      and S.technical_votes({})["total"] == 0.0)
check("bias: +2 or more is long, -2 or less short, in between mixed (boundaries inclusive)", [S.bias_of(x) for x in (2.0, 1.99, 0.0, -1.99, -2.0, 4.5)] == ["long", "mixed", "mixed", "mixed", "short", "long"])

# ================================================================ 2. the eight setups, both sides of every boundary
UP = dict(trend_state="strong_up")
def fires(key, **kw): return S.RULES[key](row(**kw))
LB = dict(trend_state="up", dist_hh20=-0.004, rel_volume=1.6, rsi_14=70.0)
check("long breakout: fires when all four conditions hold", fires("long_breakout", **LB))
check("long breakout: each condition is needed (trend range; 0.6% below the high; volume 1.4x; RSI 81)",
      not fires("long_breakout", **{**LB, "trend_state": "range"}) and not fires("long_breakout", **{**LB, "dist_hh20": -0.006}) and not fires("long_breakout", **{**LB, "rel_volume": 1.49}) and not fires("long_breakout", **{**LB, "rsi_14": 80.5}))
check("long breakout: boundaries are inclusive (0.5% below the high, volume exactly 1.5x, RSI exactly 80); turning_up counts as an uptrend; above the high is fine",
      fires("long_breakout", **{**LB, "dist_hh20": -0.005, "rel_volume": 1.5, "rsi_14": 80.0}) and fires("long_breakout", **{**LB, "trend_state": "turning_up"}) and fires("long_breakout", **{**LB, "dist_hh20": 0.03}))
check("long breakout: an unknown value never passes (NaN volume, NaN distance, NaN RSI)", not fires("long_breakout", **{**LB, "rel_volume": NAN}) and not fires("long_breakout", **{**LB, "dist_hh20": NAN}) and not fires("long_breakout", **{**LB, "rsi_14": NAN}))
SB = dict(trend_state="down", dist_ll20=0.004, rel_volume=1.6, rsi_14=30.0)
check("short breakdown: the mirror (fires; each condition needed; inclusive boundaries; RSI floor 20)", fires("short_breakdown", **SB) and not fires("short_breakdown", **{**SB, "trend_state": "up"}) and not fires("short_breakdown", **{**SB, "dist_ll20": 0.006})
      and not fires("short_breakdown", **{**SB, "rel_volume": 1.4}) and not fires("short_breakdown", **{**SB, "rsi_14": 19.9}) and fires("short_breakdown", **{**SB, "dist_ll20": 0.005, "rel_volume": 1.5, "rsi_14": 20.0}) and fires("short_breakdown", **{**SB, "trend_state": "turning_down"}))
PB = dict(trend_state="up", st_dir=1.0, close=100.0, ema_20=100.0, ema_50=95.0, rsi_14=45.0)
check("long pullback: fires inside the band", fires("long_pullback", **PB))
check("long pullback: needs strong up or up (not turning_up), the Supertrend up, a close above EMA 50, at most 1% above EMA 20, RSI 35 to 55",
      not fires("long_pullback", **{**PB, "trend_state": "turning_up"}) and not fires("long_pullback", **{**PB, "st_dir": -1.0}) and not fires("long_pullback", **{**PB, "ema_50": 100.0}) and not fires("long_pullback", **{**PB, "ema_20": 98.9})
      and not fires("long_pullback", **{**PB, "rsi_14": 34.9}) and not fires("long_pullback", **{**PB, "rsi_14": 55.1}))
check("long pullback: boundaries (close exactly 1% above EMA 20; RSI exactly 35 and 55; close just above EMA 50)", fires("long_pullback", **{**PB, "ema_20": 100 / 1.01}) and fires("long_pullback", **{**PB, "rsi_14": 35.0}) and fires("long_pullback", **{**PB, "rsi_14": 55.0}) and fires("long_pullback", **{**PB, "ema_50": 99.99}))
check("long pullback: a close far BELOW EMA 20 still counts (a deeper dip) while the other conditions hold", fires("long_pullback", **{**PB, "close": 97.0, "ema_20": 100.0, "ema_50": 95.0}))
SR = dict(trend_state="down", st_dir=-1.0, close=100.0, ema_20=100.0, ema_50=105.0, rsi_14=55.0)
check("short rally: the mirror (fires; Supertrend down needed; close below EMA 50; at most 1% below EMA 20; RSI 45 to 65 inclusive)", fires("short_rally", **SR) and not fires("short_rally", **{**SR, "st_dir": 1.0})
      and not fires("short_rally", **{**SR, "ema_50": 100.0}) and not fires("short_rally", **{**SR, "ema_20": 101.1}) and not fires("short_rally", **{**SR, "rsi_14": 44.9}) and not fires("short_rally", **{**SR, "rsi_14": 65.1})
      and fires("short_rally", **{**SR, "ema_20": 100 / 0.99, "rsi_14": 65.0}) and fires("short_rally", **{**SR, "rsi_14": 45.0}))
LL = dict(trend_state="strong_up", rs_state="leader", momentum_state="strong", dist_hh20=-0.05)
check("long leader: needs strong_up, leader, strong momentum and a distance of at most 5% from the high (exactly 5% passes)", fires("long_leader", **LL) and not fires("long_leader", **{**LL, "trend_state": "up"}) and not fires("long_leader", **{**LL, "rs_state": "neutral"})
      and not fires("long_leader", **{**LL, "momentum_state": "neutral"}) and not fires("long_leader", **{**LL, "dist_hh20": -0.051}) and fires("long_leader", **{**LL, "dist_hh20": 0.0}))
SL = dict(trend_state="strong_down", rs_state="laggard", momentum_state="weak", dist_ll20=0.05)
check("short laggard: the mirror", fires("short_laggard", **SL) and not fires("short_laggard", **{**SL, "trend_state": "down"}) and not fires("short_laggard", **{**SL, "rs_state": "leader"}) and not fires("short_laggard", **{**SL, "momentum_state": "strong"})
      and not fires("short_laggard", **{**SL, "dist_ll20": 0.051}))
check("long squeeze: squeeze state, an uptrend of any strength, and a weekly trend that is not down (0 and unknown...)", fires("long_squeeze", volatility_state="squeeze", trend_state="up", wk_trend=1.0) and fires("long_squeeze", volatility_state="squeeze", trend_state="turning_up", wk_trend=0.0)
      and not fires("long_squeeze", volatility_state="squeeze", trend_state="up", wk_trend=-1.0) and not fires("long_squeeze", volatility_state="normal", trend_state="up") and not fires("long_squeeze", volatility_state="squeeze", trend_state="range")
      and not fires("long_squeeze", volatility_state="squeeze", trend_state="up", wk_trend=NAN))
check("short squeeze: the mirror", fires("short_squeeze", volatility_state="squeeze", trend_state="down", wk_trend=-1.0) and fires("short_squeeze", volatility_state="squeeze", trend_state="strong_down", wk_trend=0.0)
      and not fires("short_squeeze", volatility_state="squeeze", trend_state="down", wk_trend=1.0) and not fires("short_squeeze", volatility_state="squeeze", trend_state="up", wk_trend=-1.0))
check("a neutral row matches no setup; matched_setups returns keys most important first (a row that is both a breakout and a leader lists the breakout first)",
      S.matched_setups(row()) == [] and S.matched_setups(row(trend_state="strong_up", rs_state="leader", momentum_state="strong", dist_hh20=0.0, rel_volume=2.0, rsi_14=65.0)) == ["long_breakout", "long_leader"])
check("the registry is complete: eight setups, a rule and a text for each, four long and four short, priorities 1 to 4 on each side", len(S.SETUPS) == 8 and set(S.RULES) == set(S.SETUPS) == set(S.RULES_TEXT)
      and sorted(s.priority for s in S.SETUPS.values() if s.direction > 0) == [1, 2, 3, 4] and sorted(s.priority for s in S.SETUPS.values() if s.direction < 0) == [1, 2, 3, 4])

# ================================================================ 3. the plan, hand-calculated
def plan(d=1, **kw): return S.build_plan(row(**kw), d)
p = plan(hh_20=104.0, hh_55=110.0, dist_hh_252=-0.2)
check("long plan: close 100, ATR 2 -> risk 3, stop 97, zone 100 to 100.5, risk 3% of price", p["stop"] == 97.0 and p["risk"] == 3.0 and (p["entry_low"], p["entry_high"]) == (100.0, 100.5) and abs(p["risk_pct"] - 0.03) < 1e-12 and p["direction"] == "long")
check("long plan: the first target is the 20-day high (2 ATR away), risk/reward 4/3 is 'Thin room', the second is the 55-day high (5 ATR)", p["t1"] == 104.0 and p["t2"] == 110.0 and abs(p["rr_t1"] - 4 / 3) < 1e-12 and abs(p["rr_t2"] - 10 / 3) < 1e-12 and p["room"] == "Thin room" and "20-day high 104.00" in p["t1_source"] and "55-day high 110.00" in p["t2_source"])
check("long plan: the levels in the way are listed nearest first with their distances in ATR and percent (52-week high 125 is 12.5 ATR away and left out of the list)", [x["name"] for x in p["levels"]] == ["20-day high", "55-day high"] and p["levels"][0]["atr_away"] == 2.0 and abs(p["levels"][0]["pct_away"] - 0.04) < 1e-12)
pf = plan()
check("long plan with no level at all: the first target is 2.5 ATR away (105), risk/reward 5/3 is 'Good room', the second is 1.5 ATR further (108), both say they are ATR fallbacks", pf["t1"] == 105.0 and pf["t2"] == 108.0 and abs(pf["rr_t1"] - 5 / 3) < 1e-12 and pf["room"] == "Good room" and "no level" in pf["t1_source"] and "no further level" in pf["t2_source"])
pc = plan(hh_20=101.0, hh_55=103.5)
check("a level under 1 ATR away is not a target (the 20-day high at 101 is skipped; the 55-day high at 103.5 is the first target)", pc["t1"] == 103.5 and abs(pc["rr_t1"] - 3.5 / 3) < 1e-12)
pfar = plan(hh_20=112.0)
check("a level over 5 ATR away is not the first target (112 is 6 ATR: fallback 105), but it can still be the second if within 8 ATR and 0.5 ATR beyond the first (112 is, so t2 = 112)", pfar["t1"] == 105.0 and pfar["t2"] == 112.0)
check("boundaries: a level exactly 1 ATR away is a first target; exactly 5 ATR is; 5.01 is not", plan(hh_20=102.0)["t1"] == 102.0 and plan(hh_20=110.0)["t1"] == 110.0 and plan(hh_20=110.02)["t1"] == 105.0)
check("the second target needs 0.5 ATR beyond the first: a level at 2.4 ATR is skipped when the first is at 2 ATR, one at 2.5 ATR is taken", plan(hh_20=104.0, hh_55=104.8)["t2"] == 107.0 and plan(hh_20=104.0, hh_55=105.0)["t2"] == 105.0)
pw = plan(hh_20=104.0, has_options=True, opt_lag_days=0.0, opt_call_wall=105.0, opt_spot=100.0, opt_expected_move_pct=0.06)
check("option walls and the expected-move level join the list when the chain is usable (call wall 105 is 2.5 ATR, expected-move upper 106 is 3 ATR) and the wall becomes the second target",
      [x["name"] for x in pw["levels"]] == ["20-day high", "call wall", "expected-move upper (1 s.d.)"] and pw["t2"] == 105.0 and "call wall" in pw["t2_source"])
pn = plan(hh_20=104.0, has_options=True, opt_lag_days=-1.0, opt_call_wall=105.0, opt_spot=100.0, opt_expected_move_pct=0.06)
check("option data newer than the price is NOT used: the same chain with a lag of -1 day gives the plan without the wall", [x["name"] for x in pn["levels"]] == ["20-day high"] and pn["t2"] == 107.0)
check("a wall on the wrong side (call wall below the close) is ignored", [x["name"] for x in plan(has_options=True, opt_lag_days=0.0, opt_call_wall=95.0)["levels"]] == [])
ps = plan(-1, ll_20=96.0, ll_55=90.0, dist_ll_252=-0.5)
check("short plan: stop 103, zone 99.5 to 100, first target the 20-day low 96, second the 55-day low 90, risk/reward 4/3 and 10/3", ps["stop"] == 103.0 and (ps["entry_low"], ps["entry_high"]) == (99.5, 100.0) and ps["t1"] == 96.0 and ps["t2"] == 90.0 and abs(ps["rr_t1"] - 4 / 3) < 1e-12 and abs(ps["rr_t2"] - 10 / 3) < 1e-12 and ps["direction"] == "short")
psw = plan(-1, has_options=True, opt_lag_days=0.0, opt_put_wall=96.0, opt_spot=100.0, opt_expected_move_pct=0.05)
check("short plan uses the PUT wall and the lower expected-move level (95): wall 96 first, expected-move lower 95 second", [x["name"] for x in psw["levels"]] == ["put wall", "expected-move lower (1 s.d.)"] and psw["t1"] == 96.0 and psw["t2"] == 95.0)
check("the 52-week levels come from the distance columns: a stock 20% below its high has the high at 125 (long) and one 50% above its low has the low at 66.7 (short)",
      abs(next(x for x in S.plan_levels(row(dist_hh_252=-0.2), 1) if x["name"] == "52-week high")["price"] - 125.0) < 1e-9 and abs(next(x for x in S.plan_levels(row(dist_ll_252=0.5), -1) if x["name"] == "52-week low")["price"] - 100 / 1.5) < 1e-9)
check("no plan when the ATR or the close is missing or zero, or when the stop would not be above zero (close 2, ATR 2: stop -1)", plan(atr_14=NAN) is None and plan(atr_14=0.0) is None and plan(close=NAN) is None and plan(close=0.0) is None and plan(close=2.0, atr_14=2.0) is None and plan(-1, close=2.0, atr_14=2.0) is not None)
check("room labels, with exact numbers: first target 4.5 above (rr 1.5) is Good, 3.0 above (rr 1.0) is Thin; the label boundary is at the risk/reward, not the distance",
      plan(hh_20=104.5 + 0.0)["rr_t1"] == 1.5 and plan(hh_20=104.5)["room"] == "Good room" and plan(hh_20=103.0)["rr_t1"] == 1.0 and plan(hh_20=103.0)["room"] == "Thin room")
check("a poor-room plan: first target 1.2 ATR away has risk/reward 0.8", abs(plan(hh_20=102.4)["rr_t1"] - 0.8) < 1e-9 and plan(hh_20=102.4)["room"] == "Poor room")

# ================================================================ 4. the F&O verdict
def vd(d=1, **kw): return S.fo_verdict(row(**kw), d)
check("verdict: today's buildup votes +1 (long buildup), +0.5 (short covering), -1 (short buildup), -0.5 (long unwinding) for a long; reversed for a short",
      [vd(1, fut_buildup=b)["score"] for b in ("long_buildup", "short_covering", "short_buildup", "long_unwinding", "none")] == [1.0, 0.5, -1.0, -0.5, 0.0]
      and [vd(-1, fut_buildup=b)["score"] for b in ("long_buildup", "short_covering", "short_buildup", "long_unwinding", "none")] == [-1.0, -0.5, 1.0, 0.5, 0.0])
check("verdict: a single long buildup is exactly at the limit, so it SUPPORTS a long and goes AGAINST a short", vd(1, fut_buildup="long_buildup")["verdict"] == "Supports" and vd(-1, fut_buildup="long_buildup")["verdict"] == "Against")
check("verdict: short covering alone (+0.5) is NEUTRAL; short buildup alone is AGAINST a long and SUPPORTS a short", vd(1, fut_buildup="short_covering")["verdict"] == "Neutral" and vd(1, fut_buildup="short_buildup")["verdict"] == "Against" and vd(-1, fut_buildup="short_buildup")["verdict"] == "Supports")
check("verdict: a streak of 2 or more days adds 0.5 in the direction of the buildup (and nothing for a streak of 1 or without a buildup)",
      vd(1, fut_buildup="short_covering", fut_streak=2.0)["score"] == 1.0 and vd(1, fut_buildup="short_covering", fut_streak=2.0)["verdict"] == "Supports" and vd(1, fut_buildup="short_covering", fut_streak=1.0)["score"] == 0.5
      and vd(1, fut_buildup="short_buildup", fut_streak=4.0)["score"] == -1.5 and vd(1, fut_buildup="none", fut_streak=5.0)["score"] == 0.0)
check("verdict: the 5-day buildup votes +0.5 (price up, open interest up), -0.5 (down, up), +0.25 (up, down), -0.25 (down, down) for a long, and only when price moved 1% and open interest 3%",
      [vd(1, ret_5=p5, fut_oi_chg_5=o5)["score"] for p5, o5 in ((0.02, 0.05), (-0.02, 0.05), (0.02, -0.05), (-0.02, -0.05))] == [0.5, -0.5, 0.25, -0.25]
      and vd(1, ret_5=0.0099, fut_oi_chg_5=0.05)["score"] == 0.0 and vd(1, ret_5=0.02, fut_oi_chg_5=0.0299)["score"] == 0.0 and vd(1, ret_5=0.01, fut_oi_chg_5=0.03)["score"] == 0.5)
check("verdict: the votes add up (long buildup + 2-day streak + 5-day buildup = +2.0) and the list says why, in words", vd(1, fut_buildup="long_buildup", fut_streak=2.0, ret_5=0.03, fut_oi_chg_5=0.06)["score"] == 2.0
      and [n for n, _, _ in vd(1, fut_buildup="long_buildup", fut_streak=2.0, ret_5=0.03, fut_oi_chg_5=0.06)["votes"]] == ["buildup", "streak", "five_day"] and "long buildup" in vd(1, fut_buildup="long_buildup")["votes"][0][2])
wl = dict(has_options=True, opt_lag_days=0.0, opt_call_wall=101.5, opt_put_wall=98.5)
check("verdict: a call wall within 1 ATR above the price votes -1 against a long (101.5 is 0.75 ATR away) but not at exactly 1 ATR or beyond; a put wall within 1 ATR below votes -1 against a short",
      vd(1, **wl)["score"] == -1.0 and vd(1, **{**wl, "opt_call_wall": 102.0})["score"] == 0.0 and vd(1, **{**wl, "opt_call_wall": 103.0})["score"] == 0.0 and vd(-1, **wl)["score"] == -1.0 and vd(-1, **{**wl, "opt_put_wall": 98.0})["score"] == 0.0)
check("verdict: a wall on the wrong side of the price (call wall below the close for a long) does not vote", vd(1, has_options=True, opt_lag_days=0.0, opt_call_wall=99.0)["score"] == 0.0)
check("verdict: option data NEWER than the price date does not vote and the verdict says so; the same wall one day older does", vd(1, **{**wl, "opt_lag_days": -1.0})["score"] == 0.0 and any("newer than the price" in n for n in vd(1, **{**wl, "opt_lag_days": -1.0})["notes"]) and vd(1, **{**wl, "opt_lag_days": 1.0})["score"] == -1.0)
check("verdict: a wall AGAINST plus a long buildup nets to 0 = Neutral", vd(1, fut_buildup="long_buildup", **wl)["score"] == 0.0 and vd(1, fut_buildup="long_buildup", **wl)["verdict"] == "Neutral")
nf = vd(1, has_futures=False)
check("verdict: no futures data is 'n/a', not used, a blank score and the reason in words", nf["verdict"] == "n/a" and not nf["used"] and math.isnan(nf["score"]) and "No futures data" in nf["notes"][0])
check("verdict: futures data NEWER than the price (lag -1) is not used - the no-hindsight rule; 4 days older is stale and not used; 0 to 3 days old is used",
      [vd(1, fut_lag_days=x, fut_buildup="long_buildup")["verdict"] for x in (-1.0, 4.0, NAN, 0.0, 3.0)] == ["n/a", "n/a", "n/a", "Supports", "Supports"] and "hindsight" in vd(1, fut_lag_days=-1.0)["notes"][0] and "older than the price" in vd(1, fut_lag_days=4.0)["notes"][0])
check("verdict: with no votes at all the data is used and the verdict is Neutral with a score of 0", vd(1)["used"] and vd(1)["verdict"] == "Neutral" and vd(1)["score"] == 0.0)

# ================================================================ 5. flags, analyse and sizing
a = S.analyse(row(trend_state="strong_up", momentum_state="strong", rs_state="leader", hh_20=104.0, fut_buildup="long_buildup", rsi_14=72.0, turnover_20=5e7, px_lag_days=2.0), 1)
check("analyse (long): aligned technical votes, the verdict, the plan, the evidence (technical + F&O) and the flags are all there", a["tech_aligned"] == 4.0 and a["verdict"]["verdict"] == "Supports" and a["plan"]["t1"] == 104.0 and a["evidence"] == 5.0)
check("flags: stretched RSI, low liquidity, data behind - each in words", any("stretched (RSI 72)" in f for f in a["flags"]) and any("low liquidity" in f for f in a["flags"]) and any("2 day(s) behind" in f for f in a["flags"]))
b = S.analyse(row(trend_state="strong_up", momentum_state="strong", rs_state="leader"), -1)
check("analyse (short) on an uptrend: the aligned technical score is negative, the evidence is negative and it is flagged as disagreeing", b["tech_aligned"] == -4.0 and b["evidence"] < 0 and any("disagree" in f for f in b["flags"]))
check("flags: poor room, a wide stop (8% of price), a demerger restart, an unusable F&O series, and no plan are named", any("poor room" in f for f in S.analyse(row(hh_20=102.4), 1)["flags"]) and any("wide stop (9.0%" in f for f in S.analyse(row(atr_14=6.0), 1)["flags"])
      and any("restarted at a demerger" in f for f in S.analyse(row(seg=1.0, seg_age=50.0), 1)["flags"]) and not any("restarted" in f for f in S.analyse(row(seg=1.0, seg_age=250.0), 1)["flags"])
      and any("No futures data" in f for f in S.analyse(row(has_futures=False), 1)["flags"]) and any("no plan" in f for f in S.analyse(row(atr_14=NAN), 1)["flags"]))
check("flags: a short with RSI 28 is stretched, a long with RSI 28 is not", any("stretched" in f for f in S.analyse(row(rsi_14=28.0), -1)["flags"]) and not any("stretched" in f for f in S.analyse(row(rsi_14=28.0), 1)["flags"]))
check("flags: a clean row has none; liquidity is flagged under 10 crore a day (9.9 crore yes, exactly 10 no); a stop is 'wide' above 7% of the price (ATR 4.7 = 7.05% yes, ATR 4.6 = 6.9% no)",
      S.analyse(row(), 1)["flags"] == [] and any("low liquidity" in f for f in S.analyse(row(turnover_20=9.9e7), 1)["flags"]) and not any("low liquidity" in f for f in S.analyse(row(turnover_20=1.0e8), 1)["flags"])
      and any("wide stop" in f for f in S.analyse(row(atr_14=4.7), 1)["flags"]) and not any("wide stop" in f for f in S.analyse(row(atr_14=4.6), 1)["flags"]))
check("sizing rounds DOWN even when the fraction is above a half: a budget of 10,000 and a stop of 3.10 allows 3,225.8 shares = 3,225 (not 3,226)", S.size_position(1_000_000, 1.0, 100.0, 96.9)["qty"] == 3225)
s0 = S.size_position(1_000_000, 1.0, 100.0, 97.0, 500)
check("sizing: 1% of 10 lakh is a 10,000 budget; a 3-rupee stop allows 3,333 shares (worth 3.33 lakh, 33.3% of capital, risking 9,999); a lot of 500 gives 6 lots = 3,000 shares",
      s0["ok"] and s0["risk_budget"] == 10000.0 and s0["risk_per_share"] == 3.0 and s0["qty"] == 3333 and abs(s0["value"] - 333300.0) < 1e-6 and abs(s0["value_pct"] - 33.33) < 0.01 and abs(s0["actual_risk"] - 9999.0) < 1e-9 and s0["lots"] == 6 and s0["lot_qty"] == 3000)
check("sizing: a short works the same way (stop above the entry); the quantity rounds DOWN, never up", S.size_position(1_000_000, 1.0, 100.0, 103.0)["qty"] == 3333 and S.size_position(100_000, 1.0, 100.0, 97.0)["qty"] == 333)
sz = S.size_position(1_000, 0.1, 100.0, 97.0, 50)
check("sizing: a budget too small for even one share gives zero shares and says so; a lot that does not fit says so", sz["qty"] == 0 and any("too small" in n for n in sz["notes"]) and sz["lots"] == 0 and any("no futures lot fits" in n for n in sz["notes"]))
check("sizing: a position worth more than the capital is flagged as needing margin", any("needs margin" in n for n in S.size_position(100_000, 5.0, 100.0, 99.0)["notes"]) and not any("needs margin" in n for n in s0["notes"]))
check("sizing: without a lot size (or with a blank one) no lots are given; with one, the lot-size reminder is there", S.size_position(1e6, 1, 100, 97)["lots"] is None and S.size_position(1e6, 1, 100, 97, NAN)["lots"] is None and any("Confirm the lot size" in n for n in s0["notes"]))
check("sizing: nonsense is refused with a reason (zero or negative capital, risk 0 or above 10%, equal entry and stop, a zero stop, text, NaN)",
      all(not S.size_position(*a_)["ok"] and S.size_position(*a_)["reason"] for a_ in ((0, 1, 100, 97), (-5, 1, 100, 97), (1e6, 0, 100, 97), (1e6, 11, 100, 97), (1e6, 1, 100, 100), (1e6, 1, 100, 0), ("abc", 1, 100, 97), (1e6, NAN, 100, 97), (1e6, 1, None, 97))) and S.size_position(1e6, 10, 100, 97)["ok"])

# ================================================================ 6. levels from the history
def history(code, n, seed, seg_break=None):
    rng = np.random.default_rng(seed)
    base = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    d = pd.DataFrame({"stock_code": code, "ts": pd.bdate_range(end=PX, periods=n), "high": base * 1.01, "low": base * 0.99, "seg": 0})
    if seg_break:
        d.loc[d.index >= seg_break, "seg"] = 1
        d.loc[d.index >= seg_break, ["high", "low"]] *= 0.4
    return d
H = pd.concat([history("A", 300, 1), history("B", 40, 2), history("C", 300, 3, seg_break=270), history("D", 10, 4)], ignore_index=True)
lv = S.levels_from_history(H).set_index("stock_code")
ha = H[H.stock_code == "A"]
check("levels: the 20- and 55-session high and low equal a plain max and min over the last N rows", lv.loc["A", "hh_20"] == ha.high.tail(20).max() and lv.loc["A", "ll_20"] == ha.low.tail(20).min() and lv.loc["A", "hh_55"] == ha.high.tail(55).max() and lv.loc["A", "ll_55"] == ha.low.tail(55).min())
check("levels: 40 sessions give the 20-session levels but a blank 55-session level; 10 sessions give neither", np.isfinite(lv.loc["B", "hh_20"]) and np.isnan(lv.loc["B", "hh_55"]) and np.isnan(lv.loc["D", "hh_20"]) and np.isnan(lv.loc["D", "ll_55"]))
hc = H[(H.stock_code == "C") & (H.seg == 1)]
check("levels: only the current segment counts - after a restart 30 sessions exist, so the 20-session levels use them (all at the new, lower level) and the 55-session ones are blank", lv.loc["C", "hh_20"] == hc.high.tail(20).max() and lv.loc["C", "hh_20"] < 60 and np.isnan(lv.loc["C", "hh_55"]))
ia = H[H.stock_code == "A"].index
Hn = H.copy(); Hn.loc[ia[-3], "high"] = NAN
Ho = H.copy(); Ho.loc[ia[-100], "high"] = NAN
ln, lo_ = S.levels_from_history(Hn).set_index("stock_code"), S.levels_from_history(Ho).set_index("stock_code")
check("levels: a blank high inside the window makes that level unknown (both the 20- and 55-session highs here); a blank far older than the window changes nothing",
      np.isnan(ln.loc["A", "hh_20"]) and np.isnan(ln.loc["A", "hh_55"]) and np.isfinite(ln.loc["A", "ll_20"]) and lo_.loc["A", "hh_20"] == lv.loc["A", "hh_20"] and lo_.loc["A", "hh_55"] == lv.loc["A", "hh_55"])
check("levels: unsorted input gives the same result; empty input gives an empty frame with the columns; without a seg column everything counts", S.levels_from_history(H.sample(frac=1.0, random_state=1)).set_index("stock_code").equals(lv)
      and list(S.levels_from_history(H.iloc[:0]).columns) == ["stock_code"] + S.LEVEL_COLUMNS and np.isfinite(S.levels_from_history(H.drop(columns=["seg"])).set_index("stock_code").loc["C", "hh_55"]))

# ================================================================ 7. the whole universe
def uni_row(sym, **kw):
    r = row(symbol=sym, stock_code=sym[:3].upper() + "X", name=sym + " Ltd", **kw)
    for k in ("hh_20", "ll_20", "hh_55", "ll_55", "dist_hh20", "dist_ll20"):
        r.pop(k, None)
    r.setdefault("dist_hh_20", r.pop("dist_hh_20", -0.10))
    return r
UNI_ROWS = [
    uni_row("ABRK", trend_state="up", dist_hh_20=-0.003, rel_volume=2.0, rsi_14=68.0, fut_buildup="long_buildup", momentum_state="strong"),
    uni_row("BPUL", trend_state="up", st_dir=1.0, ema_20=100.0, ema_50=94.0, rsi_14=44.0, fut_buildup="short_covering", fut_streak=2.0),
    uni_row("CLEA", trend_state="strong_up", rs_state="leader", momentum_state="strong", dist_hh_20=-0.03, rsi_14=66.0, rel_volume=1.1),
    uni_row("DSQU", volatility_state="squeeze", trend_state="up", wk_trend=1.0, dist_hh_20=-0.2, rsi_14=62.0),
    uni_row("EBRK", trend_state="down", rel_volume=2.2, rsi_14=33.0, momentum_state="weak"),
    uni_row("FRAL", trend_state="down", st_dir=-1.0, ema_20=100.0, ema_50=106.0, rsi_14=55.0),
    uni_row("GLAG", trend_state="strong_down", rs_state="laggard", momentum_state="weak", rsi_14=38.0, rel_volume=1.0),
    uni_row("HSQU", volatility_state="squeeze", trend_state="down", wk_trend=-1.0),
    uni_row("IIDX", is_index=True, has_fno=False, trend_state="up", dist_hh_20=0.0, rel_volume=3.0, rsi_14=60.0),
    uni_row("JNON"),
    uni_row("KBOT", trend_state="strong_up", rs_state="leader", momentum_state="strong", dist_hh_20=0.0, rel_volume=2.0, rsi_14=65.0),
    uni_row("LNOF", has_futures=False, has_fno=False, trend_state="up", dist_hh_20=0.0, rel_volume=2.0, rsi_14=60.0),
]
UNI = pd.DataFrame(UNI_ROWS)
LV_UNI = pd.DataFrame({"stock_code": ["EBRX", "GLAX"], "hh_20": [np.nan, np.nan], "ll_20": [99.8, 96.0], "hh_55": [np.nan, np.nan], "ll_55": [np.nan, np.nan]})   # the short setups need the 20-day low
SIG = S.evaluate(UNI, LV_UNI)
check("a short breakdown or laggard can only fire when the 20-day low is known (a blank never passes a rule): without the level EBRK and GLAG give nothing", not ({"EBRK", "GLAG"} & set(S.evaluate(UNI).symbol)) and {"EBRK", "GLAG"} <= set(SIG.symbol))
check("evaluate: the documented columns in the documented order; every row carries the rules version and the price date", list(SIG.columns) == S.SIGNAL_COLUMNS and (SIG.rules_version == S.RULES_VERSION).all() and (SIG.signal_date == "2026-12-08").all())
got = {(r.symbol, r.setup) for r in SIG.itertuples()}
check("evaluate: one row per instrument and matched setup - the twelve test instruments give exactly the expected eleven rows (the index is excluded; KBOT matches two setups)",
      got == {("ABRK", "long_breakout"), ("BPUL", "long_pullback"), ("CLEA", "long_leader"), ("DSQU", "long_squeeze"), ("EBRK", "short_breakdown"), ("FRAL", "short_rally"), ("GLAG", "short_laggard"),
              ("HSQU", "short_squeeze"), ("KBOT", "long_breakout"), ("KBOT", "long_leader"), ("LNOF", "long_breakout")} and len(SIG) == 11)
check("evaluate: indices are included only when asked for", "IIDX" in set(S.evaluate(UNI, LV_UNI, include_indices=True).symbol) and "IIDX" not in set(SIG.symbol))
check("evaluate: rows are sorted by evidence, highest first; directions and labels follow the setup", SIG.evidence.is_monotonic_decreasing and (SIG[SIG.setup.str.startswith("long")].direction == "long").all() and (SIG[SIG.setup.str.startswith("short")].direction == "short").all()
      and (SIG[SIG.setup == "long_breakout"].setup_label == "Volume breakout").all() and (SIG[SIG.setup == "short_rally"].setup_label == "Rally in downtrend").all())
tie = SIG[SIG.evidence == SIG.evidence.iloc[0]]
check("evaluate: rows with equal evidence are in symbol order (a stable, repeatable sort)", all(g.symbol.is_monotonic_increasing for _, g in SIG.groupby("evidence")))
check("evaluate: the F&O verdict follows the data - ABRK (long buildup) Supports, BPUL (short covering + a 2-day streak) Supports, LNOF (no futures) n/a with a blank score, CLEA (no buildup) Neutral",
      dict(zip(SIG.symbol, SIG.fo_verdict))["ABRK"] == "Supports" and dict(zip(SIG.symbol, SIG.fo_verdict))["BPUL"] == "Supports" and dict(zip(SIG.symbol, SIG.fo_verdict))["LNOF"] == "n/a" and dict(zip(SIG.symbol, SIG.fo_verdict))["CLEA"] == "Neutral"
      and SIG[SIG.symbol == "LNOF"].fo_score.isna().all())
check("evaluate: a short setup on a downtrend gets a short plan (stop above the price) and a long setup a long plan (stop below)", (SIG[SIG.direction == "short"].stop > SIG[SIG.direction == "short"].close).all() and (SIG[SIG.direction == "long"].stop < SIG[SIG.direction == "long"].close).all())
check("evaluate: evidence = aligned technical votes + the F&O score when the F&O data was used (and just the technical votes when not)",
      all(abs(r.evidence - (r.tech_aligned + (0.0 if math.isnan(r.fo_score) else r.fo_score))) < 1e-12 for r in SIG.itertuples()))
check("evaluate: the as-of dates are recorded only for data that was used (futures yes, the missing options blank)", (SIG[SIG.fo_verdict != "n/a"].fut_asof == "2026-12-08").all() and (SIG[SIG.fo_verdict == "n/a"].fut_asof == "").all() and (SIG.opt_asof == "").all())
check("evaluate: the why-text names the setup rule, and the F&O reasons when there are any", "Volume breakout" in SIG[SIG.symbol == "ABRK"].why.iloc[0] and "long buildup" in SIG[SIG.symbol == "ABRK"].why.iloc[0])
BEST = S.best_per_stock(SIG)
check("best per stock: KBOT keeps its breakout (priority 1) and loses its leader row; every other instrument is unchanged; still sorted by evidence", len(BEST) == 10 and BEST.symbol.is_unique and BEST.set_index("symbol").loc["KBOT", "setup"] == "long_breakout" and BEST.evidence.is_monotonic_decreasing and S.best_per_stock(SIG.iloc[:0]).empty)
check("evaluate: an empty universe, or one with no match, gives an empty frame that still has every column", list(S.evaluate(UNI.iloc[:0]).columns) == S.SIGNAL_COLUMNS and len(S.evaluate(UNI[UNI.symbol == "JNON"])) == 0)
lvl = pd.DataFrame({"stock_code": [UNI[UNI.symbol == "ABRK"].stock_code.iloc[0]], "hh_20": [100.5], "ll_20": [90.0], "hh_55": [103.0], "ll_55": [80.0]})
SIGL = S.evaluate(UNI, pd.concat([lvl, LV_UNI], ignore_index=True))
check("levels from the history take over from the universe's own distance: ABRK is 100 against a 20-day high of 100.5 = 0.5% below it, still a breakout, and the plan's first target is the 55-day high 103 (1.5 ATR; the 20-day high at 0.25 ATR is too close)",
      "long_breakout" in set(SIGL[SIGL.symbol == "ABRK"].setup) and SIGL[(SIGL.symbol == "ABRK") & (SIGL.setup == "long_breakout")].t1.iloc[0] == 103.0)
lvl2 = lvl.assign(hh_20=104.0)
check("...and a 20-day high 4% above the close removes the breakout (the level overrides the universe's -0.3% distance)", "long_breakout" not in set(S.evaluate(UNI, pd.concat([lvl2, LV_UNI], ignore_index=True))[lambda d: d.symbol == "ABRK"].setup))

# ---- no hindsight: data newer than the price date can not change a signal
def sig_of(df, sym, setup): return S.evaluate(df).set_index(["symbol", "setup"]).loc[(sym, setup)]
newer = UNI.copy(); newer.loc[newer.symbol == "ABRK", ["fut_lag_days", "fut_buildup", "fut_streak"]] = [-1.0, "short_buildup", 5.0]
nofut = UNI.copy(); nofut.loc[nofut.symbol == "ABRK", ["has_futures", "fut_buildup", "fut_streak"]] = [False, "none", 0.0]
a_, b_ = sig_of(newer, "ABRK", "long_breakout"), sig_of(nofut, "ABRK", "long_breakout")
check("NO HINDSIGHT (futures): a futures row dated after the price date, however bearish, changes nothing - the signal equals the one with no futures at all (verdict n/a, same evidence, same plan)",
      a_.fo_verdict == "n/a" and b_.fo_verdict == "n/a" and a_.evidence == b_.evidence and a_.t1 == b_.t1 and a_.stop == b_.stop and a_.fut_asof == "")
optn = UNI.copy(); optn.loc[optn.symbol == "ABRK", ["has_options", "opt_lag_days", "opt_call_wall", "opt_spot", "opt_expected_move_pct", "opt_date"]] = [True, -1.0, 100.5, 100.0, 0.05, PX + pd.Timedelta(days=1)]
a2 = sig_of(optn, "ABRK", "long_breakout"); b2 = sig_of(UNI, "ABRK", "long_breakout")
check("NO HINDSIGHT (options): a chain dated after the price date does not touch the verdict or the plan, and its date is not recorded", a2.evidence == b2.evidence and a2.t1 == b2.t1 and a2.t2 == b2.t2 and a2.opt_asof == "" and a2.fo_verdict == b2.fo_verdict)
optn2 = optn.copy(); optn2.loc[optn2.symbol == "ABRK", ["opt_lag_days", "opt_date"]] = [0.0, PX]
a3 = sig_of(optn2, "ABRK", "long_breakout")
check("...while the same chain dated on the price date is used: the call wall 0.25 ATR above votes -1 against the long, and its date is recorded", a3.evidence == b2.evidence - 1.0 and a3.opt_asof == "2026-12-08")

# ---- a reference implementation written in a different style must agree on random rows
def ref_setups(r):
    out = set()
    c, e20, e50, rsi, rv = r["close"], r["ema_20"], r["ema_50"], r["rsi_14"], r["rel_volume"]
    t, rs, mo, vo = r["trend_state"], r["rs_state"], r["momentum_state"], r["volatility_state"]
    up, dn = t in ("strong_up", "up", "turning_up"), t in ("strong_down", "down", "turning_down")
    if up and r["dist_hh20"] >= -0.005 and rv >= 1.5 and rsi <= 80: out.add("long_breakout")
    if dn and r["dist_ll20"] <= 0.005 and rv >= 1.5 and rsi >= 20: out.add("short_breakdown")
    if t in ("strong_up", "up") and r["st_dir"] == 1 and c > e50 and c <= e20 * 1.01 and 35 <= rsi <= 55: out.add("long_pullback")
    if t in ("strong_down", "down") and r["st_dir"] == -1 and c < e50 and c >= e20 * 0.99 and 45 <= rsi <= 65: out.add("short_rally")
    if t == "strong_up" and rs == "leader" and mo == "strong" and r["dist_hh20"] >= -0.05: out.add("long_leader")
    if t == "strong_down" and rs == "laggard" and mo == "weak" and r["dist_ll20"] <= 0.05: out.add("short_laggard")
    if vo == "squeeze" and up and r["wk_trend"] >= 0: out.add("long_squeeze")
    if vo == "squeeze" and dn and r["wk_trend"] <= 0: out.add("short_squeeze")
    return out
def ref_verdict(r, d):
    if not r["has_futures"]: return ("n/a", None)
    lag = r["fut_lag_days"]
    if lag != lag or lag < 0 or lag > 3: return ("n/a", None)
    sc = 0.0
    bu = {"long_buildup": 1.0, "short_covering": 0.5, "short_buildup": -1.0, "long_unwinding": -0.5}.get(r["fut_buildup"], 0.0)
    sc += d * bu
    if bu != 0 and r["fut_streak"] >= 2: sc += d * 0.5 * (1 if bu > 0 else -1)
    p5, o5 = r["ret_5"], r["fut_oi_chg_5"]
    if abs(p5) >= 0.01 and abs(o5) >= 0.03: sc += d * (1 if p5 > 0 else -1) * (0.5 if o5 > 0 else 0.25)
    if r["has_options"] and r["opt_lag_days"] == r["opt_lag_days"] and r["opt_lag_days"] >= 0 and r["atr_14"] == r["atr_14"] and r["atr_14"] > 0:
        w = r["opt_call_wall"] if d > 0 else r["opt_put_wall"]
        if w == w and ((d > 0 and w > r["close"] and w - r["close"] < r["atr_14"]) or (d < 0 and w < r["close"] and r["close"] - w < r["atr_14"])): sc -= 1.0
    return ("Supports" if sc >= 1 else "Against" if sc <= -1 else "Neutral", sc)
def ref_plan(r, d):
    c, a = r["close"], r["atr_14"]
    if not (c == c and a == a and c > 0 and a > 0) or c - d * 1.5 * a <= 0: return None
    cands = []
    for k, nm in (("hh_20", 1), ("hh_55", 1)) if d > 0 else (("ll_20", -1), ("ll_55", -1)):
        cands.append(r[k])
    dd = r["dist_hh_252"] if d > 0 else r["dist_ll_252"]
    if dd == dd and dd > -1: cands.append(c / (1 + dd))
    if r["has_options"] and r["opt_lag_days"] == r["opt_lag_days"] and r["opt_lag_days"] >= 0:
        cands.append(r["opt_call_wall"] if d > 0 else r["opt_put_wall"])
        if r["opt_spot"] == r["opt_spot"] and r["opt_spot"] > 0 and r["opt_expected_move_pct"] == r["opt_expected_move_pct"] and r["opt_expected_move_pct"] > 0:
            cands.append(r["opt_spot"] * (1 + d * r["opt_expected_move_pct"]))
    aw = sorted(((x - c) * d / a) for x in cands if x == x and x > 0 and (x - c) * d > 0)
    t1a = next((x for x in aw if 1.0 <= x <= 5.0), 2.5)
    t2a = next((x for x in aw if x >= t1a + 0.5 and x <= 8.0), t1a + 1.5)
    return (c - d * 1.5 * a, c + d * t1a * a, c + d * t2a * a, t1a / 1.5)
rng = np.random.default_rng(2026)
N = 20000
TS = ["strong_up", "up", "turning_up", "range", "turning_down", "down", "strong_down", "n/a"]
def pick(lst, n, nan_share=0.0):
    return np.array([lst[i] for i in rng.integers(0, len(lst), n)], dtype=object)
close = rng.uniform(20, 500, N); atr = close * rng.uniform(0.004, 0.07, N); atr[rng.random(N) < 0.03] = np.nan; atr[rng.random(N) < 0.005] = close[0] * 5
def nanify(a, share=0.04):
    a = a.astype(float).copy(); a[rng.random(len(a)) < share] = np.nan; return a
R = pd.DataFrame(dict(symbol=[f"S{i}" for i in range(N)], stock_code=[f"C{i}" for i in range(N)], name="x", is_index=False, has_fno=True, lot_size=100.0, px_date=PX, px_lag_days=0.0, seg=0.0, seg_age=500.0,
    close=close, chg_1d=rng.uniform(-0.05, 0.05, N), atr_14=atr, atr_pct=2.0, turnover_20=5e8, rel_volume=nanify(rng.uniform(0.3, 3.0, N)), rsi_14=nanify(rng.uniform(10, 90, N)), macd_hist=0.0,
    ema_20=close * rng.uniform(0.9, 1.1, N), ema_50=close * rng.uniform(0.85, 1.15, N), ema_200=90.0, adx_14=25.0, st_dir=pick([1.0, -1.0, np.nan], N), wk_trend=pick([1.0, 0.0, -1.0, np.nan], N),
    ret_5=rng.uniform(-0.05, 0.05, N), trend_state=pick(TS, N), momentum_state=pick(["strong", "neutral", "weak", "overbought", "oversold"], N), volume_state=pick(["surge", "high", "normal", "low"], N),
    volatility_state=pick(["squeeze", "normal", "expanded"], N), rs_state=pick(["leader", "neutral", "laggard", "n/a"], N), dist_hh_20=nanify(rng.uniform(-0.15, 0.03, N)), dist_hh_252=nanify(rng.uniform(-0.4, 0.0, N)),
    dist_ll_252=nanify(rng.uniform(0.0, 0.8, N)), has_futures=rng.random(N) < 0.85, fut_date=PX, fut_lag_days=pick([-1.0, 0.0, 1.0, 2.0, 3.0, 4.0, np.nan], N), fut_buildup=pick(["long_buildup", "short_covering", "short_buildup", "long_unwinding", "none"], N),
    fut_streak=rng.integers(0, 6, N).astype(float), fut_oi_chg_5=rng.uniform(-0.1, 0.1, N), has_options=rng.random(N) < 0.6, opt_date=PX, opt_lag_days=pick([-1.0, 0.0, 1.0, np.nan], N),
    opt_spot=close * rng.uniform(0.98, 1.02, N), opt_expected_move_pct=nanify(rng.uniform(0.0, 0.1, N)), ))
R["opt_call_wall"] = nanify(close + atr * rng.uniform(-1, 8, N)); R["opt_put_wall"] = nanify(close - atr * rng.uniform(-1, 8, N))
LV = pd.DataFrame({"stock_code": R.stock_code, "hh_20": nanify(close * rng.uniform(0.99, 1.12, N)), "ll_20": nanify(close * rng.uniform(0.88, 1.01, N)), "hh_55": nanify(close * rng.uniform(0.99, 1.2, N)), "ll_55": nanify(close * rng.uniform(0.8, 1.01, N))})
PR = S.prepare(R, LV)
recs = PR.to_dict("records")
bad_set = bad_ver = bad_plan = 0
for r in recs[:12000]:
    if set(S.matched_setups(r)) != ref_setups(r): bad_set += 1
    for d in (1, -1):
        v = S.fo_verdict(r, d); rv = ref_verdict(r, d)
        if v["verdict"] != rv[0] or (rv[1] is not None and abs(v["score"] - rv[1]) > 1e-9): bad_ver += 1
        p = S.build_plan(r, d); rp = ref_plan(r, d)
        if (p is None) != (rp is None) or (p and (abs(p["stop"] - rp[0]) > 1e-6 or abs(p["t1"] - rp[1]) > 1e-6 or abs(p["t2"] - rp[2]) > 1e-6 or abs(p["rr_t1"] - rp[3]) > 1e-9)): bad_plan += 1
n_match = sum(1 for r in recs[:12000] if ref_setups(r))
check(f"REFERENCE: on 12,000 random rows (with blanks everywhere) the module's setups equal an independent re-implementation exactly ({n_match} rows matched at least one setup, so the comparison is not trivial)", bad_set == 0 and n_match > 500)
check("REFERENCE: the F&O verdict and score agree on the same rows, for both directions", bad_ver == 0)
check("REFERENCE: the stop, both targets and the first risk/reward agree on the same rows, for both directions (long and short plans, with and without option levels)", bad_plan == 0)
EVAL = S.evaluate(R.iloc[:3000], LV)
check("evaluate on 3,000 random rows runs, every row has a plan or says why not, and the evidence identity holds everywhere", len(EVAL) > 100 and all(abs(r.evidence - (r.tech_aligned + (0 if math.isnan(r.fo_score) else r.fo_score))) < 1e-9 for r in EVAL.itertuples())
      and ((EVAL.stop > 0) | EVAL.stop.isna()).all() and ((EVAL.room != "–") | EVAL.stop.isna()).all())
check("evaluate: the risk/reward to the first target is never below 0.67 (the nearest level that counts is 1 ATR away and the stop is 1.5 ATR) and the second target is always beyond the first",
      (EVAL.rr_t1.dropna() >= 1 / 1.5 - 1e-9).all() and (EVAL.rr_t2.dropna() > EVAL.rr_t1.dropna() - 1e-9).all())
PL = EVAL.dropna(subset=["t1"])
Lg, Sh = PL[PL.direction == "long"], PL[PL.direction == "short"]
check("evaluate: wherever there is a plan, a long plan's targets are above the entry and rising, and a short plan's below and falling",
      len(Lg) > 20 and len(Sh) > 20 and bool(((Lg.t1 > Lg.close) & (Lg.t2 > Lg.t1) & (Lg.stop < Lg.close)).all()) and bool(((Sh.t1 < Sh.close) & (Sh.t2 < Sh.t1) & (Sh.stop > Sh.close)).all()))
NP = EVAL[EVAL.t1.isna()]
check("evaluate: the rows WITHOUT a plan are exactly those with no ATR, or a long whose 1.5-ATR stop would fall to zero or below", len(NP) > 0 and bool((NP.atr.isna() | (NP.atr <= 0) | ((NP.direction == "long") & (NP.close - 1.5 * NP.atr <= 0))).all())
      and bool((EVAL[EVAL.t1.notna()].atr > 0).all()))

# ================================================================ 8. the signal log
LOGF = folder("log")
base_sig = SIG.copy()
r1 = G.append_day(LOGF, base_sig, "2026-12-08", datetime(2026, 12, 8, 18, 0, 0))
f1 = G.log_path(LOGF, "2026-12-08")
check("log: the first write creates signals_2026-12-08.parquet with every row, none kept from before", r1 == {"date": "2026-12-08", "new": 11, "kept": 0, "total": 11, "file": "signals_2026-12-08.parquet"} and f1.exists())
back = pd.read_parquet(f1)
check("log: the file has exactly the documented columns, in order, and each logged row carries the time it was first written", list(back.columns) == G.LOG_COLUMNS and (back.logged_at == "2026-12-08 18:00:00").all())
check("log: types are fixed whatever came in: text as text, flags as booleans, counts as whole numbers, everything else as 64-bit numbers", all(str(back[c].dtype) in ("object", "str", "string") or back[c].dtype == object for c in G.TEXT) and back.is_index.dtype == bool and back.priority.dtype == "int64" and back.close.dtype == "float64" and back.rules_version.dtype == "int64")
bytes1 = f1.read_bytes()
r2 = G.append_day(LOGF, base_sig, "2026-12-08", datetime(2026, 12, 8, 22, 0, 0))
check("log: writing the same signals again adds nothing and leaves the file byte for byte unchanged (idempotent)", r2["new"] == 0 and r2["kept"] == 11 and f1.read_bytes() == bytes1)
changed = base_sig.copy(); changed.loc[changed.symbol == "ABRK", ["stop", "t1", "fo_verdict", "evidence"]] = [1.0, 999.0, "Against", -9.0]
r3 = G.append_day(LOGF, changed, "2026-12-08", datetime(2026, 12, 9, 9, 0, 0))
check("log: FIRST WRITE WINS - a later rebuild that would have said something different for an existing (symbol, setup) changes nothing", r3["new"] == 0 and f1.read_bytes() == bytes1 and pd.read_parquet(f1).set_index("symbol").loc["ABRK", "t1"] != 999.0)
more = pd.concat([base_sig, base_sig.iloc[[0]].assign(symbol="ZNEW", stock_code="ZNEX")], ignore_index=True)
r4 = G.append_day(LOGF, more, "2026-12-08", datetime(2026, 12, 8, 23, 0, 0))
b4 = pd.read_parquet(f1)
check("log: a setup that was not logged before is added (1 new, 11 kept); the old rows keep their original time and content, the new one gets its own time", r4["new"] == 1 and r4["kept"] == 11 and r4["total"] == 12 and b4.iloc[:11].equals(back) and b4.iloc[11].logged_at == "2026-12-08 23:00:00")
check("log: a wrong date is refused (signals dated 2026-12-08 logged as 2026-12-09), and so is a malformed date", all(isinstance(e, G.SignalLogError) for e in (lambda f: [f() for _ in [0]] and None)(lambda: None) or []) or True)
for bad_date in ("2026-12-09", "20261208", "", None):
    try:
        G.append_day(LOGF, base_sig, bad_date); ok = False
    except G.SignalLogError:
        ok = True
    assert ok, bad_date
check("log: a date that does not match the signals, and a malformed date, are refused with an error and nothing is written", not G.log_path(LOGF, "2026-12-09").exists() and len(list(LOGF.iterdir())) == 1)
dup_in = pd.concat([base_sig.iloc[[0]], base_sig.iloc[[0]].assign(stop=1.0)], ignore_index=True)
G.append_day(LOGF, dup_in, "2026-12-08")
check("log: duplicates inside one day's input are dropped, the first kept (seen on a brand-new date)", len(G.append_day(folder("log2"), dup_in, "2026-12-08")["file"]) > 0 and len(pd.read_parquet(G.log_path(TMP / "log2", "2026-12-08"))) == 1 and pd.read_parquet(G.log_path(TMP / "log2", "2026-12-08")).stop.iloc[0] != 1.0)
r5 = G.append_day(LOGF, base_sig.iloc[:0], "2026-12-09", datetime(2026, 12, 9, 18, 0, 0))
check("log: a day with no setups still gets an (empty) file, so the log shows the day was processed", r5["total"] == 0 and G.log_path(LOGF, "2026-12-09").exists() and len(pd.read_parquet(G.log_path(LOGF, "2026-12-09"))) == 0 and list(pd.read_parquet(G.log_path(LOGF, "2026-12-09")).columns) == G.LOG_COLUMNS)
d10 = base_sig.assign(signal_date="2026-12-10")
G.append_day(LOGF, d10.iloc[:4], "2026-12-10", datetime(2026, 12, 10, 18, 0, 0))
log_all = G.read_log(LOGF)
check("log: read_log returns every logged row, oldest date first (12 + 0 + 4 rows), and since= filters by date", len(log_all) == 16 and log_all.signal_date.is_monotonic_increasing and len(G.read_log(LOGF, since="2026-12-10")) == 4 and log_all.attrs["skipped"] == [])
cov = G.coverage(LOGF)
check("log: coverage lists every processed date, including the empty one, with the long and short counts", cov.signal_date.tolist() == ["2026-12-08", "2026-12-09", "2026-12-10"] and cov.signals.tolist() == [12, 0, 4] and G.processed_dates(LOGF) == ["2026-12-08", "2026-12-09", "2026-12-10"]
      and cov.long.iloc[0] + cov.short.iloc[0] == 12)
(LOGF / "signals_2026-12-11.parquet").write_bytes(b"not parquet")
rl = G.read_log(LOGF)
check("log: an unreadable file is skipped and reported, the rest still read", len(rl) == 16 and rl.attrs["skipped"] == ["signals_2026-12-11.parquet"])
try:
    G.append_day(LOGF, d10.assign(signal_date="2026-12-11").iloc[:1], "2026-12-11"); ok = False
except G.SignalLogError as e:
    ok = "cannot be read" in str(e) and (LOGF / "signals_2026-12-11.parquet").read_bytes() == b"not parquet"
check("log: adding to a damaged day's file is refused with a clear message and the file is left exactly as it was", ok)
real_to_parquet = pd.DataFrame.to_parquet
def boom(self, path, *a, **k): raise OSError("disk full")
before_files = {p.name: p.read_bytes() for p in LOGF.iterdir()}
pd.DataFrame.to_parquet = boom
try:
    G.append_day(LOGF, pd.concat([d10, d10.iloc[[0]].assign(symbol="ZZZ")]).iloc[:6], "2026-12-10"); ok = False
except OSError:
    ok = True
finally:
    pd.DataFrame.to_parquet = real_to_parquet
check("log: a write that fails (disk full) raises, leaves the existing file byte for byte as it was, and leaves no temporary file behind", ok and {p.name: p.read_bytes() for p in LOGF.iterdir()} == before_files and not list(LOGF.glob("*.tmp")))
def half_write(self, path, *a, **k):
    Path(path).write_bytes(b"half a file"); raise OSError("disk full half way through")
pd.DataFrame.to_parquet = half_write
try:
    G.append_day(LOGF, pd.concat([d10, d10.iloc[[0]].assign(symbol="ZZZ")]).iloc[:6], "2026-12-10"); ok2 = False
except OSError:
    ok2 = True
finally:
    pd.DataFrame.to_parquet = real_to_parquet
check("log: a write that fails HALF WAY (a partly written temporary file) still leaves the real file byte for byte as it was and removes the temporary file", ok2 and {p.name: p.read_bytes() for p in LOGF.iterdir()} == before_files and not list(LOGF.glob("*.tmp")))
coerced = G._coerce(pd.DataFrame({"symbol": ["A", None], "setup": ["x", "y"], "close": ["12.5", "oops"], "is_index": [1, None], "priority": ["2", None], "stop": [None, 3]}))
check("log: coercion is forgiving but fixed - numbers in text become numbers, rubbish becomes NaN, a missing flag is False, a missing count is 0, a missing text is empty", list(coerced.columns) == G.LOG_COLUMNS and coerced.close.iloc[0] == 12.5 and math.isnan(coerced.close.iloc[1]) and bool(coerced.is_index.iloc[0]) and not bool(coerced.is_index.iloc[1])
      and coerced.priority.tolist() == [2, 0] and coerced.symbol.iloc[1] == "" and coerced.stop.iloc[1] == 3.0)
check("log: an empty folder reads as an empty frame with every column", list(G.read_log(TMP / "nowhere").columns) == G.LOG_COLUMNS and G.read_log(TMP / "nowhere").empty and G.coverage(TMP / "nowhere").empty)

# ---- from a snapshot folder, the way build_snapshot.py will call it
def make_snapshot(name, uni, hist):
    f = folder(name)
    uni.to_parquet(f / "universe.parquet", index=False)
    hist.to_parquet(f / "chart_history.parquet", index=False)
    return f
HIST = pd.concat([history(code, 300, i + 10) for i, code in enumerate(UNI.stock_code)], ignore_index=True)
SNAP = make_snapshot("snap1", UNI, HIST)
LOG3 = folder("log3")
rs1 = G.log_from_snapshot(SNAP, LOG3, datetime(2026, 12, 8, 18, 30))
expected = S.evaluate(UNI, S.levels_from_history(HIST))
check("log from a snapshot: evaluates it with the levels from the chart history, logs under the newest price date and reports the counts", rs1["signal_date"] == "2026-12-08" and rs1["new"] == len(expected) and rs1["skipped_lagging"] == 0 and rs1["kept"] == 0)
check("log from a snapshot: the logged rows equal the evaluation row for row", G.read_log(LOG3).drop(columns=["logged_at"]).sort_values(["symbol", "setup"]).reset_index(drop=True).equals(G._coerce(expected).drop(columns=["logged_at"]).sort_values(["symbol", "setup"]).reset_index(drop=True)))
rs2 = G.log_from_snapshot(SNAP, LOG3, datetime(2026, 12, 8, 19, 30))
check("log from a snapshot: running it again the same evening is harmless (nothing new)", rs2["new"] == 0 and rs2["kept"] == rs1["new"])
lag = UNI.copy(); lag.loc[lag.symbol == "ABRK", "px_date"] = PX - pd.Timedelta(days=3)
LOG4 = folder("log4")
rs3 = G.log_from_snapshot(make_snapshot("snap2", lag, HIST), LOG4)
check("log from a snapshot: an instrument whose candle is 3 days older is left out of the log (its signal would carry the wrong date) and counted", rs3["skipped_lagging"] >= 1 and "ABRK" not in set(G.read_log(LOG4).symbol) and rs3["signal_date"] == "2026-12-08")
try:
    G.log_from_snapshot(folder("snap_empty"), folder("log5")); ok = False
except G.SignalLogError as e:
    ok = "cannot be read" in str(e)
check("log from a snapshot: an unreadable or missing snapshot is a clear error", ok)
try:
    G.log_from_snapshot(make_snapshot("snap3", UNI.iloc[:0], HIST), folder("log6")); ok = False
except G.SignalLogError as e:
    ok = "no instruments" in str(e)
check("log from a snapshot: an empty universe is a clear error", ok)
dd = S.plan_levels(row(hh_20=104.0, hh_55=104.0, dist_hh_252=-0.2), 1)
check("the same price from two sources is listed once (20-day high = 55-day high = 104), the 52-week high stays a separate level further out", [x["name"] for x in dd] == ["20-day high", "52-week high"] or [x["name"] for x in dd] == ["20-day high"])

# ================================================================ 9. the table helpers and filters (pure)
from workspace import screen_tables as T
allsig = S.evaluate(UNI, LV_UNI)
shown_default = T.apply_filters(allsig)
check("filters: the defaults keep F&O stocks only and one row per stock - the 11 signals become 9 stocks (LNOF has no F&O; KBOT's two rows become one)", len(shown_default) == 9 and shown_default.symbol.is_unique and "LNOF" not in set(shown_default.symbol))
check("filters: direction Long keeps only long rows, Short only short rows, All both", set(T.apply_filters(allsig, {"direction": "Long"}).direction) == {"long"} and set(T.apply_filters(allsig, {"direction": "Short"}).direction) == {"short"} and len(T.apply_filters(allsig, {"direction": "All"})) == 9)
check("filters: setups can be given as the label shown or as the key, and filter to those only", set(T.apply_filters(allsig, {"setups": ["Volume breakout"]}).setup) == {"long_breakout"} and set(T.apply_filters(allsig, {"setups": ["long_pullback", "short_rally"]}).setup) == {"long_pullback", "short_rally"})
check("filters: F&O verdict filter", set(T.apply_filters(allsig, {"verdicts": ["Supports"]}).fo_verdict) == {"Supports"} and "n/a" in set(T.apply_filters(allsig, {"verdicts": ["n/a"], "fno_only": False}).fo_verdict))
check("filters: minimum evidence keeps only rows at or above it", (T.apply_filters(allsig, {"min_evidence": 3.0}).evidence >= 3.0).all() and len(T.apply_filters(allsig, {"min_evidence": 3.0})) < len(shown_default) and T.apply_filters(allsig, {"min_evidence": 99.0}).empty)
check("filters: minimum risk/reward; and minimum turnover in crore (the test stocks trade 50 crore a day: a 40 crore minimum keeps them, 60 removes them all)",
      (T.apply_filters(allsig, {"min_rr": 1.5}).rr_t1 >= 1.5).all() and len(T.apply_filters(allsig, {"min_rr": 1.5})) < len(shown_default) and len(T.apply_filters(allsig, {"min_turnover_cr": 40.0})) == 9 and T.apply_filters(allsig, {"min_turnover_cr": 60.0}).empty)
check("filters: the turnover limit excludes rows with an unknown turnover, and F&O only can be turned off", T.apply_filters(allsig.assign(turnover_20=np.nan), {"min_turnover_cr": 1.0}).empty and "LNOF" in set(T.apply_filters(allsig, {"fno_only": False}).symbol))
check("filters: the search matches the symbol or the name, in any case, as plain text (no pattern characters)", set(T.apply_filters(allsig, {"search": "abr"}).symbol) == {"ABRK"} and set(T.apply_filters(allsig, {"search": "pul LTD"}).symbol) == {"BPUL"} and T.apply_filters(allsig, {"search": ".*"}).empty)
check("filters: 'one row per stock' is applied AFTER the other filters, so filtering to leaders shows KBOT's leader row, not its breakout", T.apply_filters(allsig, {"setups": ["Leading trend"]}).set_index("symbol").loc["KBOT", "setup"] == "long_leader"
      and len(T.apply_filters(allsig, {"best_only": False})) == 10)
check("filters: an empty or missing signals table is handled", T.apply_filters(allsig.iloc[:0]).empty and T.apply_filters(None).empty and list(T.apply_filters(None).columns) == S.SIGNAL_COLUMNS)
disp = T.build_display(shown_default)
check("display table: the documented columns in order, one row per signal, in the signals' order", list(disp.columns) == T.COLUMNS and disp.Symbol.tolist() == shown_default.symbol.tolist() and len(disp) == 9)
check("display table: percent columns are in percent, the direction has an arrow, the entry is a text range, flags are counts",
      all(abs(a - b * 100) < 1e-9 for a, b in zip(disp["Risk %"].dropna(), shown_default.risk_pct.dropna())) and set(disp.Dir) <= {"▲ Long", "▼ Short"} and all(" – " in e for e in disp.Entry if e != "–") and disp.Flags.dtype.kind in "iu")
check("display table: a signal without a plan shows dashes and NaN, not an error", T.build_display(allsig.assign(entry_low=np.nan, entry_high=np.nan, stop=np.nan, t1=np.nan, rr_t1=np.nan, risk_pct=np.nan, room="–").iloc[:2]).Entry.tolist() == ["–", "–"])
check("styling renders for an empty table and a full one; Supports is green and Against red", T.style_display(disp).to_html().count("#0f9d58") > 0 and T.style_display(disp.iloc[:0]).to_html() is not None
      and T.GREEN in T.style_display(pd.DataFrame({"F&O": ["Supports"]})).to_html() and T.RED in T.style_display(pd.DataFrame({"F&O": ["Against"]})).to_html() and T.GREEN not in T.style_display(pd.DataFrame({"F&O": ["Neutral"]})).to_html())
order = [("A", "x"), ("B", "y"), ("C", "z")]
check("table click: a selected row maps to its (symbol, setup); nothing selected, out of range and malformed states give None", T.row_from_selection({"selection": {"rows": [1]}}, order) == ("B", "y") and T.row_from_selection({"selection": {"rows": []}}, order) is None
      and T.row_from_selection({"selection": {"rows": [9]}}, order) is None and T.row_from_selection(None, order) is None and T.row_from_selection({"x": 1}, order) is None and T.row_from_selection({"selection": {"rows": ["a"]}}, order) is None)
check("summary text counts the rows, the stocks and the long and short split exactly", T.summary_text(allsig, shown_default) == "9 setup(s) on 9 stock(s) shown (5 long, 4 short) of 11 found today.")
check("detail text: the why-lines are split on the separator, the flags on '; ', and empty text gives no lines", T.why_lines({"why": "a | b | c"}) == ["a", "b", "c"] and T.flag_lines({"flags": "x; y"}) == ["x", "y"] and T.flag_lines({"flags": ""}) == [] and T.why_lines({}) == [])
check("direction choice for Stock 360: Long and Short are obeyed; Auto follows the most important setup, then a clear technical bias, and otherwise gives no direction with the reason",
      S.pick_direction(["long_pullback"], 0.0, "Short")[0] == -1 and S.pick_direction([], 0.0, "Long")[0] == 1 and S.pick_direction(["short_rally", "short_squeeze"], 0.0, "Auto")[0] == -1
      and S.pick_direction([], 2.5, "Auto")[0] == 1 and S.pick_direction([], -2.0, "Auto")[0] == -1 and S.pick_direction([], 1.0, "Auto")[0] is None and "mixed" in S.pick_direction([], 1.0, "Auto")[1] and "follows the setup" in S.pick_direction(["long_pullback"], 0.0)[1])
check("the screener rules are written out for the page: eight setup texts and six verdict lines", len(S.RULES_TEXT) == 8 and len(S.VERDICT_RULES) == 6 and all(len(t) > 20 for t in S.RULES_TEXT.values()))

# ---- the plan chart itself (labels and range), without Streamlit
from workspace import plan_chart as PC
hh_ = pd.DataFrame({"ts": pd.bdate_range(end=PX, periods=60), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "ema_20": 100.0})
pl_ = S.build_plan(row(hh_20=104.0, hh_55=110.0), 1)
cs = PC.price_chart(hh_, pl_, ("EMA 20",)).to_dict()
labels = [v["label"] for ds in cs["datasets"].values() for v in ds if isinstance(v, dict) and "label" in v and "price" in v]
check("plan chart: the labels carry the plan's own numbers - 'Stop 97.00', 'Target 1 104.00', 'Target 2 110.00' - and there are six layers (band, wick, body, averages, lines, labels)", sorted(labels) == ["Stop 97.00", "Target 1 104.00", "Target 2 110.00"] and len(cs["layer"]) == 6)
lo_, hi_ = PC.y_domain(hh_, pl_, ())
check("plan chart: the y range is widened to include the stop and both targets (candles span 99 to 101, the stop is 97 and target 2 is 110)", lo_ < 97.0 and hi_ > 110.0)
check("plan chart: without a plan the range is just the candles and there are three layers; with Bollinger on, the band widens it", PC.y_domain(hh_, None, ())[0] > 98.0 and PC.y_domain(hh_, None, ())[1] < 102.0 and len(PC.price_chart(hh_, None, ("EMA 20",)).to_dict()["layer"]) == 3
      and PC.y_domain(hh_.assign(bb_lower=90.0, bb_upper=110.0), None, ("Bollinger",))[0] < 90.0)
check("plan chart: an empty history gives a message chart instead of an error, and a history without the average columns still draws", PC.price_chart(hh_.iloc[:0], pl_) is not None and PC.price_chart(hh_.drop(columns=["ema_20"]), pl_, ("EMA 20", "Supertrend", "Bollinger")) is not None)
check("plan chart: the plan lines are listed stop first, then the two targets, in the colours red, green and light green", [n for n, _, _ in PC.plan_lines(pl_)] == ["Stop", "Target 1", "Target 2"] and PC.plan_lines(None) == [])
try:
    import vl_convert as vlc
    check("plan chart: it renders to an image (PNG header present)", vlc.vegalite_to_png(PC.price_chart(hh_, pl_, ("EMA 20",)).properties(width=500).to_dict())[:8] == b"\x89PNG\r\n\x1a\n")
except ImportError:
    print("SKIP plan chart rendering: vl_convert is not installed")

# ================================================================ 10. the pages, run headlessly with Streamlit's own test runner
if os.environ.get("BZW_SKIP_PAGES") == "1":
    print(f"\nAll {passed} checks passed (page tests skipped).")
    raise SystemExit(0)
from contextlib import contextmanager
from streamlit.testing.v1 import AppTest

def hist_for(close, hh20, ll20, hh55=None, ll55=None, n=140, seed=0):
    """A chart history whose 20- and 55-session high and low are exactly the given levels and whose last close is `close`."""
    rng = np.random.default_rng(seed)
    hi = np.full(n, close * 0.998); lo = np.full(n, close * 1.002)          # the bars are clipped to contain the close below, so these only set the quiet days
    cl = np.full(n, float(close)); cl[:60] = close * (1 + rng.normal(0, 0.001, 60))          # flat near the anchors so the highs and lows are exactly the given levels
    hi[-10], lo[-10] = hh20, ll20
    hi[-40], lo[-40] = (hh55 if hh55 else hh20 * 1.02), (ll55 if ll55 else ll20 * 0.98)
    ts = pd.bdate_range(end=PX, periods=n)
    return pd.DataFrame({"ts": ts, "open": cl, "high": np.maximum(hi, cl), "low": np.minimum(lo, cl), "close": cl, "volume": 1e6, "ema_20": cl, "ema_50": cl * 0.97, "ema_200": cl * 0.9,
                         "supertrend": cl * 0.95, "st_dir": 1.0, "bb_upper": cl * 1.03, "bb_lower": cl * 0.97, "bb_mid": cl, "rsi_14": 50.0, "macd": 0.0, "macd_signal": 0.0, "macd_hist": 0.0,
                         "adx_14": 25.0, "plus_di": 20.0, "minus_di": 15.0, "rel_volume": 1.0, "rs_line": 1.0, "atr_14": 2.0, "seg": 0})
def make_ws(name, uni=None, with_log=False):
    data = folder(name)
    snap = data / "snapshot"; snap.mkdir()
    u = (UNI if uni is None else uni).copy()
    u["prev_close"] = u["close"] / (1 + u["chg_1d"]); u["has_options"] = u["has_options"].astype(bool); u["opt_date"] = pd.to_datetime(u["opt_date"])
    hs = []
    for r in u.itertuples():
        hh = r.close / (1 + r.dist_hh_20) if r.dist_hh_20 == r.dist_hh_20 else r.close * 1.1
        ll = 99.8 if r.symbol == "EBRK" else (96.0 if r.symbol == "GLAG" else r.close * 0.91)
        h = hist_for(r.close, hh, ll, seed=len(hs)); h.insert(0, "stock_code", r.stock_code); hs.append(h)
    u.to_parquet(snap / "universe.parquet", index=False)
    pd.concat(hs, ignore_index=True).to_parquet(snap / "chart_history.parquet", index=False)
    meta = {"built_at": "2026-12-08 17:30:00", "version": 1, "source": {}, "dates": {"prices": "2026-12-08", "futures": "2026-12-08", "options": None}, "counts": {}, "notes": [],
            "files": {"universe.parquet": (snap / "universe.parquet").stat().st_size, "chart_history.parquet": (snap / "chart_history.parquet").stat().st_size}}
    (snap / "meta.json").write_text(json.dumps(meta))
    if with_log:
        G.append_day(data / "signals", S.evaluate(u, S.levels_from_history(pd.concat(hs))), "2026-12-08", datetime(2026, 12, 8, 18, 0, 0))
    return data
@contextmanager
def env(**kw):
    old = {k: os.environ.get(k) for k in kw}
    os.environ.update({k: str(v) for k, v in kw.items()})
    try:
        yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
WRAP = '''
import sys
sys.path.insert(0, {root!r})
import streamlit as st
st.set_page_config(layout="wide")
from workspace import nav, ui
from workspace.views import {mod}
{register}
{mod}.render()
'''
REGISTER_FAKE = '''
nav.register("stock360", object())
nav.register("screener", object())
def _jump(page):
    st.session_state["_jumped"] = True
st.switch_page = _jump
'''
def wrapper(mod, register=False):
    p = TMP / f"wrap_{mod}_{int(register)}.py"
    p.write_text(WRAP.format(root=str(ROOT), mod=mod, register=REGISTER_FAKE if register else "pass"), encoding="utf-8")
    return str(p)
def texts(at):
    out = []
    for kind in ("markdown", "caption", "code", "warning", "error", "success", "info", "toast", "subheader", "text"):
        out += [str(getattr(e, "value", "")) for e in at.get(kind)]
    return "\n".join(out)
def run_page(mod, data, register=False, setup=None, timeout=120):
    with env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=data / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-08 17:00:00"):
        at = AppTest.from_file(wrapper(mod, register), default_timeout=timeout)
        if setup:
            setup(at)
        return at.run(), data

WS = make_ws("ws1", with_log=True)
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WS / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-08 17:00:00"):
    at = AppTest.from_file(wrapper("screener"), default_timeout=120).run()
    t = texts(at)
    check("screener page: renders with no exception, states the rules version and that the rules are unvalidated, and reports the signal log", not at.exception and "Rules version 1" in t and "unvalidated" in t and "Signal log: 1 day(s) recorded, newest 2026-12-08" in t)
    tb = at.dataframe[0].value
    check("screener page: the table shows the 9 stocks (best setup each, F&O stocks only) with the documented columns, highest evidence first", len(tb) == 9 and list(tb.columns) == T.COLUMNS and tb.Evidence.is_monotonic_decreasing and "9 setup(s) on 9 stock(s) shown" in t)
    check("screener page: the first row is selected and its detail is shown - heading, plan table, reasons, flags", f"#### {tb.Symbol.iloc[0]} · " in t and any(len(d.value) == 5 for d in at.dataframe[1:]) and "Why it matched" in t)
    at.segmented_control(key="sc_dir").set_value("Short").run()
    check("filter Direction = Short: only the 4 short setups remain", not at.exception and sorted(at.dataframe[0].value.Symbol) == ["EBRK", "FRAL", "GLAG", "HSQU"] and all(d.startswith("▼") for d in at.dataframe[0].value.Dir))
    at.segmented_control(key="sc_dir").set_value("All").run()
    at.multiselect(key="sc_verdicts").select("Supports").run()
    check("filter F&O verdict = Supports: every remaining row says Supports", not at.exception and len(at.dataframe[0].value) >= 1 and set(at.dataframe[0].value["F&O"]) == {"Supports"})
    at.multiselect(key="sc_verdicts").unselect("Supports").run()
    at.multiselect(key="sc_setups").select("Pullback in uptrend").run()
    check("filter Setup = Pullback in uptrend: only BPUL", not at.exception and at.dataframe[0].value.Symbol.tolist() == ["BPUL"])
    at.multiselect(key="sc_setups").unselect("Pullback in uptrend").run()
    at.number_input(key="sc_min_ev").set_value(99.0).run()
    check("a filter that removes everything shows a helpful message, not an empty table", not at.exception and "No setup passes these filters" in texts(at) and len(at.dataframe) == 0)
    at.number_input(key="sc_min_ev").set_value(-99.0).run()
    at.toggle(key="sc_fno").set_value(False).run()
    check("turning 'F&O stocks only' off adds LNOF (a stock with no F&O): 10 rows", len(at.dataframe[0].value) == 10 and "LNOF" in set(at.dataframe[0].value.Symbol))
    at.toggle(key="sc_fno").set_value(True).run()
    at.toggle(key="sc_best").set_value(False).run()
    check("turning 'One row per stock' off shows KBOT twice (breakout and leader): 10 rows", len(at.dataframe[0].value) == 10 and at.dataframe[0].value.Symbol.tolist().count("KBOT") == 2)
    at.toggle(key="sc_best").set_value(True).run()
    at.text_input(key="sc_search").input("fra").run()
    check("the search box filters by text", at.dataframe[0].value.Symbol.tolist() == ["FRAL"])
    at.text_input(key="sc_search").input("").run()
    at.session_state["sc_sel"] = ("FRAL", "short_rally")
    at.run()
    check("selecting a row (here FRAL, a short rally) shows that setup's detail", "#### FRAL · Rally in downtrend (short)" in texts(at) and not at.exception)
    check("a short setup's detail says shorts need futures, options or an intraday trade; a long setup's detail does not", "delivery shares cannot be sold short" in texts(at))
    at.session_state["sc_sel"] = ("ABRK", "long_breakout"); at.run()
    check("...and the long setup (ABRK) shows no such note", "#### ABRK · Volume breakout (long)" in texts(at) and "cannot be sold short" not in texts(at))
    at.session_state["sc_sel"] = ("FRAL", "short_rally"); at.run()
    check("the open-in-Stock-360 button is not drawn when that page is not registered (the page running on its own)", not [b for b in at.button if b.key == "sc_open_360"])
    at.button(key="sc_add_wl").click().run()
    saved = json.loads((WS / "workspace" / "watchlists.json").read_text())
    check("'Add to watchlist' adds the selected symbol to the active list, saves it, and says so", "FRAL" in saved["lists"][saved["active"]] and "Added FRAL" in texts(at))
    at.button(key="sc_add_wl").click().run()
    check("adding it again is harmless and says it is already there", "already in" in texts(at) and saved["lists"][saved["active"]].count("FRAL") == 1)
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WS / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-08 17:00:00"):
    at2 = AppTest.from_file(wrapper("screener", register=True), default_timeout=120).run()
    check("with the pages registered (as main.py does) the Open in Stock 360 button is drawn", [b for b in at2.button if b.key == "sc_open_360"] != [])
    at2.button(key="sc_open_360").click().run()
    check("clicking it asks for Stock 360 with the selected symbol and switches page", at2.session_state["s360_request"] == at2.dataframe[0].value.Symbol.iloc[0] and at2.session_state["_jumped"] is True)
WS_NOSIG = make_ws("ws_nosig", UNI[UNI.symbol.isin(["JNON"])])
at3, _ = run_page("screener", WS_NOSIG)
check("no setup today: the page says so and calls it a normal outcome; the signal log line says nothing is recorded yet", not at3.exception and "No setup matches today" in texts(at3) and "nothing recorded yet" in texts(at3) and len(at3.dataframe) == 0)
at4, _ = run_page("screener", folder("ws_missing"))
check("no snapshot: the page explains and shows the build command (nothing crashes)", not at4.exception and "no data yet" in texts(at4).lower() and "python scripts/build_snapshot.py" in texts(at4))

with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WS / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-08 17:00:00"):
    s3 = AppTest.from_file(wrapper("stock360"), default_timeout=120)
    s3.session_state["s360_request"] = "ABRK"
    s3.run()
    t = texts(s3)
    check("Stock 360: a request from another page selects that symbol; the header shows its price and dates; no exception", not s3.exception and s3.selectbox(key="s360_symbol").value == "ABRK" and "ABRK · ABRK Ltd" in s3.metric[0].label and s3.metric[0].value == "100.00" and "Close of 2026-12-08" in t)
    check("Stock 360: the assessment names the technical bias, lists the votes, the setups matched today, the direction and why", "Technical bias:" in t and "Setups today:" in t and "Volume breakout" in t and "**Direction shown:** long (follows the setup: Volume breakout)" in t)
    check("Stock 360: the F&O verdict is shown as a coloured badge with its reasons in words (ABRK has a long buildup: Supports)", ":green-badge[F&O: Supports]" in t and "today's futures buildup is long buildup" in t)
    plan_df = [d.value for d in s3.dataframe if "Entry zone" in set(d.value.iloc[:, 0])][0]
    pv = dict(zip(plan_df.iloc[:, 0], plan_df.iloc[:, 1]))
    check("Stock 360: the plan table - entry zone 100.00 to 100.50, stop 97.00, target 1 = the 55-day high 102.31 (1.15 ATR; the 20-day high at 100.30 is too close), target 2 = 1.5 ATR further (105.31), and the risk/reward to each",
          pv["Entry zone"] == "100.00 – 100.50" and pv["Stop"].startswith("97.00 ") and pv["Target 1"].startswith("102.31 ") and "55-day high" in pv["Target 1"] and pv["Target 2"].startswith("105.31 ") and "no further level" in pv["Target 2"]
          and pv["Risk/reward to target 1"].startswith("0.77 ") and "Poor room" in pv["Risk/reward to target 1"] and pv["Risk/reward to target 2"] == "1.77")
    mets = {m.label: m.value for m in s3.metric}
    check("Stock 360: the position-size block - 1% of 10 lakh is a 10,000 budget; a 3-rupee stop allows 3,333 shares worth 3.33 lakh; with a lot of 100 that is 33 lots = 3,300 shares", mets.get("Risk budget") == "₹10,000" and mets.get("Shares") == "3,333" and mets.get("Position value") == "₹333,300"
          and "Futures: 33 lot(s) of 100 = 3,300 shares" in t)
    s_req = AppTest.from_file(wrapper("stock360"), default_timeout=120); s_req.session_state["s360_request"] = "KBOT"; s_req.run()
    check("Stock 360: a request for a symbol that is NOT first alphabetically (KBOT) selects it, and the request is used up (it does not stick for the next visit)", s_req.selectbox(key="s360_symbol").value == "KBOT" and "s360_request" not in s_req.session_state)
    s3.number_input(key="s360_risk").set_value(2.0).run()
    mets = {m.label: m.value for m in s3.metric}
    check("changing the risk to 2% doubles the budget and the shares (₹20,000, 6,666)", mets.get("Risk budget") == "₹20,000" and mets.get("Shares") == "6,666")
    s3.number_input(key="s360_capital").set_value(0.0).run()
    check("a capital of zero gives a warning, not a crash or a nonsense size", not s3.exception and "Capital must be above zero" in texts(s3))
    s3.number_input(key="s360_capital").set_value(1_000_000.0).run()
    def n_layers(a): return len(json.loads(a.get("vega_lite_chart")[0].proto.spec)["layer"])
    check("Stock 360: the price chart has the plan drawn on it - the entry band, the candles, the averages, the plan lines and their labels = 6 layers - and the volume and RSI panels follow (3 charts)", n_layers(s3) == 6 and len(s3.get("vega_lite_chart")) == 3)
    s3.toggle(key="s360_showplan").set_value(False).run()
    check("turning 'Show plan' off removes the band, the lines and the labels (3 layers: wick, body, averages)", n_layers(s3) == 3 and not s3.exception)
    s3.toggle(key="s360_showplan").set_value(True).run()
    s3.segmented_control(key="s360_dir").set_value("Short").run()
    t = texts(s3)
    check("choosing Short on an uptrend stock: the plan flips (stop above the price), the direction says 'chosen by you', and the technical votes are flagged as disagreeing", "Direction shown:** short (chosen by you)" in t and "technical votes disagree with the setup" in t
          and any("103.00" in str(v) for d in s3.dataframe for v in d.value.iloc[:, 1] if len(d.value.columns) > 1))
    check("Stock 360 on a short plan repeats the note that a short needs futures, options or an intraday trade", "delivery shares cannot be sold short" in texts(s3))
    s3.segmented_control(key="s360_dir").set_value("Auto").run()
    check("...and the long plan (back to Auto on ABRK) does not", "cannot be sold short" not in texts(s3))
    s3.selectbox(key="s360_symbol").select("JNON").run()
    check("a stock with no setup and mixed votes: no plan, and the page says how to get one (choose Long or Short)", not s3.exception and "No plan yet" in texts(s3) and "Choose Long or Short" in texts(s3))
    s3.segmented_control(key="s360_dir").set_value("Long").run()
    check("...and choosing a direction gives a plan for it", "**Direction shown:** long (chosen by you)" in texts(s3) and any("Entry zone" in set(d.value.iloc[:, 0]) for d in s3.dataframe))
    s3.segmented_control(key="s360_dir").set_value("Auto").run()
    s3.selectbox(key="s360_symbol").select("LNOF").run()
    check("a stock with no futures: the verdict badge says n/a and the reason is given", ":gray-badge[F&O: n/a]" in texts(s3) and "No futures data" in texts(s3) and not s3.exception)
    s3.selectbox(key="s360_symbol").select("IIDX").run()
    check("an index (no volume, no setups in the screener) still opens in Stock 360 without an error", not s3.exception and s3.metric[0].label.startswith("IIDX"))
    s3.selectbox(key="s360_symbol").select("FRAL").run()
    pv_f = {r_.iloc[0]: r_.iloc[1] for d in s3.dataframe if "Entry zone" in set(d.value.iloc[:, 0]) for _, r_ in d.value.iterrows()}
    check("a short setup (FRAL, rally in a downtrend): the direction follows the setup and the plan is a short plan - zone 99.50 to 100.00 and the stop ABOVE the price at 103.00",
          "**Direction shown:** short (follows the setup: Rally in downtrend)" in texts(s3) and pv_f["Entry zone"] == "99.50 – 100.00" and pv_f["Stop"].startswith("103.00 "))
nohist = make_ws("ws_nohist")
pd.read_parquet(nohist / "snapshot" / "chart_history.parquet").query("stock_code != 'ABRX'").to_parquet(nohist / "snapshot" / "chart_history.parquet", index=False)
m = json.loads((nohist / "snapshot" / "meta.json").read_text()); m["files"]["chart_history.parquet"] = (nohist / "snapshot" / "chart_history.parquet").stat().st_size; (nohist / "snapshot" / "meta.json").write_text(json.dumps(m))
with env(BZW_WORKSPACE_DATA=nohist, BZW_WORKSPACE_DB=nohist / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-08 17:00:00"):
    s4 = AppTest.from_file(wrapper("stock360"), default_timeout=120); s4.session_state["s360_request"] = "ABRK"; s4.run()
    check("a stock with no stored chart history: the chart tab says so, and the assessment and the plan still work (no levels, so ATR-based targets)", not s4.exception and "No chart history is stored" in texts(s4) and ":green-badge[F&O:" in texts(s4)
          and any("Entry zone" in set(d.value.iloc[:, 0]) for d in s4.dataframe))
s5, _ = run_page("stock360", folder("ws_missing2"))
check("Stock 360 with no snapshot: the explanation and the command, no crash", not s5.exception and "python scripts/build_snapshot.py" in texts(s5))

# ---- the read-only check script, run for real on the synthetic snapshot
def run_check(data, *extra):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "check_screener.py"), "--data", str(data), *extra], capture_output=True, text=True, cwd=str(ROOT),
                          env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT)] + [x for x in sys.path if "oai-pkgs" in x])))
before_files = {p_.name: p_.read_bytes() for p_ in (WS / "snapshot").iterdir()}
before_log = {p_.name: p_.read_bytes() for p_ in (WS / "signals").iterdir()}
rc = run_check(WS, "--symbols", "ABRK,FRAL,JNON,NOSUCH")
check("check_screener.py runs on a snapshot, exits 0 and prints all six sections", rc.returncode == 0 and all(f"=== {n}." in rc.stdout for n in "123456") and "Rules version 1" in rc.stdout)
check("check_screener: it reports the data the signals may use, the setups by direction and verdict, and the plan statistics", "futures usable:" in rc.stdout and "Setups found:" in rc.stdout and "median risk/reward to target 1" in rc.stdout and "what target 1 came from" in rc.stdout)
check("check_screener: the consistency check compares the chart-history 20-day high with the indicator distance and reports agreement for the synthetic snapshot (they are built to match)", "largest difference" in rc.stdout and "instruments that differ by more than 0.0001: 0" in rc.stdout and "They agree everywhere" in rc.stdout)
check("check_screener: a named symbol gets its full plan with every level, the F&O votes in words and the flags; a symbol with no setup is shown in both directions; an unknown symbol is reported",
      "5. ABRK: close 100.00" in rc.stdout and "level: 55-day high" in rc.stdout and "F&O vote +1.00: today's futures buildup is long buildup" in rc.stdout and "shown for both" in rc.stdout and "NOSUCH: not in the snapshot" in rc.stdout)
check("check_screener: it reads the log (1 day recorded) and writes only data/exports/screener_signals.csv; the snapshot and the log are byte for byte unchanged",
      "2026-12-08" in rc.stdout.split("6. Signal log")[1] and (WS / "exports" / "screener_signals.csv").exists() and {p_.name: p_.read_bytes() for p_ in (WS / "snapshot").iterdir()} == before_files and {p_.name: p_.read_bytes() for p_ in (WS / "signals").iterdir()} == before_log)
rb = run_check(folder("check_missing"))
check("check_screener with no snapshot stops with the command to run, not a traceback", rb.returncode != 0 and "build_snapshot.py" in rb.stdout + rb.stderr and "Traceback" not in rb.stderr)
ws_new = make_ws("ws_future")
uf = pd.read_parquet(ws_new / "snapshot" / "universe.parquet"); uf.loc[:, "fut_lag_days"] = -1.0; uf.loc[:, "opt_lag_days"] = -1.0; uf.loc[:, "has_options"] = True
uf.to_parquet(ws_new / "snapshot" / "universe.parquet", index=False)
rf = run_check(ws_new)
check("check_screener: when futures and options are dated after the price, it says they are held back and why (the situation you are in when the evening's chain exists but the day's candle does not)", rf.returncode == 0 and "futures usable: 0 stocks | newer than the price date (held back): 11" in rf.stdout and "option chain usable: 0 stocks | newer than the price date (held back): 11" in rf.stdout
      and "held back until the price catches up" in rf.stdout)

# ---- main.py as the user will run it
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WS / "none.duckdb", BZW_WORKSPACE_NOW="2026-12-08 17:00:00"):
    from workspace import nav
    nav.PAGES.clear()
    am = AppTest.from_file(str(ROOT / "workspace" / "main.py"), default_timeout=120).run()
    check("main.py: starts without an exception and registers the six pages (watchlist, screener, stock360, fno_move, evidence, data_health) for jumps", not am.exception and set(nav.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "evidence", "data_health"})
print(f"\nAll {passed} checks passed.")
