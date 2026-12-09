"""Table and text builders for the watchlist. Pure functions (no Streamlit), so they can be tested on their own.

  build_table(universe, symbols, view)   the compact table for one view, one row per symbol in watchlist order
  style_table(table)                     colours gains and losses and the state labels (a pandas Styler)
  indicator_rows(row) / fno_rows(row)    the 'Indicators' and 'F&O' panels for one instrument, as plain rows
  data_warnings(row)                     what is missing or older than the price, in plain words

Everything here DESCRIBES the data. Nothing is a recommendation, and the state thresholds are untested until Step 20.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

GREEN, RED, AMBER, GREY = "#0f9d58", "#d93025", "#b7791f", "#8a8f98"

TREND_LABELS = {"strong_up": "▲▲ Strong up", "up": "▲ Up", "turning_up": "◆ Turning up", "range": "▬ Range", "turning_down": "◆ Turning down",
                "down": "▼ Down", "strong_down": "▼▼ Strong down", "n/a": "–"}
MOMENTUM_LABELS = {"overbought": "Overbought", "strong": "Strong", "neutral": "Neutral", "weak": "Weak", "oversold": "Oversold", "n/a": "–"}
VOLUME_LABELS = {"surge": "Surge", "high": "High", "normal": "Normal", "low": "Low", "n/a": "–"}
VOLATILITY_LABELS = {"squeeze": "Squeeze", "normal": "Normal", "expanded": "Expanded", "n/a": "–"}
RS_LABELS = {"leader": "Leader", "neutral": "Neutral", "laggard": "Laggard", "n/a": "–"}
BUILDUP_LABELS = {"long_buildup": "▲ Long buildup", "short_covering": "△ Short covering", "short_buildup": "▼ Short buildup", "long_unwinding": "▽ Long unwinding", "none": "–"}
TONE = {"▲▲ Strong up": 1, "▲ Up": 1, "◆ Turning up": 1, "▼▼ Strong down": -1, "▼ Down": -1, "◆ Turning down": -1, "Strong": 1, "Weak": -1, "Overbought": 2, "Oversold": 2,
        "Leader": 1, "Laggard": -1, "▲ Long buildup": 1, "△ Short covering": 1, "▼ Short buildup": -1, "▽ Long unwinding": -1, "Surge": 2, "Squeeze": 2}

# (column in the universe, header, kind). kind: text | price | pct | pct0 | num0 | num1 | x1 | rank | label:<map> | int
VIEWS = {
    "Overview": [("symbol", "Symbol", "text"), ("close", "Price", "price"), ("chg_1d", "1d %", "pct"), ("trend_state", "Trend", "label:trend"), ("rsi_14", "RSI", "num0"),
                 ("rel_volume", "Rel vol", "x1"), ("rs_rank_60", "RS rank", "rank"), ("fut_buildup", "F&O", "label:buildup"), ("opt_atm_iv", "IV %", "pct0")],
    "Swing": [("symbol", "Symbol", "text"), ("close", "Price", "price"), ("chg_1d", "1d %", "pct"), ("ret_5", "5d %", "pct"), ("ret_20", "20d %", "pct"), ("trend_state", "Trend", "label:trend"),
              ("adx_14", "ADX", "num0"), ("rsi_14", "RSI", "num0"), ("momentum_state", "Momentum", "label:momentum"), ("rel_volume", "Rel vol", "x1"), ("atr_pct", "ATR %", "num1"),
              ("bb_pctb", "%B", "num2"), ("dist_hh_20", "From 20d high", "pct")],
    "Positional": [("symbol", "Symbol", "text"), ("close", "Price", "price"), ("chg_1d", "1d %", "pct"), ("ret_60", "60d %", "pct"), ("ret_120", "120d %", "pct"), ("trend_state", "Trend", "label:trend"),
                   ("dist_hh_252", "From 52w high", "pct"), ("pos_252", "52w position", "rank"), ("rs_60", "RS 60d", "pct"), ("rs_120", "RS 120d", "pct"), ("rs_rank_60", "RS rank", "rank"),
                   ("rs_state", "RS", "label:rs"), ("hv_20", "Vol (20d)", "pct0")],
    "F&O": [("symbol", "Symbol", "text"), ("close", "Price", "price"), ("chg_1d", "1d %", "pct"), ("fut_buildup", "Buildup", "label:buildup"), ("fut_streak", "Streak", "int"),
            ("fut_oi_chg_5", "OI 5d %", "pct"), ("fut_basis_ann", "Basis (ann.)", "pct1"), ("opt_atm_iv", "IV %", "pct0"), ("opt_expected_move_pct", "Exp. move", "pct1"),
            ("opt_skew_25", "Skew", "pct1"), ("opt_pcr_oi", "PCR", "num2"), ("opt_call_wall_dist", "Call wall", "pct1"), ("opt_put_wall_dist", "Put wall", "pct1")],
}
LABEL_MAPS = {"trend": TREND_LABELS, "momentum": MOMENTUM_LABELS, "buildup": BUILDUP_LABELS, "rs": RS_LABELS, "volume": VOLUME_LABELS, "volatility": VOLATILITY_LABELS}
PERCENT_KINDS = {"pct": 100.0, "pct0": 100.0, "pct1": 100.0}
INDEX_NAMES = {"NIFTY": "Nifty 50", "CNXBAN": "Bank Nifty"}


def display_name(symbol, name) -> str:
    return INDEX_NAMES.get(symbol) or (name if isinstance(name, str) and name else symbol)


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def build_table(universe: pd.DataFrame, symbols, view: str = "Overview") -> pd.DataFrame:
    """One row per watchlist symbol that exists in the universe, in watchlist order. Percent columns are in percent (1.5 means 1.5 %)."""
    spec = VIEWS.get(view, VIEWS["Overview"])
    u = universe.set_index("symbol", drop=False)
    rows = [s for s in symbols if s in u.index]
    out = pd.DataFrame(index=range(len(rows)))
    for col, header, kind in spec:
        src = u.loc[rows, col].reset_index(drop=True) if (col in u.columns and rows) else pd.Series([np.nan] * len(rows), dtype=float)
        if kind.startswith("label:"):
            m = LABEL_MAPS[kind[6:]]
            out[header] = [m.get(v, "–") if isinstance(v, str) else "–" for v in src]
        elif kind == "text":
            out[header] = [str(v) for v in src]
        elif kind == "int":
            out[header] = [(int(v) if math.isfinite(_num(v)) and _num(v) > 0 else None) for v in src]
        else:
            f = PERCENT_KINDS.get(kind, 1.0)
            out[header] = [_num(v) * f for v in src]
    out.attrs["view"] = view
    return out


def column_formats(view: str) -> dict:
    """header -> printf format for Streamlit's NumberColumn."""
    fm = {"price": "%.2f", "pct": "%+.2f%%", "pct0": "%.0f%%", "pct1": "%+.1f%%", "num0": "%.0f", "num1": "%.1f", "num2": "%.2f", "x1": "%.1fx", "rank": "%.2f"}
    return {header: fm[kind] for _, header, kind in VIEWS.get(view, VIEWS["Overview"]) if kind in fm}


