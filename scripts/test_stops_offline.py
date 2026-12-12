"""Offline test of core/stops.py (IV-based stop distances). No network, no Breeze, no database, no secrets.

Every figure is worked out BY HAND (the arithmetic is in each check's text) or against an INDEPENDENT formula (the normal distribution is rebuilt here from math.erf, separately from the module under test, and
the textbook value N(1.96) = 0.9750021 is checked as well). Edge cases get their own checks: a stop exactly on a threshold, a short, a stop that would fall below zero, every kind of invalid input."""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import stops as S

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
def close(a, b, tol=1e-9): return a is not None and b is not None and not (isinstance(a, float) and math.isnan(a)) and abs(a - b) <= tol
def nan(x): return isinstance(x, float) and math.isnan(x)
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001 - a broken module must FAIL a named check, not crash the test
        return default
def N(x): return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))             # the normal distribution, rebuilt independently of the module
def touch(m): return 1.0 - math.erf(m / math.sqrt(2.0))                  # 2 x (1 - N(m)) written another way

# ================================================================ 1. the expected move
check("THE EXPECTED MOVE, by hand: 100 at 20% over 5 days is 100 x 0.20 x sqrt(5 / 365) = 20 x 0.1170411 = 2.34082; over 365 days it is exactly entry x IV (100 x 0.2 = 20); over 1 day 25,800 at 15% is 3,870 x sqrt(1/365) = 3,870 x 0.0523424 = 202.565 (202.6 to one decimal); the move grows with the square root of time (4 times the days: twice the move)",
      lambda: close(S.expected_move(100, 0.20, 5), 20 * math.sqrt(5 / 365), 1e-12) and round(S.expected_move(100, 0.20, 5), 5) == 2.34082 and close(S.expected_move(100, 0.20, 365), 20.0, 1e-12) and round(S.expected_move(25800, 0.15, 1), 1) == 202.6 and close(S.expected_move(25800, 0.15, 1), 3870 / math.sqrt(365), 1e-9) and close(S.expected_move(100, 0.20, 20), 2 * S.expected_move(100, 0.20, 5), 1e-12))
check("NO EXPECTED MOVE WITHOUT ALL THREE INPUTS: a zero, negative, missing, NaN, infinite or text entry, volatility or number of days gives NaN - never an error and never a number", lambda: all(nan(S.expected_move(*a)) for a in ((0, 0.2, 5), (-1, 0.2, 5), (100, 0, 5), (100, -0.2, 5), (100, 0.2, 0), (100, 0.2, -3), (None, 0.2, 5), (100, None, 5), (100, 0.2, None), (float("nan"), 0.2, 5), (100, float("inf"), 5), ("x", 0.2, 5), (100, 0.2, "five"))))

# ================================================================ 2. the touch probability
check("THE TOUCH PROBABILITY IS 2 x (1 - N(m)), against an independent normal distribution at 0.5, 0.75, 1, 1.5 and 2 expected moves: 61.7%, 45.3%, 31.7%, 13.4% and 4.6%; the textbook N(1.96) = 0.9750021 gives 4.9996%", lambda: all(close(S.touch_probability(m), touch(m), 1e-12) for m in (0.1, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0)) and [round(S.touch_probability(m), 3) for m in (0.5, 0.75, 1.0, 1.5, 2.0)] == [0.617, 0.453, 0.317, 0.134, 0.046]
      and close(S.touch_probability(1.96), 2 * (1 - 0.9750021048517795), 1e-9))
check("AT ZERO DISTANCE IT IS CERTAIN (1.0), IT FALLS AS THE LEVEL MOVES AWAY (strictly decreasing), AND A NEGATIVE, MISSING OR TEXT DISTANCE GIVES NaN", lambda: S.touch_probability(0) == 1.0 and all(S.touch_probability(a) > S.touch_probability(b) for a, b in ((0.0, 0.1), (0.1, 0.5), (0.5, 1.0), (1.0, 2.0))) and all(nan(S.touch_probability(x)) for x in (-0.1, None, "x", float("nan"))))

# ================================================================ 3. the table of stops
LV = safely(lambda: S.stop_levels(100, 1, 0.20, 5), [])
em = 20 * math.sqrt(5 / 365)
check("THE TABLE FOR A LONG, by hand (entry 100, IV 20%, 5 days, one move = 2.34082): four rows for 0.5, 0.75, 1.0 and 1.5 moves; the 0.75 stop is 100 - 0.75 x 2.34082 = 98.24438, its risk 1.75562 points = 1.75562% of the entry, its target at 1.5 times the risk is 100 + 1.5 x 1.75562 = 102.63343 (a reward of 2.63342 points), its touch probability 45.3%",
      lambda: [r["k"] for r in LV] == [0.5, 0.75, 1.0, 1.5] and close(LV[1]["stop"], 100 - 0.75 * em, 1e-9) and round(LV[1]["stop"], 5) == 98.24438 and close(LV[1]["risk_pts"], 0.75 * em, 1e-9) and close(LV[1]["risk_pct"], 0.75 * em, 1e-9) and close(LV[1]["target"], 100 + 1.5 * 0.75 * em, 1e-9)
      and round(LV[1]["target"], 5) == 102.63343 and close(LV[1]["reward_pts"], 1.5 * 0.75 * em, 1e-9) and close(LV[1]["touch_prob"], touch(0.75), 1e-12))
