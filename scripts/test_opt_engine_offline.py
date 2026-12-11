"""Offline test of core/opt_greeks.py and core/opt_strategy.py (the Strategy Desk's mathematics and picker). No network, no Breeze, no database.

Nothing is checked only against itself. The pricing is checked against textbook values (S=K=100, T=1, r=5%, vol 20%: call 10.4506, put 5.5735, delta 0.6368, gamma 0.01876, vega 0.3752 per point), put-call
parity, and finite differences of the price (so each Greek is checked against the price it should be the slope of). The payoff figures are worked by hand on small positions (a bull call spread, a short
straddle, an iron condor, a future). The probability of profit is checked against an independent closed form built from the normal distribution, and against a brute-force sum over the distribution.
The builders are run on a synthetic chain whose prices ARE Black-Scholes prices at a known volatility, so the right answers are known in advance."""
import math
import sys
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import opt_greeks as G
from core import opt_strategy as S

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
def close(a, b, tol=1e-9): return abs(a - b) <= tol
def raises(fn, exc, text=""):
    try:
        fn()
    except exc as e:
        return text in str(e)
    return False

# independent references (written separately from the module under test)
def N(x): return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))
def ref_price(call, S_, K, T, sig, r, q):
    d1 = (math.log(S_ / K) + (r - q + 0.5 * sig * sig) * T) / (sig * math.sqrt(T)); d2 = d1 - sig * math.sqrt(T)
    return S_ * math.exp(-q * T) * N(d1) - K * math.exp(-r * T) * N(d2) if call else K * math.exp(-r * T) * N(-d2) - S_ * math.exp(-q * T) * N(-d1)
def p_above(x, S_, T, sig, r, q=0.0):
    """P(S_T > x) for a lognormal S_T with the risk-neutral drift."""
    return 1.0 - N((math.log(x / S_) - (r - q - 0.5 * sig * sig) * T) / (sig * math.sqrt(T)))

# ================================================================ 1. the normal distribution and the price
check("THE NORMAL DISTRIBUTION: N(0) = 0.5, N(1.96) = 0.975002, N(-1.96) = 0.024998, N(x) + N(-x) = 1, the density at 0 is 0.398942", lambda: close(G.norm_cdf(0), 0.5) and close(G.norm_cdf(1.96), 0.9750021048517795, 1e-12) and close(G.norm_cdf(-1.96), 1 - 0.9750021048517795, 1e-12)
      and all(close(G.norm_cdf(x) + G.norm_cdf(-x), 1.0, 1e-14) for x in (0.3, 1.1, 4.0)) and close(G.norm_pdf(0), 0.3989422804014327, 1e-14))
check("THE TEXTBOOK VALUES (S = K = 100, T = 1, r = 5%, vol 20%, no dividend): call 10.4506, put 5.5735", lambda: round(G.bs_price("CE", 100, 100, 1, 0.2, 0.05), 4) == 10.4506 and round(G.bs_price("PE", 100, 100, 1, 0.2, 0.05), 4) == 5.5735)
mx = max(abs(G.bs_price(k, s, K, T, v, 0.06, q) - ref_price(k == "CE", s, K, T, v, 0.06, q)) for k in ("CE", "PE") for s in (80, 100, 120) for K in (90, 100, 110) for T in (0.05, 0.5, 2) for v in (0.1, 0.3, 0.8) for q in (0, 0.02))
check("THE PRICE AGREES WITH AN INDEPENDENT FORMULA at 216 combinations (calls and puts, in/at/out of the money, 3 maturities, 3 volatilities, with and without a dividend yield) to 1e-12", lambda: mx < 1e-12)
check("PUT-CALL PARITY holds: C - P = S e^(-qT) - K e^(-rT) for every combination of spot, strike, time, volatility and dividend tried", lambda: all(close(G.bs_price("CE", s, K, T, v, 0.065, q) - G.bs_price("PE", s, K, T, v, 0.065, q), s * math.exp(-q * T) - K * math.exp(-0.065 * T), 1e-9) for s in (80, 100, 125) for K in (90, 100, 130) for T in (0.02, 0.4, 1.5) for v in (0.1, 0.5) for q in (0, 0.03)))
check("THE KIND IS READ LENIENTLY: 'CE', 'ce', 'C', 'Call' are calls and 'PE', 'P', 'put' are puts; anything else is an error", lambda: all(close(G.bs_price(k, 100, 100, 1, 0.2, 0.05), 10.450583572185565, 1e-9) for k in ("CE", "ce", "C", "Call", "CALL")) and all(close(G.bs_price(k, 100, 100, 1, 0.2, 0.05), 5.573526022256971, 1e-9) for k in ("PE", "P", "put")) and raises(lambda: G.bs_price("XX", 100, 100, 1, 0.2, 0.05), ValueError, "unknown option kind"))
check("AT EXPIRY the price is the intrinsic value (call 100 at spot 110: 10; put: 0; and the reverse below), and a negative time is the same; with zero volatility it is the discounted intrinsic value of the forward", lambda: G.bs_price("CE", 110, 100, 0, 0.2) == 10 and G.bs_price("PE", 110, 100, 0, 0.2) == 0 and G.bs_price("PE", 90, 100, -1, 0.2) == 10 and G.bs_price("CE", 90, 100, 0, 0.2) == 0
      and close(G.bs_price("CE", 110, 100, 1, 0.0, 0.05, 0.0), 110 - 100 * math.exp(-0.05)) and G.bs_price("PE", 110, 100, 1, 0.0, 0.05) == 0.0)
check("a non-positive spot or strike is refused (it has no logarithm), not turned into a number", lambda: raises(lambda: G.bs_price("CE", 0, 100, 1, 0.2), ValueError, "must be positive") and raises(lambda: G.bs_price("CE", 100, -5, 1, 0.2), ValueError, "must be positive"))
check("THE PRICE RISES WITH VOLATILITY (calls and puts) and a deep out-of-the-money option is worth almost nothing, a deep in-the-money one almost its intrinsic value", lambda: all(G.bs_price(k, 100, 100, 0.5, v2) > G.bs_price(k, 100, 100, 0.5, v1) for k in ("CE", "PE") for v1, v2 in ((0.1, 0.2), (0.2, 0.5))) and G.bs_price("CE", 100, 200, 0.1, 0.2) < 1e-6 and abs(G.bs_price("CE", 200, 100, 0.01, 0.2, 0.0) - 100) < 1e-6)

