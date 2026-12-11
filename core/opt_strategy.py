"""The Strategy Desk's decisions (roadmap Phase 6): which kind of position suits the situation, and what that position would look like on the current option chain.

THE PICKER (your roadmap's table, in this order of precedence)
  1. conflicting signals, or a volatile regime              -> NO TRADE
  2. trending regime + strong signal + the matching OI buildup for 3 or more days   -> FUTURES with a strict stop (the stop and target come from the expected move)
  3. low IV + strong signal                                  -> DEBIT spread, not a naked option (bull call spread on a strong buy, bear put spread on a strong sell)
  4. high IV + range-bound regime                            -> CREDIT spread (defined-risk premium selling): an iron condor when the signal is neutral, a bull put spread on a buy, a bear call spread on a sell
  5. anything else                                           -> NO TRADE
THE THRESHOLDS ARE ASSUMPTIONS, NOT FINDINGS: 'high' IV is an IV rank of 60 or more (or, without one, an at-the-money IV at least 20% above the realised volatility); 'low' is 30 or less (or 10% below). The
roadmap's principle 4 applies: none of these rules has been walk-forward tested, so this is advisory and never an order.

THE BUILDERS take an option chain (a table with columns strike, side CE/PE and ltp), the spot, the time to expiry and the lot size, and return the legs with their prices (the last traded price, or the model
price when there is none, and each leg says which), the net credit or debit, the largest profit and loss, the break-evens, the model probability of profit, the charges estimate and a margin guide. See
core/opt_greeks.py for what each figure means and what it ignores.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from core import opt_greeks as G

STREAK_MIN = 3
IV_RANK_HIGH, IV_RANK_LOW = 60.0, 30.0
IV_VS_REALISED_HIGH, IV_VS_REALISED_LOW = 1.2, 0.9
SHORT_DELTA = 0.25
DEFAULT_WIDTH_STEPS = 2
STRATEGIES = ("bull_call_spread", "bear_put_spread", "bull_put_spread", "bear_call_spread", "iron_condor", "futures_long", "futures_short")
SIGNALS = ("strong_buy", "buy", "neutral", "sell", "strong_sell")
REGIMES = ("trending", "range_bound", "volatile", "unknown")
BUILDUPS = ("long_buildup", "short_buildup", "short_covering", "long_unwinding", "none")
IV_STATES = ("high", "normal", "low", "unknown")


class StrategyError(Exception):
    """The position could not be built from this chain. The message says why."""


# ================================================================ the picker
def pick_iv_state(atm_iv: float | None, iv_rank: float | None = None, vix: float | None = None, realised_vol: float | None = None) -> str:
    """'high', 'normal', 'low' or 'unknown'. IV rank (0-100) is used when given; otherwise the at-the-money IV against the realised volatility (as a fraction, e.g. 0.14), otherwise against India VIX (in points, e.g. 14)."""
    if iv_rank is not None and not pd.isna(iv_rank):
        return "high" if iv_rank >= IV_RANK_HIGH else ("low" if iv_rank <= IV_RANK_LOW else "normal")
    ref = None
    if atm_iv is not None and not pd.isna(atm_iv):
        if realised_vol is not None and not pd.isna(realised_vol) and realised_vol > 0:
            ref = atm_iv / realised_vol
        elif vix is not None and not pd.isna(vix) and vix > 0:
            ref = atm_iv * 100.0 / vix
    if ref is None:
        return "unknown"
    return "high" if ref >= IV_VS_REALISED_HIGH else ("low" if ref <= IV_VS_REALISED_LOW else "normal")


@dataclass
class Context:
    iv_state: str = "unknown"
    regime: str = "unknown"
    signal: str = "neutral"
    buildup: str = "none"
    streak: int = 0
    conflict: bool = False


@dataclass
class Decision:
    rule: str
    name: str                      # a key of STRATEGIES, or 'no_trade'
    family: str
    reasons: list = field(default_factory=list)
    cautions: list = field(default_factory=list)


def pick_strategy(ctx: Context) -> Decision:
    caution = ["Untested rule (roadmap principle 4): advisory only, never an order."]
    if ctx.iv_state == "unknown":
        caution.append("The IV level is unknown, so the IV rules (low IV, high IV) were not applied.")
    if ctx.conflict:
        return Decision("R1", "no_trade", "none", ["The signals conflict."], caution)
    if ctx.regime == "volatile":
        return Decision("R1", "no_trade", "none", ["The regime is volatile."], caution)
    up, dn = ctx.signal == "strong_buy", ctx.signal == "strong_sell"
    if ctx.regime == "trending" and ctx.streak >= STREAK_MIN and ((up and ctx.buildup == "long_buildup") or (dn and ctx.buildup == "short_buildup")):
        d = "long" if up else "short"
        return Decision("R2", f"futures_{d}", "futures", [f"Trending regime, a strong {'buy' if up else 'sell'} and a {ctx.buildup.replace('_', ' ')} streak of {ctx.streak} days (at least {STREAK_MIN})."],
                        caution + ["Futures carry unlimited loss beyond the stop: the stop is mandatory."])
    if ctx.iv_state == "low" and (up or dn):
        name = "bull_call_spread" if up else "bear_put_spread"
        return Decision("R3", name, "debit_spread", [f"Low IV (options are cheap) and a strong {'buy' if up else 'sell'}: buy a defined-risk debit spread, not a naked option."], caution)
    if ctx.iv_state == "high" and ctx.regime == "range_bound":
        name = "bull_put_spread" if ctx.signal in ("buy", "strong_buy") else ("bear_call_spread" if ctx.signal in ("sell", "strong_sell") else "iron_condor")
        return Decision("R4", name, "credit_spread", ["High IV (options are expensive) in a range-bound regime: sell defined-risk premium."], caution + ["A credit spread's loss is bigger than its gain: check the risk:reward below."])
    why = [f"No rule of the table applies (IV {ctx.iv_state}, regime {ctx.regime}, signal {ctx.signal.replace('_', ' ')})."]
    return Decision("R5", "no_trade", "none", why, caution)


# ================================================================ the chain
def normalise_chain(df: pd.DataFrame) -> pd.DataFrame:
    """A clean copy with columns strike (float), side ('CE'/'PE') and ltp (float or NaN), sorted; rows without a strike or a side are dropped."""
    need = {"strike", "side", "ltp"}
    if not need <= set(df.columns):
        raise StrategyError(f"the chain needs the columns strike, side and ltp (it has: {', '.join(map(str, df.columns))})")
    c = pd.DataFrame({"strike": pd.to_numeric(df["strike"], errors="coerce"), "side": df["side"].astype(str).str.upper().str.strip().replace({"CALL": "CE", "PUT": "PE", "C": "CE", "P": "PE"}), "ltp": pd.to_numeric(df["ltp"], errors="coerce")})
    c = c[c["strike"].notna() & c["side"].isin(["CE", "PE"])]
    return c.sort_values(["strike", "side"]).reset_index(drop=True)


def strike_step(strikes) -> float:
    s = sorted(set(float(k) for k in strikes))
    d = [b - a for a, b in zip(s[:-1], s[1:]) if b - a > 1e-9]
    if not d:
        raise StrategyError("the chain has fewer than two strikes")
    return min(d)


def nearest_strike(strikes, spot: float) -> float:
    return float(min(strikes, key=lambda k: (abs(k - spot), k)))


def chain_table(chain: pd.DataFrame, spot: float, T: float, r: float = G.RATE, q: float = 0.0, fallback_iv: float | None = None) -> pd.DataFrame:
    """The chain with, for each row: iv (from the last traded price; NaN when none), the Greeks (from that iv, or from `fallback_iv` marked 'model'), and the price used."""
    rows = []
    for _, x in normalise_chain(chain).iterrows():
        ltp = x["ltp"] if (not pd.isna(x["ltp"]) and x["ltp"] > 0) else None
        iv = G.implied_vol(x["side"], ltp, spot, x["strike"], T, r, q) if ltp is not None else None
        use = iv if iv is not None else fallback_iv
        g = G.bs_greeks(x["side"], spot, x["strike"], T, use, r, q) if (use is not None and T > 0) else {"price": float("nan"), "delta": float("nan"), "gamma": float("nan"), "theta": float("nan"), "vega": float("nan"), "rho": float("nan")}
        price, src = (ltp, "ltp") if ltp is not None else ((g["price"], "model") if use is not None and T > 0 else (float("nan"), "none"))
        rows.append({"strike": x["strike"], "side": x["side"], "ltp": x["ltp"], "iv": iv if iv is not None else float("nan"), "delta": g["delta"], "gamma": g["gamma"], "theta": g["theta"], "vega": g["vega"], "price": price, "price_source": src})
    return pd.DataFrame(rows)


def atm_iv(chain: pd.DataFrame, spot: float, T: float, r: float = G.RATE, q: float = 0.0):
    """The at-the-money implied volatility: the mean of the call and put IV at the strike nearest the spot (among strikes that have both); with none of those, the median IV of the strikes within three steps."""
    c = normalise_chain(chain)
    both = sorted(set(c[c.side == "CE"].strike) & set(c[c.side == "PE"].strike))
    if not both:
        return None
    k0 = nearest_strike(both, spot)
    ivs = []
    for side in ("CE", "PE"):
        x = c[(c.strike == k0) & (c.side == side)]["ltp"]
        v = float(x.iloc[0]) if len(x) and not pd.isna(x.iloc[0]) and x.iloc[0] > 0 else None
        iv = G.implied_vol(side, v, spot, k0, T, r, q) if v is not None else None
        if iv is not None:
            ivs.append(iv)
    if ivs:
        return float(np.mean(ivs))
    step = strike_step(both)
    near = chain_table(c, spot, T, r, q)
    near = near[(abs(near.strike - k0) <= 3 * step) & near.iv.notna()]
    return float(near.iv.median()) if len(near) else None


def _price(chain, side, strike, spot, T, iv, r, q):
    x = chain[(chain.strike == strike) & (chain.side == side)]["ltp"]
    if len(x) and not pd.isna(x.iloc[0]) and x.iloc[0] > 0:
        return float(x.iloc[0]), "ltp"
    if iv is None or T <= 0:
        raise StrategyError(f"there is no last traded price for the {strike:g} {side} and no volatility to price it with")
    return G.bs_price(side, spot, strike, T, iv, r, q), "model"


def _above(strikes, k, n):
    higher = [s for s in sorted(strikes) if s > k + 1e-9]
    if len(higher) < 1:
        raise StrategyError(f"the chain has no strike above {k:g}")
    return higher[min(n, len(higher)) - 1]


def _below(strikes, k, n):
    lower = [s for s in sorted(strikes, reverse=True) if s < k - 1e-9]
    if len(lower) < 1:
        raise StrategyError(f"the chain has no strike below {k:g}")
    return lower[min(n, len(lower)) - 1]


def pick_by_delta(table: pd.DataFrame, side: str, spot: float, target: float = SHORT_DELTA) -> float:
    """The strike on the out-of-the-money side whose delta is closest to +/- `target`; a tie goes to the strike nearer the spot."""
    t = table[(table.side == side) & table.delta.notna()]
    t = t[t.strike >= spot - 1e-9] if side == "CE" else t[t.strike <= spot + 1e-9]
    if not len(t):
        raise StrategyError(f"no out-of-the-money {side} strike has a usable delta")
    return float(t.loc[min(t.index, key=lambda i: (abs(abs(t.loc[i, "delta"]) - target), abs(t.loc[i, "strike"] - spot))), "strike"])


# ================================================================ building a position
def build(name: str, chain: pd.DataFrame, spot: float, T: float, lots: int, lot_size: int, width_steps: int = DEFAULT_WIDTH_STEPS, r: float = G.RATE, q: float = 0.0, iv: float | None = None,
          short_delta: float = SHORT_DELTA, costs: G.Costs | None = None) -> dict:
    """The named option strategy on this chain. Returns {'name', 'legs': [Leg], 'sources': [...], 'metrics': {...}, 'iv'}. Raises StrategyError when the chain can not support it."""
    if name not in STRATEGIES or name.startswith("futures"):
        raise StrategyError(f"'{name}' is not an option strategy this builder knows")
    if lots < 1 or lot_size < 1:
        raise StrategyError("lots and lot size must be at least 1")
    if T <= 0:
        raise StrategyError("the expiry has passed")
    c = normalise_chain(chain)
    iv = iv if iv is not None else atm_iv(c, spot, T, r, q)
    qty = lots * lot_size
    strikes_ce, strikes_pe = sorted(set(c[c.side == "CE"].strike)), sorted(set(c[c.side == "PE"].strike))
    both = sorted(set(strikes_ce) & set(strikes_pe))
    if not both:
        raise StrategyError("the chain has no strike with both a call and a put")
    k0 = nearest_strike(both, spot)
    table = chain_table(c, spot, T, r, q, fallback_iv=iv)
    plan = []                                                    # (kind, side, strike)
    if name == "bull_call_spread":
        plan = [("CE", 1, k0), ("CE", -1, _above(strikes_ce, k0, width_steps))]
    elif name == "bear_put_spread":
        plan = [("PE", 1, k0), ("PE", -1, _below(strikes_pe, k0, width_steps))]
    elif name in ("bull_put_spread", "iron_condor"):
        ks = pick_by_delta(table, "PE", spot, short_delta)
        plan += [("PE", -1, ks), ("PE", 1, _below(strikes_pe, ks, width_steps))]
    if name in ("bear_call_spread", "iron_condor"):
        ks = pick_by_delta(table, "CE", spot, short_delta)
        plan += [("CE", -1, ks), ("CE", 1, _above(strikes_ce, ks, width_steps))]
    legs, sources = [], []
    for kind, side, k in plan:
        price, src = _price(c, kind, k, spot, T, iv, r, q)
        legs.append(G.Leg(kind, side, float(k), float(price), float(qty)))
        sources.append(src)
    return {"name": name, "legs": legs, "sources": sources, "iv": iv, "metrics": evaluate(legs, spot, T, iv, r, q, costs)}


def evaluate(legs, spot: float, T: float, iv: float | None, r: float = G.RATE, q: float = 0.0, costs: G.Costs | None = None) -> dict:
    """The figures of a position: net cash, largest profit and loss, break-evens, model probability of profit, risk:reward, charges, the same after charges, and the margin guide."""
    prof, loss = G.max_profit_loss(legs)
    charges = G.estimate_charges(legs, costs)
    finite = math.isfinite(prof) and math.isfinite(loss)
    return {"net_cash": G.net_premium(legs), "max_profit": prof, "max_loss": loss, "break_evens": G.break_evens(legs),
            "pop": G.probability_of_profit(legs, spot, T, iv, r, q) if (iv and T > 0) else None, "risk_reward": (prof / abs(loss)) if (finite and loss != 0) else None,
            "charges": charges, "max_profit_after_charges": prof - charges if math.isfinite(prof) else prof, "max_loss_after_charges": loss - charges if math.isfinite(loss) else loss,
            "margin": G.margin_estimate(legs, spot)}


def futures_plan(direction: int, spot: float, iv: float, days_hold: float, lots: int, lot_size: int, k_stop: float = 0.75, reward_risk: float = 1.5, costs: G.Costs | None = None) -> dict:
    """A futures position with a strict stop. The stop is `k_stop` times the expected move over the days you intend to hold; the target is `reward_risk` times the stop distance.
    Returns the legs, the stop and target prices, the money lost at the stop and made at the target (before and after charges), and the margin guide."""
    if direction not in (1, -1):
        raise StrategyError("direction must be +1 (long) or -1 (short)")
    qty = lots * lot_size
    em = G.expected_move(spot, iv, days_hold)
    stop_d = k_stop * em
    leg = G.Leg("FUT", direction, 0.0, float(spot), float(qty))
    stop, target = spot - direction * stop_d, spot + direction * reward_risk * stop_d
    charges = G.estimate_charges([leg], costs)
    loss_at_stop, profit_at_target = float(G.strategy_payoff([leg], [stop])[0]), float(G.strategy_payoff([leg], [target])[0])
    return {"name": "futures_long" if direction == 1 else "futures_short", "legs": [leg], "sources": ["spot"], "iv": iv, "expected_move": em, "stop": stop, "target": target,
            "metrics": {"loss_at_stop": loss_at_stop, "profit_at_target": profit_at_target, "charges": charges, "loss_at_stop_after_charges": loss_at_stop - charges, "profit_at_target_after_charges": profit_at_target - charges,
                        "margin": G.margin_estimate([leg], spot)}}
