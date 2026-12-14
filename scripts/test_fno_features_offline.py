"""Offline test of core/fno_features.py (the Signal Lab's F&O features, the fair test of whether they add anything, the regime-by-regime view, and the per-day cache). No network, no Breeze, no database, no secrets.

THREE KINDS OF CHECK.
  1. A HAND-BUILT WORLD: one symbol over eight days whose chains and future are built so that every feature can be worked out on paper (the arithmetic is in each check's text). A second symbol rolls its near-month
     future; a third has no future at all. The features are checked on those days, then on signals (long, short, a Saturday, a day with no chain near it, an unknown symbol, a target equal to the entry).
  2. NO LOOK-AHEAD: every chain and future AFTER a signal day is replaced by wild values; nothing about that day (and nothing before it) may move.
  3. TWO GENERATED WORLDS (scripts/fno_test_world.py): in the EDGE world the F&O data reveals a hidden trend more cleanly than the prices do, so the F&O model must beat the price-only one on the same folds; in the
     NOISE world nothing predicts anything, so F&O must add nothing and no verdict may claim an edge. A label shuffle must also remove the edge. The cache must give exactly what a fresh computation gives.
Also: the engine's open-interest table (the part the F&O tools spend most of their time in) is compared with its original slower definition on 300 random chains, because speeding it up must not change an answer."""
import hashlib
import math
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(HERE))
missing = []
for module_name, pip_name in (("lightgbm", "lightgbm"), ("sklearn", "scikit-learn")):
    try:
        __import__(module_name)
    except ImportError:
        missing.append(pip_name)
if missing:
    raise SystemExit("STOP: this test needs " + ", ".join(missing) + ". Run:  pip install " + " ".join(missing))
from core import fno_metrics as E
from core import fno_features as FF
from core import opt_greeks as G
from core import signal_lab as L
import fno_test_world as W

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
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001 - a broken tool must FAIL a named check, not crash the test
        return default
def close(a, b, tol=1e-9): return a is not None and b is not None and not (isinstance(a, float) and math.isnan(a)) and abs(a - b) <= tol
def nan(x): return x is None or (isinstance(x, float) and math.isnan(x)) or (isinstance(x, (np.floating,)) and np.isnan(x))
def T(s): return pd.Timestamp(s)
TMP = Path(tempfile.mkdtemp(prefix="bzw_s34_"))
EMPTY_DAILY = pd.DataFrame({c: [np.nan] for c in FF.DAILY_COLUMNS})

# ================================================================ 1. the hand-built world
DAYS = pd.bdate_range("2026-12-01", periods=8)                       # Tue 1 Dec ... Thu 10 Dec
EXP = T("2026-12-29")
def chain_for(sym, i, d, spot, sup, res, sup_extra, expiry=EXP):
    t = (expiry - d).days / 365.0
    rows = []
    for k in (90.0, 100.0, 110.0):
        for side in ("CE", "PE"):
            oi = 100.0 + (600.0 if (side == "CE" and k == res) else 0.0) + (sup_extra if (side == "PE" and k == sup) else 0.0)
            rows.append({"date": d, "symbol": sym, "expiry": expiry, "strike": k, "side": side, "oi": oi, "ltp": G.bs_price(side, spot, k, t, 0.20, G.RATE), "spot": spot})
    return rows
rows_c, rows_f = [], []
for i, d in enumerate(DAYS):
    spot = 100.0 + i
    sup = 90.0 if i < 5 else 100.0                                  # UP's put wall moves up from 90 to 100 on day 5
    sup_extra = 800.0 if i < 4 else 1200.0                          # and gets bigger on day 4
    rows_c += chain_for("UP", i, d, spot, sup, 110.0, sup_extra)
    rows_c += chain_for("RL", i, d, 100.0, 90.0, 110.0, 800.0)
    rows_c += chain_for("NOF", i, d, 100.0, 90.0, 110.0, 800.0)
    b = 0.002 + 0.001 * i                                            # UP's futures premium widens 0.1% a day
    rows_f.append({"date": d, "symbol": "UP", "expiry": EXP, "close": spot * (1 + b), "oi": 1000.0 + 100 * i, "volume": 1.0})
    if i <= 1:                                                       # RL's near month is the contract expiring on 2 Dec; from 3 Dec the next one
        rows_f.append({"date": d, "symbol": "RL", "expiry": DAYS[1], "close": 100.0 + i, "oi": 1000.0, "volume": 1.0})
    else:
        rows_f.append({"date": d, "symbol": "RL", "expiry": EXP, "close": 100.0 + i, "oi": 500.0 + 100 * (i - 2), "volume": 1.0})
CH, FU = pd.DataFrame(rows_c), pd.DataFrame(rows_f)
DT = safely(lambda: FF.daily_table(CH, FU), pd.DataFrame(columns=FF.DAILY_COLUMNS))
def dr(sym, i):
    x = DT[(DT["symbol"] == sym) & (DT["date"] == DAYS[i])]
    return x.iloc[0] if len(x) else pd.Series({c: np.nan for c in FF.DAILY_COLUMNS})
u7, u6, u4 = dr("UP", 7), dr("UP", 6), dr("UP", 4)
check("THE DAILY TABLE HAS ONE ROW PER SYMBOL AND DAY that has a chain (3 symbols x 8 days = 24) in the documented columns, in symbol and date order", lambda: len(DT) == 24 and list(DT.columns) == FF.DAILY_COLUMNS and DT.equals(DT.sort_values(["symbol", "date"]).reset_index(drop=True)) and set(FF.FNO_FEATURES) == set(FF.DAILY_FEATURES) | set(FF.TRADE_FEATURES))
check("UP ON THURSDAY 10 DEC (day 7), BUILDUP BY HAND: the future rose every day and so did its open interest, so it is in a LONG BUILDUP: direction +1 (bullish) and 'new positions' +1; the run is 7 days (days 1 to 7: the first day has no change), signed +7; open interest 1,700 against 1,600 is +6.25%; the price change is (107 x 1.009) / (106 x 1.008) - 1",
      lambda: u7["f_buildup_dir"] == 1.0 and u7["f_buildup_new"] == 1.0 and u7["f_streak_signed"] == 7.0 and close(u7["f_oi_chg_pct"], 6.25, 1e-9) and close(u7["f_price_chg_pct"], (107 * 1.009 / (106 * 1.008) - 1) * 100, 1e-9))
check("UP'S FIRST DAY HAS NO CHANGE (no day before it): its buildup is 'none' (direction 0, new 0, signed streak 0 - a future IS stored) and the changes are empty", lambda: dr("UP", 0)["f_buildup_dir"] == 0.0 and dr("UP", 0)["f_streak_signed"] == 0.0 and nan(dr("UP", 0)["f_oi_chg_pct"]) and nan(dr("UP", 0)["f_price_chg_pct"]))
check("PCR AND ITS 3-DAY CHANGE, by hand: puts 300 + 800 = 1,100 over calls 300 + 600 = 900 = 1.2222 on days 0 to 3; from day 4 the put wall holds 1,200 so puts are 1,500: 1.6667; the change over 3 days is empty for the first 3 days, 1.6667 - 1.2222 = +0.4444 on day 4, and 1.6667 - 1.6667 = 0 on day 7",
      lambda: close(dr("UP", 0)["f_pcr"], 1100 / 900) and close(u4["f_pcr"], 1500 / 900) and all(nan(dr("UP", i)["f_pcr_chg_3"]) for i in (0, 1, 2)) and close(u4["f_pcr_chg_3"], 1500 / 900 - 1100 / 900, 1e-9) and close(u7["f_pcr_chg_3"], 0.0, 1e-12))
check("THE BASIS, by hand: the future's premium over the spot is 0.2% on day 0 and widens by 0.1% a day, so 0.9% on day 7 (107 x 1.009 against 107); its change over 3 observations is 0.9 - 0.6 = +0.3 percentage points; empty for the first 3",
      lambda: close(dr("UP", 0)["f_basis_pct"], 0.2, 1e-9) and close(u7["f_basis_pct"], 0.9, 1e-9) and close(u7["f_basis_chg_3"], 0.3, 1e-9) and nan(dr("UP", 2)["f_basis_chg_3"]) and close(dr("UP", 3)["f_basis_chg_3"], 0.3, 1e-9))