# ================================================================ 2. the Greeks against the price
g = G.bs_greeks("CE", 100, 100, 1, 0.2, 0.05)
check("THE TEXTBOOK GREEKS of that call: delta 0.6368, gamma 0.01876, vega 0.3752 per volatility point, theta -0.01757 per day, rho 0.5323 per 1% of rate; the put's delta is -0.3632", lambda: round(g["delta"], 4) == 0.6368 and round(g["gamma"], 5) == 0.01876 and round(g["vega"], 4) == 0.3752 and round(g["theta"], 5) == -0.01757 and round(g["rho"], 4) == 0.5323 and round(G.bs_greeks("PE", 100, 100, 1, 0.2, 0.05)["delta"], 4) == -0.3632)
def fd(kind, S_, K, T, v, r, q):
    P = lambda s_=S_, T_=T, v_=v, r_=r: ref_price(kind == "CE", s_, K, T_, v_, r_, q)
    h, hv, hr, ht = S_ * 1e-4, 1e-5, 1e-6, 1e-6
    return {"delta": (P(s_=S_ + h) - P(s_=S_ - h)) / (2 * h), "gamma": (P(s_=S_ + h) - 2 * P() + P(s_=S_ - h)) / h ** 2, "vega": (P(v_=v + hv) - P(v_=v - hv)) / (2 * hv) / 100,
            "theta": -(P(T_=T + ht) - P(T_=T - ht)) / (2 * ht) / 365, "rho": (P(r_=r + hr) - P(r_=r - hr)) / (2 * hr) / 100}
worst = 0.0
for kind in ("CE", "PE"):
    for (S_, K, T, v, q) in ((100, 100, 0.5, 0.2, 0.0), (110, 100, 0.1, 0.3, 0.02), (90, 100, 1.0, 0.15, 0.0), (25800, 25900, 7 / 365, 0.15, 0.01)):
        a, b = G.bs_greeks(kind, S_, K, T, v, 0.065, q), fd(kind, S_, K, T, v, 0.065, q)
        for k in ("delta", "gamma", "vega", "theta", "rho"):
            worst = max(worst, abs(a[k] - b[k]) / max(abs(b[k]), 1e-4))
check("EACH GREEK IS THE SLOPE OF THE PRICE it should be: delta, gamma, vega, theta and rho match finite differences of an independent price at 8 cases (calls and puts, near and far expiry, with a dividend) to within 1e-4 relative", lambda: worst < 1e-4)
check("THE SIGNS: a call's delta is between 0 and 1 and a put's between -1 and 0; gamma and vega are positive; a long option's theta is negative; a call's rho is positive and a put's negative; at-the-money gamma is the largest", lambda: all(0 < G.bs_greeks("CE", 100, K, 0.5, 0.2)["delta"] < 1 and -1 < G.bs_greeks("PE", 100, K, 0.5, 0.2)["delta"] < 0 and G.bs_greeks("CE", 100, K, 0.5, 0.2)["gamma"] > 0 and G.bs_greeks("PE", 100, K, 0.5, 0.2)["vega"] > 0
      and G.bs_greeks("CE", 100, K, 0.5, 0.2, 0.0)["theta"] < 0 and G.bs_greeks("CE", 100, K, 0.5, 0.2)["rho"] > 0 and G.bs_greeks("PE", 100, K, 0.5, 0.2)["rho"] < 0 for K in (80, 100, 120)) and G.bs_greeks("CE", 100, 100, 0.1, 0.2)["gamma"] > G.bs_greeks("CE", 100, 130, 0.1, 0.2)["gamma"])
check("AT EXPIRY the Greeks collapse: an in-the-money call has delta 1 and a put -1, out of the money 0, and gamma, theta, vega and rho are all 0", lambda: G.bs_greeks("CE", 110, 100, 0, 0.2)["delta"] == 1.0 and G.bs_greeks("PE", 90, 100, 0, 0.2)["delta"] == -1.0 and G.bs_greeks("CE", 90, 100, 0, 0.2)["delta"] == 0.0 and all(G.bs_greeks("CE", 110, 100, 0, 0.2)[k] == 0.0 for k in ("gamma", "theta", "vega", "rho")))
check("a put's delta equals the call's minus e^(-qT) (the parity of deltas), and the call and put share the same gamma and vega", lambda: all(close(G.bs_greeks("CE", 100, K, 0.4, 0.25, 0.065, 0.02)["delta"] - G.bs_greeks("PE", 100, K, 0.4, 0.25, 0.065, 0.02)["delta"], math.exp(-0.02 * 0.4), 1e-12) and close(G.bs_greeks("CE", 100, K, 0.4, 0.25)["gamma"], G.bs_greeks("PE", 100, K, 0.4, 0.25)["gamma"], 1e-14) and close(G.bs_greeks("CE", 100, K, 0.4, 0.25)["vega"], G.bs_greeks("PE", 100, K, 0.4, 0.25)["vega"], 1e-14) for K in (90, 100, 110)))

# ================================================================ 3. implied volatility
bad_rt = 0.0
for kind in ("CE", "PE"):
    for K in (90, 100, 110):
        for sig in (0.05, 0.2, 0.6, 1.5):
            for T in (0.02, 0.5, 2.0):
                p = G.bs_price(kind, 100, K, T, sig, 0.065, 0.01)
                iv = G.implied_vol(kind, p, 100, K, T, 0.065, 0.01)
                vega = G.bs_greeks(kind, 100, K, T, sig, 0.065, 0.01)["vega"]
                if vega > 1e-6:
                    bad_rt = max(bad_rt, 1.0 if iv is None else abs(iv - sig))             # where the price depends on the volatility, the volatility must come back
                elif iv is not None:
                    bad_rt = max(bad_rt, 1.0 if abs(G.bs_price(kind, 100, K, T, iv, 0.065, 0.01) - p) > 1e-8 else 0.0)      # where it does not, any answer must at least reproduce the price
check("IMPLIED VOLATILITY ROUND-TRIPS: pricing at a known volatility and solving for it returns that volatility to within 1e-6, for the 68 of 72 combinations where the price depends on it (the other 4 are deep in or out of the money days from expiry at low volatility, where vega is 0 and no volatility can be recovered)", lambda: bad_rt < 1e-6)
S0, K0, T0 = 25800.0, 25800.0, 7 / 365
check("WHEN THE PRICE DOES NOT DEPEND ON THE VOLATILITY (a call struck 10% in the money, 7 days from expiry, at 5% volatility, vega 0) the solver gives None rather than an arbitrary number: a price of zero and a price at the intrinsic value are both unrecoverable", lambda: G.implied_vol("CE", G.bs_price("CE", 100, 90, 0.02, 0.05, 0.065, 0.01), 100, 90, 0.02, 0.065, 0.01) is None and G.implied_vol("CE", 0.0, 100, 110, 0.02, 0.065, 0.01) is None)
check("a REAL-SIZED CASE (Nifty 25,800, the 25,800 call, 7 days, 15%): the solved volatility is 0.15 to 1e-8", lambda: close(G.implied_vol("CE", G.bs_price("CE", S0, K0, T0, 0.15, 0.065), S0, K0, T0, 0.065), 0.15, 1e-8))
intr = max(100 - 90 * math.exp(-0.065 * 0.5), 0)
check("NO VOLATILITY EXISTS for a price at or below the option's zero-volatility value (an arbitrage), a price above its value at 600%, a zero or negative price, NaN or None, and an expired option: each gives None, never a wrong number",
      lambda: G.implied_vol("CE", 100 - 90 * math.exp(-0.065 * 0.5) - 0.01, 100, 90, 0.5) is None and G.implied_vol("CE", 100.0, 100, 90, 0.5) is None and G.implied_vol("CE", 0.0, 100, 150, 0.5) is None and G.implied_vol("CE", -1.0, 100, 100, 0.5) is None
      and G.implied_vol("CE", float("nan"), 100, 100, 0.5) is None and G.implied_vol("CE", None, 100, 100, 0.5) is None and G.implied_vol("CE", 5.0, 100, 100, 0.0) is None and G.implied_vol("CE", 5.0, 0, 100, 0.5) is None)