def _colour_change(v):
    if isinstance(v, (int, float)) and math.isfinite(v) and v != 0:
        return f"color: {GREEN if v > 0 else RED}; font-weight: 600"
    return ""


def _colour_label(v):
    t = TONE.get(v) if isinstance(v, str) else None
    if t == 1:
        return f"color: {GREEN}"
    if t == -1:
        return f"color: {RED}"
    if t == 2:
        return f"color: {AMBER}"
    return ""


SIGNED = {"1d %", "5d %", "20d %", "60d %", "120d %", "RS 60d", "RS 120d", "OI 5d %", "Basis (ann.)", "From 20d high", "From 52w high", "Skew"}


def style_table(table: pd.DataFrame):
    """A Styler: gains green, losses red, state labels coloured by direction. Always returns a Styler, even for an empty table."""
    sty = table.style
    signed = [c for c in table.columns if c in SIGNED]
    labels = [c for c in table.columns if c in ("Trend", "Momentum", "RS", "F&O", "Buildup")]
    if signed:
        sty = sty.map(_colour_change, subset=signed)
    if labels:
        sty = sty.map(_colour_label, subset=labels)
    return sty


# ================================================================ panels for one instrument
def _fmt(v, kind="num2", unit=""):
    v = _num(v)
    if not math.isfinite(v):
        return "–"
    if kind == "pct":
        return f"{v * 100:+.1f}%"
    if kind == "pct0":
        return f"{v * 100:.0f}%"
    if kind == "num0":
        return f"{v:,.0f}{unit}"
    if kind == "num1":
        return f"{v:,.1f}{unit}"
    if kind == "price":
        return f"{v:,.2f}"
    return f"{v:,.2f}{unit}"


def _vs(close, level):
    c, l = _num(close), _num(level)
    return "–" if not (math.isfinite(c) and math.isfinite(l) and l > 0) else f"{(c / l - 1) * 100:+.1f}%"


