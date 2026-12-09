"""Short-term (2 to 20 day) setups, a technical bias, an F&O verdict and a trade plan for every instrument.

EVERYTHING HERE IS A DESCRIPTION OF TODAY'S DATA, NOT A FORECAST. The rules and every number below are my first choices. They have never
been tested against what happened afterwards: that is Step 20. Until then a setup means "the data currently looks like this", and a
plan is arithmetic on today's price and volatility. Nothing is stored here; the log in core/signals.py records what was shown so it can
be measured later.

THE PIECES
  technical_votes   five votes (trend, weekly trend, momentum, relative strength, volume confirmation), each +1, +0.5, 0, -0.5 or -1.
                    Positive favours a long, negative a short. Their sum is the technical score.
  SETUPS            eight named setups (four long, four mirrored short). Each is a plain rule on the indicator columns (see RULES_TEXT).
  fo_verdict        whether the futures and option data SUPPORT, are NEUTRAL to, or go AGAINST a given direction (votes listed below).
  build_plan        an ATR-based stop, an entry zone and two targets taken from the nearest price levels, with the risk/reward to the first.
  size_position     the quantity a given risk budget allows (arithmetic only; check your lot size with your broker).
  evaluate          all of the above for every instrument: one row per instrument and matched setup.

NO LOOK-AHEAD, FOR THE LOG'S SAKE. A signal dated D may only use data that existed at the close of D. Futures data newer than the price date,
and option data newer than the price date, are therefore NOT used for the verdict or the plan; the signal says so. (This happens right now
whenever the evening's option chain has been collected but that day's daily candle has not yet been published.)

F&O VERDICT VOTES (aligned with the direction: a long wants positive, a short wants negative raw values)
  today's buildup   long buildup +1, short covering +0.5, short buildup -1, long unwinding -0.5
  streak            2 or more days of the same type: +0.5 (long buildup, short covering) or -0.5 (short buildup, long unwinding)
  5-day buildup     price over 5 days moved 1% or more AND futures open interest over 5 days moved 3% or more: +0.5 (price up, open interest up),
                    -0.5 (price down, open interest up), +0.25 (price up, open interest down), -0.25 (price down, open interest down)
  option wall       the wall in the trade direction (call wall above for a long, put wall below for a short) is within 1 ATR of the price: -1
  Verdict: total +1 or more SUPPORTS, -1 or less is AGAINST, otherwise NEUTRAL. No futures data, or data older than 3 days: n/a.
Put/call ratio and skew are shown in the workspace but do not vote: whether a high ratio is bullish or bearish is not settled by anything I have.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

RULES_VERSION = 1

# ---------------------------------------------------------------- thresholds (my choices, untested)
UP_TRENDS = ("strong_up", "up", "turning_up")
DOWN_TRENDS = ("strong_down", "down", "turning_down")
PULLBACK_RSI = (35.0, 55.0)           # a pullback in an uptrend: RSI has cooled to this band
RALLY_RSI = (45.0, 65.0)              # a rally in a downtrend
NEAR_EMA20 = 0.01                     # at or within 1% of the 20-day average, on the pullback side
BREAK_NEAR = 0.005                    # within 0.5% of the 20-day high (low)
BREAK_REL_VOL = 1.5
BREAK_RSI_MAX, BREAKDOWN_RSI_MIN = 80.0, 20.0
LEADER_NEAR = 0.05                    # a leader holds within 5% of its 20-day high
BIAS_MIN = 2.0                        # technical score needed to call a bias long or short
STOP_ATR = 1.5
ZONE_ATR = 0.25                       # entry zone: the close up to 0.25 ATR in the trade direction (do not chase further)
MIN_TARGET_ATR, MAX_T1_ATR, FALLBACK_T1_ATR = 1.0, 5.0, 2.5
T2_MIN_GAP_ATR, MAX_T2_ATR, FALLBACK_T2_STEP_ATR = 0.5, 8.0, 1.5
RR_GOOD, RR_THIN = 1.5, 1.0
VERDICT_LIMIT = 1.0
FO_MAX_LAG_DAYS = 3
FIVE_DAY_PRICE, FIVE_DAY_OI = 0.01, 0.03
WALL_ROOM_ATR = 1.0
LOW_TURNOVER = 1.0e8                  # rupees traded per day on average: under ten crore is flagged
WIDE_STOP_PCT = 0.07
RESTART_SESSIONS = 200

BUILDUP_VOTE = {"long_buildup": 1.0, "short_covering": 0.5, "short_buildup": -1.0, "long_unwinding": -0.5}
TREND_VOTE = {"strong_up": 1.0, "up": 1.0, "turning_up": 0.5, "strong_down": -1.0, "down": -1.0, "turning_down": -0.5}
LEVEL_COLUMNS = ["hh_20", "ll_20", "hh_55", "ll_55"]
VERDICT_RULES = [
    "Today's futures buildup: long buildup +1, short covering +0.5, short buildup -1, long unwinding -0.5 (reversed for a short).",
    "A streak of 2 or more days of the same type adds 0.5 in its direction.",
    "5-day buildup (price moved 1% or more and open interest 3% or more): +0.5 price up with open interest up, -0.5 down with up, +0.25 up with down, -0.25 down with down.",
    "An option wall in the trade direction within 1 ATR of the price: -1.",
    "Total +1 or more SUPPORTS, -1 or less is AGAINST, otherwise NEUTRAL. No futures data, or data older than 3 days or newer than the price date: n/a.",
    "Put/call ratio and skew are shown but do not vote.",
]


# ---------------------------------------------------------------- the setups
@dataclass(frozen=True)
class Setup:
    key: str
    direction: int
    priority: int
    label: str
    rule: str


def _f(r, k) -> float:
    """A number from a row or dictionary; blank, missing and non-numeric all give NaN (unknown)."""
    try:
        v = float(r.get(k))
    except (TypeError, ValueError, AttributeError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def _s(r, k) -> str:
    v = r.get(k) if hasattr(r, "get") else None
    return v if isinstance(v, str) else ""


def _between(x, lo, hi) -> bool:
    return bool(x >= lo and x <= hi)                 # NaN compares False: an unknown value never passes a rule


def r_long_breakout(r) -> bool:
    return (_s(r, "trend_state") in UP_TRENDS and _f(r, "dist_hh20") >= -BREAK_NEAR and _f(r, "rel_volume") >= BREAK_REL_VOL and _f(r, "rsi_14") <= BREAK_RSI_MAX)


def r_short_breakdown(r) -> bool:
    return (_s(r, "trend_state") in DOWN_TRENDS and _f(r, "dist_ll20") <= BREAK_NEAR and _f(r, "rel_volume") >= BREAK_REL_VOL and _f(r, "rsi_14") >= BREAKDOWN_RSI_MIN)


def r_long_pullback(r) -> bool:
    c = _f(r, "close")
    return (_s(r, "trend_state") in ("strong_up", "up") and _f(r, "st_dir") == 1.0 and c > _f(r, "ema_50") and c <= _f(r, "ema_20") * (1 + NEAR_EMA20)
            and _between(_f(r, "rsi_14"), *PULLBACK_RSI))


def r_short_rally(r) -> bool:
    c = _f(r, "close")
    return (_s(r, "trend_state") in ("strong_down", "down") and _f(r, "st_dir") == -1.0 and c < _f(r, "ema_50") and c >= _f(r, "ema_20") * (1 - NEAR_EMA20)
            and _between(_f(r, "rsi_14"), *RALLY_RSI))


def r_long_leader(r) -> bool:
    return (_s(r, "trend_state") == "strong_up" and _s(r, "rs_state") == "leader" and _s(r, "momentum_state") == "strong" and _f(r, "dist_hh20") >= -LEADER_NEAR)


def r_short_laggard(r) -> bool:
    return (_s(r, "trend_state") == "strong_down" and _s(r, "rs_state") == "laggard" and _s(r, "momentum_state") == "weak" and _f(r, "dist_ll20") <= LEADER_NEAR)


def r_long_squeeze(r) -> bool:
    return _s(r, "volatility_state") == "squeeze" and _s(r, "trend_state") in UP_TRENDS and _f(r, "wk_trend") >= 0


def r_short_squeeze(r) -> bool:
    return _s(r, "volatility_state") == "squeeze" and _s(r, "trend_state") in DOWN_TRENDS and _f(r, "wk_trend") <= 0


SETUPS = {s.key: s for s in (
    Setup("long_breakout", 1, 1, "Volume breakout", "uptrend; within 0.5% of the 20-day high (or above it); volume at least 1.5x its 20-day median; RSI at most 80"),
    Setup("long_pullback", 1, 2, "Pullback in uptrend", "strong up or up trend with the Supertrend still up; close above EMA 50 and at most 1% above EMA 20; RSI between 35 and 55"),
    Setup("long_leader", 1, 3, "Leading trend", "strong uptrend, relative-strength leader, strong momentum, within 5% of the 20-day high"),
    Setup("long_squeeze", 1, 4, "Squeeze in uptrend", "Bollinger width in the lowest tenth of the last 120 days, uptrend, weekly trend not down: watch for the expansion"),
    Setup("short_breakdown", -1, 1, "Volume breakdown", "downtrend; within 0.5% of the 20-day low (or below it); volume at least 1.5x; RSI at least 20"),
    Setup("short_rally", -1, 2, "Rally in downtrend", "strong down or down trend with the Supertrend still down; close below EMA 50 and at most 1% below EMA 20; RSI between 45 and 65"),
    Setup("short_laggard", -1, 3, "Lagging trend", "strong downtrend, relative-strength laggard, weak momentum, within 5% of the 20-day low"),
    Setup("short_squeeze", -1, 4, "Squeeze in downtrend", "Bollinger width in the lowest tenth of the last 120 days, downtrend, weekly trend not up"),
)}
RULES = {"long_breakout": r_long_breakout, "long_pullback": r_long_pullback, "long_leader": r_long_leader, "long_squeeze": r_long_squeeze,
         "short_breakdown": r_short_breakdown, "short_rally": r_short_rally, "short_laggard": r_short_laggard, "short_squeeze": r_short_squeeze}
RULES_TEXT = {k: s.rule for k, s in SETUPS.items()}


def matched_setups(r) -> list:
    """Keys of every setup the row satisfies, most important first."""
    return [k for k in sorted(SETUPS, key=lambda k: (SETUPS[k].priority, -SETUPS[k].direction)) if RULES[k](r)]


# ---------------------------------------------------------------- votes
def technical_votes(r) -> dict:
    """The five technical votes and their sum. Positive favours a long, negative a short."""
    wk = _f(r, "wk_trend")
    chg = _f(r, "chg_1d")
    heavy = _s(r, "volume_state") in ("surge", "high")
    votes = {"trend": TREND_VOTE.get(_s(r, "trend_state"), 0.0),
             "weekly": 1.0 if wk > 0 else (-1.0 if wk < 0 else 0.0),
             "momentum": {"strong": 1.0, "weak": -1.0}.get(_s(r, "momentum_state"), 0.0),
             "strength": {"leader": 1.0, "laggard": -1.0}.get(_s(r, "rs_state"), 0.0),
             "volume": (1.0 if chg > 0 else -1.0 if chg < 0 else 0.0) if heavy else 0.0}
    votes["total"] = float(sum(votes.values()))
    return votes


def pick_direction(setup_keys, total: float, choice: str = "Auto") -> tuple:
    """(direction, why) for Stock 360. direction is +1, -1 or None. 'Long' and 'Short' are the user's own choice; 'Auto' follows the most important
    matched setup, then the technical bias, and gives None (with the reason) when there is neither."""
    if choice == "Long":
        return 1, "chosen by you"
    if choice == "Short":
        return -1, "chosen by you"
    if setup_keys:
        st = SETUPS[setup_keys[0]]
        return st.direction, f"follows the setup: {st.label}"
    b = bias_of(total)
    if b != "mixed":
        return (1 if b == "long" else -1), f"follows the technical bias ({b}, score {total:+.1f})"
    return None, f"no setup matched and the technical votes are mixed (score {total:+.1f})"


def bias_of(total: float) -> str:
    return "long" if total >= BIAS_MIN else ("short" if total <= -BIAS_MIN else "mixed")


def opt_ok(r) -> bool:
    """Option data may be used: the chain exists and is not newer than the price date."""
    return bool(r.get("has_options")) and _f(r, "opt_lag_days") >= 0


def fut_ok(r) -> tuple:
    """(usable, reason). Futures data may be used when it exists, is not newer than the price date and is at most 3 days older."""
    if not bool(r.get("has_futures")):
        return False, "No futures data for this instrument."
    lag = _f(r, "fut_lag_days")
    if not math.isfinite(lag):
        return False, "The futures date is unknown, so it is not used."
    if lag < 0:
        return False, "The futures data is newer than the price date, so it is not used (this keeps a logged signal free of hindsight)."
    if lag > FO_MAX_LAG_DAYS:
        return False, f"The futures data is {int(lag)} days older than the price, so it is not used."
    return True, ""


def fo_verdict(r, d: int) -> dict:
    """Whether the F&O data supports (+) or goes against (-) direction d (+1 long, -1 short). Returns verdict, score, used, votes and notes."""
    ok, why = fut_ok(r)
    if not ok:
        return {"verdict": "n/a", "score": float("nan"), "used": False, "votes": [], "notes": [why]}
    votes, notes = [], []
    b = _s(r, "fut_buildup")
    raw = BUILDUP_VOTE.get(b, 0.0)
    if raw:
        votes.append(("buildup", d * raw, f"today's futures buildup is {b.replace('_', ' ')}"))
    streak = _f(r, "fut_streak")
    if raw and streak >= 2:
        votes.append(("streak", d * 0.5 * np.sign(raw), f"{int(streak)} days in a row of {b.replace('_', ' ')}"))
    p5, o5 = _f(r, "ret_5"), _f(r, "fut_oi_chg_5")
    if abs(p5) >= FIVE_DAY_PRICE and abs(o5) >= FIVE_DAY_OI:
        w = 0.5 if o5 > 0 else 0.25
        votes.append(("five_day", d * (1.0 if p5 > 0 else -1.0) * w, f"over 5 days price {p5 * 100:+.1f}% with open interest {o5 * 100:+.1f}%"))
    if opt_ok(r):
        c, atr = _f(r, "close"), _f(r, "atr_14")
        wall = _f(r, "opt_call_wall") if d > 0 else _f(r, "opt_put_wall")
        if atr > 0 and ((d > 0 and wall > c and wall - c < WALL_ROOM_ATR * atr) or (d < 0 and wall < c and c - wall < WALL_ROOM_ATR * atr)):
            votes.append(("wall", -1.0, f"the {'call' if d > 0 else 'put'} wall at {wall:,.2f} is within 1 ATR of the price"))
    elif bool(r.get("has_options")) and _f(r, "opt_lag_days") < 0:
        notes.append("Option data is newer than the price date, so the option walls are not used.")
    score = float(sum(v for _, v, _ in votes))
    verdict = "Supports" if score >= VERDICT_LIMIT else ("Against" if score <= -VERDICT_LIMIT else "Neutral")
    return {"verdict": verdict, "score": score, "used": True, "votes": votes, "notes": notes}


# ---------------------------------------------------------------- the plan
def plan_levels(r, d: int) -> list:
    """Price levels in the trade direction, nearest first: name, price, distance in ATR and in percent. Only levels beyond the close count."""
    c, atr = _f(r, "close"), _f(r, "atr_14")
    if not (c > 0 and atr > 0):
        return []
    cand = []
    if d > 0:
        cand += [("20-day high", _f(r, "hh_20")), ("55-day high", _f(r, "hh_55"))]
        dh = _f(r, "dist_hh_252")
        cand.append(("52-week high", c / (1 + dh) if dh > -1 else float("nan")))
    else:
        cand += [("20-day low", _f(r, "ll_20")), ("55-day low", _f(r, "ll_55"))]
        dl = _f(r, "dist_ll_252")
        cand.append(("52-week low", c / (1 + dl) if dl > -1 else float("nan")))
    if opt_ok(r):
        spot, em = _f(r, "opt_spot"), _f(r, "opt_expected_move_pct")
        cand.append(("call wall" if d > 0 else "put wall", _f(r, "opt_call_wall" if d > 0 else "opt_put_wall")))
        if spot > 0 and em > 0:
            cand.append(("expected-move upper (1 s.d.)" if d > 0 else "expected-move lower (1 s.d.)", spot * (1 + d * em)))
    out = []
    for name, price in cand:
        if math.isfinite(price) and price > 0 and (price - c) * d > 0:
            away = (price - c) * d / atr
            out.append({"name": name, "price": float(price), "atr_away": float(away), "pct_away": float((price / c - 1) * d)})
    out.sort(key=lambda x: (x["atr_away"], x["name"]))
    dedup = []
    for x in out:                                           # the 20-day and 55-day high are often one and the same price: list it once
        if dedup and abs(x["price"] - dedup[-1]["price"]) <= 1e-9 * x["price"]:
            continue
        dedup.append(x)
    return dedup


def build_plan(r, d: int):
    """The trade plan for direction d, or None when the price or the ATR is missing or the stop would not be above zero."""
    c, atr = _f(r, "close"), _f(r, "atr_14")
    if not (c > 0 and atr > 0):
        return None
    risk = STOP_ATR * atr
    stop = c - d * risk
    if stop <= 0:
        return None
    levels = plan_levels(r, d)
    t1_lv = next((x for x in levels if MIN_TARGET_ATR <= x["atr_away"] <= MAX_T1_ATR), None)
    if t1_lv:
        t1, t1_away, t1_src = t1_lv["price"], t1_lv["atr_away"], f"{t1_lv['name']} {t1_lv['price']:,.2f}"
    else:
        t1_away = FALLBACK_T1_ATR
        t1, t1_src = c + d * t1_away * atr, f"{FALLBACK_T1_ATR:g} x ATR (no level between {MIN_TARGET_ATR:g} and {MAX_T1_ATR:g} ATR away)"
    t2_lv = next((x for x in levels if x["atr_away"] >= t1_away + T2_MIN_GAP_ATR and x["atr_away"] <= MAX_T2_ATR), None)
    if t2_lv:
        t2, t2_src = t2_lv["price"], f"{t2_lv['name']} {t2_lv['price']:,.2f}"
    else:
        t2, t2_src = t1 + d * FALLBACK_T2_STEP_ATR * atr, f"first target + {FALLBACK_T2_STEP_ATR:g} x ATR (no further level)"
    rr1, rr2 = abs(t1 - c) / risk, abs(t2 - c) / risk
    room = "Good room" if rr1 >= RR_GOOD else ("Thin room" if rr1 >= RR_THIN else "Poor room")
    lo, hi = (c, c + ZONE_ATR * atr) if d > 0 else (c - ZONE_ATR * atr, c)
    return {"direction": "long" if d > 0 else "short", "entry_low": float(lo), "entry_high": float(hi), "entry_ref": float(c), "stop": float(stop), "t1": float(t1), "t2": float(t2),
            "rr_t1": float(rr1), "rr_t2": float(rr2), "risk": float(risk), "risk_pct": float(risk / c), "t1_source": t1_src, "t2_source": t2_src, "room": room,
            "atr": float(atr), "levels": [x for x in levels if x["atr_away"] <= MAX_T2_ATR + 1.0]}


def size_position(capital, risk_pct, entry, stop, lot_size=None) -> dict:
    """How many shares (and futures lots) a risk budget allows. risk_pct is a percentage of capital (1 means 1%). Arithmetic only."""
    out = {"ok": False, "reason": "", "risk_budget": float("nan"), "risk_per_share": float("nan"), "qty": 0, "lots": None, "lot_qty": None, "value": 0.0,
           "value_pct": float("nan"), "actual_risk": 0.0, "notes": []}
    try:
        capital, risk_pct, entry, stop = float(capital), float(risk_pct), float(entry), float(stop)
    except (TypeError, ValueError):
        out["reason"] = "Capital, risk, entry and stop must be numbers."
        return out
    if not all(math.isfinite(x) for x in (capital, risk_pct, entry, stop)):
        out["reason"] = "Capital, risk, entry and stop must be numbers."
        return out
    if capital <= 0 or not (0 < risk_pct <= 10):
        out["reason"] = "Capital must be above zero and the risk per trade between 0 and 10 percent."
        return out
    if entry <= 0 or stop <= 0 or entry == stop:
        out["reason"] = "Entry and stop must both be above zero and different."
        return out
    budget, per_share = capital * risk_pct / 100.0, abs(entry - stop)
    qty = int(math.floor(budget / per_share))
    out.update(ok=True, risk_budget=budget, risk_per_share=per_share, qty=qty, value=qty * entry, value_pct=qty * entry / capital * 100.0, actual_risk=qty * per_share)
    if qty == 0:
        out["notes"].append(f"One share risks {per_share:,.2f}, above your whole budget of {budget:,.2f}: the budget is too small for this stop.")
    if out["value"] > capital:
        out["notes"].append(f"The position is worth {out['value']:,.0f}, more than your capital of {capital:,.0f}: it needs margin or leverage, or a smaller risk.")
    try:
        ls = float(lot_size)
    except (TypeError, ValueError):
        ls = float("nan")
    if math.isfinite(ls) and ls > 0:
        lots = int(math.floor(qty / ls))
        out.update(lots=lots, lot_qty=int(lots * ls))
        if lots == 0:
            out["notes"].append(f"One lot of {ls:,.0f} risks {ls * per_share:,.0f}, above your budget of {budget:,.0f}: no futures lot fits. Confirm the lot size with your broker; it changes from time to time.")
        else:
            out["notes"].append("Confirm the lot size with your broker; NSE revises it from time to time.")
    return out


# ---------------------------------------------------------------- one direction and the whole universe
def flags_for(r, d: int, plan, verdict, aligned_tech: float) -> list:
    out = []
    rsi = _f(r, "rsi_14")
    if (d > 0 and rsi >= 70) or (d < 0 and rsi <= 30):
        out.append(f"stretched (RSI {rsi:.0f})")
    if aligned_tech < 0:
        out.append("technical votes disagree with the setup")
    if plan is None:
        out.append("no plan (price or ATR missing)")
    else:
        if plan["room"] == "Poor room":
            out.append(f"poor room to the first target (risk/reward {plan['rr_t1']:.1f})")
        if plan["risk_pct"] > WIDE_STOP_PCT:
            out.append(f"wide stop ({plan['risk_pct'] * 100:.1f}% of price)")
    tv = _f(r, "turnover_20")
    if math.isfinite(tv) and tv < LOW_TURNOVER:
        out.append("low liquidity (under 10 crore a day)")
    if _f(r, "px_lag_days") > 0:
        out.append(f"price data {int(_f(r, 'px_lag_days'))} day(s) behind the newest instrument")
    if _f(r, "seg") > 0 and _f(r, "seg_age") < RESTART_SESSIONS:
        out.append("indicators restarted at a demerger: short history")
    for n in verdict["notes"]:
        out.append(n.rstrip("."))
    return out


def analyse(r, d: int) -> dict:
    """Everything for one instrument in one direction: technical votes, F&O verdict, plan, flags and the combined evidence."""
    tech = technical_votes(r)
    aligned = d * tech["total"]
    verdict = fo_verdict(r, d)
    plan = build_plan(r, d)
    fo_part = verdict["score"] if verdict["used"] else 0.0
    return {"direction": "long" if d > 0 else "short", "tech": tech, "tech_aligned": float(aligned), "verdict": verdict, "plan": plan,
            "evidence": float(aligned + fo_part), "flags": flags_for(r, d, plan, verdict, aligned)}


SIGNAL_COLUMNS = ["signal_date", "symbol", "stock_code", "name", "is_index", "has_fno", "lot_size", "setup", "setup_label", "direction", "priority", "tech_score",
                  "tech_aligned", "fo_verdict", "fo_score", "evidence", "close", "entry_low", "entry_high", "stop", "t1", "t2", "rr_t1", "rr_t2", "risk_pct", "t1_source",
                  "t2_source", "room", "atr", "atr_pct", "turnover_20", "rel_volume", "rsi_14", "trend_state", "chg_1d", "flags", "why", "fut_asof", "opt_asof", "rules_version"]


def _day(x):
    t = pd.Timestamp(x) if x is not None and not (isinstance(x, float) and math.isnan(x)) else pd.NaT
    return "" if pd.isna(t) else t.strftime("%Y-%m-%d")


def build_signal(r, key: str) -> dict:
    st = SETUPS[key]
    a = analyse(r, st.direction)
    plan, v = a["plan"], a["verdict"]
    why = [f"{st.label}: {st.rule}"]
    why += [f"{k} vote {x:+.1f}" for k, x in a["tech"].items() if k != "total" and x]
    why += [f"F&O: {t}" for _, _, t in v["votes"]]
    row = {"signal_date": _day(r.get("px_date")), "symbol": r.get("symbol"), "stock_code": r.get("stock_code"), "name": r.get("name"), "is_index": bool(r.get("is_index")),
           "has_fno": bool(r.get("has_fno")), "lot_size": _f(r, "lot_size"), "setup": key, "setup_label": st.label, "direction": a["direction"], "priority": st.priority,
           "tech_score": a["tech"]["total"], "tech_aligned": a["tech_aligned"], "fo_verdict": v["verdict"], "fo_score": v["score"], "evidence": a["evidence"],
           "close": _f(r, "close"), "atr": _f(r, "atr_14"), "atr_pct": _f(r, "atr_pct"), "turnover_20": _f(r, "turnover_20"), "rel_volume": _f(r, "rel_volume"),
           "rsi_14": _f(r, "rsi_14"), "trend_state": _s(r, "trend_state"), "chg_1d": _f(r, "chg_1d"), "flags": "; ".join(a["flags"]), "why": " | ".join(why),
           "fut_asof": _day(r.get("fut_date")) if v["used"] else "", "opt_asof": _day(r.get("opt_date")) if opt_ok(r) else "", "rules_version": RULES_VERSION}
    for k in ("entry_low", "entry_high", "stop", "t1", "t2", "rr_t1", "rr_t2", "risk_pct"):
        row[k] = plan[k] if plan else float("nan")
    row["t1_source"], row["t2_source"], row["room"] = (plan["t1_source"], plan["t2_source"], plan["room"]) if plan else ("", "", "–")
    return row


def prepare(universe: pd.DataFrame, levels: pd.DataFrame | None = None) -> pd.DataFrame:
    """The universe with the price levels merged in and the distances to the 20-day high and low worked out."""
    u = universe.copy()
    u = u.drop(columns=[c for c in LEVEL_COLUMNS if c in u], errors="ignore")
    if levels is not None and len(levels):
        u = u.merge(levels[["stock_code"] + LEVEL_COLUMNS], how="left", on="stock_code")
    else:
        for c in LEVEL_COLUMNS:
            u[c] = np.nan
    close = pd.to_numeric(u["close"], errors="coerce")
    with np.errstate(divide="ignore", invalid="ignore"):
        fallback = pd.to_numeric(u["dist_hh_20"], errors="coerce") if "dist_hh_20" in u else pd.Series(np.nan, index=u.index)
        u["dist_hh20"] = np.where(u["hh_20"] > 0, close / u["hh_20"] - 1.0, fallback)
        u["dist_ll20"] = np.where(u["ll_20"] > 0, close / u["ll_20"] - 1.0, np.nan)
    return u


def evaluate(universe: pd.DataFrame, levels: pd.DataFrame | None = None, include_indices: bool = False) -> pd.DataFrame:
    """One row per instrument and matched setup (see SIGNAL_COLUMNS). Indices are left out unless include_indices."""
    u = prepare(universe, levels)
    if not include_indices and "is_index" in u:
        u = u[~u["is_index"].map(lambda v: False if pd.isna(v) else bool(v))]
    rows = []
    for r in u.to_dict("records"):
        for key in matched_setups(r):
            rows.append(build_signal(r, key))
    out = pd.DataFrame(rows, columns=SIGNAL_COLUMNS)
    return out.sort_values(["evidence", "symbol"], ascending=[False, True], kind="stable").reset_index(drop=True) if len(out) else out


def best_per_stock(signals: pd.DataFrame) -> pd.DataFrame:
    """One row per instrument: the most important setup (breakout before pullback before leader before squeeze), then the higher evidence."""
    if signals.empty:
        return signals
    s = signals.sort_values(["symbol", "priority", "evidence"], ascending=[True, True, False], kind="stable")
    return s.drop_duplicates("symbol", keep="first").sort_values(["evidence", "symbol"], ascending=[False, True], kind="stable").reset_index(drop=True)


def levels_from_history(h: pd.DataFrame) -> pd.DataFrame:
    """The 20- and 55-session high and low of every instrument from its chart history (columns stock_code, ts, high, low and optionally seg).
    Only the current segment counts (a demerger restart makes earlier prices a different level). Blank when fewer sessions exist."""
    cols = ["stock_code"] + LEVEL_COLUMNS
    if h is None or len(h) == 0:
        return pd.DataFrame(columns=cols)
    d = h.copy()
    d["stock_code"] = d["stock_code"].astype(str)
    d = d.sort_values(["stock_code", "ts"], kind="stable")
    if "seg" in d:
        d = d[d["seg"] == d.groupby("stock_code")["seg"].transform("last")]
    rows = []
    for code, g in d.groupby("stock_code", sort=True):
        hi, lo = g["high"].to_numpy(float), g["low"].to_numpy(float)
        def pick(a, n, fn):
            w = a[-n:]
            return float(fn(w)) if len(a) >= n and np.isfinite(w).all() else float("nan")
        rows.append((code, pick(hi, 20, np.max), pick(lo, 20, np.min), pick(hi, 55, np.max), pick(lo, 55, np.min)))
    return pd.DataFrame(rows, columns=cols)