check("EXPECTED MOVE: spot x IV x sqrt(days / 365): 25,800 at 15% over 5 days is 452.95 (hand: 3,870 x 0.117041); zero days and negative days give 0", lambda: close(G.expected_move(25800, 0.15, 5), 3870 * math.sqrt(5 / 365), 1e-9) and round(G.expected_move(25800, 0.15, 5), 2) == 452.95 and G.expected_move(25800, 0.15, 0) == 0.0 and G.expected_move(25800, 0.15, -3) == 0.0)
check("TIME TO EXPIRY: from Friday 11 Dec 16:10 to the close of Tuesday 15 Dec (15:30) is 95 h 20 min = 343,200 s = 0.010883 years; at the close itself and after it, 0.0", lambda: close(G.years_to_expiry(datetime(2026, 12, 11, 16, 10), date(2026, 12, 15)), 343200 / (365 * 86400), 1e-12) and G.years_to_expiry(datetime(2026, 12, 15, 15, 30), date(2026, 12, 15)) == 0.0 and G.years_to_expiry(datetime(2026, 12, 16, 9, 0), date(2026, 12, 15)) == 0.0)

# ================================================================ 4. payoffs, worked by hand
L = G.Leg
long_call = L("CE", 1, 100, 5, 10)
check("A LONG CALL (strike 100, premium 5, 10 units): -50 at spots 90 and 100, +50 at 110, +150 at 120 (hand: (max(S-100,0) - 5) x 10)", lambda: list(G.leg_payoff(long_call, [90, 100, 110, 120])) == [-50, -50, 50, 150])
check("A SHORT PUT (strike 100, premium 3, 4 units): +12 at spots 100 and 110, +2... at 99: (3 - 1) x 4 = +8, at 90: (3 - 10) x 4 = -28", lambda: list(G.leg_payoff(L("PE", -1, 100, 3, 4), [110, 100, 99, 90])) == [12, 12, 8, -28])
check("A LONG FUTURE bought at 100 (5 units): -50 at 90, 0 at 100, +100 at 120; a SHORT future the opposite", lambda: list(G.leg_payoff(L("FUT", 1, 0, 100, 5), [90, 100, 120])) == [-50, 0, 100] and list(G.leg_payoff(L("FUT", -1, 0, 100, 5), [90, 100, 120])) == [50, 0, -100])
check("a leg refuses nonsense: a side other than +1/-1, a quantity of 0 or less, an unknown kind", lambda: raises(lambda: L("CE", 2, 100, 5, 1), ValueError, "side") and raises(lambda: L("CE", 1, 100, 5, 0), ValueError, "quantity") and raises(lambda: L("XX", 1, 100, 5, 1), ValueError, "unknown leg kind"))
bcs = [L("CE", 1, 100, 5, 10), L("CE", -1, 110, 2, 10)]
check("A BULL CALL SPREAD (long 100 call at 5, short 110 call at 2, 10 units), by hand: net cash -30 (a debit); largest loss -30 (spot at or below 100); largest profit +70 ((10 - 3) x 10, spot at or above 110); the single break-even is 103 (100 + the 3 paid)",
      lambda: G.net_premium(bcs) == -30 and G.max_profit_loss(bcs) == (70.0, -30.0) and G.break_evens(bcs) == [103.0] and list(G.strategy_payoff(bcs, [90, 103, 110, 200])) == [-30, 0, 70, 70])
straddle = [L("CE", -1, 100, 4, 1), L("PE", -1, 100, 3, 1)]
check("A SHORT STRADDLE at 100 (credit 4 + 3), by hand: net cash +7; largest profit 7 (at spot 100); the loss is UNBOUNDED (-inf: two short sides, the call side unbounded); break-evens 93 and 107", lambda: G.net_premium(straddle) == 7 and G.max_profit_loss(straddle) == (7.0, -math.inf) and G.break_evens(straddle) == [93.0, 107.0])
condor = [L("PE", -1, 95, 2, 1), L("PE", 1, 90, 0.5, 1), L("CE", -1, 105, 2, 1), L("CE", 1, 110, 0.5, 1)]
check("AN IRON CONDOR (short 95 put at 2, long 90 put at 0.5, short 105 call at 2, long 110 call at 0.5), by hand: credit 3; largest profit 3; largest loss -2 (width 5 minus the credit); break-evens 92 (95 - 3) and 108 (105 + 3); everything is bounded",
      lambda: close(G.net_premium(condor), 3.0) and G.max_profit_loss(condor) == (3.0, -2.0) and [round(x, 9) for x in G.break_evens(condor)] == [92.0, 108.0] and G.tail_slope(condor) == 0.0)
check("A LONG CALL: the loss is the premium (-50), the profit is UNBOUNDED (+inf), the break-even is 105; A SHORT CALL: the profit is the premium, the loss is unbounded; A LONG PUT: the loss is the premium, the profit finite (strike minus premium, at spot 0)",
      lambda: G.max_profit_loss([long_call]) == (math.inf, -50.0) and G.break_evens([long_call]) == [105.0] and G.max_profit_loss([L("CE", -1, 100, 5, 10)]) == (50.0, -math.inf) and G.max_profit_loss([L("PE", 1, 100, 4, 1)]) == (96.0, -4.0) and G.break_evens([L("PE", 1, 100, 4, 1)]) == [96.0])