def indicator_rows(r) -> list:
    """(group, name, value, reading) rows for the Indicators panel. r is one universe row (a Series or a dict)."""
    g = r.get if hasattr(r, "get") else (lambda k, d=None: r[k] if k in r else d)
    c = g("close")
    rsi, adx = _num(g("rsi_14")), _num(g("adx_14"))
    def band(v, lo, hi, names):
        return "–" if not math.isfinite(v) else (names[0] if v <= lo else names[2] if v >= hi else names[1])
    st_dir = _num(g("st_dir"))
    rows = [
        ("Trend", "Trend state", TREND_LABELS.get(g("trend_state"), "–"), "Averages and ADX: strong needs ADX 25+, any trend label needs ADX 20+"),
        ("Trend", "Close vs EMA 20 / 50 / 200", f"{_vs(c, g('ema_20'))} / {_vs(c, g('ema_50'))} / {_vs(c, g('ema_200'))}", "Percent above (+) or below (−) each average"),
        ("Trend", "ADX (+DI / −DI)", f"{_fmt(adx, 'num0')} ({_fmt(g('plus_di'), 'num0')} / {_fmt(g('minus_di'), 'num0')})", band(adx, 20, 25, ("Weak trend, below 20", "Developing, 20–25", "Strong trend, 25+"))),
        ("Trend", "Supertrend (10, 3)", "–" if not math.isfinite(st_dir) else ("Up" if st_dir > 0 else "Down"), "Stop line " + _vs(c, g("supertrend")) + " from the close"),
        ("Trend", "Weekly trend", {1.0: "Up", -1.0: "Down"}.get(_num(g("wk_trend")), "–"), "Weekly EMA 10 against EMA 30, completed weeks only"),
        ("Trend", "From 52-week high", _fmt(g("dist_hh_252"), "pct"), "Position in the 52-week range: " + _fmt(g("pos_252"), "num2") + " (0 = low, 1 = high)"),
        ("Momentum", "Momentum state", MOMENTUM_LABELS.get(g("momentum_state"), "–"), "RSI 70+ overbought, 30− oversold; strong/weak also need MACD histogram"),
        ("Momentum", "RSI (14)", _fmt(rsi, "num1"), band(rsi, 30, 70, ("Oversold", "Between 30 and 70", "Overbought"))),
        ("Momentum", "MACD histogram", _fmt(g("macd_hist"), "num2"), "Positive: MACD above its signal line"),
        ("Momentum", "Returns 5 / 20 / 60 / 120 days", " / ".join(_fmt(g(f"ret_{n}"), "pct") for n in (5, 20, 60, 120)), "Close against the close that many sessions ago"),
        ("Volume", "Relative volume", _fmt(g("rel_volume"), "num1", "x"), "Today against the median of the previous 20 sessions (" + VOLUME_LABELS.get(g("volume_state"), "–") + ")"),
        ("Volume", "Turnover (20d average)", "–" if not math.isfinite(_num(g("turnover_20"))) else f"₹{_num(g('turnover_20')) / 1e7:,.1f} cr", "Average rupees traded a day"),
        ("Volume", "OBV slope (20d)", _fmt(g("obv_slope_20"), "num2"), "−1 all selling, +1 all buying, by volume"),
        ("Volatility", "ATR (14) / price", _fmt(g("atr_pct"), "num1", "%"), "Average daily range as a share of price"),
        ("Volatility", "Realised volatility (20d)", _fmt(g("hv_20"), "pct0"), "Annualised standard deviation of daily returns"),
        ("Volatility", "Bollinger %B / width rank", f"{_fmt(g('bb_pctb'), 'num2')} / {_fmt(g('bb_width_pct120'), 'num2')}", "Volatility state: " + VOLATILITY_LABELS.get(g("volatility_state"), "–")),
        ("Strength vs NIFTY", "RS 20 / 60 / 120 days", " / ".join(_fmt(g(f"rs_{n}"), "pct") for n in (20, 60, 120)), "Stock return minus NIFTY's over the same sessions"),
        ("Strength vs NIFTY", "RS rank (60d)", _fmt(g("rs_rank_60"), "num2"), "Percentile among all stocks (1.00 = strongest). " + RS_LABELS.get(g("rs_state"), "–")),
    ]
    return rows