check("THE IMPLIED VOLATILITY is the 20% the prices were built with (to 1e-7), and its RANK IS EMPTY on every day (only 7 earlier days exist; 20 are needed - the roadmap: for stocks it needs months of saved data)", lambda: close(u7["f_atm_iv"], 0.20, 1e-7) and DT["f_iv_rank"].isna().all())
check("THE FLOOR AND THE CEILING over 3 days of the same expiry: UP's support was 90, 90, 90, 90, 90, 100, 100, 100 - so on day 4 it is FLAT (0), on days 5 and 6 RISING (+1: it ended higher without falling), on day 7 FLAT again; the first two days are empty; the resistance never moved: flat (0) from day 2",
      lambda: nan(dr("UP", 1)["f_floor"]) and dr("UP", 2)["f_floor"] == 0.0 and u4["f_floor"] == 0.0 and dr("UP", 5)["f_floor"] == 1.0 and u6["f_floor"] == 1.0 and u7["f_floor"] == 0.0 and nan(dr("UP", 1)["f_ceiling"]) and u7["f_ceiling"] == 0.0)
check("THE DISTANCES, by hand, on day 7 (spot 107): the support at 100 is 7 below = 6.5421% of the spot; the resistance at 110 is 3 above = 2.8037%; max pain, by the engine's rule (settling at 90 costs 15,000, at 100 costs 2,000, at 110 costs 3,000), is 100: 6.5421% BELOW the spot, so -6.5421; 19 calendar days to the 29 Dec expiry",
      lambda: close(u7["f_support_dist_pct"], 7 / 107 * 100, 1e-9) and close(u7["f_resistance_dist_pct"], 3 / 107 * 100, 1e-9) and close(u7["f_max_pain_dist_pct"], -7 / 107 * 100, 1e-9) and u7["f_dte"] == 19.0 and dr("UP", 0)["f_dte"] == 28.0)
rl2, rl3, rl4 = dr("RL", 2), dr("RL", 3), dr("RL", 4)
check("RL, WHOSE NEAR MONTH ROLLED: on 2 Dec (day 1) its future is the contract expiring that day; on 3 Dec (day 2) the near month is the NEXT contract, so there is nothing to compare with: the open-interest change is EMPTY and the buildup is 'none' (direction 0), not a fake one; on 4 Dec it is compared with 3 Dec's same contract: price 103/102 - 1, open interest 600/500 - 1 = +20%: a long buildup of 1 day",
      lambda: nan(rl2["f_oi_chg_pct"]) and rl2["f_buildup_dir"] == 0.0 and nan(rl2["f_price_chg_pct"]) and close(rl3["f_oi_chg_pct"], 20.0, 1e-9) and close(rl3["f_price_chg_pct"], (103 / 102 - 1) * 100, 1e-9) and rl3["f_buildup_dir"] == 1.0 and rl3["f_streak_signed"] == 1.0)
nf = dr("NOF", 7)
check("NOF, WITH NO FUTURE STORED: every futures-based feature is EMPTY (not zero): buildup, streak, open-interest and price changes, basis; the chain-based ones are there (PCR 1.2222, IV 20%, support 90, resistance 110 distances)", lambda: all(nan(nf[c]) for c in ("f_buildup_dir", "f_buildup_new", "f_streak_signed", "f_oi_chg_pct", "f_price_chg_pct", "f_basis_pct", "f_basis_chg_3")) and close(nf["f_pcr"], 1100 / 900) and close(nf["f_atm_iv"], 0.20, 1e-7) and close(nf["f_support_dist_pct"], 10.0) and close(nf["f_resistance_dist_pct"], 10.0))
DT_nofut = safely(lambda: FF.daily_table(CH, FU.iloc[0:0]), pd.DataFrame(columns=FF.DAILY_COLUMNS))
check("NO FUTURES TABLE AT ALL: the table is still built (24 rows) with the chain features and every futures feature empty; no chains at all gives an empty table with the columns", lambda: len(DT_nofut) == 24 and DT_nofut["f_buildup_dir"].isna().all() and DT_nofut["f_basis_pct"].isna().all() and DT_nofut["f_pcr"].notna().all() and (lambda e: len(e) == 0 and list(e.columns) == FF.DAILY_COLUMNS)(FF.daily_table(CH.iloc[0:0], FU)))

# ---- onto the signals
SIG = pd.DataFrame([("UP", "2026-12-10", 107.0, 103.0, 110.5), ("UP", "2026-12-10", 107.0, 103.0, 108.0), ("UP", "2026-12-10", 107.0, 111.0, 103.0), ("UP", "2026-12-09", 106.0, 102.0, 109.0),
                    ("UP", "2026-12-12", 107.0, 103.0, 110.5), ("UP", "2026-12-15", 107.0, 103.0, 110.5), ("ZZZ", "2026-12-10", 50.0, 48.0, 54.0), ("UP", "2026-12-10", 107.0, 103.0, 107.0)], columns=["symbol", "date", "close", "stop", "t1"])
SIG["date"] = pd.to_datetime(SIG["date"])
SIG.index = [10 * k for k in range(len(SIG))]                        # the signals keep their own index
AT = safely(lambda: FF.attach(SIG, DT), SIG.assign(**{c: np.nan for c in FF.FNO_FEATURES + ["f_gap_days"]}))
def ar(k): return AT.iloc[k]
check("ATTACH KEEPS EVERY SIGNAL IN ITS OWN ORDER WITH ITS OWN INDEX and its own columns, and adds the 17 day features, the 3 trade features and f_gap_days", lambda: list(AT.index) == list(SIG.index) and list(AT["symbol"]) == list(SIG["symbol"]) and list(AT["date"]) == list(SIG["date"]) and all(c in AT.columns for c in FF.FNO_FEATURES + ["f_gap_days"]) and len(FF.FNO_FEATURES) == 20)
check("A SIGNAL ON UP'S OWN DAY takes that day's figures (the same as the daily table's day 7: buildup +1, streak 7, PCR 1.6667, support distance 6.5421%), with a gap of 0 days", lambda: ar(0)["f_gap_days"] == 0.0 and ar(0)["f_buildup_dir"] == 1.0 and ar(0)["f_streak_signed"] == 7.0 and close(ar(0)["f_pcr"], 1500 / 900) and close(ar(0)["f_support_dist_pct"], 7 / 107 * 100, 1e-9))
check("THE WALL RATIO, by hand: a LONG from 107 to 110.5 has the resistance wall at 110 standing 3 of the 3.5 points of the way: 3 / 3.5 = 0.8571 (the wall BLOCKS the target); with target 1 at 108 the wall is beyond it: 3 / 1 = 3.0 (clear); a SHORT from 107 to 103 has the support wall at 100 beyond its target: (107 - 100) / (107 - 103) = 1.75; a long from 106 to 109 on day 6: (110 - 106) / 3 = 1.3333",
      lambda: close(ar(0)["f_wall_ratio"], 3 / 3.5, 1e-9) and close(ar(1)["f_wall_ratio"], 3.0, 1e-9) and close(ar(2)["f_wall_ratio"], 1.75, 1e-9) and close(ar(3)["f_wall_ratio"], 4 / 3, 1e-9))
check("THE AGREEMENT FEATURES, by hand: a long in a bullish buildup: +1; a SHORT in the same long buildup: -1 (it points the other way); the trend agreement is the floor for a long (day 7 flat: 0; day 6 rising: +1) and the NEGATED ceiling for a short (flat ceiling: 0)",
      lambda: ar(0)["f_buildup_agree"] == 1.0 and ar(2)["f_buildup_agree"] == -1.0 and ar(0)["f_trend_agree"] == 0.0 and ar(3)["f_trend_agree"] == 1.0 and ar(2)["f_trend_agree"] == 0.0 and ar(3)["f_buildup_agree"] == 1.0)
check("A SATURDAY SIGNAL (12 Dec, no chain that day) takes the LATEST EARLIER chain, Thursday's (a gap of 2 days), never a later one; a signal 5 days after the last chain (Tuesday 15 Dec) is beyond the 3-day tolerance and gets EMPTY F&O features and an empty gap", lambda: ar(4)["f_gap_days"] == 2.0 and ar(4)["f_buildup_dir"] == 1.0 and close(ar(4)["f_pcr"], 1500 / 900) and nan(ar(5)["f_gap_days"]) and all(nan(ar(5)[c]) for c in FF.FNO_FEATURES))
check("AN UNKNOWN SYMBOL (ZZZ) and A TARGET EQUAL TO THE ENTRY: the unknown one has no F&O features; the one with no direction has its day features but no trade features (agreement and wall ratio empty)", lambda: nan(ar(6)["f_gap_days"]) and all(nan(ar(6)[c]) for c in FF.FNO_FEATURES) and ar(7)["f_gap_days"] == 0.0 and ar(7)["f_buildup_dir"] == 1.0 and all(nan(ar(7)[c]) for c in FF.TRADE_FEATURES))
cov = FF.coverage(AT.assign(label=[1, 0, np.nan, 1, 0, 1, 0, np.nan]))
check("COVERAGE says how many signals have F&O data and how many of those have an outcome: 8 signals, 6 with F&O data (the Tuesday one and ZZZ have none), 4 of them labelled; the share is 0.75; the first and last day of the covered signals are 9 and 12 Dec", lambda: cov["signals"] == 8 and cov["with_fno"] == 6 and cov["labelled_with_fno"] == 4 and cov["share"] == 0.75 and cov["first_day"] == T("2026-12-09") and cov["last_day"] == T("2026-12-12") and FF.coverage(SIG.iloc[0:0])["share"] == 0.0)
check("ATTACHING TO NOTHING is safe: no signals or no daily table gives the signals back with empty F&O columns, never an error", lambda: len(FF.attach(SIG.iloc[0:0], DT)) == 0 and FF.attach(SIG, DT.iloc[0:0])["f_pcr"].isna().all() and len(FF.attach(SIG, DT.iloc[0:0])) == len(SIG))