check("A LONG FUTURE has an unbounded profit; its largest loss is at spot 0 (price x units = -500); its break-even is its price; a SHORT future has an unbounded loss; a future has no premium (net cash 0)", lambda: G.max_profit_loss([L("FUT", 1, 0, 100, 5)]) == (math.inf, -500.0) and G.break_evens([L("FUT", 1, 0, 100, 5)]) == [100.0] and G.max_profit_loss([L("FUT", -1, 0, 100, 5)])[1] == -math.inf and G.net_premium([L("FUT", 1, 0, 100, 5)]) == 0.0)
check("A PERFECT HEDGE (a long and a short of the same call at the same price) is flat zero: profit 0, loss 0 and NO break-even (a flat line has none); a flat positive line (long call at 1, short call at 5 at the same strike: +4 everywhere) has none either", lambda: G.max_profit_loss([L("CE", 1, 100, 5, 1), L("CE", -1, 100, 5, 1)]) == (0.0, 0.0) and G.break_evens([L("CE", 1, 100, 5, 1), L("CE", -1, 100, 5, 1)]) == [] and G.break_evens([L("CE", 1, 100, 1, 1), L("CE", -1, 100, 5, 1)]) == [])
check("A BREAK-EVEN THAT IS EXACTLY A STRIKE is found once: long the 100 call at 5, short the 105 call at 0 (qty 1): the payoff is -5 up to 100, rises to 0 at 105 and stays 0 beyond: one break-even, 105; and a payoff that is 0 up to 100 and then rises (long 100 call at 0, short 110 call at 0) has its break-even at 100", lambda: G.break_evens([L("CE", 1, 100, 5, 1), L("CE", -1, 105, 0, 1)]) == [105.0] and G.break_evens([L("CE", 1, 100, 0, 1), L("CE", -1, 110, 0, 1)]) == [100.0])
check("A STRADDLE LONG (call 100 at 4, put 100 at 3): break-evens 93 and 107 and the loss is bounded at -7; the profit is unbounded", lambda: G.break_evens([L("CE", 1, 100, 4, 1), L("PE", 1, 100, 3, 1)]) == [93.0, 107.0] and G.max_profit_loss([L("CE", 1, 100, 4, 1), L("PE", 1, 100, 3, 1)]) == (math.inf, -7.0))
check("the knots are 0 and the strikes, ascending, with no duplicates and no futures strike; the tail slope is the net units long in calls and futures (a short call and a long future of equal size cancel)", lambda: G.knots(condor) == [0.0, 90.0, 95.0, 105.0, 110.0] and G.knots([L("FUT", 1, 0, 100, 1)]) == [0.0] and G.tail_slope([L("CE", -1, 100, 5, 3), L("FUT", 1, 0, 100, 3)]) == 0.0 and G.tail_slope([L("CE", 1, 100, 5, 3), L("PE", 1, 100, 5, 3)]) == 3.0)

# ================================================================ 5. the probability of profit, against independent formulas
Sx, Tx, sg, rx = 100.0, 0.25, 0.30, 0.05
lc = [L("CE", 1, 100, 10, 1)]
check("A LONG CALL'S PROBABILITY OF PROFIT is P(S_T > strike + premium) = N(d): strike 100, premium 10, spot 100, 3 months, 30%: matches the closed form built from the normal distribution to 1e-9", lambda: close(G.probability_of_profit(lc, Sx, Tx, sg, rx), p_above(110, Sx, Tx, sg, rx), 1e-9) and 0.25 < G.probability_of_profit(lc, Sx, Tx, sg, rx) < 0.45)
sp = [L("PE", -1, 100, 6, 1)]
check("A SHORT PUT'S is P(S_T > strike - credit) = P(S_T > 94)", lambda: close(G.probability_of_profit(sp, Sx, Tx, sg, rx), p_above(94, Sx, Tx, sg, rx), 1e-9))
bcs2 = [L("CE", 1, 100, 6, 1), L("CE", -1, 110, 2, 1)]
ic2 = [L("PE", -1, 90, 2, 1), L("PE", 1, 85, 0.5, 1), L("CE", -1, 110, 2, 1), L("CE", 1, 115, 0.5, 1)]
check("A BULL CALL SPREAD'S is P(S_T > its break-even 104); AN IRON CONDOR'S is P(lower break-even < S_T < upper) = P(S_T > 87) - P(S_T > 113) (credit 3: break-evens 90 - 3 and 110 + 3): both match the closed forms", lambda: close(G.probability_of_profit(bcs2, Sx, Tx, sg, rx), p_above(104, Sx, Tx, sg, rx), 1e-9) and close(G.probability_of_profit(ic2, Sx, Tx, sg, rx), p_above(87, Sx, Tx, sg, rx) - p_above(113, Sx, Tx, sg, rx), 1e-9))
def brute(legs, S_, T, v, r_, q=0.0, n=400001):
    z = np.linspace(-9, 9, n); w = np.exp(-0.5 * z * z) / math.sqrt(2 * math.pi) * (z[1] - z[0])
    spots = np.exp(math.log(S_) + (r_ - q - 0.5 * v * v) * T + v * math.sqrt(T) * z)
    return float(w[G.strategy_payoff(legs, spots) > 0].sum())
check("A BRUTE-FORCE SUM over the whole distribution (400,001 points) agrees with the exact figure to 1e-4 for a three-legged, odd-shaped position (a ratio spread: long 1 call at 100, short 2 calls at 110, long 1 call at 125)", lambda: (lambda legs: abs(G.probability_of_profit(legs, 100, 0.3, 0.25, 0.06) - brute(legs, 100, 0.3, 0.25, 0.06)) < 1e-4)([L("CE", 1, 100, 8, 1), L("CE", -1, 110, 3.5, 2), L("CE", 1, 125, 0.4, 1)]))
check("PROBABILITY LIMITS: a position that is +4 everywhere (long a call at 1, short the same call at 5) has probability exactly 1.0; one that is -1 everywhere (long at 6, short at 5) exactly 0.0; every probability stays within 0 and 1", lambda: G.probability_of_profit([L("CE", 1, 100, 1, 1), L("CE", -1, 100, 5, 1)], 100, 0.25, 0.3, 0.05) == 1.0 and G.probability_of_profit([L("CE", 1, 100, 6, 1), L("CE", -1, 100, 5, 1)], 100, 0.25, 0.3, 0.05) == 0.0 and all(0.0 <= G.probability_of_profit(lg, 100, 0.25, 0.3, 0.05) <= 1.0 for lg in (condor, straddle, bcs, [long_call])))
check("with no time left or no volatility the probability is 1 or 0 by the payoff at today's spot (a call 100 bought at 5 with spot 110: 1; spot 103: 0)", lambda: G.probability_of_profit([L("CE", 1, 100, 5, 1)], 110, 0, 0.3) == 1.0 and G.probability_of_profit([L("CE", 1, 100, 5, 1)], 103, 0.1, 0.0) == 0.0)
check("a HIGHER VOLATILITY widens the distribution: a short strangle's probability of profit falls as volatility rises, and a long straddle's rises", lambda: G.probability_of_profit(condor, 100, 0.1, 0.1, 0.05) > G.probability_of_profit(condor, 100, 0.1, 0.4, 0.05) and G.probability_of_profit([L("CE", 1, 100, 4, 1), L("PE", 1, 100, 3, 1)], 100, 0.1, 0.1, 0.05) < G.probability_of_profit([L("CE", 1, 100, 4, 1), L("PE", 1, 100, 3, 1)], 100, 0.1, 0.4, 0.05))

