"""What a trade costs in India, in rupees and in R (one R = the money risked between entry and stop). Pure functions on numbers and numpy arrays.

WHY IT MATTERS. A setup that makes +0.1 R before costs can lose money after them. The plans here risk 1.5 ATR (typically 2 to 5% of the price), so a round trip
that costs 0.2% of the position is about 0.05 R, and slippage and brokerage come on top. Every backtest and every live outcome is shown net of these.

THE RATES (RATES) were checked against NSE's own page and several charge guides on 2026-12-09. They change: the F&O STT rose on 1 April 2026. RATE_NOTES says how
well each one is sourced, and the build scripts print them next to the results. Check a contract note from your own broker before relying on a cost figure.

WHAT YOU MUST SET YOURSELF (CostParams): brokerage and slippage depend on your broker plan and on how you trade. The defaults are ASSUMPTIONS, not facts about your account:
  brokerage     delivery 0 rupees, futures 20 rupees per order (a common discount-broker plan), no percentage fee
  DP charge     0 (a depository fee of about 13 to 16 rupees is charged per delivery sale; it is broker specific, so not assumed)
  slippage      0.05% of the price on each of entry and exit (the gap between the price you hoped for and the price you got)
  sizing        capital 10 lakh, 1% of capital risked per trade, position value at most 1x capital for delivery and 5x for futures (notional)

SEGMENTS. A long can be held as delivery (cash market) or as a stock future. A short can only be a stock future (delivery shares cannot be sold short). Futures costs here
are for ONE contract month: a trade that rolls to the next month pays again, which this model does not include.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

RATES_AS_OF = "2026-12-09"
RATES = {
    "delivery": {"stt_buy": 0.001, "stt_sell": 0.001, "exchange": 0.0000307, "stamp_buy": 0.00015},
    "futures": {"stt_buy": 0.0, "stt_sell": 0.0005, "exchange": 0.0000183, "stamp_buy": 0.00002},
}
SEBI_FEE = 1.0e-6          # 10 rupees per crore of turnover, both sides
GST = 0.18                 # on brokerage, exchange charges and the SEBI fee (not on STT or stamp duty)
SEGMENTS = ("delivery", "futures")
RATE_NOTES = {
    "STT, equity delivery 0.1% on both buy and sell": "verified: several 2026 charge guides, unchanged by Budget 2026",
    "STT, futures 0.05% of the sell value": "verified: NSE's STT page (raised from 0.02% on 1 April 2026)",
    "Exchange charge, futures 0.00183% of value, both sides": "verified: two charge guides quoting NSE (183 rupees per crore)",
    "Exchange charge, equity cash 0.00307% of value, both sides": "one charge guide only; NSE's published rate may differ slightly",
    "SEBI fee 10 rupees per crore, both sides": "verified: one charge guide quoting SEBI",
    "Stamp duty, futures 0.002% of the buy value": "verified: one charge guide quoting the notified rate",
    "Stamp duty, delivery 0.015% of the buy value": "NOT confirmed by a source I found: it is the notified national rate as I remember it. Check a contract note",
    "GST 18% on brokerage, exchange charge and SEBI fee": "verified: several charge guides",
}


@dataclass(frozen=True)
class CostParams:
    """Everything the cost model needs that is not a statutory rate. All defaults are assumptions, see the module notes."""
    capital: float = 1_000_000.0
    risk_pct: float = 1.0                     # percent of capital risked per trade
    brokerage_flat_delivery: float = 0.0      # rupees per order
    brokerage_flat_futures: float = 20.0
    brokerage_pct: float = 0.0                # fraction of value, both segments (0.0003 = 0.03%)
    dp_charge: float = 0.0                    # rupees per delivery sale
    slippage_pct: float = 0.0005              # fraction of the price, on entry and again on exit
    max_value_delivery: float = 1.0           # position value at most this multiple of capital
    max_value_futures: float = 5.0

    def checked(self) -> "CostParams":
        bad = []
        if not self.capital > 0:
            bad.append("capital must be above zero")
        if not (0 < self.risk_pct <= 10):
            bad.append("risk_pct must be between 0 and 10 (percent)")
        for n in ("brokerage_flat_delivery", "brokerage_flat_futures", "brokerage_pct", "dp_charge", "slippage_pct"):
            if getattr(self, n) < 0:
                bad.append(f"{n} can not be negative")
        if self.brokerage_pct > 0.01 or self.slippage_pct > 0.02:
            bad.append("brokerage_pct above 1% or slippage_pct above 2% is almost certainly a typing mistake (fractions, not percent: 0.0003 means 0.03%)")
        if not (self.max_value_delivery > 0 and self.max_value_futures > 0):
            bad.append("the position-value limits must be above zero")
        if bad:
            raise ValueError("; ".join(bad))
        return self

    def describe(self) -> dict:
        return {"capital": self.capital, "risk_pct": self.risk_pct, "brokerage_flat_delivery": self.brokerage_flat_delivery, "brokerage_flat_futures": self.brokerage_flat_futures,
                "brokerage_pct": self.brokerage_pct, "dp_charge": self.dp_charge, "slippage_pct": self.slippage_pct, "max_value_delivery": self.max_value_delivery,
                "max_value_futures": self.max_value_futures, "rates_as_of": RATES_AS_OF, "rates": RATES, "sebi_fee": SEBI_FEE, "gst": GST}


def segment_for(direction: int, long_segment: str = "delivery") -> str:
    """A long is held in `long_segment`; a short can only be a future."""
    if long_segment not in SEGMENTS:
        raise ValueError(f"long_segment must be one of {SEGMENTS}")
    return long_segment if direction > 0 else "futures"


def position_value(entry, stop, segment: str, p: CostParams):
    """Rupee value of the position that risks risk_pct of capital between entry and stop, limited by the segment's cap. Arrays or scalars; a stop at or beyond
    the entry (no risk) gives NaN."""
    if segment not in SEGMENTS:
        raise ValueError(f"segment must be one of {SEGMENTS}")
    entry, stop = np.asarray(entry, dtype=float), np.asarray(stop, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        frac = np.abs(entry - stop) / entry
        value = np.where(frac > 0, p.capital * p.risk_pct / 100.0 / frac, np.nan)
    cap = p.capital * (p.max_value_delivery if segment == "delivery" else p.max_value_futures)
    out = np.minimum(value, cap)
    return out if out.ndim else float(out)


def trade_costs(segment: str, direction, entry, exit_, value, p: CostParams) -> dict:
    """The costs of one round trip, in rupees, for arrays or scalars. `value` is the rupee value of the position at the ENTRY price; the exit leg is worth
    value x exit / entry. direction +1 buys at entry and sells at exit, -1 (futures only) sells at entry and buys at exit.
    Returns stt, exchange, sebi, stamp, brokerage, dp, gst, slippage and total (every one an array of the same shape)."""
    if segment not in SEGMENTS:
        raise ValueError(f"segment must be one of {SEGMENTS}")
    d = np.asarray(direction, dtype=float)
    if segment == "delivery" and np.any(d < 0):
        raise ValueError("a short can not be held as delivery: use the futures segment")
    entry, exit_, value = (np.asarray(x, dtype=float) for x in (entry, exit_, value))
    r = RATES[segment]
    with np.errstate(divide="ignore", invalid="ignore"):
        v_entry, v_exit = value, value * exit_ / entry
    buy_value = np.where(d > 0, v_entry, v_exit)
    sell_value = np.where(d > 0, v_exit, v_entry)
    stt = r["stt_buy"] * buy_value + r["stt_sell"] * sell_value
    both = v_entry + v_exit
    exchange = r["exchange"] * both
    sebi = SEBI_FEE * both
    stamp = r["stamp_buy"] * buy_value
    flat = p.brokerage_flat_delivery if segment == "delivery" else p.brokerage_flat_futures
    brokerage = 2.0 * flat + p.brokerage_pct * both
    gst = GST * (brokerage + exchange + sebi)
    dp = np.full(np.broadcast(value, exit_).shape, p.dp_charge if segment == "delivery" else 0.0)
    slippage = p.slippage_pct * both
    total = stt + exchange + sebi + stamp + brokerage + gst + dp + slippage
    out = {"stt": stt, "exchange": exchange, "sebi": sebi, "stamp": stamp, "brokerage": brokerage, "gst": gst, "dp": dp, "slippage": slippage, "total": total}
    return {k: (v if np.ndim(v) else float(v)) for k, v in out.items()}


def cost_in_r(segment: str, direction, entry, exit_, stop, p: CostParams) -> dict:
    """Costs of the round trip in R for a position sized by position_value: total rupees divided by the rupees at risk (value x |entry - stop| / entry).
    Returns the cost_r, the position value, the rupees at risk and the rupee breakdown."""
    entry, exit_, stop = (np.asarray(x, dtype=float) for x in (entry, exit_, stop))
    value = position_value(entry, stop, segment, p)
    c = trade_costs(segment, direction, entry, exit_, value, p)
    with np.errstate(divide="ignore", invalid="ignore"):
        at_risk = value * np.abs(entry - stop) / entry
        cost_r = np.where(at_risk > 0, c["total"] / at_risk, np.nan)
    return {"cost_r": cost_r if np.ndim(cost_r) else float(cost_r), "value": value, "at_risk": at_risk if np.ndim(at_risk) else float(at_risk), "costs": c}
