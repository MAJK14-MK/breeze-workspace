"""F&O features from FUTURES: buildup type and streaks, open-interest trend, basis trend and rollover.

NOTHING IS STORED. Everything is worked out on read from the continuous futures series built in Step 14
(core/fno_adjust.py: bonuses and splits already adjusted, one row per stock and day, near contract chosen only
within 40 days of expiry). Option-chain features and implied volatility are in core/fno_options.py.

BUILDUP TYPE (price change against open-interest change, on the near contract's own day)
  long_buildup    price up,   open interest up    new buyers are entering
  short_buildup   price down, open interest up    new sellers are entering
  short_covering  price up,   open interest down  sellers are leaving
  long_unwinding  price down, open interest down  buyers are leaving
  none            no change in price or in open interest (or a value is missing)
  A move smaller than MIN_PRICE_MOVE or an open-interest change smaller than MIN_OI_MOVE is 'none': it is noise,
  not a signal. Both thresholds are my choices and are untested until Step 20.

WHICH OPEN INTEREST. Near-month open interest falls on the last days before expiry because positions are rolled to
the next month, not because buyers or sellers left. So:
  * until DTE_USE_TOTAL days before expiry the near contract's own open-interest change is used;
  * from then on, and on the roll day, the change in near + next open interest (total_oi_chg from Step 14) is used;
  * on the expiry day itself no buildup is given at all (settlement is happening, so the numbers are not a view).
  oi_basis tells which one was used ('near', 'total' or 'none').

THE OPEN-INTEREST LEVEL. oi is the open interest of near + next contract (the near contract alone when there is no next
one), in shares. Near-month open interest alone drops at every expiry and jumps at every roll, so only the sum is a
trend. A bonus or split restates the number of shares on the ex-date; Step 14 already restated the history, so changes
across those dates are comparable. oi_chg_5 and oi_chg_20 are the changes over 5 and 20 sessions; oi_pct_20 is where
today's level sits among the last 20 sessions (0 = lowest, 1 = highest), blank until 20 exist.

STREAK. The number of consecutive trading days the same buildup type has held, ending today (1 = today only). A day
with type 'none' or no buildup ends the streak. A streak is counted per stock and never runs across a missing day in
the series (a gap in the data ends it). streak_pct is the price change over the streak: the near contract's own daily
returns multiplied together, so a roll from one contract to the next never adds a jump.

BASIS TREND. basis_pct comes from Step 14 (near close / adjusted cash close - 1) and converges to zero by itself as the
expiry nears, so the trend is read on basis_ann (annualised, blank in the last 3 days). basis_z is today's basis_ann against
the mean and standard deviation of the previous BASIS_WINDOW sessions (today excluded), blank until 20 are available.
basis_chg_5 is the change in basis_ann over 5 sessions (in annual terms: 0.02 = 2 percentage points a year).

ROLLOVER. rollover_pct = next-month open interest / (near + next) open interest. It rises toward 1 in the last days
before expiry. roll_cost_pct = next close / near close - 1 is the calendar spread (the cost of rolling).

NO LOOK-AHEAD. Every value on a date uses only that date and earlier ones. The tests recompute on truncated data and
require identical values.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MIN_PRICE_MOVE = 0.001      # 0.1 percent
MIN_OI_MOVE = 0.005         # 0.5 percent of the open interest
DTE_USE_TOTAL = 5           # within this many calendar days of expiry, use near + next open interest
BASIS_WINDOW = 60
BASIS_MIN = 20
OI_WINDOWS = (5, 20)
MIN_FRONT_DTE = 3           # the front option expiry is the first with at least this many days to run
MAX_STREAK_GAP_DAYS = 7     # a hole of more than this many calendar days in the series ends a streak

TYPES = ("long_buildup", "short_buildup", "short_covering", "long_unwinding", "none")
STREAK_TYPES = TYPES[:4]

OUT_COLUMNS = [
    "stock_code", "trade_date", "near_ok", "near_expiry", "dte", "is_expiry_day", "roll", "close", "price_chg_pct",
    "oi_basis", "oi_chg_pct", "buildup", "streak", "streak_pct", "oi", "oi_chg_5", "oi_chg_20", "oi_pct_20",
    "volume", "rel_volume_fut", "basis_pct", "basis_ann", "basis_z", "basis_chg_5", "rollover_pct", "roll_cost_pct",
    "basis_suspect", "break_flag"]


class FnoEngineError(Exception):
    """A problem the user must see. The message says what to send us."""


# ================================================================ building blocks
def classify_buildup(price_chg: float, oi_chg_pct: float, min_price: float = MIN_PRICE_MOVE, min_oi: float = MIN_OI_MOVE) -> str:
    """The buildup type for one day. Missing values and moves below the noise thresholds give 'none'."""
    if price_chg is None or oi_chg_pct is None or not (math.isfinite(price_chg) and math.isfinite(oi_chg_pct)):
        return "none"
    if abs(price_chg) < min_price or abs(oi_chg_pct) < min_oi:
        return "none"
    if price_chg > 0:
        return "long_buildup" if oi_chg_pct > 0 else "short_covering"
    return "short_buildup" if oi_chg_pct > 0 else "long_unwinding"


def streak_lengths(types, trade_dates, max_gap_days: int = MAX_STREAK_GAP_DAYS) -> np.ndarray:
    """Consecutive days (today included) with the same buildup type. 0 for 'none'. A gap of more than max_gap_days
    calendar days in the dates ends the streak."""
    n = len(types)
    out = np.zeros(n, dtype=int)
    if n == 0:
        return out
    d = pd.to_datetime(pd.Series(trade_dates)).to_numpy("datetime64[ns]")
    gap = np.r_[0.0, np.diff(d).astype("timedelta64[D]").astype(float)]
    run, prev = 0, None
    for i in range(n):
        t = types[i]
        if t not in STREAK_TYPES:
            run, prev = 0, None
        elif t == prev and gap[i] <= max_gap_days:
            run += 1
        else:
            run, prev = 1, t
        out[i] = run
    return out


def _roll(x, n, how, min_periods=None):
    r = pd.Series(np.asarray(x, dtype=float)).rolling(n, min_periods=n if min_periods is None else min_periods)
    return getattr(r, how)().to_numpy()


def _shift(x, n):
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    if n < len(x):
        out[n:] = x[:len(x) - n]
    return out


# ================================================================ the feature frame
def build_fno_features(cont: pd.DataFrame, min_price: float = MIN_PRICE_MOVE, min_oi: float = MIN_OI_MOVE,
                       dte_use_total: int = DTE_USE_TOTAL) -> pd.DataFrame:
    """cont is the output of fno_adjust.build_features (the continuous series with the basis added). One row per
    stock and day, with the columns in OUT_COLUMNS."""
    need = ["stock_code", "trade_date", "near_ok", "near_close", "near_oi", "near_volume", "dte", "is_expiry_day", "roll",
            "near_ret", "near_oi_chg", "total_oi_chg", "oi_total", "next_oi", "next_close", "basis_pct", "basis_ann", "basis_suspect", "break_flag", "near_expiry"]
    if cont is None or len(cont) == 0:
        return pd.DataFrame(columns=OUT_COLUMNS)           # nothing to work on is not an error
    missing = [c for c in need if c not in cont.columns]
    if missing:
        raise FnoEngineError(f"The continuous series is missing columns {missing}. It must come from fno_adjust.build_features.")
    d = cont.copy()
    d["stock_code"] = d["stock_code"].astype(str)
    d["trade_date"] = pd.to_datetime(d["trade_date"]).dt.normalize().astype("datetime64[ns]")
    d = d.sort_values(["stock_code", "trade_date"], kind="stable").reset_index(drop=True)
    parts = []
    for code, g in d.groupby("stock_code", sort=False):
        n = len(g)
        ok = g["near_ok"].to_numpy(bool)
        f = lambda c: pd.to_numeric(g[c], errors="coerce").to_numpy(float)
        close, oi, vol = f("near_close"), f("near_oi"), f("near_volume")
        dte = f("dte")
        exp_day = g["is_expiry_day"].to_numpy(bool)
        roll = g["roll"].to_numpy(bool)
        ret = f("near_ret")
        near_chg, tot_chg, tot_oi = f("near_oi_chg"), f("total_oi_chg"), f("oi_total")
        use_total = ok & ~exp_day & (roll | (dte <= dte_use_total))
        use_near = ok & ~exp_day & ~use_total
        prev_tot = tot_oi - tot_chg                         # total open interest yesterday
        with np.errstate(divide="ignore", invalid="ignore"):
            base_near = oi - near_chg                       # near open interest yesterday
            pct_near = np.where(base_near > 0, near_chg / base_near, np.nan)
            pct_tot = np.where(prev_tot > 0, tot_chg / prev_tot, np.nan)
        oi_chg = np.where(use_total, pct_tot, np.where(use_near, pct_near, np.nan))
        basis_kind = np.where(use_total, "total", np.where(use_near, "near", "none"))
        buildup = np.array([classify_buildup(ret[i], oi_chg[i], min_price, min_oi) if ok[i] else "none" for i in range(n)], dtype=object)
        streak = streak_lengths(buildup, g["trade_date"])
        level = np.where(np.isfinite(tot_oi) & (tot_oi > 0), tot_oi, oi)
        with np.errstate(divide="ignore", invalid="ignore"):
            oi5, oi20 = level / _shift(level, 5) - 1.0, level / _shift(level, 20) - 1.0
            oi_pct20 = _pct_rank(level, 20)
            relv = vol / _shift(_roll(vol, 20, "median", 15), 1)
        oi5[~np.isfinite(oi5)] = np.nan
        oi20[~np.isfinite(oi20)] = np.nan
        relv[~np.isfinite(relv)] = np.nan
        basis, ann = f("basis_pct"), f("basis_ann")
        prior = pd.Series(ann).shift(1)
        mu, sd = prior.rolling(BASIS_WINDOW, min_periods=BASIS_MIN).mean().to_numpy(), prior.rolling(BASIS_WINDOW, min_periods=BASIS_MIN).std(ddof=1).to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            bz = np.where(sd > 0, (ann - mu) / sd, np.nan)
            b5 = ann - _shift(ann, 5)
            rollover = np.where(tot_oi > 0, f("next_oi") / tot_oi, np.nan)
            cost = np.where(close > 0, f("next_close") / close - 1.0, np.nan)
        pc = np.where(np.isfinite(ret), ret, np.nan)
        part = pd.DataFrame({
            "stock_code": code, "trade_date": g["trade_date"].to_numpy(), "near_ok": ok, "near_expiry": g["near_expiry"].to_numpy(),
            "dte": dte, "is_expiry_day": exp_day, "roll": roll, "close": close, "price_chg_pct": pc, "oi_basis": basis_kind,
            "oi_chg_pct": oi_chg, "buildup": buildup, "streak": streak, "oi": level, "oi_chg_5": oi5, "oi_chg_20": oi20,
            "oi_pct_20": oi_pct20, "volume": vol, "rel_volume_fut": relv, "basis_pct": basis, "basis_ann": ann,
            "basis_z": bz, "basis_chg_5": b5, "rollover_pct": rollover, "roll_cost_pct": cost,
            "basis_suspect": g["basis_suspect"].to_numpy(bool), "break_flag": g["break_flag"].to_numpy(bool)})
        # a near contract that is not valid blanks every value on that row
        blank = ~ok
        for c in ("close", "price_chg_pct", "oi_chg_pct", "oi", "oi_chg_5", "oi_chg_20", "oi_pct_20", "volume", "rel_volume_fut",
                  "basis_pct", "basis_ann", "basis_z", "basis_chg_5", "rollover_pct", "roll_cost_pct"):
            part.loc[blank, c] = np.nan
        part.loc[blank, "oi_basis"] = "none"
        parts.append(part)
    out = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=OUT_COLUMNS)
    if len(out):
        out["streak_pct"] = _streak_price_change(out)
    else:
        out["streak_pct"] = pd.Series(dtype=float)
    return out[OUT_COLUMNS].reset_index(drop=True)


def _pct_rank(x, window):
    """Share of the last `window` finite values (today included) that are <= today's value. Blank until a full window."""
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