# ================================================================ 6. charges and margin
c0 = G.Costs()
check("THE STT RATES are the ones in force since 1 April 2026: 0.15% of the premium on the sell side of options, 0.05% on the sell side of futures; the default brokerage is 20 per order", lambda: c0.stt_option_sell == 0.0015 and c0.stt_future_sell == 0.0005 and c0.brokerage_per_order == 20.0)
check("CHARGES BY HAND for the bull call spread (qty 10: premiums 5 and 2): brokerage 2 legs x 2 orders x 20 = 80; STT 0.15% of 50 + 0.15% of 20 = 0.105; other 2 x turnover x 0.05% = 0.05 + 0.02 = 0.07; total 80.175", lambda: close(G.estimate_charges(bcs), 80.175, 1e-9))
check("...and for a future bought at 100 (5 units): brokerage 40 + STT 0.05% of 500 = 0.25 + other 2 x 500 x 0.05% = 0.5 = 40.75; custom costs are used (brokerage 0 and no other: only the STT remains: 0.25)", lambda: close(G.estimate_charges([L("FUT", 1, 0, 100, 5)]), 40.75, 1e-9) and close(G.estimate_charges([L("FUT", 1, 0, 100, 5)], G.Costs(0, 0.0015, 0.0005, 0.0)), 0.25, 1e-9))
check("MARGIN: a defined-risk spread needs its largest loss (30 for the bull call spread; 2 for the condor); a future needs 12% of its contract value (5 x 100 x 0.12 = 60, long or short); a naked short option has NO number and says why", lambda: G.margin_estimate(bcs, 100)["amount"] == 30.0 and close(G.margin_estimate(condor, 100)["amount"], 2.0) and close(G.margin_estimate([L("FUT", 1, 0, 100, 5)], 100)["amount"], 60.0) and close(G.margin_estimate([L("FUT", -1, 0, 100, 5)], 100)["amount"], 60.0)
      and G.margin_estimate(straddle, 100)["amount"] is None and "SPAN" in G.margin_estimate(straddle, 100)["basis"] and G.margin_estimate([L("FUT", 1, 0, 100, 5)], 100, 0.2)["amount"] == 100.0)
check("the lot sizes the desk knows are Nifty 65 and Bank Nifty 30 (also under Breeze's code CNXBAN)", lambda: G.LOT_SIZES == {"NIFTY": 65, "CNXBAN": 30, "BANKNIFTY": 30})

# ================================================================ 7. the picker
def pick(**kw): return S.pick_strategy(S.Context(**kw))
check("IV STATE FROM THE IV RANK: 60 and above is high, 30 and below is low, in between normal (60 -> high, 59.99 -> normal, 30 -> low, 30.01 -> normal); the rank wins over everything else", lambda: S.pick_iv_state(0.2, iv_rank=60) == "high" and S.pick_iv_state(0.2, iv_rank=59.99) == "normal" and S.pick_iv_state(0.2, iv_rank=30) == "low" and S.pick_iv_state(0.2, iv_rank=30.01) == "normal" and S.pick_iv_state(0.2, iv_rank=10, vix=5, realised_vol=0.05) == "low")
check("WITHOUT A RANK the at-the-money IV is compared with the realised volatility (ratio 1.25 high, 1.15 normal, 0.95 normal, 0.85 low), and failing that with India VIX in points (16 against 12 high, 14 against 14 normal, 12 against 14 low); nothing to compare with is 'unknown'",
      lambda: S.pick_iv_state(0.25, realised_vol=0.2) == "high" and S.pick_iv_state(0.23, realised_vol=0.2) == "normal" and S.pick_iv_state(0.19, realised_vol=0.2) == "normal" and S.pick_iv_state(0.17, realised_vol=0.2) == "low" and S.pick_iv_state(0.16, vix=12) == "high" and S.pick_iv_state(0.14, vix=14) == "normal"
      and S.pick_iv_state(0.12, vix=14) == "low" and S.pick_iv_state(None) == "unknown" and S.pick_iv_state(0.2) == "unknown" and S.pick_iv_state(float("nan"), realised_vol=0.2) == "unknown" and S.pick_iv_state(0.2, realised_vol=0.0, vix=None) == "unknown")
check("RULE R1: conflicting signals, or a volatile regime, give NO TRADE - whatever else is true (a strong buy with low IV and a long-buildup streak still gives no trade when the regime is volatile or the signals conflict)", lambda: pick(conflict=True, iv_state="low", regime="trending", signal="strong_buy", buildup="long_buildup", streak=9).name == "no_trade" and pick(regime="volatile", iv_state="low", signal="strong_buy", buildup="long_buildup", streak=9).name == "no_trade"
      and pick(regime="volatile").rule == "R1" and "volatile" in pick(regime="volatile").reasons[0] and "conflict" in pick(conflict=True).reasons[0])
check("RULE R2: TRENDING + a strong signal + the matching buildup for at least 3 days gives FUTURES with a strict stop (long on a strong buy with a long buildup, short on a strong sell with a short buildup); with a streak of 2, a mismatched buildup, a plain 'buy', or a range-bound regime it does NOT",
      lambda: pick(regime="trending", signal="strong_buy", buildup="long_buildup", streak=3).name == "futures_long" and pick(regime="trending", signal="strong_sell", buildup="short_buildup", streak=5).name == "futures_short" and pick(regime="trending", signal="strong_buy", buildup="long_buildup", streak=2).name == "no_trade"
      and pick(regime="trending", signal="strong_buy", buildup="short_covering", streak=5).name == "no_trade" and pick(regime="trending", signal="buy", buildup="long_buildup", streak=5).name == "no_trade" and pick(regime="range_bound", signal="strong_buy", buildup="long_buildup", streak=5).name == "no_trade"
      and "stop is mandatory" in " ".join(pick(regime="trending", signal="strong_buy", buildup="long_buildup", streak=3).cautions) and pick(regime="trending", signal="strong_buy", buildup="long_buildup", streak=3).rule == "R2")
check("RULE R3: LOW IV + a strong signal gives a DEBIT SPREAD, not a naked option (bull call spread on a strong buy, bear put spread on a strong sell); low IV with only a 'buy', or normal IV with a strong buy, gives no trade", lambda: pick(iv_state="low", signal="strong_buy").name == "bull_call_spread" and pick(iv_state="low", signal="strong_sell").name == "bear_put_spread" and pick(iv_state="low", signal="strong_buy").family == "debit_spread"
      and pick(iv_state="low", signal="buy").name == "no_trade" and pick(iv_state="normal", signal="strong_buy").name == "no_trade" and pick(iv_state="low", signal="strong_buy").rule == "R3")
check("RULE R4: HIGH IV + a RANGE-BOUND regime gives a CREDIT SPREAD: an iron condor on a neutral signal, a bull put spread on a buy or strong buy, a bear call spread on a sell or strong sell; high IV in a trending regime gives no trade",
      lambda: pick(iv_state="high", regime="range_bound", signal="neutral").name == "iron_condor" and pick(iv_state="high", regime="range_bound", signal="buy").name == "bull_put_spread" and pick(iv_state="high", regime="range_bound", signal="strong_buy").name == "bull_put_spread"
      and pick(iv_state="high", regime="range_bound", signal="sell").name == "bear_call_spread" and pick(iv_state="high", regime="range_bound", signal="strong_sell").name == "bear_call_spread" and pick(iv_state="high", regime="trending", signal="neutral").name == "no_trade" and pick(iv_state="high", regime="range_bound").family == "credit_spread")
