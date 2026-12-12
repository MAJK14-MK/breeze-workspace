"""Stop distances from implied volatility (roadmap Phase 6: 'IV-based stop distance'). Pure functions: no screen, no database, no Breeze, no network, no dependency on any other module of the project.

THE IDEA. The at-the-money implied volatility (IV) is what the options market says a typical year-long move looks like. Scaled to the days you expect to hold, it gives ONE EXPECTED MOVE in rupees:

        expected move = entry x IV x sqrt(days / 365)                  (days are CALENDAR days, as everywhere else in this project)

A stop placed a tenth of an expected move away is hit by ordinary noise; a stop placed two moves away loses a lot when it is hit. This module turns that into numbers: the stop and target prices for several
multiples of the expected move, how far YOUR stop is in expected moves, and how likely a random walk is to touch it.

  stop_levels   a table of stops (and the targets at a chosen reward:risk) at 0.5, 0.75, 1.0 and 1.5 expected moves
  judge_stop    your own entry, stop and target 1: how many expected moves each is away, the chance of each being touched within the holding period, and a verdict: 'tight', 'ok' or 'wide'

THE PROBABILITIES. If the price moved at random with no drift and the volatility the options imply (a model, not a forecast), the chance that it touches a level `m` expected moves away at some point within the
holding period is 2 x (1 - N(m)) (the reflection principle); N is the normal distribution. At m = 0.75 that is 45%: a stop that close is touched about every second trade. The chance that the target is reached BEFORE
the stop, with no time limit, is stop distance / (stop distance + target distance): at 1.5 reward to 1 risk that is 40% (the break-even hit rate for that reward:risk, before charges).

THE THRESHOLDS ('tight' below 0.5 expected moves, 'wide' above 1.5) ARE ASSUMPTIONS made before seeing your data, not findings. Roadmap principle 4 applies: nothing here has been tested against outcomes; the Swing
F&O Check's track record is where that happens. Nothing here places an order.
"""
from __future__ import annotations

import math

K_LEVELS = (0.5, 0.75, 1.0, 1.5)
TIGHT_BELOW, WIDE_ABOVE = 0.5, 1.5
DEFAULT_K, DEFAULT_REWARD_RISK = 0.75, 1.5
DAYS_IN_YEAR = 365.0


def _f(x) -> float:
    """A plain float, or NaN."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v


def _pos(x) -> bool:
    v = _f(x)
    return math.isfinite(v) and v > 0


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


def expected_move(entry, iv, days) -> float:
    """One standard deviation of the price over `days` calendar days: entry x iv x sqrt(days / 365). NaN unless the entry, the volatility (a fraction, 0.20 = 20%) and the days are all positive numbers."""
    if not (_pos(entry) and _pos(iv) and _pos(days)):
        return float("nan")
    return float(entry) * float(iv) * math.sqrt(float(days) / DAYS_IN_YEAR)


def touch_probability(moves) -> float:
    """The chance that a driftless random price touches a level `moves` expected moves away at some point within the holding period: 2 x (1 - N(moves)). 1.0 at a distance of 0; NaN for a negative or missing distance."""
    m = _f(moves)
    if not math.isfinite(m) or m < 0:
        return float("nan")
    return 1.0 if m == 0 else 2.0 * (1.0 - norm_cdf(m))


def stop_levels(entry, direction, iv, days, ks=K_LEVELS, reward_risk: float = DEFAULT_REWARD_RISK) -> list:
    """One row per multiple `k` of the expected move: {'k', 'stop', 'target', 'risk_pts', 'risk_pct', 'reward_pts', 'touch_prob'}. The stop is k moves against the trade (below a long's entry, above a short's), the target
    `reward_risk` times as far the other way, `touch_prob` the chance of the stop being touched within the holding period. A stop that would be at or below zero is NaN. An empty list when the idea or the inputs are not valid."""
    em = expected_move(entry, iv, days)
    if direction not in (1, -1) or not math.isfinite(em) or not _pos(reward_risk):
        return []
    rows = []
    for k in ks:
        if not _pos(k):
            continue
        dist = k * em
        stop = float(entry) - direction * dist
        rows.append({"k": float(k), "stop": stop if stop > 0 else float("nan"), "target": float(entry) + direction * reward_risk * dist, "risk_pts": dist, "risk_pct": dist / float(entry) * 100.0,
                     "reward_pts": reward_risk * dist, "touch_prob": touch_probability(k)})
    return rows


def judge_stop(entry, stop, t1, direction, iv, days) -> dict:
    """Your entry, stop and target 1 against the expected move. Returns {'status': 'tight' | 'ok' | 'wide' | 'invalid', 'reason' (for invalid), 'expected_move', 'stop_pts', 'stop_moves', 't1_pts', 't1_moves',
    'reward_risk', 'touch_stop', 'touch_t1', 'target_first', 'text'}. 'target_first' is the chance of reaching target 1 before the stop if the price moved at random with no time limit."""
    bad = lambda why: {"status": "invalid", "reason": why, "text": why}
    if direction not in (1, -1):
        return bad("The side must be long (+1) or short (-1).")
    if not (_pos(entry) and _pos(stop) and _pos(t1)):
        return bad("The entry, the stop and target 1 must all be positive prices.")
    d = direction
    if (float(entry) - float(stop)) * d <= 0:
        return bad("The stop must be on the other side of the entry from the trade's direction (below a long's entry, above a short's).")
    if (float(t1) - float(entry)) * d <= 0:
        return bad("Target 1 must be beyond the entry in the trade's direction.")
    if not _pos(iv):
        return bad("The implied volatility is missing or not positive, so the expected move can not be worked out.")
    if not _pos(days):
        return bad("The holding period must be a positive number of days.")
    em = expected_move(entry, iv, days)
    stop_pts, t1_pts = (float(entry) - float(stop)) * d, (float(t1) - float(entry)) * d
    sm, tm = stop_pts / em, t1_pts / em
    status = "tight" if sm < TIGHT_BELOW else ("wide" if sm > WIDE_ABOVE else "ok")
    note = {"tight": f" That is under {TIGHT_BELOW:g}: ordinary day-to-day noise is likely to hit it.", "wide": f" That is over {WIDE_ABOVE:g}: when it is hit the loss is large.", "ok": ""}[status]
    ts, t1p = touch_probability(sm), touch_probability(tm)
    text = (f"One expected move over {float(days):g} days is {em:,.1f} (IV {float(iv) * 100:.1f}%). The stop is {stop_pts:,.1f} away = {sm:.2f} expected moves; if the price moved at random it would be touched within the "
            f"period about {ts * 100:.0f}% of the time.{note} Target 1 is {t1_pts:,.1f} away = {tm:.2f} moves (touched about {t1p * 100:.0f}% of the time); the reward:risk is 1:{t1_pts / stop_pts:.2f}.")
    return {"status": status, "reason": "", "expected_move": em, "stop_pts": stop_pts, "stop_moves": sm, "t1_pts": t1_pts, "t1_moves": tm, "reward_risk": t1_pts / stop_pts, "touch_stop": ts, "touch_t1": t1p,
            "target_first": stop_pts / (stop_pts + t1_pts), "text": text}
