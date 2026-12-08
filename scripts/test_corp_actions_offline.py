"""Offline test of core/corp_actions.py. No network, no secrets, and your database is
never touched. The price LEVELS around each event are the real one-day moves from your
corporate_action_candidates.csv; everything else in each series is made up."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from core import corp_actions as ca

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

DATES = pd.bdate_range("2021-12-09", periods=1239)

def walk(seed, start, n=1239, vol=0.012):
    rng = np.random.default_rng(seed)
    return start * np.exp(np.cumsum(rng.normal(0, vol, n)))

def frame(code, prices, dates=None):
    dates = DATES[:len(prices)] if dates is None else dates
    return pd.DataFrame({"code": code, "ts": dates, "close": prices})

def split_at(prices, k, factor):
    p = prices.copy(); p[k:] = p[k:] / factor; return p

def ev(df, code):
    return df[df["code"] == code].reset_index(drop=True)

def steady(level, n):
    """n days that stay within about +-0.4% of a level (no moves near 20%)."""
    return level * (1 + 0.004 * np.sin(np.arange(n) * 1.3))

def around(before, moves, after, n_before=30, n_after=30):
    """Series: steady days at `before`, then the given closes, then steady days at `after`."""
    return np.concatenate([steady(before, n_before), np.array(moves, float), steady(after, n_after)])

# ---------------------------------------------------------------- quiet data
quiet = pd.concat([frame(f"Q{i}", walk(i, 500)) for i in range(40)])
check("40 quiet instruments x 1239 days give no events", ca.detect(quiet).empty)
check("empty input gives an empty result with the right columns",
      list(ca.detect(frame("X", np.array([]))).columns) == ca.COLUMNS)

# ---------------------------------------------------------------- real splits and bonuses
cases = {"NESTLE": (27150.0, 2665.5, 10), "BAJFIN": (9331.0, 938.0, 10), "DRREDDY": (6514.7, 1311.5, 5),
         "KOTAK": (2132.6, 421.0, 5), "HDFCAMC": (5336.5, 2679.0, 2), "ANGEL": (2489.9, 246.5, 10)}
for code, (a, b, snap) in cases.items():
    r = ev(ca.detect(frame(code, around(a, [b], b))), code)
    check(f"{code}: one persistent drop is a split_bonus_candidate, snapped to {snap}",
          len(r) == 1 and r.loc[0, "class"] == "split_bonus_candidate" and r.loc[0, "snapped"] == snap)

# ---------------------------------------------------------------- the 2022 spikes: real numbers
# one candle at the old price, then straight back to the adjusted level (rows from your CSV)
spikes = {"TATA_MAR": (133.93, 1334.65, 130.62, 130.75), "TATA_JUN": (99.5, 996.15, 96.13, 90.7),
          "JUBLFOOD": (526.4, 2629.65, 523.0, 527.2), "TORNT_MAR": (1360.0, 2809.9, 1416.0, 1395.95),
          "TORNT_JUN": (1410.65, 2815.15, 1405.68, 1400.0), "AUBANK": (609.5, 1215.65, 605.0, 623.5)}
for code, (before, spike, back, later) in spikes.items():
    r = ev(ca.detect(frame(code, around(before, [spike, back], later))), code)
    check(f"{code}: a one-day spike and its return are bad_print + rebound, never a split candidate",
          list(r["class"]) == ["bad_print", "rebound"] and r.loc[0, "direction"] != r.loc[1, "direction"])
v1 = ca.detect(frame("TATA_MAR", around(133.93, [1334.65, 130.62], 130.75)))
check("regression guard: the return day of a spike is never a split_bonus_candidate",
      "split_bonus_candidate" not in set(v1["class"]))

# BRITANNIA: spike downwards, return upwards
for name, row in {"BRIT_NOV": (4285.35, 28.57, 4401.25, 4403.35), "BRIT_DEC": (4409.7, 28.78, 4444.7, 4509.05)}.items():
    r = ev(ca.detect(frame(name, around(row[0], [row[1], row[2]], row[3]))), name)
    check(f"{name}: spike down then return up is bad_print + rebound", list(r["class"]) == ["bad_print", "rebound"])

# a two-day spike
p = walk(71, 1500, 600); p[300:302] = 15.0
r = ev(ca.detect(frame("TWODAY", p)), "TWODAY")
check("two-day bad print: bad_print + rebound", sorted(r["class"]) == ["bad_print", "rebound"])

# a real split shortly AFTER an unrelated spike in the other direction is still found
p = np.concatenate([steady(500, 30), [5000], steady(500, 3), steady(100, 30)])
r = ca.detect(frame("SPLITAFTER", p))
check("a genuine 5:1 split right after a spike is still a candidate",
      list(r["class"]) == ["bad_print", "rebound", "split_bonus_candidate"])

# ---------------------------------------------------------------- partial rebound is not a clean spike
r = ev(ca.detect(frame("BHEL", around(311.45, [246.55, 270.0], 278.0))), "BHEL")
check("BHEL-style fall that only partly recovers is NOT called a bad_print",
      len(r) == 1 and r.loc[0, "class"] == "check_manually" and r.loc[0, "persistence"] == "unclear")
r = ev(ca.detect(frame("ADANI8", around(1814.2, [2215.05, 1860.0], 1850.0))), "ADANI8")
check("a rise that falls fully back is still a bad_print (spike)", r.loc[0, "class"] == "bad_print")

# ---------------------------------------------------------------- not a clean split
r = ev(ca.detect(frame("DEMERGE", split_at(walk(72, 800, 700), 350, 1.34))), "DEMERGE")
check("persistent 25% fall (factor 1.34) is check_manually, not a split",
      len(r) == 1 and r.loc[0, "class"] == "check_manually" and pd.isna(r.loc[0, "snapped"]))
r = ev(ca.detect(frame("VBLBONUS", around(1101.9, [744.0], 740.7))), "VBLBONUS")
check("VBL-style 1:2 bonus (factor 1.48) is check_manually with the bonus_ratio_like hint",
      len(r) == 1 and r.loc[0, "class"] == "check_manually" and "bonus_ratio_like" in r.loc[0, "hint"])
r = ev(ca.detect(frame("CRASH", split_at(walk(73, 800, 700), 350, 2.0))), "CRASH")
check("LIMITATION: a real 50% crash that stays is flagged as a candidate (needs confirming)",
      len(r) == 1 and r.loc[0, "class"] == "split_bonus_candidate")
r = ev(ca.detect(frame("REVERSE", split_at(walk(74, 100, 700), 350, 1 / 5))), "REVERSE")
check("a rise that stays is check_manually with rise_stayed",
      len(r) == 1 and r.loc[0, "class"] == "check_manually" and "rise_stayed" in r.loc[0, "hint"])

# ---------------------------------------------------------------- hints
r = ev(ca.detect(frame("PAYTM", around(761.4, [609.0, 487.2], 452.8))), "PAYTM")
check("two consecutive exact -20% days carry the exactly_20pct hint",
      len(r) == 2 and all("exactly_20pct" in h for h in r["hint"]))
r = ev(ca.detect(frame("CIRCUITUP", around(100.0, [120.0], 120.0))), "CIRCUITUP")
check("an exact +20% rise carries exactly_20pct", len(r) == 1 and "exactly_20pct" in r.loc[0, "hint"])
cl = pd.concat([frame(f"C{i}", around(1000.0, [750.0], 740.0)) for i in range(5)])
r = ca.detect(cl)
check("five stocks falling on the same date carry cluster_5", len(r) == 5 and all(h.endswith("cluster_5") or "cluster_5" in h for h in r["hint"]))
two = pd.concat([frame(f"D{i}", around(1000.0, [750.0], 740.0)) for i in range(2)])
check("two stocks on the same date is not a cluster", all("cluster" not in h for h in ca.detect(two)["hint"]))
r = ev(ca.detect(frame("TRUESPLIT", around(2000.0, [200.0], 200.0))), "TRUESPLIT")
check("a clean 10:1 split carries no misleading hint", len(r) == 1 and r.loc[0, "hint"] == "")

# ---------------------------------------------------------------- judging near the end of the data
p = split_at(walk(77, 1000, 700), 699, 5)
check("a move on the last day is too_recent", ca.detect(frame("LASTDAY", p)).loc[0, "class"] == "too_recent")
p = split_at(walk(78, 1000, 700), 698, 5)
check("a move with only 1 later session is too_recent", ca.detect(frame("LAST2", p)).loc[0, "class"] == "too_recent")
p = split_at(walk(79, 1000, 700), 697, 5)
check("a move with 2 later sessions can already be judged", ca.detect(frame("LAST3", p)).loc[0, "class"] == "split_bonus_candidate")

# ---------------------------------------------------------------- bad rows and thresholds
df = frame("ZERO", walk(80, 500, 400)); df.loc[200, "close"] = 0.0; df.loc[201, "close"] = np.nan
check("zero or missing closes are ignored, no events", ca.detect(df).empty)
check("a series shorter than 3 candles is skipped", ca.detect(frame("TINY", np.array([100.0, 40.0]))).empty)
flat = np.concatenate([np.full(200, 100.0), np.full(200, 84.0)])
check("a move that computes to 19.9996% is still flagged (rounding must not hide a 20% move)",
      len(ca.detect(frame("ROUND", np.concatenate([np.full(30, 100.0), np.full(30, 119.9996)])))) == 1)
check("a move of 18% is not flagged by default",
      ca.detect(frame("EIGHTEEN", np.concatenate([np.full(30, 100.0), np.full(30, 118.0)]))).empty)
check("default threshold (19%) does not flag a -16% move", ca.detect(frame("SMALL", flat)).empty)
check("a lower threshold (15%) does flag it", len(ca.detect(frame("SMALL", flat), min_move=0.15)) == 1)
check("snap: 10.19 -> 10, 5.07 -> 5, 9.95 -> 10", [ca.snap_factor(x) for x in (10.19, 5.07, 9.95)] == [10, 5, 10])
check("snap: 153 and 1.34 and 7 do not snap", [ca.snap_factor(x) for x in (153, 1.34, 7.0)] == [None, None, None])

# ---------------------------------------------------------------- gaps
a = frame("GAPPY", walk(90, 100, 1239)); a = a[(a["ts"] < "2023-03-01") | (a["ts"] > "2023-06-20")]
gaps = ca.find_gaps(pd.concat([a, frame("FULL", walk(91, 100, 1239))]))
check("one gap found, in the right instrument, with its size",
      len(gaps) == 1 and gaps.loc[0, "code"] == "GAPPY" and 110 <= gaps.loc[0, "days"] <= 120)

print(f"\nAll {passed} checks passed.")