check("PRECEDENCE: futures (R2) beat the low-IV debit spread when both apply; no data at all gives 'no trade' with the reason spelled out", lambda: pick(iv_state="low", regime="trending", signal="strong_buy", buildup="long_buildup", streak=4).name == "futures_long" and pick().name == "no_trade" and "No rule of the table applies" in pick().reasons[0])
check("EVERY ANSWER CARRIES THE WARNING that the rules are untested and advisory (roadmap principle 4), and an unknown IV level is said to disable the IV rules; the answer is always a key the builders know or 'no_trade'", lambda: all("Untested rule" in pick(**kw).cautions[0] for kw in ({}, {"conflict": True}, {"iv_state": "low", "signal": "strong_buy"}, {"regime": "trending", "signal": "strong_buy", "buildup": "long_buildup", "streak": 3})) and "IV level is unknown" in " ".join(pick().cautions)
      and "IV level is unknown" not in " ".join(pick(iv_state="low").cautions) and all(pick(iv_state=i, regime=g, signal=s_).name in S.STRATEGIES + ("no_trade",) for i in S.IV_STATES for g in S.REGIMES for s_ in S.SIGNALS))

# ================================================================ 8. a synthetic chain whose prices are Black-Scholes prices at 15%
SPOT, TT, R_, SIG = 25800.0, 7 / 365, 0.065, 0.15
STRIKES = [25000.0 + 50 * i for i in range(33)]
def make_chain(ltp_override=None, drop=()):
    rows = []
    for k in STRIKES:
        for side in ("CE", "PE"):
            if (k, side) in drop: continue
            rows.append({"strike": k, "side": side, "ltp": G.bs_price(side, SPOT, k, TT, SIG, R_)})
    df = pd.DataFrame(rows)
    for key, v in (ltp_override or {}).items(): df.loc[(df.strike == key[0]) & (df.side == key[1]), "ltp"] = v
    return df
CH = make_chain()
check("THE CHAIN IS NORMALISED: sides in any spelling (call, PUT, c, p) become CE/PE, strikes and prices become numbers, rows without a strike or a recognisable side are dropped, the result is sorted; missing columns are named", lambda: (lambda c: list(c.side) == ["CE", "PE", "CE"] and list(c.strike) == [100.0, 100.0, 110.0] and c.ltp.isna().sum() == 1)(S.normalise_chain(pd.DataFrame({"strike": ["110", "100", "100", None, "120"], "side": ["call", "PUT", "c", "x", "zz"], "ltp": [5, "abc", 3, 1, 1]})))
      and raises(lambda: S.normalise_chain(pd.DataFrame({"strike": [1]})), S.StrategyError, "needs the columns strike, side and ltp"))
check("STRIKE STEP and the nearest strike: the step is the smallest gap (50); the nearest strike to 25,824 is 25,800, to 25,826 is 25,850; a tie (25,825) goes to the LOWER strike; fewer than two strikes is an error", lambda: S.strike_step(STRIKES) == 50.0 and S.nearest_strike(STRIKES, 25824) == 25800.0 and S.nearest_strike(STRIKES, 25826) == 25850.0 and S.nearest_strike(STRIKES, 25825) == 25800.0 and raises(lambda: S.strike_step([100.0]), S.StrategyError, "fewer than two strikes"))
check("THE AT-THE-MONEY IV of the synthetic chain is the 15% it was built with (to 1e-7); it is the mean of the call's and the put's when both have a price, the one that has a price when only one does, and the median of the neighbours when neither does",
      lambda: close(S.atm_iv(CH, SPOT, TT, R_), 0.15, 1e-7) and close(S.atm_iv(make_chain(drop=[(25800.0, "PE")]), SPOT, TT, R_), 0.15, 1e-7) and close(S.atm_iv(make_chain({(25800.0, "CE"): float("nan"), (25800.0, "PE"): float("nan")}), SPOT, TT, R_), 0.15, 1e-6)
      and S.atm_iv(pd.DataFrame({"strike": [100.0], "side": ["CE"], "ltp": [5.0]}), 100, 0.1) is None and close(S.atm_iv(make_chain({(25800.0, "CE"): G.bs_price("CE", SPOT, 25800.0, TT, 0.20, R_), (25800.0, "PE"): G.bs_price("PE", SPOT, 25800.0, TT, 0.10, R_)}), SPOT, TT, R_), 0.15, 1e-6))
tab = S.chain_table(CH, SPOT, TT, R_)
r0 = tab[(tab.strike == 25800.0) & (tab.side == "CE")].iloc[0]
check("THE CHAIN TABLE has, per row, the volatility solved from the last traded price (15%), the Greeks at that volatility (the 25,800 call: delta 0.5124...), and the price used with its source 'ltp'", lambda: len(tab) == 66 and close(r0.iv, 0.15, 1e-7) and close(r0.delta, G.bs_greeks("CE", SPOT, 25800.0, TT, 0.15, R_)["delta"], 1e-6) and (tab.price_source == "ltp").all() and 0.50 < r0.delta < 0.53)
tab2 = S.chain_table(make_chain({(25900.0, "CE"): 0.0, (25850.0, "PE"): float("nan")}), SPOT, TT, R_, fallback_iv=0.15)
x1, x2 = tab2[(tab2.strike == 25900.0) & (tab2.side == "CE")].iloc[0], tab2[(tab2.strike == 25850.0) & (tab2.side == "PE")].iloc[0]
check("A ROW WITH NO USABLE PRICE (zero or NaN) is priced from the fallback volatility and marked 'model' - its price equals the Black-Scholes price at 15% - while its iv column stays empty (it was not observed)", lambda: x1.price_source == "model" and math.isnan(x1.iv) and close(x1.price, G.bs_price("CE", SPOT, 25900.0, TT, 0.15, R_), 1e-9) and x2.price_source == "model" and close(x2.price, G.bs_price("PE", SPOT, 25850.0, TT, 0.15, R_), 1e-9))
# strike by delta
def ref_delta(side, k):
    d1 = (math.log(SPOT / k) + (R_ + 0.5 * SIG * SIG) * TT) / (SIG * math.sqrt(TT))
    return N(d1) if side == "CE" else N(d1) - 1
