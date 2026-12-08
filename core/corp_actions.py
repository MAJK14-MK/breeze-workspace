"""Spot days where a stock's price jumps in a way that suggests a split, a bonus
issue, or a bad data point. READ-ONLY: nothing is changed or adjusted here.

Why this exists: Breeze's daily history is NOT adjusted for splits and bonuses,
so a 10-for-1 split shows up as a one-day fall of about 90%. Indicators and
backtests that run across such a day would be wrong.

How a flagged day (a move of 20% or more) is judged, using only the price data:

  stays      the price keeps the new level for the next sessions
             -> a real change of level (split, bonus, demerger, or a real crash)
  reverts    the price goes back to the old level within the next sessions
             -> a bad data point, not a corporate action
  too_recent not enough later sessions to tell

and the size of the move is compared with the factors real actions produce:
  2, 2.5, 3, 4, 5, 6, 8, 10, 20 (for example a 1:5 split is 5, a 1:1 bonus is 2,
  a 1:2 split plus a 4:1 bonus is 2 x 5 = 10), with a 12% tolerance because the
  stock also moves on the day itself.

Classes:
  split_bonus_candidate  level change by a clean factor of 2 or more (a CANDIDATE:
                         a real 50% crash would look the same, so each one must
                         still be confirmed against a corporate-action record)
  bad_print              the move reverts
  rebound                the jump back after a bad_print (not a separate event)
  check_manually         level change that is not a clean factor (demerger, big real
                         move), a rise that stays (reverse split?), or unclear
  too_recent             too close to the end of the data to judge
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MIN_MOVE = 0.20
LOOK_AFTER = 3          # sessions after the move used to judge it
MIN_AFTER = 2           # fewer than this and the move is 'too_recent'
NEAR = math.log(1.3)    # "close to a level" means within about 30%
CLEAN_FACTORS = (2, 2.5, 3, 4, 5, 6, 8, 10, 20)
SNAP_TOL = 0.12
REBOUND_WINDOW = 6      # sessions after a bad_print in which a jump back is its rebound

COLUMNS = ["code", "date", "prev_close", "close", "direction", "factor", "snapped",
           "persistence", "after_median", "class"]


def snap_factor(f: float):
    """The clean split/bonus factor that f is close to, or None."""
    best = min(CLEAN_FACTORS, key=lambda s: abs(f / s - 1))
    return best if abs(f / best - 1) <= SNAP_TOL else None


def judge_persistence(p0: float, p1: float, after) -> tuple[str, float | None]:
    if len(after) < MIN_AFTER:
        return "too_recent", None
    m = float(np.median(after))
    d0, d1 = abs(math.log(m / p0)), abs(math.log(m / p1))
    if d1 <= d0 and d1 <= NEAR:
        return "stays", m
    if d0 < d1 and d0 <= NEAR:
        return "reverts", m
    return "unclear", m


def classify(direction: str, persistence: str, snapped, bad_print_just_before: bool) -> str:
    if persistence == "too_recent":
        return "too_recent"
    if persistence == "reverts":
        return "bad_print"
    if persistence == "stays":
        if direction == "jump" and bad_print_just_before:
            return "rebound"
        if direction == "drop" and snapped:
            return "split_bonus_candidate"
    return "check_manually"


def detect(df: pd.DataFrame, min_move: float = MIN_MOVE) -> pd.DataFrame:
    """df needs columns code, ts, close. Returns one row per flagged day."""
    rows = []
    d = df[["code", "ts", "close"]].copy()
    d["ts"] = pd.to_datetime(d["ts"])
    d["close"] = pd.to_numeric(d["close"], errors="coerce")
    d = d[d["close"] > 0]
    for code, g in d.groupby("code", sort=False):
        g = g.sort_values("ts")
        c = g["close"].to_numpy(float)
        dates = g["ts"].dt.date.to_numpy()
        if len(c) < 3:
            continue
        move = np.abs(c[1:] / c[:-1] - 1)
        last_bad = -10 ** 9
        for i in np.nonzero(move >= min_move - 1e-12)[0] + 1:
            p0, p1 = float(c[i - 1]), float(c[i])
            direction = "drop" if p1 < p0 else "jump"
            factor = max(p0 / p1, p1 / p0)
            persistence, m = judge_persistence(p0, p1, c[i + 1:i + 1 + LOOK_AFTER])
            snapped = snap_factor(factor)
            klass = classify(direction, persistence, snapped, i - last_bad <= REBOUND_WINDOW)
            if klass == "bad_print":
                last_bad = i
            rows.append((code, dates[i], p0, p1, direction, factor, snapped, persistence, m, klass))
    return pd.DataFrame(rows, columns=COLUMNS)


def find_gaps(df: pd.DataFrame, min_days: int = 7) -> pd.DataFrame:
    """Stretches with no candles for more than min_days calendar days."""
    d = df[["code", "ts"]].copy()
    d["ts"] = pd.to_datetime(d["ts"])
    rows = []
    for code, g in d.groupby("code", sort=False):
        t = g["ts"].sort_values().reset_index(drop=True)
        gap = t.diff().dt.days
        for i in np.nonzero((gap > min_days).to_numpy())[0]:
            rows.append((code, t[i - 1].date(), t[i].date(), int(gap[i])))
    return pd.DataFrame(rows, columns=["code", "last_candle_before", "first_candle_after", "days"])