def _streak_price_change(f: pd.DataFrame) -> np.ndarray:
    """Price change over the streak ending on each row: the daily own-contract returns of the streak multiplied together."""
    res = np.full(len(f), np.nan)
    code = f["stock_code"].to_numpy()
    ret = f["price_chg_pct"].to_numpy(float)
    streak = f["streak"].to_numpy(int)
    for i in range(len(f)):
        s_ = streak[i]
        if s_ <= 0 or i - s_ + 1 < 0 or code[i - s_ + 1] != code[i]:
            continue
        r = ret[i - s_ + 1:i + 1]
        if np.isfinite(r).all():
            res[i] = float(np.prod(1.0 + r) - 1.0)
    return res


def latest_snapshot(feat: pd.DataFrame) -> pd.DataFrame:
    """The newest row of every stock."""
    if feat.empty:
        return feat.copy()
    return feat.sort_values(["stock_code", "trade_date"], kind="stable").groupby("stock_code", sort=True).tail(1).reset_index(drop=True)


# ================================================================ market-wide view
def market_breadth(feat: pd.DataFrame, min_stocks: int = 20) -> pd.DataFrame:
    """One row per day: how many stocks sit in each buildup type, and the share of bullish types. Blank under min_stocks."""
    cols = ["trade_date", "n", "long_buildup", "short_buildup", "short_covering", "long_unwinding", "none", "bullish_share", "bearish_share"]
    if feat.empty:
        return pd.DataFrame(columns=cols)
    f = feat[feat["near_ok"] & ~feat["is_expiry_day"]]
    cnt = f.pivot_table(index="trade_date", columns="buildup", values="stock_code", aggfunc="count", fill_value=0)
    for t in TYPES:
        if t not in cnt:
            cnt[t] = 0
    cnt = cnt[list(TYPES)]
    out = cnt.copy()
    out["n"] = cnt.sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        out["bullish_share"] = (cnt["long_buildup"] + cnt["short_covering"]) / out["n"]
        out["bearish_share"] = (cnt["short_buildup"] + cnt["long_unwinding"]) / out["n"]
    small = out["n"] < min_stocks
    out.loc[small, ["bullish_share", "bearish_share"]] = np.nan
    return out.reset_index()[cols]


