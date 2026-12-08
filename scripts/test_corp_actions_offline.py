"""Offline test of core/corp_actions.py on SYNTHETIC price series. No network, no
secrets, and your database is never touched. The levels below reuse the real
one-day moves you saw in check_history.py (for example 27150 -> 2665.5), but the
rest of each series is made up."""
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

# ---- quiet data: no false alarms
quiet = pd.concat([frame(f"Q{i}", walk(i, 500)) for i in range(40)])
check("40 quiet instruments x 1239 days give no events", ca.detect(quiet).empty)

# ---- the real moves from your output, each placed inside a quiet series
cases = {"NESTLE": (27150.0, 2665.5, 10), "BAJFIN": (9331.0, 938.0, 10),
         "DRREDDY": (6514.7, 1311.5, 5), "KOTAK": (2132.6, 421.0, 5)}
series = []
for n, (code, (a, b, snap)) in enumerate(cases.items()):
    pre = walk(10 + n, a, 600)
    pre = pre * (a / pre[-1])                      # the last close before the split is exactly the real one
    post = b * np.exp(np.cumsum(np.random.default_rng(50 + n).normal(0, 0.01, 200)))
    post = post * (b / post[0])                    # the first close after the split is exactly the real one
    series.append(frame(code, np.concatenate([pre, post])))
allx = pd.concat(series)
res = ca.detect(allx)
for code, (a, b, snap) in cases.items():
    r = ev(res, code)
    check(f"{code}: one event, split_bonus_candidate, snapped to {snap}",
          len(r) == 1 and r.loc[0, "class"] == "split_bonus_candidate" and r.loc[0, "snapped"] == snap
          and r.loc[0, "direction"] == "drop" and abs(r.loc[0, "factor"] - a / b) / (a / b) < 0.05)

# ---- BRITANNIA: a one-day bad print on two separate dates
p = walk(70, 4400, 1100)
p[400] = 28.78
p[800] = 28.57
res = ev(ca.detect(frame("BRIT", p)), "BRIT")
check("one-day bad prints: 2 bad_print + 2 rebound, no split candidate",
      sorted(res["class"]) == ["bad_print", "bad_print", "rebound", "rebound"])
check("bad print is judged 'reverts', factor about 153",
      (res[res["class"] == "bad_print"]["persistence"] == "reverts").all()
      and (abs(res[res["class"] == "bad_print"]["factor"] - 153) < 25).all())
check("a bad print is not given a clean factor", res[res["class"] == "bad_print"]["snapped"].isna().all())

# ---- two-day bad print
p = walk(71, 1500, 600)
p[300:302] = 15.0
res = ev(ca.detect(frame("TWODAY", p)), "TWODAY")
check("two-day bad print: 1 bad_print + 1 rebound", sorted(res["class"]) == ["bad_print", "rebound"])

# ---- a demerger: persistent fall that is not a clean factor
p = split_at(walk(72, 800, 700), 350, 1.34)
res = ev(ca.detect(frame("DEMERGE", p)), "DEMERGE")
check("persistent 25% fall (factor 1.34) is check_manually, not a split",
      len(res) == 1 and res.loc[0, "class"] == "check_manually" and pd.isna(res.loc[0, "snapped"]))

# ---- limitation: a real 50% crash that stays looks like a 1:1 bonus
p = split_at(walk(73, 800, 700), 350, 2.0)
res = ev(ca.detect(frame("CRASH", p)), "CRASH")
check("LIMITATION: a real 50% crash that stays is flagged as a candidate (needs confirming)",
      len(res) == 1 and res.loc[0, "class"] == "split_bonus_candidate")

# ---- reverse split: a rise that stays
p = split_at(walk(74, 100, 700), 350, 1 / 5)
res = ev(ca.detect(frame("REVERSE", p)), "REVERSE")
check("a rise that stays is check_manually (reverse split?)",
      len(res) == 1 and res.loc[0, "class"] == "check_manually" and res.loc[0, "direction"] == "jump")