# ---- a symbol whose nearest expiry ROLLS (so the 'same expiry' grouping matters) and whose walls move
EXP_A = T("2026-12-04")
def generic_chain(sym, d, spot, expiry, pcr_put_extra, sup, res, iv=0.20):
    t = max((expiry - d).days, 0) / 365.0
    rows = []
    for k in (90.0, 100.0, 110.0):
        for side in ("CE", "PE"):
            oi = 100.0 + (600.0 if (side == "CE" and k == res) else 0.0) + (pcr_put_extra if (side == "PE" and k == sup) else 0.0)
            rows.append({"date": d, "symbol": sym, "expiry": expiry, "strike": k, "side": side, "oi": oi, "ltp": G.bs_price(side, spot, k, t, iv, G.RATE) if t > 0 else max(spot - k, 0.0) if side == "CE" else max(k - spot, 0.0), "spot": spot})
    return rows
rc_c, rc_f = [], []
PUT_EXTRA = [800, 800, 800, 800, 1400, 1400, 1400, 1400]                 # puts at the support strike: PCR 1.2222 for the first expiry's days, then 1.8889 (put total 1,700 over calls 900)
SUP_RC = [90, 90, 90, 90, 100, 100, 100, 100]
RES_RC = [110, 110, 110, 110, 110, 110, 100, 100]                         # the resistance wall falls from 110 to 100 on the 7th day (Dec 9)
for i, d in enumerate(DAYS):
    ex = EXP_A if i <= 3 else EXP
    rc_c += generic_chain("RC", d, 100.0, ex, PUT_EXTRA[i], SUP_RC[i], RES_RC[i])
    b = 0.001 * (i + 1) if i <= 3 else 0.010 + 0.002 * (i - 4)             # the future's premium: 0.1% ... 0.4% on the first contract, then 1.0%, 1.2%, 1.4%, 1.6% on the next
    rc_f.append({"date": d, "symbol": "RC", "expiry": ex, "close": 100.0 * (1 + b), "oi": 1000.0 + 10 * i, "volume": 1.0})
DT_RC = safely(lambda: FF.daily_table(pd.DataFrame(rc_c), pd.DataFrame(rc_f)), pd.DataFrame(columns=FF.DAILY_COLUMNS))
def rc(i):
    x_ = DT_RC[DT_RC["date"] == DAYS[i]]
    return x_.iloc[0] if len(x_) else pd.Series({c: np.nan for c in FF.DAILY_COLUMNS})
check("ACROSS AN EXPIRY ROLL NOTHING IS COMPARED WITH THE OTHER CONTRACT, by hand (RC's nearest expiry is 4 Dec for its first four days, 1 to 4 Dec, and 29 Dec from 7 Dec): the 3-day PCR change on the 4th day of the OLD expiry (4 Dec) is a real 0 (the same contract's PCR 3 days earlier was the same); on the first THREE days of the NEW expiry (7, 8, 9 Dec) it is EMPTY - there are older days, but of the other contract; on the 4th day of the new expiry (10 Dec) it is its PCR (put total 1,700 over calls 900 = 1.8889) against 7 Dec's: 0",
      lambda: close(rc(7)["f_pcr"], 1700 / 900) and close(rc(3)["f_pcr_chg_3"], 0.0, 1e-12) and nan(rc(4)["f_pcr_chg_3"]) and nan(rc(5)["f_pcr_chg_3"]) and nan(rc(6)["f_pcr_chg_3"]) and close(rc(7)["f_pcr_chg_3"], 0.0, 1e-12))
check("...THE BASIS CHANGE IS WITHIN ONE CONTRACT TOO: on 10 Dec (the 4th observation of the new contract) it is 1.6% - 1.0% = +0.6 points, not 1.6% - 0.4%; it is EMPTY for the first three observations of the new contract (7, 8, 9 Dec); the first contract's own 4th day (4 Dec) is 0.4% - 0.1% = +0.3",
      lambda: close(rc(7)["f_basis_chg_3"], 0.6, 1e-9) and nan(rc(4)["f_basis_chg_3"]) and nan(rc(5)["f_basis_chg_3"]) and nan(rc(6)["f_basis_chg_3"]) and close(rc(3)["f_basis_chg_3"], 0.3, 1e-9))
check("...AND SO ARE THE FLOOR AND THE CEILING: the support (all 100 in the new expiry) has a floor that is EMPTY on the first two days of the new expiry (7 and 8 Dec: fewer than 3 days of that expiry), flat (0) on 9 and 10 Dec; the resistance of the new expiry runs 110, 110, 100, 100: empty on 7 and 8 Dec, then FALLING (-1) on 9 Dec ([110, 110, 100]) and on 10 Dec ([110, 100, 100]) - a symbol-wide look would have called 7 Dec's floor 'rising' (90, 90, 100)",
      lambda: nan(rc(4)["f_floor"]) and nan(rc(5)["f_floor"]) and rc(6)["f_floor"] == 0.0 and rc(7)["f_floor"] == 0.0 and nan(rc(4)["f_ceiling"]) and nan(rc(5)["f_ceiling"]) and rc(6)["f_ceiling"] == -1.0 and rc(7)["f_ceiling"] == -1.0)
rc_sig = pd.DataFrame([("RC", "2026-12-10", 100.0, 104.0, 94.0), ("RC", "2026-12-10", 100.0, 96.0, 106.0)], columns=["symbol", "date", "close", "t1", "stop"]).assign(date=lambda d: pd.to_datetime(d["date"]))
rc_at = safely(lambda: FF.attach(rc_sig, DT_RC), rc_sig.assign(**{c: np.nan for c in FF.FNO_FEATURES}))
check("THE TREND AGREEMENT FOR A SHORT USES THE CEILING, NEGATED: on 10 Dec RC's ceiling is falling (-1): a SHORT (target below the entry) gets +1 (a falling ceiling is good for a short), while a LONG gets the floor's value (flat: 0) - a falling ceiling must never read as good for a long", lambda: rc_at.iloc[1]["f_trend_agree"] == 1.0 and rc_at.iloc[0]["f_trend_agree"] == 0.0)
# ---- the other three buildup types, in a sequence built to show each once
uw_c, uw_f = [], []
UW_CLOSE, UW_OI = [100.0, 101.0, 100.0, 99.0], [1000.0, 900.0, 950.0, 900.0]
for i in range(4):
    uw_c += generic_chain("UW", DAYS[i], 100.0, EXP, 800, 90.0, 110.0)
    uw_f.append({"date": DAYS[i], "symbol": "UW", "expiry": EXP, "close": UW_CLOSE[i], "oi": UW_OI[i], "volume": 1.0})
DT_UW = safely(lambda: FF.daily_table(pd.DataFrame(uw_c), pd.DataFrame(uw_f)), pd.DataFrame(columns=FF.DAILY_COLUMNS))
def uw(i):
    x_ = DT_UW[DT_UW["date"] == DAYS[i]]
    return x_.iloc[0] if len(x_) else pd.Series({c: np.nan for c in FF.DAILY_COLUMNS})
check("THE OTHER THREE BUILDUP TYPES, by hand, in a sequence that shows each once (price 100, 101, 100, 99; open interest 1,000, 900, 950, 900): day 1 price UP and open interest DOWN = SHORT COVERING: bullish (+1) and positions CLOSING (-1), signed run +1; day 2 price DOWN and open interest UP = SHORT BUILDUP: bearish (-1), new positions (+1), signed run -1; day 3 price DOWN and open interest DOWN = LONG UNWINDING: bearish (-1), closing (-1), signed run -1",
      lambda: uw(1)["f_buildup_dir"] == 1.0 and uw(1)["f_buildup_new"] == -1.0 and uw(1)["f_streak_signed"] == 1.0 and uw(2)["f_buildup_dir"] == -1.0 and uw(2)["f_buildup_new"] == 1.0 and uw(2)["f_streak_signed"] == -1.0 and uw(3)["f_buildup_dir"] == -1.0 and uw(3)["f_buildup_new"] == -1.0 and uw(3)["f_streak_signed"] == -1.0)