best_pe = min([k for k in STRIKES if k <= SPOT], key=lambda k: (abs(abs(ref_delta("PE", k)) - 0.25), abs(k - SPOT)))
best_ce = min([k for k in STRIKES if k >= SPOT], key=lambda k: (abs(abs(ref_delta("CE", k)) - 0.25), abs(k - SPOT)))
check("THE SHORT STRIKE BY DELTA, against an independent delta: the put whose |delta| is nearest 0.25 and the call whose delta is nearest 0.25 on this chain are the strikes the picker chooses (and they are 'out of the money')", lambda: S.pick_by_delta(tab, "PE", SPOT) == best_pe and S.pick_by_delta(tab, "CE", SPOT) == best_ce and best_pe < SPOT < best_ce)
hand = pd.DataFrame({"strike": [25650.0, 25700.0, 25750.0], "side": ["PE"] * 3, "delta": [-0.20, -0.30, -0.45]})
check("A TIE IN DELTA goes to the strike nearer the spot (|-0.30| and |-0.20| are both 0.05 from 0.25: 25,700 is nearer 25,800 than 25,650); a different target picks a different strike (0.45 -> 25,750); no usable strike is an error", lambda: S.pick_by_delta(hand, "PE", 25800.0) == 25700.0 and S.pick_by_delta(hand, "PE", 25800.0, 0.45) == 25750.0 and raises(lambda: S.pick_by_delta(hand, "CE", 25800.0), S.StrategyError, "no out-of-the-money CE"))

# ================================================================ 9. building positions
LOTS, LOT = 2, 65
QTY = LOTS * LOT
b = S.build("bull_call_spread", CH, SPOT, TT, LOTS, LOT, r=R_)
p1, p2 = G.bs_price("CE", SPOT, 25800.0, TT, SIG, R_), G.bs_price("CE", SPOT, 25900.0, TT, SIG, R_)
m = b["metrics"]
check("A BULL CALL SPREAD ON THE CHAIN, against the known prices: long the 25,800 call, short the 25,900 call (2 steps up), 2 lots of 65; every price from the chain ('ltp'); net cash = -(p1 - p2) x 130; the largest loss is that debit; the largest profit is (100 x 130) minus it; the break-even is 25,800 + (p1 - p2)",
      lambda: [(l.kind, l.side, l.strike) for l in b["legs"]] == [("CE", 1, 25800.0), ("CE", -1, 25900.0)] and b["sources"] == ["ltp", "ltp"] and close(m["net_cash"], -(p1 - p2) * QTY, 1e-6) and close(m["max_loss"], -(p1 - p2) * QTY, 1e-6) and close(m["max_profit"], 100 * QTY - (p1 - p2) * QTY, 1e-6)
      and len(m["break_evens"]) == 1 and close(m["break_evens"][0], 25800 + (p1 - p2), 1e-6) and close(b["iv"], 0.15, 1e-7))
check("...its probability of profit equals the independent closed form P(S_T > break-even) at the chain's own 15% volatility; its charges are what the charges formula says for these two legs; the figures after charges are the figures minus the charges; the margin is the largest loss; risk:reward is profit over loss",
      lambda: close(m["pop"], p_above(m["break_evens"][0], SPOT, TT, 0.15, R_), 1e-6) and close(m["charges"], G.estimate_charges(b["legs"]), 1e-9) and close(m["max_loss_after_charges"], m["max_loss"] - m["charges"], 1e-9) and close(m["max_profit_after_charges"], m["max_profit"] - m["charges"], 1e-9)
      and close(m["margin"]["amount"], abs(m["max_loss"]), 1e-9) and close(m["risk_reward"], m["max_profit"] / abs(m["max_loss"]), 1e-9))
bp = S.build("bear_put_spread", CH, SPOT, TT, LOTS, LOT, r=R_)
q1, q2 = G.bs_price("PE", SPOT, 25800.0, TT, SIG, R_), G.bs_price("PE", SPOT, 25700.0, TT, SIG, R_)
check("A BEAR PUT SPREAD: long the 25,800 put, short the 25,700 put; its break-even is 25,800 - (q1 - q2); its probability of profit is P(S_T < break-even) = 1 - P(S_T > break-even)", lambda: [(l.kind, l.side, l.strike) for l in bp["legs"]] == [("PE", 1, 25800.0), ("PE", -1, 25700.0)] and close(bp["metrics"]["break_evens"][0], 25800 - (q1 - q2), 1e-6) and close(bp["metrics"]["pop"], 1 - p_above(bp["metrics"]["break_evens"][0], SPOT, TT, 0.15, R_), 1e-6))
bps = S.build("bull_put_spread", CH, SPOT, TT, LOTS, LOT, r=R_)
ks = best_pe
c1, c2 = G.bs_price("PE", SPOT, ks, TT, SIG, R_), G.bs_price("PE", SPOT, ks - 100, TT, SIG, R_)
check("A BULL PUT SPREAD (credit): short the put chosen by delta, long the put 100 lower; net cash = +(c1 - c2) x 130; the largest profit is that credit; the largest loss is (100 x 130) minus it; the break-even is the short strike minus the credit per unit", lambda: [(l.kind, l.side, l.strike) for l in bps["legs"]] == [("PE", -1, ks), ("PE", 1, ks - 100)] and close(bps["metrics"]["net_cash"], (c1 - c2) * QTY, 1e-6) and close(bps["metrics"]["max_profit"], (c1 - c2) * QTY, 1e-6)
      and close(bps["metrics"]["max_loss"], -(100 * QTY - (c1 - c2) * QTY), 1e-6) and close(bps["metrics"]["break_evens"][0], ks - (c1 - c2), 1e-6))
bcsp = S.build("bear_call_spread", CH, SPOT, TT, LOTS, LOT, r=R_)
check("A BEAR CALL SPREAD (credit): short the call chosen by delta, long the call 100 higher; a credit; the break-even is the short strike plus the credit per unit", lambda: [(l.kind, l.side, l.strike) for l in bcsp["legs"]] == [("CE", -1, best_ce), ("CE", 1, best_ce + 100)] and bcsp["metrics"]["net_cash"] > 0 and close(bcsp["metrics"]["break_evens"][0], best_ce + bcsp["metrics"]["net_cash"] / QTY, 1e-6))
ic = S.build("iron_condor", CH, SPOT, TT, LOTS, LOT, r=R_)
cr = bps["metrics"]["net_cash"] + bcsp["metrics"]["net_cash"]
check("AN IRON CONDOR is the bull put spread and the bear call spread together: four legs, the credits add up, the largest profit is the total credit, the largest loss is (100 x 130) minus it (only one side can be breached), two break-evens (short put strike minus the credit per unit, short call strike plus it), and the margin is that loss",
      lambda: len(ic["legs"]) == 4 and close(ic["metrics"]["net_cash"], cr, 1e-6) and close(ic["metrics"]["max_profit"], cr, 1e-6) and close(ic["metrics"]["max_loss"], -(100 * QTY - cr), 1e-6) and len(ic["metrics"]["break_evens"]) == 2 and close(ic["metrics"]["break_evens"][0], best_pe - cr / QTY, 1e-6) and close(ic["metrics"]["break_evens"][1], best_ce + cr / QTY, 1e-6)
      and close(ic["metrics"]["margin"]["amount"], 100 * QTY - cr, 1e-6))