LS = safely(lambda: S.stop_levels(100, -1, 0.20, 5), [])
check("A SHORT IS THE MIRROR: the 0.75 stop is ABOVE the entry (101.75562) and the target below it (97.36657); the risk and the touch probability are the same as the long's", lambda: close(LS[1]["stop"], 100 + 0.75 * em, 1e-9) and close(LS[1]["target"], 100 - 1.5 * 0.75 * em, 1e-9) and close(LS[1]["risk_pts"], LV[1]["risk_pts"], 1e-12) and close(LS[1]["touch_prob"], LV[1]["touch_prob"], 1e-12) and round(LS[1]["target"], 5) == 97.36657)
check("EVERY ROW SCALES WITH ITS MULTIPLE: the risk of the 1.5 row is three times that of the 0.5 row; a different reward:risk (2.0) moves only the targets (the 0.75 target becomes 100 + 2 x 1.75562 = 103.51124); custom multiples (0.25 and 2.0) give exactly those two rows; a multiple of 0 or below is skipped", lambda: close(LV[3]["risk_pts"], 3 * LV[0]["risk_pts"], 1e-12) and close(S.stop_levels(100, 1, 0.20, 5, reward_risk=2.0)[1]["target"], 100 + 2.0 * 0.75 * em, 1e-9) and close(S.stop_levels(100, 1, 0.20, 5, reward_risk=2.0)[1]["stop"], LV[1]["stop"], 1e-12)
      and [r["k"] for r in S.stop_levels(100, 1, 0.20, 5, ks=(0.25, 2.0))] == [0.25, 2.0] and [r["k"] for r in S.stop_levels(100, 1, 0.20, 5, ks=(0, -1, 1.0))] == [1.0])
check("A LONG STOP THAT WOULD FALL TO OR BELOW ZERO IS NaN (never a negative price): at 600% volatility over a year, 100 - 1.5 x 600 is far below zero; the other fields of the row are still given", lambda: (lambda rows: nan(rows[3]["stop"]) and close(rows[3]["risk_pts"], 900.0, 1e-9) and rows[3]["target"] > 100)(S.stop_levels(100, 1, 6.0, 365)))
check("NO TABLE FOR AN INVALID SETUP: a direction other than +1/-1, no volatility, zero days, a non-positive reward:risk and a missing entry each give an empty list", lambda: all(S.stop_levels(*a) == [] for a in ((100, 0, 0.2, 5), (100, None, 0.2, 5), (100, 1, 0, 5), (100, 1, 0.2, 0), (100, 1, None, 5), (None, 1, 0.2, 5))) and S.stop_levels(100, 1, 0.2, 5, reward_risk=0) == [])

# ================================================================ 4. judging your own stop
J = safely(lambda: S.judge_stop(100, 98, 104, 1, 0.20, 5), {"status": "(crashed)"})
check("YOUR STOP, by hand (long from 100, stop 98, target 1 at 104, IV 20%, 5 days): the stop is 2 points = 2 / 2.34082 = 0.8544 expected moves and target 1 is 4 points = 1.7088 moves; the reward:risk is 1:2; verdict 'ok' (between 0.5 and 1.5); the numbers are the module's own expected move",
      lambda: J["status"] == "ok" and close(J["expected_move"], em, 1e-9) and close(J["stop_pts"], 2.0) and close(J["stop_moves"], 2 / em, 1e-9) and round(J["stop_moves"], 4) == 0.8544 and close(J["t1_pts"], 4.0) and close(J["t1_moves"], 4 / em, 1e-9) and close(J["reward_risk"], 2.0))
check("...THE PROBABILITIES: the stop is touched with probability 2 x (1 - N(0.8544)) = 39.3% (independent formula); target 1 with 2 x (1 - N(1.7088)) = 8.75%; and the chance of reaching the target BEFORE the stop, with no time limit, is 2 / (2 + 4) = 1/3 - the break-even hit rate for a 1:2 trade",
      lambda: close(J["touch_stop"], touch(2 / em), 1e-12) and round(J["touch_stop"], 3) == 0.393 and close(J["touch_t1"], touch(4 / em), 1e-12) and round(J["touch_t1"], 2) == 0.09 and close(J["target_first"], 1 / 3, 1e-12))