check("A BEARISH RUN IS SIGNED NEGATIVE: three short-buildup days in a row (price falling, open interest rising) give a signed streak of -3 on the third - the run length times the direction", lambda: (lambda d3: d3.iloc[3]["f_streak_signed"] == -3.0 and d3.iloc[3]["f_buildup_dir"] == -1.0)(FF.daily_table(pd.DataFrame(sum([generic_chain("SB", DAYS[i], 100.0, EXP, 800, 90.0, 110.0) for i in range(4)], [])), pd.DataFrame([{"date": DAYS[i], "symbol": "SB", "expiry": EXP, "close": 100.0 - i, "oi": 1000.0 + 50 * i, "volume": 1.0} for i in range(4)]))))
# ---- the IV rank boundary (20 earlier days)
def iv_world(n_days, last_iv=None):
    ds = pd.bdate_range("2026-10-01", periods=n_days)
    rows = []
    for i, d in enumerate(ds):
        iv = last_iv if (last_iv is not None and i == n_days - 1) else 0.10 + 0.01 * i
        rows += generic_chain("IVR", d, 100.0, T("2027-01-28"), 800, 90.0, 110.0, iv=iv)
    return pd.DataFrame(rows)
DT_IV = safely(lambda: FF.daily_table(iv_world(26), pd.DataFrame(columns=["date", "symbol", "expiry", "close", "oi", "volume"])), pd.DataFrame(columns=FF.DAILY_COLUMNS))
DT_IV2 = safely(lambda: FF.daily_table(iv_world(25, last_iv=0.175), pd.DataFrame(columns=["date", "symbol", "expiry", "close", "oi", "volume"])), pd.DataFrame(columns=FF.DAILY_COLUMNS))
check("THE IV RANK APPEARS EXACTLY WHEN 20 EARLIER DAYS EXIST and never counts today: with the volatility rising 0.10, 0.11, ... a day with 19 earlier days (index 19) is EMPTY, the day with 20 earlier days (index 20) is 100 (today's IV is the highest ever); a middle value, by hand: on day 24 an IV of 0.175 against the 24 earlier days 0.10 to 0.33 ranks (0.175 - 0.10) / (0.33 - 0.10) = 32.61",
      lambda: DT_IV["f_iv_rank"].iloc[:20].isna().all() and close(DT_IV["f_iv_rank"].iloc[20], 100.0, 1e-4) and close(DT_IV["f_iv_rank"].iloc[25], 100.0, 1e-4) and close(DT_IV2["f_iv_rank"].iloc[24], 100 * 0.075 / 0.23, 1e-3) and close(DT_IV["f_atm_iv"].iloc[10], 0.20, 1e-6))

# ================================================================ 2. no look-ahead
CHW, FUW = CH.copy(), FU.copy()
late = CHW["date"] > DAYS[6]
CHW.loc[late, "oi"] = CHW.loc[late, "oi"] * 10 + 999
CHW.loc[late, "ltp"] = CHW.loc[late, "ltp"] * 3
CHW.loc[late, "spot"] = CHW.loc[late, "spot"] * 2
latef = FUW["date"] > DAYS[6]
FUW.loc[latef, "close"], FUW.loc[latef, "oi"] = FUW.loc[latef, "close"] * 2, FUW.loc[latef, "oi"] * 50
DTW = safely(lambda: FF.daily_table(CHW, FUW), pd.DataFrame(columns=FF.DAILY_COLUMNS))
before_a = DT[DT["date"] <= DAYS[6]].reset_index(drop=True)
before_b = DTW[DTW["date"] <= DAYS[6]].reset_index(drop=True)
check("NO LOOK-AHEAD IN THE DAY TABLE: replacing every chain and every future AFTER 9 Dec with wild values (open interest x10, prices x3, spot x2, futures x2) leaves EVERY row up to and including 9 Dec exactly unchanged, for every feature, while 10 Dec's own row does change (so the wild values really reached it)",
      lambda: len(before_a) == len(before_b) == 21 and before_a.equals(before_b) and not DT[DT["date"] == DAYS[7]].reset_index(drop=True).equals(DTW[DTW["date"] == DAYS[7]].reset_index(drop=True)))
AT_a, AT_b = FF.attach(SIG.iloc[[3]], DT), FF.attach(SIG.iloc[[3]], DTW)
check("...and NOTHING OF A SIGNAL ON 9 DEC MOVES: its 20 F&O features and its gap are identical in both versions", lambda: all((AT_a.iloc[0][c] == AT_b.iloc[0][c]) or (nan(AT_a.iloc[0][c]) and nan(AT_b.iloc[0][c])) for c in FF.FNO_FEATURES + ["f_gap_days"]))
SAT = SIG.iloc[[4]].assign(date=T("2026-12-12"))
SUNDAY = FF.attach(pd.DataFrame({"symbol": ["UP"], "date": [T("2026-12-06")], "close": [104.0], "stop": [100.0], "t1": [108.0]}), DT)
check("A SIGNAL BETWEEN TWO CHAIN DAYS TAKES THE EARLIER ONE even when the later is nearer: a Sunday signal (6 Dec) has Friday 4 Dec's chain (2 days before; PCR 1.2222, its put wall still 800) and not Monday 7 Dec's (1 day after; PCR 1.6667)", lambda: SUNDAY.iloc[0]["f_gap_days"] == 2.0 and close(SUNDAY.iloc[0]["f_pcr"], 1100 / 900) and SUNDAY.iloc[0]["f_floor"] == 0.0)
check("A SIGNAL NEVER TAKES A LATER CHAIN: a signal dated 8 Dec uses 8 Dec's row (gap 0) even though 9 and 10 Dec exist, and a signal dated 30 Nov (before every chain) has no F&O features", lambda: FF.attach(SIG.iloc[[3]].assign(date=T("2026-12-08")), DT).iloc[0]["f_gap_days"] == 0.0 and close(FF.attach(SIG.iloc[[3]].assign(date=T("2026-12-08")), DT).iloc[0]["f_pcr"], 1500 / 900) and nan(FF.attach(SIG.iloc[[3]].assign(date=T("2026-11-30")), DT).iloc[0]["f_gap_days"]))

# ================================================================ 3. the cache
calls = []
real_dm = E.daily_metrics
def spy(chains, *a, **k):
    calls.append(len(chains.groupby(["symbol", "date"])))
    return real_dm(chains, *a, **k)
E.daily_metrics = spy
try:
    CF = TMP / "cache" / "dm.parquet"
    c1 = safely(lambda: FF.daily_table(CH, FU, cache_file=CF), pd.DataFrame()); n1 = list(calls)
    calls.clear(); c2 = safely(lambda: FF.daily_table(CH, FU, cache_file=CF), pd.DataFrame()); n2 = list(calls)
    calls.clear(); c3 = safely(lambda: FF.daily_table(CH[CH["date"] <= DAYS[5]], FU, cache_file=CF), pd.DataFrame()); n3 = list(calls)
    calls.clear(); c4 = safely(lambda: FF.daily_table(CH, FU, cache_file=CF), pd.DataFrame()); n4 = list(calls)
    calls.clear(); CHx = CH.copy(); CHx.loc[(CHx["symbol"] == "UP") & (CHx["date"] == DAYS[3]) & (CHx["strike"] == 100.0) & (CHx["side"] == "PE"), "oi"] += 500.0
    c5 = safely(lambda: FF.daily_table(CHx, FU, cache_file=CF), pd.DataFrame()); n5 = list(calls)
    calls.clear(); c6 = safely(lambda: FF.daily_table(CH, FU, window_pct=0.05, cache_file=CF), pd.DataFrame()); n6 = list(calls)
    CF.parent.mkdir(parents=True, exist_ok=True)
    CF.write_bytes(b"this is not a parquet file")
    calls.clear(); c7 = safely(lambda: FF.daily_table(CH, FU, cache_file=CF), pd.DataFrame()); n7 = list(calls)
finally:
    E.daily_metrics = real_dm
check("THE CACHE, STEP BY STEP: the first call works out all 24 symbol-days and writes the file; the second works out NOTHING (read back) and returns exactly the same table; the table equals one made with no cache at all",
      lambda: n1 == [24] and CF.exists() and n2 == [] and c1.equals(DT) and c2.equals(DT))
