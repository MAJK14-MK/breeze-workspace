"""Stock indicators on cleaned, split-adjusted DAILY prices.

NOTHING IS STORED. Indicators are worked out when they are read, from the adjusted prices, because a new
bonus or split restates history and a stored RSI or moving average would silently go stale.

WHAT THIS COVERS
  Daily-candle indicators for the short-swing (2 to 20 days) and positional (1 to 3 months) horizons.
  The intraday horizon needs intraday candles, which are not collected yet (Step 24).
  Delivery percentage is not available from Breeze, so it is not used.

THE INDICATORS (standard definitions; Wilder smoothing and EMAs are seeded with a simple average of the first
n values, as in the textbooks and in charting platforms, so the numbers can be compared with your broker)
  trend        ema_20, ema_50, ema_200; adx_14 with plus_di and minus_di; supertrend (ATR 10, factor 3) and
               st_dir (+1 up, -1 down); 20, 55 and 252-day distance from the highest high; wk_trend from weekly
               EMA 10 against EMA 30 (completed weeks only)
  momentum     rsi_14; macd, macd_signal, macd_hist and macd_pct (macd as % of price); returns over 5, 20, 60
               and 120 sessions
  volume       rel_volume (volume / median of the PREVIOUS 20 sessions; at least 15 of them must have traded),
               turnover_20 (average rupees traded),
               obv_slope_20 (net on-balance-volume change over 20 sessions as a share of the volume traded, -1 to +1)
  volatility   atr_14, atr_pct, bollinger bands (20, 2) with bb_width and bb_pctb, bb_width_pct120 (where today's
               width sits among the last 120 sessions), hv_20 (annualised volatility of daily returns)
  position     pos_252 (0 = 52-week low, 1 = 52-week high), dist_ll_252
  strength     rs_20, rs_60, rs_120 (stock return minus NIFTY return over the same sessions), rs_line (stock / NIFTY),
               rs_vs_ma50 (the RS line against its own 50-day average, 40 of 50 days needed), rs_rank_60 (percentile among all stocks that
               day)
  states       trend_state, momentum_state, volume_state, volatility_state, rs_state: plain labels built from the
               columns above with the thresholds listed in STATE_RULES. They DESCRIBE; they do not predict. The
               thresholds are my choices and have not been tested yet (that is Step 20).

NO LOOK-AHEAD. Every value on a date uses only that date and earlier ones. Weekly figures use completed weeks only.
The test suite proves this by recomputing on truncated data and requiring identical values.

DATA QUALITY (from Step 13)
  - a bad_candle (price_ok False) is dropped before anything is calculated;
  - at a demerger or capital-reduction ex-date whose price moved by BREAK_SEGMENT_MIN (8%) or more, the series is
    SPLIT and every indicator restarts, so two different price levels are never mixed in one average. A smaller
    change keeps the series whole (the one-day return on that date is already blanked by Step 13);
  - indicators need their full warm-up inside the current segment, otherwise they are blank (NaN), never guessed.
  seg and seg_age (sessions since the segment started) are in the output.

BLANK MEANS UNKNOWN: a value is NaN when there is not enough history, a needed price is missing, or a division
would be by zero. Nothing is filled in.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- parameters
EMA_SPANS = (20, 50, 200)
RSI_N = 14
ATR_N = 14
ADX_N = 14
ST_N, ST_MULT = 10, 3.0
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
BB_N, BB_K = 20, 2.0
RET_WINDOWS = (5, 20, 60, 120)
RS_WINDOWS = (20, 60, 120)
RS_MA, RS_MA_MIN = 50, 40      # the RS line's 50-day average needs at least 40 of the 50 days
RS_RANK_WINDOW = 60
VOL_N = 20
VOL_MIN = 15                  # volume windows tolerate up to 5 missing or zero-volume days out of 20
HV_N, HV_MIN = 20, 15
SQUEEZE_WINDOW = 120
HIGH_WINDOWS = (20, 55, 252)
WEEK_FAST, WEEK_SLOW = 10, 30
BREAK_SEGMENT_MIN = 0.08      # a level_break moving the price by this much or more restarts the indicators
RANK_MIN_NAMES = 20           # a cross-sectional rank needs at least this many stocks on the day

# first row (0 = first candle of a segment) on which each indicator has a value
WARMUP = {"ema_20": 19, "ema_50": 49, "ema_200": 199, "rsi_14": 14, "atr_14": 13, "adx_14": 27, "plus_di": 14,
          "macd": 25, "macd_signal": 33, "bb_mid": 19, "dist_hh_20": 19, "dist_hh_55": 54, "dist_hh_252": 251, "dist_ll_252": 251, "supertrend": 9, "ret_5": 5, "ret_20": 20, "ret_60": 60,
          "ret_120": 120, "rel_volume": 15, "obv_slope_20": 15, "turnover_20": 14, "hv_20": 15, "bb_width_pct120": 138, "pos_252": 251}

STATE_RULES = {
    "trend_state": "strong_up: close>ema_20>ema_50>ema_200 and adx_14>=25 | up: close>ema_50>ema_200 and adx_14>=20 | "
                   "turning_up: close above all three averages, adx_14>=20 and ema_50 not above ema_200 | "
                   "strong_down / down / turning_down: the mirror | range: anything else, including every day with adx_14<20 | "
                   "n/a: ema_200 or adx_14 missing",
    "momentum_state": "overbought: rsi_14>=70 | oversold: rsi_14<=30 | strong: rsi_14>=55 and macd_hist>0 | "
                      "weak: rsi_14<=45 and macd_hist<0 | neutral: otherwise | n/a: missing",
    "volume_state": "surge: rel_volume>=2 | high: >=1.5 | low: <0.7 | normal: otherwise | n/a: missing",
    "volatility_state": "squeeze: bb_width_pct120<=0.10 | expanded: >=0.90 | normal: otherwise | n/a: missing",
    "rs_state": "leader: rs_rank_60>=0.80 and rs_60>0 | laggard: rs_rank_60<=0.20 and rs_60<0 | neutral | n/a: missing",
}

BASE_COLUMNS = ["stock_code", "ts", "open", "high", "low", "close", "volume", "seg", "seg_age"]
INDICATOR_COLUMNS = (
    ["ema_20", "ema_50", "ema_200", "adx_14", "plus_di", "minus_di", "supertrend", "st_dir",
     "dist_hh_20", "dist_hh_55", "dist_hh_252", "wk_trend", "wk_gap_pct",
     "rsi_14", "macd", "macd_signal", "macd_hist", "macd_pct"] + [f"ret_{n}" for n in RET_WINDOWS] +
    ["rel_volume", "turnover_20", "obv_slope_20",
     "atr_14", "atr_pct", "bb_mid", "bb_upper", "bb_lower", "bb_width", "bb_pctb", "bb_width_pct120", "hv_20",
     "pos_252", "dist_ll_252"] + [f"rs_{n}" for n in RS_WINDOWS] + ["rs_line", "rs_vs_ma50", "rs_rank_60"])
STATE_COLUMNS = ["trend_state", "momentum_state", "volume_state", "volatility_state", "rs_state"]
COLUMNS = BASE_COLUMNS + INDICATOR_COLUMNS + STATE_COLUMNS

HORIZON_COLUMNS = {
    "swing_2_20d": ["ema_20", "ema_50", "supertrend", "st_dir", "adx_14", "rsi_14", "macd_hist", "ret_5", "ret_20", "rel_volume",
                    "atr_14", "atr_pct", "bb_pctb", "bb_width_pct120", "dist_hh_20", "rs_20"],
    "positional_1_3m": ["ema_50", "ema_200", "wk_trend", "wk_gap_pct", "ret_60", "ret_120", "dist_hh_252", "pos_252", "obv_slope_20",
                        "turnover_20", "hv_20", "rs_60", "rs_120", "rs_rank_60", "rs_vs_ma50"],
}


class IndicatorError(Exception):
    """A problem the user must see. The message says what to send us."""


# ================================================================ numeric building blocks
def _recur(x, n: int, alpha: float) -> np.ndarray:
    """Exponential smoothing seeded with the plain average of the first n consecutive finite values.
    A missing value after the seed gives a missing output and leaves the state as it was."""
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    fin = np.isfinite(x)
    c = np.concatenate([[0], np.cumsum(fin)])
    full = (c[n:] - c[:-n]) == n
    if not full.any():
        return out
    start = int(np.argmax(full)) + n - 1
    state = float(x[start - n + 1:start + 1].mean())
    out[start] = state
    for i in range(start + 1, len(x)):
        v = x[i]
        if v == v and v not in (math.inf, -math.inf):
            state += alpha * (v - state)
            out[i] = state
    return out


def ema(x, n: int) -> np.ndarray:
    return _recur(x, n, 2.0 / (n + 1))


def rma(x, n: int) -> np.ndarray:
    """Wilder's smoothing (alpha = 1 / n)."""
    return _recur(x, n, 1.0 / n)