check("A SHORT GIVES THE SAME ANSWER FROM THE OTHER SIDE (entry 100, stop 102, target 1 at 96): the same distances in moves, probabilities and verdict", lambda: (lambda js: js["status"] == "ok" and close(js["stop_moves"], J["stop_moves"], 1e-12) and close(js["touch_stop"], J["touch_stop"], 1e-12) and close(js["target_first"], J["target_first"], 1e-12))(S.judge_stop(100, 102, 96, -1, 0.20, 5)))
# thresholds on an easy grid: 365 days at 20% makes one move exactly 20 points on a price of 100
def status(stop_pts, **kw): return S.judge_stop(100, 100 - stop_pts, 140, 1, 0.20, 365)["status"]
check("THE THRESHOLDS ARE EXACT, on a grid where one expected move is exactly 20 points (entry 100, IV 20%, 365 days): a stop 9.999 away (0.49995 moves) is 'tight'; exactly 10 (0.5) is 'ok' (the limit itself is not tight); exactly 30 (1.5) is 'ok'; 30.001 is 'wide'; 20 (1.0) is 'ok'", lambda: status(9.999) == "tight" and status(10) == "ok" and status(20) == "ok" and status(30) == "ok" and status(30.001) == "wide")
JT, JW = S.judge_stop(100, 99.5, 104, 1, 0.20, 5), S.judge_stop(100, 96, 104, 1, 0.20, 5)
check("THE WORDS SAY WHY: a tight stop (0.5 away = 0.21 moves) says it is 'under 0.5: ordinary day-to-day noise is likely to hit it'; a wide one (4 away = 1.71 moves) says it is 'over 1.5: when it is hit the loss is large'; an ok one says neither; every text gives the expected move, the IV and the reward:risk",
      lambda: JT["status"] == "tight" and "under 0.5: ordinary day-to-day noise is likely to hit it" in JT["text"] and JW["status"] == "wide" and "over 1.5: when it is hit the loss is large" in JW["text"] and "under 0.5" not in J["text"] and "over 1.5" not in J["text"]
      and "One expected move over 5 days is 2.3 (IV 20.0%)" in J["text"] and "the reward:risk is 1:2.00" in J["text"] and "0.85 expected moves" in J["text"] and "about 39%" in J["text"])
jb = lambda *args: safely(lambda: S.judge_stop(*args), {"status": "(crashed)", "reason": ""})
bad_cases = {"direction": jb(100, 98, 104, 0, 0.2, 5), "prices": jb(100, None, 104, 1, 0.2, 5), "stop_wrong_side": jb(100, 102, 104, 1, 0.2, 5), "stop_equal": jb(100, 100, 104, 1, 0.2, 5), "t1_wrong_side": jb(100, 98, 99, 1, 0.2, 5),
             "short_stop": jb(100, 98, 96, -1, 0.2, 5), "short_t1": jb(100, 102, 104, -1, 0.2, 5), "iv": jb(100, 98, 104, 1, None, 5), "iv_zero": jb(100, 98, 104, 1, 0, 5), "days": jb(100, 98, 104, 1, 0.2, 0), "negative": jb(-5, -6, -4, 1, 0.2, 5)}
check("EVERY INVALID IDEA IS REFUSED WITH THE REASON IN WORDS, never scored: a direction of 0; a missing or negative price; a long whose stop is above its entry or equal to it; a long whose target is below the entry; a short whose stop is below its entry or whose target is above; a missing or zero volatility; zero days",
      lambda: all(v["status"] == "invalid" and v["reason"] and v["text"] == v["reason"] for v in bad_cases.values()) and "side must be long" in bad_cases["direction"]["reason"] and "positive prices" in bad_cases["prices"]["reason"] and "other side of the entry" in bad_cases["stop_wrong_side"]["reason"] and "other side of the entry" in bad_cases["stop_equal"]["reason"]
      and "beyond the entry" in bad_cases["t1_wrong_side"]["reason"] and "other side of the entry" in bad_cases["short_stop"]["reason"] and "beyond the entry" in bad_cases["short_t1"]["reason"] and "implied volatility is missing" in bad_cases["iv"]["reason"] and "implied volatility is missing" in bad_cases["iv_zero"]["reason"] and "holding period" in bad_cases["days"]["reason"])
check("A STOP IN THE TABLE JUDGES THE SAME AS TYPING IT: taking the 0.75 row's stop and target (98.24438 and 102.63343) as your own gives a stop of exactly 0.75 expected moves, a reward:risk of 1:1.5 and the same touch probability", lambda: (lambda r, j: close(j["stop_moves"], 0.75, 1e-9) and close(j["reward_risk"], 1.5, 1e-9) and close(j["touch_stop"], r["touch_prob"], 1e-9) and j["status"] == "ok")(LV[1], S.judge_stop(100, LV[1]["stop"], LV[1]["target"], 1, 0.20, 5)))
src = (ROOT / "core" / "stops.py").read_text(encoding="utf-8")
check("THE MODULE ONLY COMPUTES: no order call, no Breeze library, no network library, no database, no file access, and no import of any other module of the project", lambda: all(w not in src for w in ("place_order", "breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "sqlite", "open(", "write_text", "to_parquet", "read_parquet", "from core", "import core", "numpy", "pandas")))
print(f"\nAll {passed} checks passed.")