check("...a call on only the first six days computes nothing and returns just those days (18 rows); and asking again for all eight STILL computes nothing, because the cache kept the days that were not asked for - a smaller request never throws stored days away", lambda: n3 == [] and len(c3) == 18 and c3["date"].max() == DAYS[5] and n4 == [] and c4.equals(DT) and len(pd.read_parquet(CF)) == 24)
CF_GROW = TMP / "cache_grow" / "dm.parquet"
calls.clear(); E.daily_metrics = spy
try:
    g1 = safely(lambda: FF.daily_table(CH[CH["date"] <= DAYS[5]], FU, cache_file=CF_GROW), pd.DataFrame()); ng1 = list(calls)
    calls.clear(); g2 = safely(lambda: FF.daily_table(CH, FU, cache_file=CF_GROW), pd.DataFrame()); ng2 = list(calls)
finally:
    E.daily_metrics = real_dm
check("A GROWING DATABASE (the real case: one new day a day): first 6 days worked out (18 symbol-days), then all 8 days asked for: ONLY the 6 new symbol-days (2 days x 3 symbols) are worked out, and the table equals the one made from scratch", lambda: ng1 == [18] and ng2 == [6] and g2.equals(DT))
check("A DAY WHOSE CHAIN ROWS CHANGED (UP's 100 put on day 3 has 500 more open interest) IS WORKED OUT AGAIN - only that one symbol-day - and its PCR changes; a different wall window is a different cache and everything is worked out again (24)",
      lambda: n5 == [1] and not close(c5[(c5.symbol == "UP") & (c5.date == DAYS[3])].iloc[0]["f_pcr"], dr("UP", 3)["f_pcr"]) and n6 == [24] and len(c6) == 24)
check("A DAMAGED CACHE FILE IS IGNORED AND REBUILT (all 24 worked out again, the right table returned, the file readable afterwards); no cache file means the old behaviour", lambda: n7 == [24] and c7.equals(DT) and len(pd.read_parquet(CF)) == 24 and FF.daily_table(CH, FU).equals(DT))
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        FF.daily_table(CH, FU, cache_file=TMP / "cache2" / "x.parquet"); err = None
    except OSError as e:
        err = str(e)
finally:
    os.replace = real_replace
check("A CACHE WRITE THAT FAILS AT THE LAST STEP raises and leaves neither the file nor a .tmp", lambda: err == "disk full" and not list((TMP / "cache2").glob("*")))

# ================================================================ 4. the engine's open-interest table against its original definition
def reference_oi_by_strike(c):
    """The ORIGINAL definition (a pivot table), kept here as the yardstick."""
    if not len(c):
        return pd.DataFrame(columns=["call_oi", "put_oi"], dtype=float)
    p = c.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").reindex(columns=["CE", "PE"]).fillna(0.0)
    p.columns = ["call_oi", "put_oi"]
    return p.sort_index()
rng = np.random.default_rng(1)
diffs = 0
for _ in range(300):
    n = int(rng.integers(0, 14))
    c = pd.DataFrame({"strike": rng.choice([90.0, 95.0, 100.0, 105.0, 110.0, 120.0], size=n), "side": rng.choice(["CE", "PE", "CE", "PE", "XX"], size=n), "oi": rng.choice([0.0, 50.0, 100.0, 500.0, np.nan], size=n), "date": T("2026-12-07"), "symbol": "X", "expiry": EXP, "ltp": np.nan, "spot": 100.0})
    a, b = reference_oi_by_strike(c), safely(lambda: E.oi_by_strike(c), None)
    ok = b is not None and a.shape == b.shape and list(a.columns) == list(b.columns) and (len(a) == 0 or (a.index.equals(b.index) and np.allclose(a.to_numpy(), b.to_numpy())))
    for sp in (100.0, float("nan")):
        ok = ok and b is not None and safely(lambda: E.oi_walls(c, sp), None) is not None
    diffs += 0 if ok else 1
check("THE ENGINE'S OPEN-INTEREST TABLE EQUALS ITS ORIGINAL DEFINITION on 300 random chains (calls and puts missing, repeated strikes, empty and NaN open interest, an unknown side, empty chains): the same strikes, columns and numbers every time - so making it faster can not have changed an answer", lambda: diffs == 0)

# ================================================================ 5. does it add anything? (hand-built folds)
def folds(auc, base=None):
    return {"folds": pd.DataFrame({"fold": range(len(auc)), "auc_model": auc, "auc_base": base if base is not None else [0.5] * len(auc)}), "oof": pd.DataFrame(), "model": "lightgbm"}
P5 = folds([0.60] * 5)
v1 = safely(lambda: FF.fno_value(P5, folds([0.66, 0.63, 0.62, 0.61, 0.59]), require_bootstrap=False), {"adds_value": None, "mean_lift": float("nan")})
check("THE FOLD RULE ON ITS OWN (the bootstrap is switched off to test it separately), by hand: price-only 0.60 in every fold against price+F&O 0.66, 0.63, 0.62, 0.61, 0.59: lifts +0.06, +0.03, +0.02, +0.01, -0.01: mean +0.022 (at least the 0.02 needed) and 4 of 5 folds positive (0.8, at least 0.6): it ADDS VALUE", lambda: v1["adds_value"] is True and close(v1["mean_lift"], 0.022, 1e-9) and v1["share_of_folds_with_lift"] == 0.8 and v1["n_folds"] == 5 and list(v1["table"].columns) == ["fold", "auc_price", "auc_fno", "lift"])
check("EACH CONDITION CAN FAIL ALONE: a mean lift of only 0.01 in every fold (below 0.02); a large mean lift (0.108) but in only 2 of 5 folds (0.4, below 0.6); and exactly 3 of 5 folds (0.6) with a mean of 0.04 passes - the share boundary is inclusive",
      lambda: FF.fno_value(P5, folds([0.61] * 5), require_bootstrap=False)["adds_value"] is False and (lambda r: r["adds_value"] is False and close(r["mean_lift"], 0.108, 1e-9) and r["share_of_folds_with_lift"] == 0.4)(FF.fno_value(P5, folds([0.90, 0.90, 0.58, 0.58, 0.58]), require_bootstrap=False)) and FF.fno_value(P5, folds([0.70, 0.70, 0.70, 0.55, 0.55]), require_bootstrap=False)["adds_value"] is True)
check("FOLDS ARE MATCHED, NOT ASSUMED: a fold the F&O model could not train (missing) or whose AUC is empty is left out and the rest are compared (4 folds); no folds at all is 'adds_value' False with 0 folds and empty figures, never an error", lambda: (lambda r: r["n_folds"] == 4)(FF.fno_value(P5, {"folds": folds([0.7, 0.7, 0.7, 0.7, 0.7])["folds"].iloc[:4], "oof": pd.DataFrame()}, require_bootstrap=False)) and (lambda r: r["n_folds"] == 4)(FF.fno_value(P5, folds([0.7, 0.7, 0.7, 0.7, float("nan")]), require_bootstrap=False))
      and (lambda r: r["adds_value"] is False and r["n_folds"] == 0 and math.isnan(r["mean_lift"]))(FF.fno_value({"folds": pd.DataFrame(), "oof": pd.DataFrame()}, P5)))
check("THE LIFT THRESHOLDS ARE PARAMETERS: with lift_min 0.05 the 0.022 lift no longer adds value; with folds_min 0.9 the 4-of-5 result no longer does", lambda: FF.fno_value(P5, folds([0.66, 0.63, 0.62, 0.61, 0.59]), lift_min=0.05, require_bootstrap=False)["adds_value"] is False and FF.fno_value(P5, folds([0.66, 0.63, 0.62, 0.61, 0.59]), folds_min=0.9, require_bootstrap=False)["adds_value"] is False)

# ---- the paired bootstrap, by hand
rngb = np.random.default_rng(4)
n_days, per_day = 60, 3
bd = np.repeat(pd.bdate_range("2026-03-02", periods=n_days).to_numpy(), per_day)
yb = (rngb.random(len(bd)) < 0.4).astype(int)
p_rand = rngb.random(len(bd))
p_perfect = yb * 0.8 + 0.1 + rngb.random(len(bd)) * 0.05
def oof_of(scores, label=yb, dates=bd): return pd.DataFrame({"date": dates, "label": label, "p_model": scores, "fold": 0, "r_multiple": 1.0})
check("THE AUC BY HAND: the textbook example (scores 0.1, 0.4, 0.35, 0.8 against outcomes 0, 0, 1, 1) is 0.75; identical scores are 0.5 (ties share their rank); a perfect ranking is 1.0 and a perfectly wrong one 0.0; one outcome only is empty", lambda: close(FF._auc_pooled(np.array([0, 0, 1, 1]), np.array([0.1, 0.4, 0.35, 0.8])), 0.75) and FF._auc_pooled(np.array([1, 0, 1, 0]), np.array([0.5] * 4)) == 0.5
      and FF._auc_pooled(np.array([0, 0, 1, 1]), np.array([0.1, 0.2, 0.8, 0.9])) == 1.0 and FF._auc_pooled(np.array([0, 0, 1, 1]), np.array([0.9, 0.8, 0.2, 0.1])) == 0.0 and math.isnan(FF._auc_pooled(np.array([1, 1, 1]), np.array([0.1, 0.5, 0.9]))))