def fno_rows(r) -> list:
    """(section, name, value, note) rows for the F&O panel."""
    g = r.get if hasattr(r, "get") else (lambda k, d=None: r[k] if k in r else d)
    em = _num(g("opt_expected_move_pct"))
    spot = _num(g("opt_spot"))
    rng = "–" if not (math.isfinite(em) and math.isfinite(spot)) else f"{spot * (1 - em):,.1f} to {spot * (1 + em):,.1f}"
    q = g("opt_iv_quality")
    qnote = {"good": "5+ call/put pairs traded: a reliable forward", "thin": "3–4 pairs: usable, less precise", "approx": "fewer than 3 pairs: the forward comes from spot (dividends ignored), treat as approximate",
             "stale": "over 90% of the chain did not trade today", "none": "no volatility could be read"}.get(q, "")
    return [
        ("Futures", "Buildup (today)", BUILDUP_LABELS.get(g("fut_buildup"), "–"), "Price against open-interest change; open interest measured on " + str(g("fut_oi_basis") or "–") + " contract(s)"),
        ("Futures", "Streak", "–" if not (_num(g("fut_streak")) > 0) else f"{int(_num(g('fut_streak')))} day(s), price {_fmt(g('fut_streak_pct'), 'pct')}", "Consecutive days of the same type"),
        ("Futures", "Open interest today / 5d / 20d", " / ".join(_fmt(g(k), "pct") for k in ("fut_oi_chg_pct", "fut_oi_chg_5", "fut_oi_chg_20")), "Near + next month, in shares; bonuses and splits already adjusted"),
        ("Futures", "Open interest vs last 20 days", _fmt(g("fut_oi_pct_20"), "num2"), "0 = lowest, 1 = highest of the last 20 sessions"),
        ("Futures", "Basis (annualised) / z-score", f"{_fmt(g('fut_basis_ann'), 'pct')} / {_fmt(g('fut_basis_z'), 'num1')}", "Futures over cash; the z-score needs 20 earlier sessions"),
        ("Futures", "Rollover share / spread cost", f"{_fmt(g('fut_rollover_pct'), 'pct0')} / {_fmt(g('fut_roll_cost_pct'), 'pct')}", "Next-month share of open interest, and next over near close"),
        ("Futures", "Relative volume (futures)", _fmt(g("fut_rel_volume"), "num1", "x"), "Against the median of the previous 20 sessions"),
        ("Options", f"Front expiry", "–" if g("opt_expiry") is None or pd.isna(g("opt_expiry")) else f"{str(g('opt_expiry'))[:10]} ({_fmt(g('opt_dte'), 'num0')} days)", "First expiry with at least 3 days to run"),
        ("Options", "At-the-money implied volatility", _fmt(g("opt_atm_iv"), "pct"), qnote and ("Quality: " + str(q) + " — " + qnote)),
        ("Options", "Expected move to expiry (1 s.d.)", f"{_fmt(em, 'pct')} → {rng}", "Forward × volatility × √time"),
        ("Options", "25-delta skew", _fmt(g("opt_skew_25"), "pct"), "Put volatility minus call volatility; positive = downside costs more"),
        ("Options", "Term slope (back − front)", _fmt(g("opt_term_slope"), "pct"), "Only when the back expiry has 3+ call/put pairs"),
        ("Options", "Put/call ratio (open interest / volume)", f"{_fmt(g('opt_pcr_oi'), 'num2')} / {_fmt(g('opt_pcr_vol'), 'num2')}", "Puts over calls"),
        ("Options", "Call wall / put wall", f"{_fmt(g('opt_call_wall'), 'price')} ({_fmt(g('opt_call_wall_dist'), 'pct')}) / {_fmt(g('opt_put_wall'), 'price')} ({_fmt(g('opt_put_wall_dist'), 'pct')})",
         "Strike with the most call open interest at or above spot / most put open interest at or below it"),
        ("Options", "Max pain", f"{_fmt(g('opt_max_pain'), 'price')} ({_fmt(g('opt_max_pain_dist'), 'pct')})", "Strike where option buyers collect the least at expiry"),
    ]


def data_warnings(r) -> list:
    """Plain-language notes on what is missing or older than the price."""
    g = r.get if hasattr(r, "get") else (lambda k, d=None: r[k] if k in r else d)
    out = []
    if not g("has_futures"):
        out.append("No futures data for this instrument." if g("has_fno") else "This instrument has no futures or options.")
    elif _num(g("fut_lag_days")) > 0:
        out.append(f"Futures data is {int(_num(g('fut_lag_days')))} day(s) older than the price.")
    if g("has_futures") or g("has_fno"):
        if not g("has_options"):
            out.append("No option chain stored for this instrument.")
        elif _num(g("opt_lag_days")) > 0:
            out.append(f"Option data is {int(_num(g('opt_lag_days')))} day(s) older than the price.")
    if _num(g("px_lag_days")) > 0:
        out.append(f"Price data is {int(_num(g('px_lag_days')))} day(s) behind the newest instrument.")
    if g("opt_iv_quality") == "approx":
        out.append("Implied volatility is approximate: fewer than 3 call/put pairs traded.")
    if _num(g("seg_age")) < 200 and _num(g("seg")) > 0:
        out.append("The indicators restarted at a demerger, so the long-term averages are still building.")
    return out