# ---- a 5-for-1 split on a day the stock also rose 6%
p = walk(75, 2000, 700)
p[350:] = p[349] / 5 * 1.06 * (p[350:] / p[350])
res = ev(ca.detect(frame("NOISY", p)), "NOISY")
check("5:1 split plus a +6% day (factor about 4.7) still snaps to 5",
      len(res) == 1 and res.loc[0, "snapped"] == 5 and res.loc[0, "class"] == "split_bonus_candidate")

# ---- two splits in one series
p = split_at(split_at(walk(76, 3000, 1000), 300, 5), 800, 2)
res = ev(ca.detect(frame("TWICE", p)), "TWICE")
check("two splits are both found, in date order",
      list(res["snapped"]) == [5, 2] and list(res["class"]) == ["split_bonus_candidate"] * 2
      and res.loc[0, "date"] < res.loc[1, "date"])

# ---- too close to the end of the data
p = split_at(walk(77, 1000, 700), 699, 5)
res = ev(ca.detect(frame("LASTDAY", p)), "LASTDAY")
check("a move on the last day is too_recent", len(res) == 1 and res.loc[0, "class"] == "too_recent")
p = split_at(walk(78, 1000, 700), 698, 5)
res = ev(ca.detect(frame("LAST2", p)), "LAST2")
check("a move with only 1 later session is too_recent", len(res) == 1 and res.loc[0, "class"] == "too_recent")
p = split_at(walk(79, 1000, 700), 697, 5)
res = ev(ca.detect(frame("LAST3", p)), "LAST3")
check("a move with 2 later sessions can already be judged", len(res) == 1 and res.loc[0, "class"] == "split_bonus_candidate")

# ---- bad rows and edge cases
p = walk(80, 500, 400)
df = frame("ZERO", p)
df.loc[200, "close"] = 0.0
df.loc[201, "close"] = np.nan
check("zero or missing closes are ignored, no events", ca.detect(df).empty)
check("a series shorter than 3 candles is skipped", ca.detect(frame("TINY", np.array([100.0, 40.0]))).empty)
check("empty input gives an empty result with the right columns",
      list(ca.detect(frame("X", np.array([]))).columns) == ca.COLUMNS)
exact = walk(81, 100, 400); exact[200:] = exact[200:] * 0 + exact[199] * 0.8
check("a move of exactly -20% is flagged", len(ca.detect(frame("EXACT", exact))) == 1)
flat = np.concatenate([np.full(200, 100.0), np.full(200, 84.0)])      # exactly -16%
check("default threshold (20%) does not flag a -16% move", ca.detect(frame("SMALL", flat)).empty)
check("a lower threshold (15%) does flag it", len(ca.detect(frame("SMALL", flat), min_move=0.15)) == 1)

# ---- snapping rules
check("snap: 10.19 -> 10, 5.07 -> 5, 9.95 -> 10", [ca.snap_factor(x) for x in (10.19, 5.07, 9.95)] == [10, 5, 10])
check("snap: 153 and 1.34 and 7 do not snap", [ca.snap_factor(x) for x in (153, 1.34, 7.0)] == [None, None, None])
check("snap: 2.2 -> 2 and 2.4 -> 2.5", [ca.snap_factor(2.2), ca.snap_factor(2.4)] == [2, 2.5])

# ---- gaps
a = frame("GAPPY", walk(90, 100, 1239))
a = a[(a["ts"] < "2023-03-01") | (a["ts"] > "2023-06-20")]
b = frame("FULL", walk(91, 100, 1239))
gaps = ca.find_gaps(pd.concat([a, b]))
check("one gap found, in the right instrument, with its size",
      len(gaps) == 1 and gaps.loc[0, "code"] == "GAPPY" and 110 <= gaps.loc[0, "days"] <= 120)
check("a normal long weekend is not a gap", ca.find_gaps(b).empty)

print(f"\nAll {passed} checks passed.")