PLg = safely(lambda: FF.paired_lift(oof_of(p_rand), oof_of(p_perfect)), {"lift": float("nan"), "lower": float("nan"), "aligned": False, "n": 0})
PLn = safely(lambda: FF.paired_lift(oof_of(p_rand), oof_of(p_rand)), {"lift": float("nan"), "lower": float("nan"), "aligned": False, "n": 0})
check("THE PAIRED LIFT: a random model against a near-perfect one on the same 180 signals has a large lift (about +0.5) whose bootstrap lower bound is far above zero; the same scores against themselves have a lift of exactly 0 and a lower bound of 0 (nothing to resample); both are 'aligned' and count 180 signals",
      lambda: PLg["aligned"] and PLg["n"] == 180 and PLg["lift"] > 0.35 and PLg["lower"] > 0.25 and PLn["aligned"] and PLn["lift"] == 0.0 and PLn["lower"] == 0.0)
rng2 = np.random.default_rng(9)
PLs = safely(lambda: FF.paired_lift(oof_of(rng2.random(len(bd))), oof_of(rng2.random(len(bd)))), {"lift": float("nan"), "lower": float("nan"), "aligned": False})
check("TWO USELESS MODELS (independent random scores) have a lower bound clearly BELOW zero: the lift is whatever chance gave, and the bootstrap says it is not believable (lower bound under 0)", lambda: PLs["aligned"] and PLs["lower"] < 0.0)
check("THE LOWER BOUND IS BELOW THE LIFT, by a real margin: for the near-perfect model the lift is about +0.56 and its 5%-quantile bound is more than 0.03 lower (a bound equal to the median of the bootstrap would sit on the lift itself)", lambda: PLg["lift"] - PLg["lower"] > 0.03)
cl_first = np.repeat(np.arange(n_days), per_day) < 12
p_clu = np.where(cl_first, p_perfect, p_rand)                       # the F&O model is perfect on the first 12 days only and identical to the price model afterwards
PLc5 = safely(lambda: FF.paired_lift(oof_of(p_rand), oof_of(p_clu), block=5), {"lift": float("nan"), "lower": float("nan")})
PLc1 = safely(lambda: FF.paired_lift(oof_of(p_rand), oof_of(p_clu), block=1), {"lift": float("nan"), "lower": float("nan")})
def fold_pair(a, b): return ({"folds": pd.DataFrame({"fold": range(5), "auc_model": [a] * 5, "auc_base": [0.5] * 5}), "oof": oof_of(p_rand), "model": "lightgbm"}, {"folds": pd.DataFrame({"fold": range(5), "auc_model": [b] * 5, "auc_base": [0.5] * 5}), "oof": oof_of(p_clu), "model": "lightgbm"})
check("THE BOOTSTRAP RESAMPLES WHOLE STRETCHES OF DAYS, NOT SINGLE DAYS: a lift that comes entirely from one cluster of 12 days (+0.18 pooled) has a lower bound of 0.0 with 5-day blocks - the page does not believe it - but 0.1 if days were resampled one at a time (a day-by-day shuffle would wrongly believe it); with the same folds, fno_value says no with the default blocks and yes with blocks of 1",
      lambda: abs(PLc5["lift"] - 0.176) < 0.01 and PLc5["lower"] < 0.02 and PLc1["lower"] > 0.05 and FF.fno_value(*fold_pair(0.6, 0.7))["adds_value"] is False and FF.fno_value(*fold_pair(0.6, 0.7), block=1)["adds_value"] is True)
check("THE BOOTSTRAP LOWER BOUND IS HELD TO THE MINIMUM LIFT, NOT JUST TO ZERO: folds that gain +0.50 (so the fold rule passes at a minimum of 0.48) with a near-perfect pooled model whose pessimistic end is about 0.44: below the 0.48 minimum, so it does NOT add value - while at the default minimum of 0.02 the same pair does",
      lambda: FF.fno_value({"folds": pd.DataFrame({"fold": range(5), "auc_model": [0.5] * 5, "auc_base": [0.5] * 5}), "oof": oof_of(p_rand)}, {"folds": pd.DataFrame({"fold": range(5), "auc_model": [1.0] * 5, "auc_base": [0.5] * 5}), "oof": oof_of(p_perfect)}, lift_min=0.48)["adds_value"] is False
      and FF.fno_value({"folds": pd.DataFrame({"fold": range(5), "auc_model": [0.5] * 5, "auc_base": [0.5] * 5}), "oof": oof_of(p_rand)}, {"folds": pd.DataFrame({"fold": range(5), "auc_model": [1.0] * 5, "auc_base": [0.5] * 5}), "oof": oof_of(p_perfect)})["adds_value"] is True)
check("THE BOOTSTRAP IS REPRODUCIBLE and the seed matters: the same seed gives the same lower bound exactly; another seed gives a (slightly) different one", lambda: FF.paired_lift(oof_of(p_rand), oof_of(p_perfect), seed=3)["lower"] == FF.paired_lift(oof_of(p_rand), oof_of(p_perfect), seed=3)["lower"] and FF.paired_lift(oof_of(p_rand), oof_of(p_perfect), seed=3)["lower"] != FF.paired_lift(oof_of(p_rand), oof_of(p_perfect), seed=4)["lower"])
bad_label = yb.copy(); bad_label[0] = 1 - bad_label[0]
check("FRAMES THAT ARE NOT THE SAME SIGNALS ARE REFUSED, not compared: a different length, a flipped outcome, a changed date, or missing columns give 'aligned' False and an empty lift - the lift is never computed on mismatched rows",
      lambda: not FF.paired_lift(oof_of(p_rand), oof_of(p_perfect).iloc[:-1])["aligned"] and not FF.paired_lift(oof_of(p_rand), oof_of(p_perfect, label=bad_label))["aligned"] and not FF.paired_lift(oof_of(p_rand), oof_of(p_perfect, dates=bd + np.timedelta64(1, "D")))["aligned"]
      and not FF.paired_lift(oof_of(p_rand).drop(columns=["p_model"]), oof_of(p_perfect))["aligned"] and not FF.paired_lift(oof_of(p_rand).iloc[0:0], oof_of(p_perfect).iloc[0:0])["aligned"] and math.isnan(FF.paired_lift(oof_of(p_rand), oof_of(p_perfect).iloc[:-1])["lift"]))
def folds_with_oof(auc, oof): return {"folds": pd.DataFrame({"fold": range(len(auc)), "auc_model": auc, "auc_base": [0.5] * len(auc)}), "oof": oof, "model": "lightgbm"}
VB = safely(lambda: FF.fno_value(folds_with_oof([0.60] * 5, oof_of(p_rand)), folds_with_oof([0.70] * 5, oof_of(p_perfect))), {"adds_value": None, "bootstrap_ok": None})
VB2 = safely(lambda: FF.fno_value(folds_with_oof([0.60] * 5, oof_of(p_rand)), folds_with_oof([0.70] * 5, oof_of(p_rand))), {"adds_value": None, "bootstrap_ok": None})
VB3 = safely(lambda: FF.fno_value(folds_with_oof([0.60] * 5, oof_of(p_rand)), folds_with_oof([0.70] * 5, oof_of(p_perfect).iloc[:-1])), {"adds_value": None, "bootstrap_ok": None})
check("BOTH TESTS MUST PASS: folds that look good (+0.10 in every fold) AND a believable pooled lift: adds value; folds that look good but a pooled lift of exactly 0 (the bootstrap does not believe it): does NOT; folds that look good but frames that do not line up: does NOT - and with the bootstrap switched off the fold rule alone would have said yes in both of those cases",
      lambda: VB["adds_value"] is True and VB["bootstrap_ok"] is True and VB2["adds_value"] is False and VB2["bootstrap_ok"] is False and VB3["adds_value"] is False and VB3["bootstrap_ok"] is False
      and FF.fno_value(folds_with_oof([0.60] * 5, oof_of(p_rand)), folds_with_oof([0.70] * 5, oof_of(p_rand)), require_bootstrap=False)["adds_value"] is True and close(VB["lift_pooled"], PLg["lift"], 1e-9) and VB["lift_lower"] == PLg["lower"])