def rolling(x, n: int, how: str, min_periods: int | None = None) -> np.ndarray:
    """Rolling statistic over n rows (today included). Blank until min_periods finite values are in the window (default n)."""
    r = pd.Series(np.asarray(x, dtype=float)).rolling(n, min_periods=n if min_periods is None else min_periods)
    if how == "std0":
        return r.std(ddof=0).to_numpy()
    if how == "std1":
        return r.std(ddof=1).to_numpy()
    return getattr(r, how)().to_numpy()


def rolling_pct(x, window: int) -> np.ndarray:
    """Share of the last `window` values (today included) that are <= today's value. Blank until a full window of finite values."""
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if len(x) < window:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, window)
    with np.errstate(invalid="ignore"):
        pct = (w <= w[:, -1:]).mean(axis=1)
    pct[~np.isfinite(w).all(axis=1)] = np.nan
    out[window - 1:] = pct
    return out


def shift(x, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if n < len(x):
        out[n:] = x[:len(x) - n]
    return out


def true_range(high, low, close) -> np.ndarray:
    """Wilder's true range; the first candle of a series has no previous close, so it is high - low."""
    h, l, c = (np.asarray(a, dtype=float) for a in (high, low, close))
    pc = shift(c, 1)
    tr = np.fmax(h - l, np.fmax(np.abs(h - pc), np.abs(l - pc)))
    tr[0] = h[0] - l[0]
    return tr


def rsi(close, n: int = RSI_N) -> np.ndarray:
    c = np.asarray(close, dtype=float)
    d = c - shift(c, 1)
    gain = np.where(d > 0, d, 0.0)
    loss = np.where(d < 0, -d, 0.0)
    gain[~np.isfinite(d)] = np.nan
    loss[~np.isfinite(d)] = np.nan
    ag, al = rma(gain, n), rma(loss, n)
    out = np.full(len(c), np.nan)
    ok = np.isfinite(ag) & np.isfinite(al)
    both0 = ok & (ag == 0) & (al == 0)
    loss0 = ok & (al == 0) & (ag > 0)
    norm = ok & (al > 0)
    out[norm] = 100.0 - 100.0 / (1.0 + ag[norm] / al[norm])
    out[loss0] = 100.0
    out[both0] = 50.0
    return out


def atr(high, low, close, n: int = ATR_N) -> np.ndarray:
    return rma(true_range(high, low, close), n)


def adx(high, low, close, n: int = ADX_N):
    """(adx, plus_di, minus_di). Directional movement starts on the second candle; all smoothing is Wilder's."""
    h, l, c = (np.asarray(a, dtype=float) for a in (high, low, close))
    up, down = h - shift(h, 1), shift(l, 1) - l
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = true_range(h, l, c)
    for a in (plus_dm, minus_dm, tr):
        a[0] = np.nan
    str_, spdm, smdm = rma(tr, n), rma(plus_dm, n), rma(minus_dm, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi, mdi = 100.0 * spdm / str_, 100.0 * smdm / str_
        tot = pdi + mdi
        dx = np.where(tot > 0, 100.0 * np.abs(pdi - mdi) / tot, 0.0)
    dx[~np.isfinite(pdi) | ~np.isfinite(mdi)] = np.nan
    pdi[~np.isfinite(str_) | (str_ == 0)] = np.nan
    mdi[~np.isfinite(str_) | (str_ == 0)] = np.nan
    return rma(dx, n), pdi, mdi


def macd(close, fast: int = MACD_FAST, slow: int = MACD_SLOW, signal: int = MACD_SIGNAL):
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def bollinger(close, n: int = BB_N, k: float = BB_K):
    c = np.asarray(close, dtype=float)
    mid, sd = rolling(c, n, "mean"), rolling(c, n, "std0")
    upper, lower = mid + k * sd, mid - k * sd
    with np.errstate(divide="ignore", invalid="ignore"):
        width = np.where(mid > 0, (upper - lower) / mid, np.nan)
        rng = upper - lower
        pctb = np.where(rng > 0, (c - lower) / rng, np.nan)
    return mid, upper, lower, width, pctb


def supertrend(high, low, close, n: int = ST_N, mult: float = ST_MULT):
    """(line, direction). Direction +1 is an uptrend (the line is the stop below price), -1 a downtrend.
    The first direction is up if the close is above the midpoint of the candle, else down; it only matters until the first flip."""
    h, l, c = (np.asarray(a, dtype=float) for a in (high, low, close))
    a = atr(h, l, c, n)
    hl2 = (h + l) / 2.0
    ub, lb = hl2 + mult * a, hl2 - mult * a
    line = np.full(len(c), np.nan)
    direc = np.full(len(c), np.nan)
    fin = np.isfinite(a)
    if not fin.any():
        return line, direc
    i0 = int(np.argmax(fin))
    fub, flb = ub[i0], lb[i0]
    d = 1.0 if c[i0] > hl2[i0] else -1.0
    line[i0], direc[i0] = (flb if d > 0 else fub), d
    for i in range(i0 + 1, len(c)):
        if not np.isfinite(a[i]):
            continue
        fub = ub[i] if (ub[i] < fub or c[i - 1] > fub) else fub
        flb = lb[i] if (lb[i] > flb or c[i - 1] < flb) else flb
        if d < 0 and c[i] > fub:
            d = 1.0
        elif d > 0 and c[i] < flb:
            d = -1.0
        line[i], direc[i] = (flb if d > 0 else fub), d
    return line, direc


def obv_slope(close, volume, n: int = 20, min_periods: int = VOL_MIN) -> np.ndarray:
    """Net on-balance-volume change over n sessions divided by the volume traded in them: -1 (all selling) to +1 (all buying)."""
    c, v = np.asarray(close, dtype=float), np.asarray(volume, dtype=float)
    v = np.where(np.isfinite(v) & (v > 0), v, np.nan)
    d = c - shift(c, 1)
    signed = np.where(d > 0, v, np.where(d < 0, -v, 0.0))
    signed[~np.isfinite(d) | ~np.isfinite(v)] = np.nan
    net = rolling(signed, n, "sum", min_periods)
    tot = rolling(np.where(np.isfinite(signed), v, np.nan), n, "sum", min_periods)
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(tot > 0, net / tot, np.nan)
    return out


def weekly_trend(ts: pd.Series, close: np.ndarray, fast: int = WEEK_FAST, slow: int = WEEK_SLOW):
    """(wk_trend, wk_gap_pct) per day from weekly EMAs of COMPLETED weeks only (a day sees the week before its own)."""
    n = len(close)
    wk = pd.DatetimeIndex(ts).to_period("W-FRI")
    df = pd.DataFrame({"wk": wk.asi8, "c": np.asarray(close, dtype=float)})
    last_close = df.groupby("wk", sort=True)["c"].last()
    f, s = ema(last_close.to_numpy(), fast), ema(last_close.to_numpy(), slow)
    with np.errstate(divide="ignore", invalid="ignore"):
        gap = np.where(s > 0, f / s - 1.0, np.nan)
    trend = np.where(np.isfinite(gap), np.sign(gap), np.nan)
    keys = last_close.index.to_numpy()
    prev_gap = pd.Series(gap, index=keys).shift(1)          # the week before
    prev_trend = pd.Series(trend, index=keys).shift(1)
    return df["wk"].map(prev_trend).to_numpy(dtype=float), df["wk"].map(prev_gap).to_numpy(dtype=float)


# ================================================================ one unbroken stretch of one stock
def _series_indicators(g: pd.DataFrame, bench_close: np.ndarray | None) -> dict:
    o, h, l, c = (g[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    v = g["volume"].to_numpy(float) if "volume" in g else np.full(len(g), np.nan)
    n = len(g)
    out = {}
    for span in EMA_SPANS:
        out[f"ema_{span}"] = ema(c, span)
    a, pdi, mdi = adx(h, l, c)
    out["adx_14"], out["plus_di"], out["minus_di"] = a, pdi, mdi
    out["supertrend"], out["st_dir"] = supertrend(h, l, c)
    for w in HIGH_WINDOWS:
        with np.errstate(divide="ignore", invalid="ignore"):
            hh = rolling(h, w, "max")
            out[f"dist_hh_{w}"] = np.where(hh > 0, c / hh - 1.0, np.nan)
    out["wk_trend"], out["wk_gap_pct"] = weekly_trend(g["ts"], c)
    out["rsi_14"] = rsi(c)
    m, sg, hist = macd(c)
    out["macd"], out["macd_signal"], out["macd_hist"] = m, sg, hist
    with np.errstate(divide="ignore", invalid="ignore"):
        out["macd_pct"] = np.where(c > 0, 100.0 * m / c, np.nan)
    for w in RET_WINDOWS:
        out[f"ret_{w}"] = c / shift(c, w) - 1.0
    vv = np.where(np.isfinite(v) & (v > 0), v, np.nan)
    med_prev = shift(rolling(vv, VOL_N, "median", VOL_MIN), 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        out["rel_volume"] = np.where(med_prev > 0, vv / med_prev, np.nan)
    out["turnover_20"] = rolling(np.where(np.isfinite(vv), c * vv, np.nan), VOL_N, "mean", VOL_MIN)
    out["obv_slope_20"] = obv_slope(c, v, 20)
    atr14 = atr(h, l, c)
    out["atr_14"] = atr14
    with np.errstate(divide="ignore", invalid="ignore"):
        out["atr_pct"] = np.where(c > 0, 100.0 * atr14 / c, np.nan)
    mid, up_b, lo_b, width, pctb = bollinger(c)
    out["bb_mid"], out["bb_upper"], out["bb_lower"], out["bb_width"], out["bb_pctb"] = mid, up_b, lo_b, width, pctb
    out["bb_width_pct120"] = rolling_pct(width, SQUEEZE_WINDOW)
    if "ret" in g:        # the clean one-day return from Step 13: blank next to a bad candle, a demerger or a gap
        r = g["ret"].to_numpy(float)
        good = np.isfinite(r) & (r > -1)
        logret = np.where(good, np.log1p(np.where(good, r, 0.0)), np.nan)
    else:
        logret = np.log(c / shift(c, 1))
    out["hv_20"] = rolling(logret, HV_N, "std1", HV_MIN) * math.sqrt(252)
    hh252, ll252 = rolling(h, 252, "max"), rolling(l, 252, "min")
    with np.errstate(divide="ignore", invalid="ignore"):
        out["pos_252"] = np.where(hh252 > ll252, (c - ll252) / (hh252 - ll252), np.nan)
        out["dist_ll_252"] = np.where(ll252 > 0, c / ll252 - 1.0, np.nan)
    nan = np.full(n, np.nan)
    if bench_close is not None:
        b = np.asarray(bench_close, dtype=float)
        bret = {w: b / shift(b, w) - 1.0 for w in RS_WINDOWS}
        for w in RS_WINDOWS:
            out[f"rs_{w}"] = out[f"ret_{w}"] - bret[w]
        with np.errstate(divide="ignore", invalid="ignore"):
            line = np.where(b > 0, c / b, np.nan)
            out["rs_line"] = line
            ma = rolling(line, RS_MA, "mean", RS_MA_MIN)
            out["rs_vs_ma50"] = np.where(ma > 0, line / ma - 1.0, np.nan)
    else:
        for w in RS_WINDOWS:
            out[f"rs_{w}"] = nan.copy()
        out["rs_line"], out["rs_vs_ma50"] = nan.copy(), nan.copy()
    return out


# ================================================================ states
def add_states(df: pd.DataFrame) -> pd.DataFrame:
    """Add the five state labels. They describe the columns; see STATE_RULES."""
    out = df.copy()
    g = lambda k: out[k].to_numpy(float)
    c, e20, e50, e200, adx_v = g("close"), g("ema_20"), g("ema_50"), g("ema_200"), g("adx_14")
    with np.errstate(invalid="ignore"):
        have = np.isfinite(e200) & np.isfinite(adx_v) & np.isfinite(e50) & np.isfinite(e20)
        s_up = (c > e20) & (e20 > e50) & (e50 > e200) & (adx_v >= 25)
        up = (c > e50) & (e50 > e200) & (adx_v >= 20)
        s_dn = (c < e20) & (e20 < e50) & (e50 < e200) & (adx_v >= 25)
        dn = (c < e50) & (e50 < e200) & (adx_v >= 20)
    with np.errstate(invalid="ignore"):
        t_up = (c > e20) & (c > e50) & (c > e200) & (adx_v >= 20)
        t_dn = (c < e20) & (c < e50) & (c < e200) & (adx_v >= 20)
    out["trend_state"] = np.select([~have, s_up, up, t_up, s_dn, dn, t_dn],
                                   ["n/a", "strong_up", "up", "turning_up", "strong_down", "down", "turning_down"], "range")
    r, mh = g("rsi_14"), g("macd_hist")
    with np.errstate(invalid="ignore"):
        out["momentum_state"] = np.select(
            [~np.isfinite(r), r >= 70, r <= 30, (r >= 55) & (mh > 0), (r <= 45) & (mh < 0)],
            ["n/a", "overbought", "oversold", "strong", "weak"], "neutral")
    rv = g("rel_volume")
    with np.errstate(invalid="ignore"):
        out["volume_state"] = np.select([~np.isfinite(rv), rv >= 2.0, rv >= 1.5, rv < 0.7], ["n/a", "surge", "high", "low"], "normal")
    sq = g("bb_width_pct120")
    with np.errstate(invalid="ignore"):
        out["volatility_state"] = np.select([~np.isfinite(sq), sq <= 0.10, sq >= 0.90], ["n/a", "squeeze", "expanded"], "normal")
    rk, r60 = g("rs_rank_60"), g("rs_60")
    with np.errstate(invalid="ignore"):
        out["rs_state"] = np.select([~np.isfinite(rk) | ~np.isfinite(r60), (rk >= 0.80) & (r60 > 0), (rk <= 0.20) & (r60 < 0)],
                                    ["n/a", "leader", "laggard"], "neutral")
    for k in STATE_COLUMNS:
        out[k] = out[k].astype(object)
    return out


# ================================================================ the whole frame
def _clean_input(df: pd.DataFrame) -> pd.DataFrame:
    need = ["stock_code", "ts", "open", "high", "low", "close"]
    missing = [c for c in need if c not in df.columns]
    if missing:
        raise IndicatorError(f"The price table is missing columns {missing}. It needs {need} and optionally volume, dq_flags, price_ok, ret.")
    out = df.copy()
    out["stock_code"] = out["stock_code"].astype(str)
    out["ts"] = pd.to_datetime(out["ts"]).dt.normalize().astype("datetime64[ns]")
    for c in ("open", "high", "low", "close", "volume", "ret"):
        if c in out:
            out[c] = pd.to_numeric(out[c], errors="coerce").astype(float)
    if "price_ok" in out:
        out = out[out["price_ok"].fillna(True).astype(bool)]
    ok = np.isfinite(out[["open", "high", "low", "close"]].to_numpy(float)).all(axis=1) & (out[["open", "high", "low", "close"]].to_numpy(float) > 0).all(axis=1)
    out = out[ok]
    if "dq_flags" not in out:
        out["dq_flags"] = ""
    out["dq_flags"] = out["dq_flags"].fillna("").astype(str)
    out = out.drop_duplicates(["stock_code", "ts"], keep="last")
    return out.sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)


def _segments(df: pd.DataFrame, break_min: float) -> np.ndarray:
    """Segment number per row: increases at a level_break whose price move is at least break_min."""
    code = df["stock_code"].to_numpy()
    close = df["close"].to_numpy(float)
    new_stock = np.r_[True, code[1:] != code[:-1]]
    prev = np.r_[np.nan, close[:-1]]
    with np.errstate(divide="ignore", invalid="ignore"):
        move = np.abs(close / prev - 1.0)
    is_break = df["dq_flags"].str.contains("level_break", regex=False).to_numpy(bool) & ~new_stock & (move >= break_min)
    seg = np.zeros(len(df), dtype=int)
    cur = 0
    for i in range(len(df)):
        if new_stock[i]:
            cur = 0
        elif is_break[i]:
            cur += 1
        seg[i] = cur
    return seg


def compute_indicators(df: pd.DataFrame, benchmark: pd.DataFrame | None = None, exclude_from_rank=(),
                       break_min: float = BREAK_SEGMENT_MIN, rank_min_names: int = RANK_MIN_NAMES,
                       with_states: bool = True) -> pd.DataFrame:
    """Indicators for every stock and day. df needs stock_code, ts, open, high, low, close; it may carry
    volume, dq_flags, price_ok and ret (all produced by quality.load_clean_daily).

    benchmark: a frame with ts and close (NIFTY). Without it the relative-strength columns are blank.
    exclude_from_rank: stock codes (indices, the benchmark) that are not ranked against the stocks.
    """
    d = _clean_input(df)
    n = len(d)
    cols = {k: np.full(n, np.nan) for k in INDICATOR_COLUMNS}
    d["seg"] = _segments(d, break_min) if n else np.zeros(0, dtype=int)
    d["seg_age"] = 0
    bench = None
    if benchmark is not None and len(benchmark):
        b = benchmark[["ts", "close"]].copy()
        b["ts"] = pd.to_datetime(b["ts"]).dt.normalize().astype("datetime64[ns]")
        b["close"] = pd.to_numeric(b["close"], errors="coerce")
        bench = b[b["close"] > 0].drop_duplicates("ts", keep="last").set_index("ts")["close"].sort_index()
    seg_age = np.zeros(n, dtype=int)
    if n:
        key = d["stock_code"].to_numpy().astype(object)
        seg = d["seg"].to_numpy()
        starts = np.flatnonzero(np.r_[True, (key[1:] != key[:-1]) | (seg[1:] != seg[:-1])])
        ends = np.r_[starts[1:], n]
        for s, e in zip(starts, ends):
            g = d.iloc[s:e]
            bc = bench.reindex(pd.DatetimeIndex(g["ts"])).to_numpy(float) if bench is not None else None
            res = _series_indicators(g, bc)
            for k, arr in res.items():
                cols[k][s:e] = arr
            seg_age[s:e] = np.arange(e - s)
    out = d[["stock_code", "ts", "open", "high", "low", "close"]].copy()
    out["volume"] = d["volume"].to_numpy(float) if "volume" in d else np.nan
    out["seg"], out["seg_age"] = d["seg"].to_numpy(), seg_age
    for k in INDICATOR_COLUMNS:
        out[k] = cols[k]
    # percentile of the 60-session relative strength among the stocks on the same day
    ranks = np.full(n, np.nan)
    if n:
        elig = ~out["stock_code"].isin(set(map(str, exclude_from_rank))).to_numpy()
        tmp = out.loc[elig & np.isfinite(out["rs_60"].to_numpy(float)), ["ts", "rs_60"]]
        if len(tmp):
            cnt = tmp.groupby("ts")["rs_60"].transform("count")
            pct = tmp.groupby("ts")["rs_60"].rank(pct=True)
            pct[cnt < rank_min_names] = np.nan
            ranks[out.index.get_indexer(tmp.index)] = pct.to_numpy()
    out["rs_rank_60"] = ranks
    out = out[BASE_COLUMNS + INDICATOR_COLUMNS]
    return add_states(out) if with_states else out


def latest_snapshot(ind: pd.DataFrame) -> pd.DataFrame:
    """The last row of every stock."""
    if ind.empty:
        return ind.copy()
    return ind.sort_values(["stock_code", "ts"], kind="stable").groupby("stock_code", sort=True).tail(1).reset_index(drop=True)


# ================================================================ from the database
def load_indicator_frame(con, codes=None, benchmark_code: str = "NIFTY"):
    """Read cleaned, adjusted daily prices from the database and return (indicators, notes). Read-only."""
    from core import quality

    px = quality.load_clean_daily(con, codes)
    need = ["stock_code", "ts", "open", "high", "low", "close", "volume", "dq_flags", "price_ok", "ret"]
    missing = [c for c in need if c not in px.columns]
    if missing:
        raise IndicatorError(f"quality.load_clean_daily did not return {missing}; got {list(px.columns)}.")
    notes = []
    n_bad = int((~px["price_ok"].fillna(True).astype(bool)).sum())
    if n_bad:
        notes.append(f"{n_bad} bad candle(s) were dropped before calculating (flagged price_ok False in Step 13).")
    bench_px = px if codes is None else quality.load_clean_daily(con, [benchmark_code])
    bench = bench_px[bench_px["stock_code"] == benchmark_code][["ts", "close"]]
    if bench.empty:
        notes.append(f"No daily candles for the benchmark {benchmark_code}: relative strength is blank.")
        bench = None
    idx = {r[0] for r in con.execute("SELECT breeze_code FROM instruments WHERE is_index").fetchall()}
    return compute_indicators(px[need], bench, exclude_from_rank=idx | {benchmark_code}), notes