# ================================================================ options joined to futures
OPT_COLUMNS = ["opt_expiry", "opt_dte", "opt_spot", "opt_forward", "opt_atm_iv", "opt_expected_move_pct", "opt_skew_25", "opt_pcr_oi", "opt_pcr_vol",
               "opt_call_wall", "opt_call_wall_dist", "opt_call_wall_share", "opt_put_wall", "opt_put_wall_dist", "opt_put_wall_share",
               "opt_max_pain", "opt_max_pain_dist", "opt_back_iv", "opt_term_slope", "opt_iv_rank", "opt_iv_percentile",
               "opt_d_pcr_oi", "opt_d_atm_iv", "opt_put_wall_shift", "opt_call_wall_shift", "opt_chg_ok", "opt_note"]


def front_back(summary: pd.DataFrame, label: str = "eod", min_dte: int = MIN_FRONT_DTE) -> pd.DataFrame:
    """One row per stock and snapshot day: the front option expiry (first with at least min_dte days to run) and the back
    expiry's volatility. term_slope = back volatility - front volatility (positive = later expiries cost more). Index
    chains have weekly expiries, so for an index the 'back' is the next WEEK, not the next month. Columns are OPT_COLUMNS
    plus stock_code and trade_date. Blank for a stock with no expiry that far out."""
    cols = ["stock_code", "trade_date"] + OPT_COLUMNS
    if summary is None or len(summary) == 0:
        return pd.DataFrame(columns=cols)
    s = summary[(summary["snapshot_label"] == label) & (summary["dte"] >= min_dte)].copy()
    s = s.sort_values(["snapshot_date", "stock_code", "expiry_date"], kind="stable")
    s["rk"] = s.groupby(["snapshot_date", "stock_code"]).cumcount()
    front = s[s["rk"] == 0].copy()
    back = s[s["rk"] == 1][["snapshot_date", "stock_code", "atm_iv"]].rename(columns={"atm_iv": "opt_back_iv"})
    f = front.merge(back, how="left", on=["snapshot_date", "stock_code"])
    with np.errstate(divide="ignore", invalid="ignore"):
        spot = f["spot"].to_numpy(float)
        dist = lambda k: np.where(spot > 0, f[k].to_numpy(float) / spot - 1.0, np.nan)
        out = pd.DataFrame({
            "stock_code": f["stock_code"], "trade_date": f["snapshot_date"], "opt_expiry": f["expiry_date"], "opt_dte": f["dte"], "opt_spot": f["spot"],
            "opt_forward": f["forward"], "opt_atm_iv": f["atm_iv"], "opt_expected_move_pct": f["expected_move_pct"], "opt_skew_25": f["skew_25"],
            "opt_pcr_oi": f["pcr_oi"], "opt_pcr_vol": f["pcr_vol"], "opt_call_wall": f["call_wall"], "opt_call_wall_dist": dist("call_wall"),
            "opt_call_wall_share": f["call_wall_share"], "opt_put_wall": f["put_wall"], "opt_put_wall_dist": dist("put_wall"),
            "opt_put_wall_share": f["put_wall_share"], "opt_max_pain": f["max_pain"], "opt_max_pain_dist": dist("max_pain"),
            "opt_back_iv": f["opt_back_iv"], "opt_term_slope": f["opt_back_iv"] - f["atm_iv"],
            "opt_iv_rank": f["iv_rank"] if "iv_rank" in f else np.nan, "opt_iv_percentile": f["iv_percentile"] if "iv_percentile" in f else np.nan,
            "opt_d_pcr_oi": f["d_pcr_oi"] if "d_pcr_oi" in f else np.nan, "opt_d_atm_iv": f["d_atm_iv"] if "d_atm_iv" in f else np.nan,
            "opt_put_wall_shift": f["put_wall_shift"] if "put_wall_shift" in f else np.nan,
            "opt_call_wall_shift": f["call_wall_shift"] if "call_wall_shift" in f else np.nan,
            "opt_chg_ok": f["chg_ok"].astype(bool) if "chg_ok" in f else False, "opt_note": f["note"]})
    return out[cols].reset_index(drop=True)