check("THE CONDOR'S PROBABILITY OF PROFIT is the chance of landing between its break-evens, against the closed form: P(S_T > lower) - P(S_T > upper), and it is strictly between 0 and 1", lambda: close(ic["metrics"]["pop"], p_above(ic["metrics"]["break_evens"][0], SPOT, TT, 0.15, R_) - p_above(ic["metrics"]["break_evens"][1], SPOT, TT, 0.15, R_), 1e-6) and 0 < ic["metrics"]["pop"] < 1)
b3 = S.build("bull_call_spread", CH, SPOT, TT, 1, 65, width_steps=3, r=R_)
check("THE WIDTH is in strike steps: 3 steps makes the short call 25,950; the cost per lot scales with the lot count (1 lot is half of 2 lots)", lambda: b3["legs"][1].strike == 25950.0 and close(S.build("bull_call_spread", CH, SPOT, TT, 1, 65, r=R_)["metrics"]["net_cash"] * 2, b["metrics"]["net_cash"], 1e-6))
bm = S.build("bull_call_spread", make_chain({(25900.0, "CE"): 0.0}), SPOT, TT, LOTS, LOT, r=R_)
check("A LEG WITH NO LAST PRICE IS PRICED FROM THE MODEL AND SAYS SO: with the 25,900 call at zero the leg's source is 'model' and its price is the Black-Scholes price at the chain's volatility, so the spread is the same as before to 1e-6", lambda: bm["sources"] == ["ltp", "model"] and close(bm["legs"][1].price, p2, 1e-6) and close(bm["metrics"]["net_cash"], b["metrics"]["net_cash"], 1e-4))
check("THE CHAIN MUST SUPPORT THE POSITION: no strike above the at-the-money (a chain that stops at 25,800), no put/call overlap, an empty chain, an unknown strategy name, a futures name given to the option builder, lots of 0 and an expired option are each a plain StrategyError that names the problem",
      lambda: raises(lambda: S.build("bull_call_spread", CH[CH.strike <= 25800.0], SPOT, TT, 1, 65), S.StrategyError, "no strike above") and raises(lambda: S.build("bull_call_spread", CH[(CH.side == "CE")], SPOT, TT, 1, 65), S.StrategyError, "no strike with both")
      and raises(lambda: S.build("bull_call_spread", CH.iloc[0:0], SPOT, TT, 1, 65), S.StrategyError) and raises(lambda: S.build("straddle", CH, SPOT, TT, 1, 65), S.StrategyError, "not an option strategy") and raises(lambda: S.build("futures_long", CH, SPOT, TT, 1, 65), S.StrategyError, "not an option strategy")
      and raises(lambda: S.build("bull_call_spread", CH, SPOT, TT, 0, 65), S.StrategyError, "at least 1") and raises(lambda: S.build("bull_call_spread", CH, SPOT, 0.0, 1, 65), S.StrategyError, "expiry has passed"))
no_prices = make_chain({(k, s_): float("nan") for k in STRIKES for s_ in ("CE", "PE")})
check("A CHAIN WITH NO PRICES AT ALL cannot be priced: the builder says there is no last traded price and no volatility, instead of inventing one; with a volatility given by hand it can (iv=0.15 prices every leg from the model)", lambda: raises(lambda: S.build("bull_call_spread", no_prices, SPOT, TT, 1, 65), S.StrategyError, "no volatility") and S.build("bull_call_spread", no_prices, SPOT, TT, 1, 65, iv=0.15, r=R_)["sources"] == ["model", "model"])
check("EVERY OPTION STRATEGY THE PICKER CAN NAME can be built on this chain and its legs are all in the chain's strikes, with 2 legs for a spread and 4 for the condor", lambda: all(len(S.build(n, CH, SPOT, TT, 1, 65, r=R_)["legs"]) == (4 if n == "iron_condor" else 2) and all(l.strike in STRIKES for l in S.build(n, CH, SPOT, TT, 1, 65, r=R_)["legs"]) for n in ("bull_call_spread", "bear_put_spread", "bull_put_spread", "bear_call_spread", "iron_condor")))

# ================================================================ 10. futures with a stop
fp = S.futures_plan(1, SPOT, 0.15, 5, 1, 65)
em = SPOT * 0.15 * math.sqrt(5 / 365)
check("A FUTURES PLAN, by hand: expected move over 5 days = 25,800 x 15% x sqrt(5/365); the stop is 0.75 of it below the entry (long), the target 1.5 times the stop distance above; the loss at the stop is -(stop distance x 65) and the profit at the target is 1.5 times the loss; the margin is 12% of the contract value",
      lambda: close(fp["expected_move"], em, 1e-9) and close(fp["stop"], SPOT - 0.75 * em, 1e-9) and close(fp["target"], SPOT + 1.5 * 0.75 * em, 1e-9) and close(fp["metrics"]["loss_at_stop"], -0.75 * em * 65, 1e-6) and close(fp["metrics"]["profit_at_target"], 1.5 * 0.75 * em * 65, 1e-6) and close(fp["metrics"]["margin"]["amount"], SPOT * 65 * 0.12, 1e-6))
fs = S.futures_plan(-1, SPOT, 0.15, 5, 2, 65, k_stop=1.0, reward_risk=2.0)
check("A SHORT PLAN mirrors it: the stop is ABOVE the entry and the target below; a stop of 1.0 expected move and a 2:1 target are used when asked; the charges are subtracted from both outcomes", lambda: fs["stop"] > SPOT > fs["target"] and close(fs["stop"], SPOT + em, 1e-9) and close(fs["target"], SPOT - 2 * em, 1e-9) and close(fs["metrics"]["loss_at_stop"], -em * 130, 1e-6) and close(fs["metrics"]["loss_at_stop_after_charges"], fs["metrics"]["loss_at_stop"] - fs["metrics"]["charges"], 1e-9)
      and close(fs["metrics"]["profit_at_target_after_charges"], fs["metrics"]["profit_at_target"] - fs["metrics"]["charges"], 1e-9) and fs["name"] == "futures_short")
check("a futures plan with a direction other than +1 or -1 is an error", lambda: raises(lambda: S.futures_plan(0, SPOT, 0.15, 5, 1, 65), S.StrategyError, "direction"))

# ================================================================ 11. what the module must never do
src = (ROOT / "core" / "opt_greeks.py").read_text(encoding="utf-8") + (ROOT / "core" / "opt_strategy.py").read_text(encoding="utf-8")
check("THE ENGINE PLACES NO ORDER AND TOUCHES NO DATABASE OR NETWORK: no order call, no Breeze library, no network library, no database, no file writes", lambda: all(w not in src for w in ("place_order", "square_off", "breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "duckdb", "sqlite", "open(", "write_text", "to_parquet", "to_csv")))
print(f"\nAll {passed} checks passed.")
