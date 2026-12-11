"""Option mathematics for the Strategy Desk (roadmap Phase 6): prices, Greeks, implied volatility, payoff at expiry, break-evens, probability of profit, charges and a margin estimate.
Pure functions: no screen, no database, no Breeze, no network. The only dependency is the standard library (numpy is used for the payoff curves).

MODEL. Black-Scholes-Merton with a continuous rate r and dividend yield q (index options and stock options on NSE are European). Time is in years of 365 days to 15:30 on the expiry day.
Prices are per unit; a position's size is in UNITS (lots x lot size). Greeks: delta per 1 of spot; gamma per 1 of spot squared; vega per 1 volatility POINT (1%); theta per CALENDAR DAY; rho per 1% of rate.

WHAT THE NUMBERS ARE NOT. The probability of profit assumes the spot at expiry is lognormal with the volatility you give (a model, not a forecast), ignores charges and assumes the trade is held to expiry. The charges
are an estimate for a trade closed before expiry (see Costs). The margin is a rough guide for defined-risk spreads only; for a naked short option or a future ask your broker's margin calculator.
Lot sizes (NSE, from the January 2026 series): Nifty 65, Bank Nifty 30 (Breeze's code for Nifty Bank is CNXBAN). Stock lot sizes differ and change; type them in.
STT (from 1 April 2026): 0.15% of the premium on the SELL side of options, 0.05% of the price on the sell side of futures.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import numpy as np

RATE = 0.065
IV_MIN, IV_MAX = 1e-4, 6.0
SQRT2 = math.sqrt(2.0)
LOT_SIZES = {"NIFTY": 65, "CNXBAN": 30, "BANKNIFTY": 30}
CALLS, PUTS, FUTS = ("CE", "C", "CALL"), ("PE", "P", "PUT"), ("FUT", "F", "FUTURE")


def norm_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / SQRT2)


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def is_call(kind: str) -> bool:
    k = str(kind).upper()
    if k in CALLS:
        return True
    if k in PUTS:
        return False
    raise ValueError(f"unknown option kind '{kind}' (use CE or PE)")


def years_to_expiry(now: datetime, expiry: date, close: tuple = (15, 30)) -> float:
    """Years (of 365 days) from `now` to the close of the expiry day; 0.0 once it has passed."""
    end = datetime.combine(expiry, time(*close))
    return max((end - now).total_seconds(), 0.0) / (365.0 * 86400.0)


def _d1d2(S, K, T, sigma, r, q):
    vs = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / vs
    return d1, d1 - vs


def bs_price(kind: str, S: float, K: float, T: float, sigma: float, r: float = RATE, q: float = 0.0) -> float:
    """The Black-Scholes-Merton price of a European option. At or after expiry it is the intrinsic value; with no volatility it is the discounted intrinsic value of the forward."""
    call = is_call(kind)
    if S <= 0 or K <= 0:
        raise ValueError("spot and strike must be positive")
    if T <= 0:
        return max(S - K, 0.0) if call else max(K - S, 0.0)
    if sigma <= 0:
        fwd = S * math.exp(-q * T) - K * math.exp(-r * T)
        return max(fwd, 0.0) if call else max(-fwd, 0.0)
    d1, d2 = _d1d2(S, K, T, sigma, r, q)
    if call:
        return S * math.exp(-q * T) * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)
    return K * math.exp(-r * T) * norm_cdf(-d2) - S * math.exp(-q * T) * norm_cdf(-d1)


def bs_greeks(kind: str, S: float, K: float, T: float, sigma: float, r: float = RATE, q: float = 0.0) -> dict:
    """{'price', 'delta', 'gamma', 'theta' (per day), 'vega' (per vol point), 'rho' (per 1% rate)}. At or after expiry: delta is 1, -1 or 0 (in or out of the money), the rest 0."""
    call = is_call(kind)
    price = bs_price(kind, S, K, T, sigma, r, q)
    if T <= 0 or sigma <= 0:
        itm = (S > K) if call else (S < K)
        d = (1.0 if call else -1.0) if itm else 0.0
        return {"price": price, "delta": d, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "rho": 0.0}
    d1, d2 = _d1d2(S, K, T, sigma, r, q)
    eq, er = math.exp(-q * T), math.exp(-r * T)
    pdf = norm_pdf(d1)
    common = -S * eq * pdf * sigma / (2.0 * math.sqrt(T))
    if call:
        delta = eq * norm_cdf(d1)
        theta = common - r * K * er * norm_cdf(d2) + q * S * eq * norm_cdf(d1)
        rho = K * T * er * norm_cdf(d2)
    else:
        delta = eq * (norm_cdf(d1) - 1.0)
        theta = common + r * K * er * norm_cdf(-d2) - q * S * eq * norm_cdf(-d1)
        rho = -K * T * er * norm_cdf(-d2)
    return {"price": price, "delta": delta, "gamma": eq * pdf / (S * sigma * math.sqrt(T)), "theta": theta / 365.0, "vega": S * eq * pdf * math.sqrt(T) / 100.0, "rho": rho / 100.0}


def implied_vol(kind: str, price: float, S: float, K: float, T: float, r: float = RATE, q: float = 0.0, tol: float = 1e-10):
    """The volatility that reproduces `price`, by bisection between 0.01% and 600%. None when there is none: a price at or below the option's value at zero volatility, above its value at 600%, a price that is
    not a number, or no time left."""
    if T <= 0 or price is None or not math.isfinite(price) or S <= 0 or K <= 0:
        return None
    lo, hi = IV_MIN, IV_MAX
    if price <= bs_price(kind, S, K, T, lo, r, q) + 1e-12 or price >= bs_price(kind, S, K, T, hi, r, q):
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if bs_price(kind, S, K, T, mid, r, q) < price:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    return 0.5 * (lo + hi)


def expected_move(spot: float, iv: float, days: float) -> float:
    """One standard deviation of the spot over `days` calendar days: spot x IV x sqrt(days / 365)."""
    return spot * iv * math.sqrt(max(days, 0.0) / 365.0)


# ================================================================ positions
@dataclass(frozen=True)
class Leg:
    kind: str          # 'CE', 'PE' or 'FUT'
    side: int          # +1 bought, -1 sold
    strike: float      # 0 for a future
    price: float       # the premium paid or received per unit, or the futures price
    qty: float         # units (lots x lot size)

    def __post_init__(self):
        if self.side not in (1, -1):
            raise ValueError("side must be +1 (bought) or -1 (sold)")
        if str(self.kind).upper() not in CALLS + PUTS + FUTS:
            raise ValueError(f"unknown leg kind '{self.kind}'")
        if self.qty <= 0:
            raise ValueError("a leg's quantity must be positive")

    @property
    def k(self) -> str:
        return "FUT" if str(self.kind).upper() in FUTS else ("CE" if is_call(self.kind) else "PE")


def leg_payoff(leg: Leg, spots) -> np.ndarray:
    """The profit or loss of one leg at expiry for each spot (premium included)."""
    s = np.asarray(spots, dtype="float64")
    if leg.k == "CE":
        v = np.maximum(s - leg.strike, 0.0) - leg.price
    elif leg.k == "PE":
        v = np.maximum(leg.strike - s, 0.0) - leg.price
    else:
        v = s - leg.price
    return leg.side * leg.qty * v


def strategy_payoff(legs, spots) -> np.ndarray:
    s = np.asarray(spots, dtype="float64")
    out = np.zeros_like(s)
    for leg in legs:
        out = out + leg_payoff(leg, s)
    return out


def knots(legs) -> list:
    """The spots where the payoff line bends: 0 and every strike, ascending."""
    return sorted({0.0} | {float(l.strike) for l in legs if l.k != "FUT" and l.strike > 0})


def tail_slope(legs) -> float:
    """The slope of the payoff for a very high spot: the net number of units long in calls and futures."""
    return float(sum(l.side * l.qty for l in legs if l.k in ("CE", "FUT")))


def net_premium(legs) -> float:
    """Cash at the start: positive for a net credit, negative for a net debit (options only; a future has no premium)."""
    return float(sum(-l.side * l.price * l.qty for l in legs if l.k != "FUT"))


def max_profit_loss(legs) -> tuple:
    """(max profit, max loss) at expiry. +inf profit or -inf loss when the payoff is unbounded (a net long call/future side makes the profit unbounded, a net short one the loss)."""
    ks = knots(legs)
    vals = strategy_payoff(legs, ks)
    sl = tail_slope(legs)
    prof = math.inf if sl > 1e-12 else float(vals.max())
    loss = -math.inf if sl < -1e-12 else float(vals.min())
    return prof, loss


def break_evens(legs) -> list:
    """The spots at expiry where the profit is exactly zero, ascending. The payoff is a straight line between strikes, so each root is found exactly (no search)."""
    ks = knots(legs)
    vals = strategy_payoff(legs, ks)
    sl = tail_slope(legs)
    eps = 1e-9 * max(1.0, float(np.abs(vals).max()))
    roots = []
    zero = [abs(v) <= eps for v in vals]
    for i in range(len(ks)):
        left_flat = i == 0 or zero[i - 1]
        right_flat = (zero[i + 1] if i + 1 < len(ks) else abs(sl) <= 1e-12)
        if zero[i] and ks[i] > 0 and not (left_flat and right_flat):         # a payoff that is zero on both sides has no break-even (a flat line), one that leaves zero or arrives at it has
            roots.append(ks[i])
        if i + 1 < len(ks):
            a, b, va, vb = ks[i], ks[i + 1], vals[i], vals[i + 1]
            if abs(va) > eps and abs(vb) > eps and va * vb < 0:
                roots.append(a + (b - a) * (-va) / (vb - va))
    last = vals[-1]
    if abs(sl) > 1e-12 and abs(last) > eps and (-last / sl) > 0:
        roots.append(ks[-1] + (-last / sl))
    out = []
    for r_ in sorted(roots):
        if not out or abs(r_ - out[-1]) > 1e-7:
            out.append(float(r_))
    return out


def probability_of_profit(legs, S: float, T: float, sigma: float, r: float = RATE, q: float = 0.0) -> float:
    """The chance that the position ends in profit at expiry if the spot is lognormal with volatility `sigma` and the risk-neutral drift: exact, from the break-evens (no sampling).
    A model figure: it ignores charges, and real returns are not lognormal."""
    if T <= 0 or sigma <= 0:
        return 1.0 if float(strategy_payoff(legs, [S])[0]) > 0 else 0.0
    m = math.log(S) + (r - q - 0.5 * sigma * sigma) * T
    s = sigma * math.sqrt(T)
    edges = [0.0] + break_evens(legs) + [math.inf]
    prob = 0.0
    for a, b in zip(edges[:-1], edges[1:]):
        sample = (a + 1.0) * 1.5 if math.isinf(b) else (a + b) / 2.0
        if float(strategy_payoff(legs, [sample])[0]) > 1e-9:
            ca = 0.0 if a <= 0 else norm_cdf((math.log(a) - m) / s)
            cb = 1.0 if math.isinf(b) else norm_cdf((math.log(b) - m) / s)
            prob += cb - ca
    return min(max(prob, 0.0), 1.0)


# ================================================================ charges and margin
@dataclass
class Costs:
    brokerage_per_order: float = 20.0        # your broker's fee per order: set it from your contract note
    stt_option_sell: float = 0.0015          # 0.15% of the premium on the sell side of options (from 1 April 2026)
    stt_future_sell: float = 0.0005          # 0.05% on the sell side of futures (from 1 April 2026)
    other_pct: float = 0.0005                # a rough allowance (exchange fee, GST, stamp duty) on the turnover of both sides: an ASSUMPTION, check your contract note


def estimate_charges(legs, costs: Costs | None = None) -> float:
    """Round-trip charges in rupees for a trade CLOSED BEFORE EXPIRY at its entry prices: two orders per leg, STT on the sell side of each leg, and the rough allowance on both sides' turnover."""
    c = costs or Costs()
    total = 0.0
    for l in legs:
        turnover = l.price * l.qty
        total += 2 * c.brokerage_per_order
        total += turnover * (c.stt_future_sell if l.k == "FUT" else c.stt_option_sell)
        total += 2 * turnover * c.other_pct
    return float(total)


def margin_estimate(legs, spot: float, fut_margin_pct: float = 0.12) -> dict:
    """A rough capital need. Defined-risk positions: the largest loss (plus nothing else: a debit spread's loss is the premium paid, a credit spread's is width minus the credit). Futures alone: a percentage
    of the contract value (editable, NOT the exchange's figure). Anything with an unbounded loss: no number, because the exchange's SPAN margin depends on volatility and the broker's rules."""
    if all(l.k == "FUT" for l in legs):
        notional = sum(abs(l.qty) * spot for l in legs)
        return {"amount": notional * fut_margin_pct, "basis": f"rough: {fut_margin_pct * 100:.0f}% of the contract value (an assumption, not the exchange's figure)"}
    prof, loss = max_profit_loss(legs)
    if math.isinf(loss):
        return {"amount": None, "basis": "unbounded loss: the margin is set by the exchange (SPAN) and your broker; use your broker's margin calculator"}
    return {"amount": abs(loss), "basis": "defined risk: the largest possible loss (brokers may ask for somewhat more; a debit spread's cost is its premium)"}