check("THE BOOTSTRAP LOWER BOUND MUST REACH THE MINIMUM LIFT, not merely exceed zero: with lift_min raised to 0.6 the same near-perfect model (lower bound about 0.3) no longer passes", lambda: FF.fno_value(folds_with_oof([0.60] * 5, oof_of(p_rand)), folds_with_oof([0.70] * 5, oof_of(p_perfect)), lift_min=0.6)["adds_value"] is False)

# ================================================================ 6. regime by regime (hand-built)
rd = pd.bdate_range("2026-01-05", periods=60)
reg = pd.Series(["trending"] * 20 + ["range_bound"] * 20 + ["volatile"] * 5 + ["trending"] * 15, index=rd)
reg_a = pd.Series(["trending"] * 20 + ["range_bound"] * 20 + ["volatile"] * 5, index=rd[:45])
rows = []
for i, d in enumerate(rd[:45]):
    for j in range(2):
        if i < 20:   rows.append((d, 1 if j == 0 else 0, 0.9 if j == 0 else 0.1))                       # trending: the score separates the outcomes perfectly
        elif i < 40: rows.append((d, 1 if j == 0 else 0, 0.5))                                         # range bound: the same score for both outcomes: AUC exactly 0.5
        else:        rows.append((d, 1 if j == 0 else 0, 0.9 if j == 0 else 0.1))                       # volatile: perfect, but only 10 signals
early = pd.DataFrame({"date": [rd[0] - pd.Timedelta(days=10)] * 35, "label": [1, 0] * 17 + [1], "p_model": [0.9, 0.1] * 17 + [0.9]})
OOF = pd.DataFrame(rows, columns=["date", "label", "p_model"]).assign(fold=0, r_multiple=lambda d: np.where(d["label"] == 1, 2.0, -1.0))
OOF = pd.concat([OOF, early.assign(fold=0, r_multiple=lambda d: np.where(d["label"] == 1, 2.0, -1.0))], ignore_index=True)
RB = safely(lambda: FF.regime_breakdown(OOF, reg_a), {"table": pd.DataFrame(columns=["regime"]), "allowed": ["(crashed)"]})
tb = RB["table"].set_index("regime") if len(RB["table"]) else pd.DataFrame()
check("THE REGIME BREAKDOWN, by hand: signals in a TRENDING stretch (40, a perfect score: AUC 1.0, hit rate 0.5) 'works'; in a RANGE-BOUND stretch (40, the same score for every signal: AUC exactly 0.5) it is 'weak'; in a VOLATILE stretch there are only 10 signals: 'too_few' (even though they are perfect); signals dated before any regime is known are 'unknown' (35 of them, perfect, but never allowed); the allowed list is only ['trending']",
      lambda: list(tb.index) == ["range_bound", "trending", "unknown", "volatile"] and tb.loc["trending", "signals"] == 40 and tb.loc["trending", "auc"] == 1.0 and tb.loc["trending", "status"] == "works" and tb.loc["range_bound", "signals"] == 40 and tb.loc["range_bound", "auc"] == 0.5 and tb.loc["range_bound", "status"] == "weak"
      and tb.loc["volatile", "signals"] == 10 and tb.loc["volatile", "status"] == "too_few" and tb.loc["unknown", "signals"] == 35 and tb.loc["unknown", "status"] == "works" and RB["allowed"] == ["trending"] and tb.loc["trending", "hit_rate"] == 0.5)
check("THE EXPECTANCY OF THE BEST-SCORED SIGNALS IS PER REGIME: in the trending regime the top-30% by score are all winners (R +2): +2 minus the 0.05 cost = 1.95; in the range-bound regime (all scores equal, so all are 'top') the average R is (20 x 2 - 20 x 1) / 40 = 0.5, minus 0.05 = 0.45", lambda: close(tb.loc["trending", "expectancy_top30"], 1.95, 1e-9) and close(tb.loc["range_bound", "expectancy_top30"], 0.45, 1e-9))
check("A SIGNAL USES THE LATEST REGIME AT OR BEFORE ITS DAY (the regime table has no weekend rows): a signal dated Saturday 17 Jan takes Friday 16 Jan's regime", lambda: (lambda r: r["table"].set_index("regime").loc["trending", "signals"] == 2)(FF.regime_breakdown(pd.DataFrame({"date": [T("2026-01-17")] * 2, "label": [1, 0], "p_model": [0.9, 0.1], "fold": 0, "r_multiple": [2.0, -1.0]}), reg_a)))
check("THE THRESHOLDS ARE PARAMETERS (min_n 5 turns the volatile stretch into a 'works'; auc_min 1.1 makes nothing work) and nothing to split gives an empty table and no allowed regimes, never an error", lambda: FF.regime_breakdown(OOF, reg_a, min_n=5)["table"].set_index("regime").loc["volatile", "status"] == "works" and FF.regime_breakdown(OOF, reg_a, auc_min=1.1)["allowed"] == []
      and (lambda r: len(r["table"]) == 0 and r["allowed"] == [])(FF.regime_breakdown(OOF.iloc[0:0], reg_a)) and FF.regime_breakdown(OOF, None)["allowed"] == [] and FF.regime_breakdown(OOF, reg_a.iloc[0:0])["allowed"] == [])

# ================================================================ 7. the importance of each feature, and the verdict
Xi = pd.DataFrame(np.random.default_rng(3).normal(size=(600, 4)), columns=["f_pcr", "noise_a", "noise_b", "noise_c"])
yi = (Xi["f_pcr"] > 0.2).astype(int)
mdl, _ = L.make_model("lightgbm"); mdl.fit(Xi, yi)
imp = safely(lambda: FF.feature_importance(mdl, list(Xi.columns)), pd.DataFrame(columns=["feature", "importance"]))
check("FEATURE IMPORTANCE: for a label that depends only on f_pcr the ranking puts f_pcr first with the bulk of the weight; the shares sum to 1 and are in descending order", lambda: imp.iloc[0]["feature"] == "f_pcr" and imp.iloc[0]["importance"] > 0.4 and close(imp["importance"].sum(), 1.0, 1e-9) and imp["importance"].is_monotonic_decreasing and list(imp.columns) == ["feature", "importance"])
check("A MODEL WITHOUT IMPORTANCES, or a column list of the wrong length, gives an empty table and not an invented ranking", lambda: len(FF.feature_importance(object(), ["a"])) == 0 and len(FF.feature_importance(mdl, ["a", "b"])) == 0)
RD = {"ready": True, "text": "Enough labelled data to train."}
def synth(auc_m, auc_b):
    k = len(auc_m)
    folds_ = pd.DataFrame({"fold": range(k), "auc_model": auc_m, "auc_base": auc_b})
    rows = []
    for f_ in range(k):
        rows.append(pd.DataFrame({"fold": f_, "p_model": 0.5, "p_base": [0.1] * 10 + [0.9] * 10, "label": [1] * 10 + [0] * 10, "r_multiple": [2.0] * 10 + [-1.0] * 10}))
    return {"oof": pd.concat(rows, ignore_index=True), "folds": folds_, "model": "lightgbm"}