def build_fno_frame(fut: pd.DataFrame, summary: pd.DataFrame, label: str = "eod") -> pd.DataFrame:
    """Futures features and front-expiry option features side by side, one row per stock and day. It is an OUTER join, so a
    day that has option data but no futures candle yet (or the reverse) keeps its row with the other half blank."""
    opt = front_back(summary, label)
    f = fut.copy()
    f["trade_date"] = pd.to_datetime(f["trade_date"]).dt.normalize().astype("datetime64[ns]")
    if len(opt):
        opt["trade_date"] = pd.to_datetime(opt["trade_date"]).dt.normalize().astype("datetime64[ns]")
    out = f.merge(opt, how="outer", on=["stock_code", "trade_date"]) if len(opt) else f.assign(**{c: np.nan for c in OPT_COLUMNS})
    return out.sort_values(["trade_date", "stock_code"], kind="stable").reset_index(drop=True)


# ================================================================ from the database
def load_fno_features(con, codes=None, overrides_path=None):
    """Read futures, corporate actions and cleaned cash prices; return (features, decisions). Read-only."""
    from core import fno_adjust

    cont, decisions = fno_adjust.load_futures_features(con, codes, overrides_path)
    return build_fno_features(cont), decisions


def load_fno_engine(con, codes=None, overrides_path=None, label: str = "eod", since=None) -> dict:
    """Everything this step computes, from the database (read-only).
    Returns {'futures': buildup frame, 'options': per-expiry chain summaries, 'frame': both joined, 'decisions': Step 14 decisions,
    'notes': list of plain-language remarks}."""
    from core import adjust, fno_options

    notes = []
    fut, decisions = load_fno_features(con, codes, overrides_path)
    try:
        events = adjust.read_table(con)
    except adjust.AdjustError:
        events = None
        notes.append("No corporate_actions table: day-to-day option changes are not checked against bonuses, splits or demergers.")
    try:
        opts = fno_options.load_chain_summaries(con, codes, since, events=events)
    except fno_options.OptionsError as e:
        opts = pd.DataFrame(columns=fno_options.SUMMARY_COLUMNS)
        notes.append(str(e))
    if len(opts) == 0:
        notes.append("No option-chain snapshots stored: the option columns are blank.")
    else:
        days = opts["snapshot_date"].nunique()
        if days < fno_options.HISTORY_MIN:
            notes.append(f"Only {days} day(s) of option-chain history: IV rank and percentile are blank until {fno_options.HISTORY_MIN} days exist.")
    return {"futures": fut, "options": opts, "frame": build_fno_frame(fut, opts, label), "decisions": decisions, "notes": notes}
