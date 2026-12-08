"""Spot days where a stock's price jumps in a way that suggests a split, a bonus
issue, a demerger, a price-band day, or a bad data point. READ-ONLY: nothing is
changed or adjusted here.

Why this exists: Breeze's daily history is adjusted for SOME splits and bonuses
and NOT for others, and a few single candles are left at the old, unadjusted
price. So each event has to be found in the stored prices, and then confirmed
against an exchange record. A split that is already adjusted leaves no drop in
the data, and must not be adjusted a second time.

How a flagged day (a one-day move of 19% or more) is judged, using only the price data:

  stays      the price keeps the new level for the next sessions
  reverts    the price is back within about 10% of the old level
  unclear    in between (a partial rebound, for example)
  too_recent not enough later sessions to tell

Classes:
  split_bonus_candidate  a persistent fall by a clean factor of 2 or more
                         (a CANDIDATE: a real 50% crash looks the same, so each
                         one must be confirmed against a corporate-action record)
  bad_print              a one-day spike that came all the way back (a data error,
                         or a real spike: the price data cannot tell which)
  rebound                the move that brings the price back after a bad_print, in
                         the opposite direction and by about the same factor.
                         It is the mirror of the spike, NOT a separate event.
  check_manually         anything else: a fall by a factor below 2 (a 1:2 bonus
                         is 1.5, for example), a demerger, a real crash, a
                         price-band day, a rise that stayed, or unclear
  too_recent             too close to the end of the data to judge

The 'hint' column adds clues, never decisions:
  exactly_20pct    the move is almost exactly 20%, which is how a price-band
                   limit looks
  bonus_ratio_like a persistent fall near 1.25, 1.33, 1.5 or 1.67 (bonus 1:4,
                   1:3, 1:2 or 2:3). A real fall of that size looks the same.
  rise_stayed      a rise that kept its level (reverse split or real rally)
  cluster_N        N or more instruments flagged on the same date
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MIN_MOVE = 0.19         # not 0.20: a 20% move can compute as 19.9% once prices are rounded to the tick
LOOK_AFTER = 3          # sessions after the move used to judge it
MIN_AFTER = 2           # fewer than this and the move is 'too_recent'
NEAR = math.log(1.3)    # "close to the new level" means within about 30%
REVERT_TOL = math.log(1.10)   # "back at the old level" means within about 10%
CLEAN_FACTORS = (2, 2.5, 3, 4, 5, 6, 8, 10, 20)
SNAP_TOL = 0.12
REBOUND_WINDOW = 6      # sessions after a bad_print in which the return counts as its mirror
MIRROR_TOL = math.log(1.25)   # the return factor must be within 25% of the spike factor
BONUS_RATIOS = (1.25, 4 / 3, 1.5, 5 / 3)   # bonus 1:4, 1:3, 1:2, 2:3
BONUS_TOL = 0.05
CLUSTER_MIN = 3

COLUMNS = ["code", "date", "prev_close", "close", "direction", "factor", "snapped",
           "persistence", "after_median", "class", "hint"]


def snap_factor(f: float):
    """The clean split/bonus factor that f is close to, or None."""
    best = min(CLEAN_FACTORS, key=lambda s: abs(f / s - 1))
    return best if abs(f / best - 1) <= SNAP_TOL else None


def judge_persistence(p0: float, p1: float, after) -> tuple[str, float | None]:
    if len(after) < MIN_AFTER:
        return "too_recent", None
    m = float(np.median(after))
    d0, d1 = abs(math.log(m / p0)), abs(math.log(m / p1))
    if d0 <= REVERT_TOL and d0 < d1:
        return "reverts", m
    if d1 <= d0 and d1 <= NEAR:
        return "stays", m
    return "unclear", m


def classify(direction: str, persistence: str, snapped, is_mirror: bool) -> str:
    if persistence == "too_recent":
        return "too_recent"
    if is_mirror:
        return "rebound"
    if persistence == "reverts":
        return "bad_print"
    if persistence == "stays" and direction == "drop" and snapped:
        return "split_bonus_candidate"
    return "check_manually"


def _is_mirror(i: int, direction: str, factor: float, last_bad) -> bool:
    """Is this move the return from a one-day spike seen a few sessions ago?"""
    if last_bad is None:
        return False
    bad_i, bad_dir, bad_factor = last_bad
    return (i - bad_i <= REBOUND_WINDOW and direction != bad_dir
            and abs(math.log(factor / bad_factor)) <= MIRROR_TOL)


def _hints(row, cluster_size: int) -> str:
    out = []
    f, d, persistence, klass = row["factor"], row["direction"], row["persistence"], row["class"]
    if klass in ("check_manually", "too_recent"):
        if (d == "drop" and abs(f - 1.25) <= 0.006) or (d == "jump" and abs(f - 1.2) <= 0.008):
            out.append("exactly_20pct")
        if d == "drop" and persistence == "stays" and any(abs(f / r - 1) <= BONUS_TOL for r in BONUS_RATIOS):
            out.append("bonus_ratio_like")
        if d == "jump" and persistence == "stays":
            out.append("rise_stayed")
    if cluster_size >= CLUSTER_MIN:
        out.append(f"cluster_{cluster_size}")
    return ";".join(out)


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
        last_bad = None
        for i in np.nonzero(move >= min_move - 1e-12)[0] + 1:
            p0, p1 = float(c[i - 1]), float(c[i])
            direction = "drop" if p1 < p0 else "jump"
            factor = max(p0 / p1, p1 / p0)
            persistence, m = judge_persistence(p0, p1, c[i + 1:i + 1 + LOOK_AFTER])
            snapped = snap_factor(factor)
            klass = classify(direction, persistence, snapped, _is_mirror(int(i), direction, factor, last_bad))
            if klass == "bad_print":
                last_bad = (int(i), direction, factor)
            rows.append((code, dates[i], p0, p1, direction, factor, snapped, persistence, m, klass, ""))
    ev = pd.DataFrame(rows, columns=COLUMNS)
    if not ev.empty:
        size = ev.groupby("date")["code"].transform("nunique")
        ev["hint"] = [_hints(r, int(n)) for (_, r), n in zip(ev.iterrows(), size)]
    return ev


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