GOOD = synth([0.62] * 10, [0.55] * 10)
val_yes, val_no = {"adds_value": True}, {"adds_value": False}
fv = safely(lambda: FF.fno_verdict(GOOD, val_yes, RD), {"verdict": "(crashed)", "message": ""})
check("THE VERDICT WHEN EVERY TEST PASSES AND THE F&O FEATURES ADDED VALUE: 'edge_candidate', the Signal Lab's reminder that 4 to 8 weeks of paper trading must follow, and the words 'The F&O features ADDED value over the price features.'", lambda: fv["verdict"] == "edge_candidate" and fv["fno_adds_value"] is True and "4 to 8 weeks of paper trading" in fv["message"] and "The F&O features ADDED value over the price features." in fv["message"] and fv["failed"] == [])
fv2 = safely(lambda: FF.fno_verdict(GOOD, val_no, RD), {"verdict": "(crashed)", "fno_adds_value": None, "message": ""})
check("AN EDGE THE PRICE FEATURES ALREADY HAD is called what it is: the same passing result with no added value is still an 'edge_candidate' but the message says the F&O features did NOT add value and the price features alone reach about the same", lambda: fv2["verdict"] == "edge_candidate" and fv2["fno_adds_value"] is False and "did NOT add value" in fv2["message"])
fv3 = safely(lambda: FF.fno_verdict(synth([0.54] * 10, [0.50] * 10), val_yes, RD), {"verdict": "(crashed)", "fno_adds_value": None, "message": ""})
check("NO EDGE IS NEVER CLAIMED BECAUSE THE F&O FEATURES ADDED VALUE: a model whose mean AUC is 0.54 is 'no_edge' even if the F&O features beat the price-only model; the message lists the tests not passed ('mean AUC >= 0.55') and the added-value flag is still reported", lambda: fv3["verdict"] == "no_edge" and "Tests not passed: mean AUC >= 0.55" in fv3["message"] and fv3["fno_adds_value"] is True)
fv4 = safely(lambda: FF.fno_verdict(GOOD, val_yes, {"ready": False, "text": "Not enough labelled data yet (days: 4 of 60)."}), {"verdict": "(crashed)", "fno_adds_value": None, "message": ""})
check("NOT ENOUGH DATA (your real situation for weeks) is 'not_enough_data' whatever the folds say, with the Signal Lab's sentence as the message and 'added value' false; a run with no trainable fold is 'no_edge'", lambda: fv4["verdict"] == "not_enough_data" and fv4["message"] == "Not enough labelled data yet (days: 4 of 60)." and fv4["fno_adds_value"] is False and safely(lambda: FF.fno_verdict({"oof": pd.DataFrame(), "folds": pd.DataFrame()}, val_no, RD), {"verdict": "(crashed)"})["verdict"] == "no_edge")

# ================================================================ 8. two generated worlds
def prepare(world, daily):
    sig, cd = world["signals"], world["candles"]
    lab = L.build_labels(sig, cd, 5)
    ft, _ = L.build_features(sig, cd)
    df = pd.concat([sig.reset_index(drop=True), lab.reset_index(drop=True), ft.drop(columns=["date", "symbol"]).reset_index(drop=True)], axis=1)
    return FF.attach(df, daily)
WE = W.make_world(11, True)
DAILY_E = safely(lambda: FF.daily_table(WE["chains"], WE["futures"], cache_file=TMP / "edge_cache.parquet"), pd.DataFrame(columns=FF.DAILY_COLUMNS))
DFE = prepare(WE, DAILY_E)
RDY_E = L.readiness(DFE["label"], DFE["date"])
COV_E = FF.coverage(DFE)
check("THE EDGE WORLD: 14 symbols over 120 days give 1,260 signals; every one has F&O data (the chain of its own day: gap 0); 1,214 have an outcome; enough labelled data to train; the daily table has 1,680 rows", lambda: len(DAILY_E) == 1680 and COV_E["signals"] == 1260 and COV_E["with_fno"] == 1260 and COV_E["labelled_with_fno"] == 1214 and RDY_E["ready"] and (DFE["f_gap_days"] == 0).all())
BASE_E, BOTH_E = safely(lambda: FF.compare_models(DFE, L.FEATURES, FF.FNO_FEATURES), ({"folds": pd.DataFrame(), "oof": pd.DataFrame()},) * 2)
VAL_E = FF.fno_value(BASE_E, BOTH_E)
fp, ff = BASE_E["folds"]["auc_model"], BOTH_E["folds"]["auc_model"]
check("IN THE EDGE WORLD THE F&O FEATURES ADD VALUE, on the same signals and the same folds: five folds each; the price+F&O model's mean AUC is above 0.72 and beats the price-only model's by more than 0.05; it wins in at least 4 of 5 folds; 'adds_value' is True", lambda: len(fp) == 5 and len(ff) == 5 and list(BASE_E["folds"]["test_start"]) == list(BOTH_E["folds"]["test_start"]) and ff.mean() > 0.72 and ff.mean() - fp.mean() > 0.05 and VAL_E["share_of_folds_with_lift"] >= 0.8 and VAL_E["adds_value"] is True)
MD, _ = L.train_final(DFE, L.FEATURES + FF.FNO_FEATURES)
IMP_E = FF.feature_importance(MD, L.FEATURES + FF.FNO_FEATURES)
check("AND THE MODEL USES THEM: of the features it was given, at least one of the F&O features that reveal the hidden trend (the put/call ratio, the open-interest change, the buildup direction or the basis change) is in its top five", lambda: len(IMP_E) == len(L.FEATURES) + len(FF.FNO_FEATURES) and bool({"f_pcr", "f_oi_chg_pct", "f_buildup_dir", "f_buildup_agree", "f_pcr_chg_3", "f_streak_signed"} & set(IMP_E["feature"].head(5))))
def noise(seed):
    w = W.make_world(seed, False)
    d = FF.daily_table(w["chains"], w["futures"])
    df = prepare(w, d)
    base, both = FF.compare_models(df, L.FEATURES, FF.FNO_FEATURES)
    val = FF.fno_value(base, both)
    return df, both, val, FF.fno_verdict(both, val, L.readiness(df["label"], df["date"]))
NZ = [safely(lambda s=s: noise(s), (None, {"folds": pd.DataFrame(), "oof": pd.DataFrame()}, {"adds_value": None}, {"verdict": "(crashed)"})) for s in (21, 22)]
check("IN THE NOISE WORLD THE F&O FEATURES ADD NOTHING AND NO EDGE IS EVER CLAIMED: across 2 different pure-chance worlds the price+F&O model's mean AUC stays between 0.44 and 0.58, 'adds_value' is False, and the verdict is 'no_edge' every time (a claimed edge in noise is the failure this lab exists to prevent)",
      lambda: all(0.44 <= z[1]["folds"]["auc_model"].mean() <= 0.58 for z in NZ) and all(z[2]["adds_value"] is False for z in NZ) and all(z[3]["verdict"] == "no_edge" for z in NZ))
DFS = DFE.copy(); rs = np.random.default_rng(5); idx = DFS.index[DFS["label"].notna()]
DFS.loc[idx, "label"] = rs.permutation(DFS.loc[idx, "label"].to_numpy())
BS, FS = FF.compare_models(DFS, L.FEATURES, FF.FNO_FEATURES)
VS = FF.fno_value(BS, FS)
DFC = DFE.copy(); perm = np.random.default_rng(11).permutation(len(DFC))
for c_ in FF.FNO_FEATURES:
    DFC[c_] = DFC[c_].to_numpy()[perm]
BC, FC = FF.compare_models(DFC, L.FEATURES, FF.FNO_FEATURES)
VC = FF.fno_value(BC, FC)
check("SHUFFLING THE F&O COLUMNS ACROSS THE SIGNALS (the outcomes and the price features untouched) MAKES THE F&O FEATURES WORTHLESS and the test must say so: in the edge world, where the real F&O features add a lot, the same columns shuffled do NOT add value (this control matters: the fold rule alone let it through, the bootstrap with a plain 'above zero' bound let it through, the minimum-lift bound does not)", lambda: VAL_E["adds_value"] is True and VC["adds_value"] is False)
check("A LABEL SHUFFLE REMOVES THE EDGE: the edge world with its outcomes shuffled (the features unchanged) has a mean AUC within 0.05 of 0.5, adds no value, and is 'no_edge' - so the lift above was earned by the relationship, not by the pipeline", lambda: abs(FS["folds"]["auc_model"].mean() - 0.5) < 0.05 and VS["adds_value"] is False and FF.fno_verdict(FS, VS, L.readiness(DFS["label"], DFS["date"]))["verdict"] == "no_edge")
check("WITH TOO LITTLE DATA THE VERDICT IS 'not_enough_data' ON REAL NUMBERS: the first 5 signal days of the edge world (a few hundred signals at most, 5 days) cannot train - readiness says so, and so does the verdict", lambda: (lambda r, s: not r["ready"] and FF.fno_verdict(FF.compare_models(s, L.FEATURES, FF.FNO_FEATURES)[1], {"adds_value": False}, r)["verdict"] == "not_enough_data")(L.readiness(DFE[DFE["date"] <= DFE["date"].sort_values().unique()[4]]["label"], DFE[DFE["date"] <= DFE["date"].sort_values().unique()[4]]["date"]), DFE[DFE["date"] <= DFE["date"].sort_values().unique()[4]]))
src = (ROOT / "core" / "fno_features.py").read_text(encoding="utf-8")
check("THE MODULE ONLY COMPUTES: no order call, no Breeze library, no network library, no database; the only file it writes is the cache, atomically (one os.replace)", lambda: all(w not in src for w in ("place_order", "breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "sqlite", "read_csv", "to_csv", "pickle")) and src.count("os.replace(") == 1 and src.count(".to_parquet(") == 1)
print(f"\nAll {passed} checks passed.")
