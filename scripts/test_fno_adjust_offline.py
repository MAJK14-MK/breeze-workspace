"""Offline test of core/fno_adjust.py. No network, no secrets, in-memory database: your real data is never touched.

The futures here are SYNTHETIC but built to mimic how stored history can look around a bonus or split:
  - fully unadjusted (price and open interest in OLD units before the ex-date: what the exchange does to the
    live contract on the day, with nothing re-stated afterwards),
  - fully re-stated (the vendor rewrote earlier days),
  - and the mixed cases. The ground truth (the true price and open interest in today's units) is known, so every
    adjusted series can be checked against it, and the futures basis against the cost of carry I put in."""
import math
import sys
import tempfile
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# A pandas warning raised from this project's own code (or from this test) is a failure.
warnings.filterwarnings("error", module=r"core\.")
warnings.filterwarnings("error", module=r"__main__")

import duckdb
import numpy as np
import pandas as pd
from core import fno_adjust as F

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

T = pd.Timestamp
BD = pd.bdate_range("2026-09-30", "2026-12-07")
EXP_DEC, EXP_JAN = T("2026-12-29"), T("2027-01-25")
START = {EXP_DEC: T("2026-09-30"), EXP_JAN: T("2026-10-28")}       # the real first candles of your two live contracts
CARRY = 0.08                                                          # annual cost of carry put into the synthetic prices
N = len(BD)

def spot_path(level): return level * (1 + 0.01 * np.sin(np.arange(N) * 0.37) + 0.0005 * np.arange(N))
def oi_path(level): return level * (1 + 0.03 * np.sin(np.arange(N) * 0.53))

def make_stock(code, spot_level, oi_level, events=(), price_unadj=True, oi_unadj=True, px_before_mult=None):
    """Returns (futures rows, cash rows). `events` = [(ex_date, factor)]. Ground truth is in today's units."""
    spot, oi_true = spot_path(spot_level), oi_path(oi_level)
    rows = []
    for exp, start in START.items():
        for i, d in enumerate(BD):
            if d < start:
                continue
            dte = (exp - d).days
            price_true = spot[i] * (1 + CARRY * dte / 365) * (1 + 0.002 * np.sin(i * 1.7 + exp.day))
            pm, om = 1.0, 1.0
            for ex, fac in events:
                if d < ex:
                    if price_unadj:
                        pm *= (px_before_mult if px_before_mult else fac)
                    if oi_unadj:
                        om /= fac
            c = price_true * pm
            size = 1.0 if exp == EXP_DEC else 0.2
            rows.append((code, exp, d, c * 0.998, c * 1.004, c * 0.995, c, 1000.0 * size * om * (1 + 0.1 * np.sin(i)), oi_true[i] * om * size))
    fut = pd.DataFrame(rows, columns=["stock_code", "expiry_date", "trade_date", "open", "high", "low", "close", "volume", "open_interest"])
    cash = pd.DataFrame({"stock_code": code, "ts": BD, "close": spot})
    return fut, cash

def ev_row(sym, code, ex, factor, kind="factor", purpose="x"):
    return (sym, T(ex), kind, code, factor, purpose)
def ev_frame(rows):
    return pd.DataFrame(rows, columns=["nse_symbol", "ex_date", "kind", "breeze_code", "factor", "purpose"])

EX = T("2026-11-30")
S = {
    "BON": make_stock("BON", 1800, 5_000_000, [(EX, 2.0)]),                                   # price and OI unadjusted
    "VEN": make_stock("VEN", 1800, 5_000_000, [(EX, 2.0)], price_unadj=False, oi_unadj=False),  # vendor re-stated both
    "OIO": make_stock("OIO", 1800, 5_000_000, [(EX, 2.0)], price_unadj=False, oi_unadj=True),   # price fine, OI not
    "PXO": make_stock("PXO", 1800, 5_000_000, [(EX, 2.0)], price_unadj=True, oi_unadj=False),   # OI fine, price not
    "SMALL": make_stock("SMALL", 1800, 5_000_000, [(EX, 1.25)]),                                # 1:4 bonus
    "AMB": make_stock("AMB", 1800, 5_000_000, [(EX, 2.0)], px_before_mult=1.33),                # price fell only 25% for a 2x factor
    "AFT": make_stock("AFT", 1800, 5_000_000),                                                  # ex-date after the last candle
    "BEF": make_stock("BEF", 1800, 5_000_000),                                                  # ex-date before the first candle
    "NEWC": make_stock("NEWC", 1800, 5_000_000, [(T("2026-10-15"), 2.0)]),                       # ex-date before the January contract exists
    "TWO": make_stock("TWO", 1800, 5_000_000, [(T("2026-11-05"), 2.0), (EX, 5.0)]),              # two events on one contract
    "CONS": make_stock("CONS", 1800, 5_000_000, [(T("2026-11-16"), 0.1)]),                       # consolidation 10 into 1
    "DEM": make_stock("DEM", 1800, 5_000_000),                                                  # demerger, level change
    "IDX": make_stock("IDX", 25000, 12_000_000),                                                 # no events at all
    "FRST": make_stock("FRST", 1800, 5_000_000, [(T("2026-10-27"), 2.0)]),                       # January contract's first candle is the day after the ex-date
}
events = ev_frame([
    ev_row("BON", "BON", "2026-11-30", 2.0, purpose="Bonus 1:1"), ev_row("VEN", "VEN", "2026-11-30", 2.0), ev_row("OIO", "OIO", "2026-11-30", 2.0),
    ev_row("PXO", "PXO", "2026-11-30", 2.0), ev_row("SMALL", "SMALL", "2026-11-30", 1.25, purpose="Bonus 1:4"), ev_row("AMB", "AMB", "2026-11-30", 2.0),
    ev_row("AFT", "AFT", "2026-12-20", 2.0), ev_row("BEF", "BEF", "2026-09-01", 2.0), ev_row("NEWC", "NEWC", "2026-10-15", 2.0),
    ev_row("TWO", "TWO", "2026-11-05", 2.0), ev_row("TWO", "TWO", "2026-11-30", 5.0), ev_row("CONS", "CONS", "2026-11-16", 0.1),
    ev_row("DEM", "DEM", "2026-12-02", np.nan, kind="demerger", purpose="Demerger"), ev_row("FRST", "FRST", "2026-10-27", 2.0),
])
# the demerger: the stored futures price also steps down 30% on the ex-date (a level change nobody announced a factor for)
dem = S["DEM"][0]
dem.loc[dem.trade_date >= T("2026-12-02"), ["open", "high", "low", "close"]] *= 0.7
fut = pd.concat([v[0] for v in S.values()], ignore_index=True)
cash = pd.concat([v[1] for v in S.values()], ignore_index=True)

# ================================================================ 1. judging events
dec = F.judge_events(fut, events)
def d_(code, exp=EXP_DEC, ex=None):
    x = dec[(dec.stock_code == code) & (dec.expiry_date == exp)]
    if ex is not None:
        x = x[x.ex_date == T(ex)]
    return x
def acts(code, exp=EXP_DEC, ex=None):
    x = d_(code, exp, ex)
    return (x.price_action.iloc[0], x.oi_action.iloc[0], x.status.iloc[0]) if len(x) == 1 else None

check("columns are the documented ones", list(dec.columns) == F.DECISION_COLUMNS)
check("BON (price and OI both unadjusted): both applied", acts("BON") == ("apply", "apply", "applied"))
check("BON: the evidence is stored (price drop about 2, OI rise about 2)",
      abs(d_("BON").price_observed.iloc[0] - 2) < 0.15 and abs(d_("BON").oi_ratio.iloc[0] - 2) < 0.3 and d_("BON").oi_evidence.iloc[0] == "scaled")
check("VEN (vendor re-stated both): consistent, nothing applied", acts("VEN") == ("none", "none", "consistent"))
check("OIO (price re-stated, OI not): price none, OI applied alone, with a note", acts("OIO") == ("none", "apply", "applied") and "quantity scaled only" in d_("OIO").note.iloc[0])
check("PXO (OI fine, price not): price applied alone, with a note", acts("PXO") == ("apply", "none", "applied") and "quantity left" in d_("PXO").note.iloc[0])
check("SMALL (factor 1.25): OI evidence is 'weak' and follows the price", d_("SMALL").oi_evidence.iloc[0] == "weak" and acts("SMALL") == ("apply", "apply", "applied")
      and "too noisy" in d_("SMALL").note.iloc[0])
check("AMB (price fell only 25% for a 2x factor): price is 'check' and is NOT applied; OI is applied", acts("AMB") == ("check", "apply", "check"))
check("an ex-date after the last candle gets no decision", d_("AFT").empty)
check("an ex-date before the first candle gets no decision", d_("BEF").empty)
check("NEWC: the December contract is decided, the January contract (started after the ex-date) is not",
      len(d_("NEWC", EXP_DEC)) == 1 and d_("NEWC", EXP_JAN).empty)
check("a stock with no events has no decisions", d_("IDX").empty)
check("a demerger is not a bonus or split decision", d_("DEM").empty)
check("TWO: both events decided on the contract", len(d_("TWO")) == 2 and acts("TWO", ex="2026-11-05") == ("apply", "apply", "applied") and acts("TWO", ex="2026-11-30") == ("apply", "apply", "applied"))
check("CONS (consolidation, factor 0.1): both applied", acts("CONS") == ("apply", "apply", "applied"))
check("FRST: a contract whose first candle comes the day AFTER the ex-date needs nothing; the contract that spans it is decided",
      d_("FRST", EXP_JAN).empty and len(d_("FRST", EXP_DEC)) == 1 and acts("FRST") == ("apply", "apply", "applied"))
holey = fut[~((fut.stock_code == "BON") & (fut.expiry_date == EXP_DEC) & (fut.trade_date >= T("2026-11-26")) & (fut.trade_date <= T("2026-12-04")))]
check("a hole right after the ex-date (next candle 7 days later) means no decision on that contract, and no guess",
      F.judge_events(holey, events[events.breeze_code == "BON"]).query("expiry_date == @EXP_DEC").empty)
check("each contract is judged on its own (BON has a decision for each of its two contracts)", len(d_("BON", EXP_DEC)) == 1 and len(d_("BON", EXP_JAN)) == 1)

# ================================================================ 2. the OI evidence and decision rules on their own
check("judge_oi: a rise by the factor is 'scaled'", F.judge_oi(2.0, [100] * 3, [200] * 3)[0] == "scaled")
check("judge_oi: no change is 'flat'", F.judge_oi(2.0, [100] * 3, [102] * 3)[0] == "flat")
check("judge_oi: a fall when a rise was expected is 'other'", F.judge_oi(2.0, [100] * 3, [50] * 3)[0] == "other")
check("judge_oi: a modest rise (11%) for a 2x factor is 'flat', not 'scaled'", F.judge_oi(2.0, [100] * 3, [111] * 3)[0] == "flat")
check("judge_oi: a rise to 1.5x for a 2x factor is in between, so 'other' (the decision is check)", F.judge_oi(2.0, [100] * 3, [150] * 3)[0] == "other")
check("judge_oi: a rise of 3.5x for a 2x factor is too much, so 'other'", F.judge_oi(2.0, [100] * 3, [350] * 3)[0] == "other")
check("judge_oi: a factor below 1.5 is 'weak' whatever the numbers", F.judge_oi(1.25, [100] * 3, [125] * 3)[0] == "weak")
check("judge_oi: missing, zero or negative OI is no_data", F.judge_oi(2.0, [], [1])[0] == "no_data" and F.judge_oi(2.0, [0, 0], [5])[0] == "no_data" and F.judge_oi(2.0, [np.nan], [5])[0] == "no_data")
check("judge_oi: a consolidation (factor 0.1) with OI divided by 10 is 'scaled'", F.judge_oi(0.1, [1000] * 3, [100] * 3)[0] == "scaled")
check("decide: price check + OI scaled gives check/apply", F.decide("check", "scaled") == ("check", "apply"))
check("decide: weak OI follows price none and price check", F.decide("already_adjusted", "weak") == ("none", "none") and F.decide("check", "weak") == ("check", "check"))
check("decide: no price data and no OI data is no_data both", F.decide("no_price_data", "no_data") == ("no_data", "no_data"))
check("decide: OI 'other' is check whatever the price says", F.decide("unadjusted", "other") == ("apply", "check"))

# ================================================================ 3. adjusting: against the ground truth
adj = F.adjust_futures(fut, dec)
def series(df, code, exp=EXP_DEC): return df[(df.stock_code == code) & (df.expiry_date == exp)].set_index("trade_date")
def across(df, code, ex, col, exp=EXP_DEC):
    s = series(df, code, exp)[col]; i = s.index.searchsorted(ex)
    return float(s.iloc[i - 1] / s.iloc[i])

for code in ("BON", "OIO", "PXO", "SMALL", "VEN"):
    pr, oi = across(adj, code, EX, "close"), across(adj, code, EX, "open_interest")
    check(f"{code}: after adjusting, close and open interest are continuous across the ex-date (ratios {pr:.3f}, {oi:.3f})", 0.97 < pr < 1.03 and 0.85 < oi < 1.15)
check("BON: the raw data had the 2x price fall and the 2x OI jump that the adjustment removes",
      across(fut, "BON", EX, "close") > 1.9 and across(fut, "BON", EX, "open_interest") < 0.6)
check("TWO: continuous across BOTH ex-dates after adjusting", all(0.97 < across(adj, "TWO", e, "close") < 1.03 and 0.85 < across(adj, "TWO", e, "open_interest") < 1.15 for e in (T("2026-11-05"), EX)))
cs = across(adj, "CONS", T("2026-11-16"), "close")
check(f"CONS: a consolidation is continuous too (ratio {cs:.3f}); earlier prices are multiplied by 10", 0.97 < cs < 1.03 and series(adj, "CONS").close.iloc[0] > 9 * series(fut, "CONS").close.iloc[0])
check("AMB: the price is left alone (check), the OI is adjusted", np.allclose(series(adj, "AMB").close, series(fut, "AMB").close) and 0.85 < across(adj, "AMB", EX, "open_interest") < 1.15)
check("an already adjusted event is not adjusted a second time (VEN unchanged)", np.allclose(series(adj, "VEN").close, series(fut, "VEN").close) and np.allclose(series(adj, "VEN").open_interest, series(fut, "VEN").open_interest))
b = series(fut, "BON"); a = series(adj, "BON")
check("prices before the ex-date are divided by exactly 2, on and after it untouched, OI and volume multiplied by 2",
      np.allclose(a.close[a.index < EX], b.close[b.index < EX] / 2) and np.allclose(a.close[a.index >= EX], b.close[b.index >= EX])
      and np.allclose(a.open_interest[a.index < EX], b.open_interest[b.index < EX] * 2) and np.allclose(a.volume[a.index < EX], b.volume[b.index < EX] * 2)
      and np.allclose(a.open[a.index < EX], b.open[b.index < EX] / 2) and np.allclose(a.high[a.index < EX], b.high[b.index < EX] / 2))
check("px_factor and oi_factor show what each row was divided and multiplied by",
      (a.px_factor[a.index < EX] == 2.0).all() and (a.px_factor[a.index >= EX] == 1.0).all() and (a.oi_factor[a.index < EX] == 2.0).all())
t_ = series(adj, "TWO")
check("TWO: factors multiply (10 before the first event, 5 between, 1 after)", (t_.px_factor[t_.index < T("2026-11-05")] == 10).all()
      and (t_.px_factor[(t_.index >= T("2026-11-05")) & (t_.index < EX)] == 5).all() and (t_.px_factor[t_.index >= EX] == 1).all())
n_ = series(adj, "NEWC", EXP_JAN)
check("NEWC: the January contract is untouched, the December contract adjusted", (n_.px_factor == 1).all() and (series(adj, "NEWC").px_factor.iloc[0] == 2))
check("adjusting never changes the input and keeps the row count", len(adj) == len(fut) and fut.loc[fut.stock_code == "BON", "close"].max() > 3000)
check("no decisions at all returns the data with factors of 1", (F.adjust_futures(fut, dec.iloc[:0]).px_factor == 1).all() and len(F.adjust_futures(fut, None)) == len(fut))
shuf = fut.sample(frac=1.0, random_state=5).reset_index(drop=True)
check("shuffled input gives the same adjusted result", np.allclose(F.adjust_futures(shuf, dec).close.to_numpy(), adj.close.to_numpy()))

# ================================================================ 4. the continuous series, basis and the end-to-end check
feat, dec2 = F.build_features(fut, cash, events)
check("build_features returns the documented columns plus the basis columns", list(feat.columns) == F.CONT_COLUMNS + ["cash_close", "basis_pct", "basis_ann", "basis_suspect"])
check("decisions from build_features equal judge_events", dec2.equals(dec))
bon = feat[feat.stock_code == "BON"].reset_index(drop=True)
first_ok = bon[bon.near_ok].trade_date.min()
check("the near contract starts only when the December contract is within 40 days of expiry (2026-11-19), not on 30 Sep", first_ok == T("2026-11-19"))
check("days before that have near_ok False and a reason that names the distance", (~bon[bon.trade_date < T("2026-11-19")].near_ok).all() and "not the near month" in bon.reason.iloc[0] and "90 days" in bon.reason.iloc[0])
check("and those rows carry no prices (NaN, never a third-month price passed off as the near month)", bon[~bon.near_ok].near_close.isna().all())
ok = bon[bon.near_ok]
check("from 2026-11-19 the near contract is the December one and the next is January", (ok.near_expiry == EXP_DEC).all() and (ok.next_expiry == EXP_JAN).all())
check("dte is calendar days to expiry", (ok.dte == (EXP_DEC - ok.trade_date).dt.days).all() and ok.is_expiry_day.sum() == 0 and ok.roll.sum() == 0)
check("oi_total is near plus next, and the calendar spread is next / near - 1", np.allclose(ok.oi_total, ok.near_oi + ok.next_oi) and np.allclose(ok.spread_pct, ok.next_close / ok.near_close - 1))
check("BON: the adjusted OI and prices are continuous across the bonus day inside the continuous series",
      all(abs(r) < 0.04 for r in ok[ok.trade_date == EX].near_ret) and 0.85 < float(ok[ok.trade_date == EX].near_oi.iloc[0] / ok[ok.trade_date == T("2026-11-27")].near_oi.iloc[0]) < 1.15)
exp_basis = CARRY * ok.dte / 365
check("BASIS: after adjusting, basis_pct matches the cost of carry I put in (within 1%) on EVERY day, before and after the ex-date",
      (ok.basis_pct - exp_basis).abs().max() < 0.01 and ok.cash_close.notna().all())
raw_cont = F.add_basis(F.build_continuous(F.adjust_futures(fut, dec.iloc[:0])), cash)
rb = raw_cont[(raw_cont.stock_code == "BON") & raw_cont.near_ok & (raw_cont.trade_date < EX)]
check("WITHOUT the adjustment the basis before the ex-date is about +100% and is flagged suspect (this is how the adjustment can be verified on real data)",
      (rb.basis_pct > 0.9).all() and rb.basis_suspect.all() and not ok.basis_suspect.any())
check("basis_ann = basis_pct * 365 / dte", np.allclose(ok.basis_ann, ok.basis_pct * 365 / ok.dte))
for code in ("VEN", "OIO", "PXO", "SMALL", "TWO", "CONS", "IDX", "NEWC"):
    s = feat[(feat.stock_code == code) & feat.near_ok]
    check(f"{code}: basis is the cost of carry on every day of its continuous series (max error {((s.basis_pct - CARRY * s.dte / 365).abs().max()):.4f})", (s.basis_pct - CARRY * s.dte / 365).abs().max() < 0.012 and not s.basis_suspect.any())
amb = feat[(feat.stock_code == "AMB") & feat.near_ok]
check("AMB: because its price decision is 'check' and was not applied, the basis before the ex-date is clearly wrong and flagged",
      amb[amb.trade_date < EX].basis_suspect.any() or (amb[amb.trade_date < EX].basis_pct.abs() > 0.15).any())

# ================================================================ 5. the series itself: returns, chaining, level breaks
r = ok.near_ret.to_numpy()
cc = ok.cont_close.to_numpy()
check("cont_close ends at the latest real near close", math.isclose(cc[-1], ok.near_close.iloc[-1]))
check("each cont_close step equals 1 + near_ret", np.allclose(cc[1:] / cc[:-1] - 1, r[1:], atol=1e-9, equal_nan=False))
check("the first near day already has a return, because the December contract has earlier candles of its own", not np.isnan(r[0]) and not ok.cont_filled.iloc[0])
young = fut[(fut.stock_code == "IDX") & (fut.expiry_date == EXP_DEC) & (fut.trade_date >= T("2026-12-01"))]
yc = F.build_continuous(young)
check("a contract whose very first candle is its first near day has no return that day, and that is not counted as a filled gap",
      np.isnan(yc.near_ret.iloc[0]) and not yc.cont_filled.iloc[0] and yc.near_ret.iloc[1:].notna().all() and not yc.cont_filled.any())
dm = feat[(feat.stock_code == "DEM") & feat.near_ok].reset_index(drop=True)
check("DEM: the demerger ex-date has break_flag True and NO return, the day after has a normal return",
      dm[dm.trade_date == T("2026-12-02")].break_flag.iloc[0] and np.isnan(dm[dm.trade_date == T("2026-12-02")].near_ret.iloc[0]) and abs(dm[dm.trade_date == T("2026-12-03")].near_ret.iloc[0]) < 0.05)
check("DEM: cont_filled marks the blanked return and the chained close does not jump 30% there", dm[dm.trade_date == T("2026-12-02")].cont_filled.iloc[0]
      and abs(dm.cont_close.iloc[dm.index[dm.trade_date == T("2026-12-02")][0]] / dm.cont_close.iloc[dm.index[dm.trade_date == T("2026-12-02")][0] - 1] - 1) < 1e-9)
check("level_break_days finds the first candle on or after the ex-date", F.level_break_days(fut, events) == {("DEM", T("2026-12-02"))})
check("the DEM futures price really did step down 30%, so the break flag is doing the work",
      float(series(fut, "DEM").close.loc[T("2026-12-02")] / series(fut, "DEM").close.loc[T("2026-12-01")]) < 0.75)

# ================================================================ 6. a real roll across three expiries
EXP_NOV = T("2026-11-24")
RB = pd.bdate_range("2026-09-01", "2026-12-10")
def roll_fixture():
    rows = []
    cfg = {EXP_NOV: (T("2026-08-26"), 1000.0, -10.0), EXP_DEC: (T("2026-09-01"), 500.0, 20.0), EXP_JAN: (T("2026-10-28"), 100.0, 5.0)}
    for exp, (start, oi0, step) in cfg.items():
        for i, d in enumerate(RB):
            if d < start or d > exp:
                continue
            spot = 1000 * (1 + 0.01 * np.sin(i * 0.4))
            c = spot * (1 + CARRY * (exp - d).days / 365)
            rows.append(("ROLL", exp, d, c, c, c, c, 1000.0, oi0 + step * i))
    return pd.DataFrame(rows, columns=["stock_code", "expiry_date", "trade_date", "open", "high", "low", "close", "volume", "open_interest"])
rf = roll_fixture()
rc = F.build_continuous(rf)
ro = rc[rc.near_ok].reset_index(drop=True)
check("ROLL: the first near day is 40 days before the November expiry", ro.trade_date.min() == T("2026-10-15"))
exp_day = ro[ro.trade_date == EXP_NOV].iloc[0]
after = ro[ro.trade_date == T("2026-11-25")].iloc[0]
check("ROLL: the expiry day is flagged, and the contract is still November", exp_day.is_expiry_day and exp_day.near_expiry == EXP_NOV and exp_day.dte == 0 and not exp_day.roll)
check("ROLL: the next day rolls to December and is flagged roll", after.near_expiry == EXP_DEC and after.roll and after.dte == 34 and ro.roll.sum() == 1)
dec_close = rf[rf.expiry_date == EXP_DEC].set_index("trade_date").close
check("ROLL: the return on the roll day is the DECEMBER contract's own return, not December against November (no spread jump)",
      math.isclose(after.near_ret, dec_close.loc[T("2026-11-25")] / dec_close.loc[T("2026-11-24")] - 1, rel_tol=1e-12)
      and abs(after.near_ret - (dec_close.loc[T("2026-11-25")] / rf[rf.expiry_date == EXP_NOV].set_index("trade_date").close.loc[T("2026-11-24")] - 1)) > 0.003)
check("ROLL: the chained close steps by that same return across the roll", math.isclose(ro.cont_close[ro.trade_date == T("2026-11-25")].iloc[0] / ro.cont_close[ro.trade_date == T("2026-11-24")].iloc[0] - 1, after.near_ret, rel_tol=1e-9))
mid = ro[ro.trade_date == T("2026-11-20")].iloc[0]
check("ROLL: total OI change counts near and next while both are live (-10 + 20 = +10)", math.isclose(mid.total_oi_chg, 10.0) and math.isclose(mid.near_oi_chg, -10.0))
check("ROLL: on the expiry day the expiring contract is left out of the total (only the next contract's +20)", math.isclose(exp_day.total_oi_chg, 20.0))
check("ROLL: after the roll the total is December plus January (+20 + 5 = 25)", math.isclose(after.total_oi_chg, 25.0))
early = ro[ro.trade_date == T("2026-10-16")].iloc[0]
check("ROLL: on 16 Oct the near contract is November and the next is December (January is only the third)", early.near_expiry == EXP_NOV and early.next_expiry == EXP_DEC)
solo = F.build_continuous(rf[rf.expiry_date != EXP_JAN])
sd = solo[solo.trade_date == T("2026-11-30")].iloc[0]
check("ROLL: with no later contract stored, next_* and oi_total and spread are NaN and total_oi_chg is the near contract alone (+20)",
      sd.near_expiry == EXP_DEC and pd.isna(sd.next_expiry) and np.isnan(sd.oi_total) and np.isnan(sd.spread_pct) and np.isnan(sd.next_close) and math.isclose(sd.total_oi_chg, 20.0))
check("ROLL: cont_close ends at the latest near close", math.isclose(ro.cont_close.iloc[-1], ro.near_close.iloc[-1]))

# a hole inside a contract's candles
hole = rf[~((rf.expiry_date == EXP_DEC) & (rf.trade_date > T("2026-11-02")) & (rf.trade_date < T("2026-11-16")))]
hc = F.build_continuous(hole)
hr = hc[(hc.near_ok) & (hc.near_expiry == EXP_DEC)].reset_index(drop=True)
back = hr[hr.trade_date == T("2026-11-25")].iloc[0]
rr = F.build_continuous(rf); rr = rr[rr.near_ok]
h2 = F.build_continuous(rf[~((rf.expiry_date == EXP_NOV) & (rf.trade_date > T("2026-10-23")) & (rf.trade_date < T("2026-11-05")))])
h2r = h2[h2.near_ok].reset_index(drop=True)
first_after = h2r[h2r.trade_date == T("2026-11-05")].iloc[0]
check("a hole of more than 7 days in the near contract: the return and OI change after it are NaN, cont_filled is True",
      np.isnan(first_after.near_ret) and np.isnan(first_after.near_oi_chg) and first_after.cont_filled)
check("and the chained close does not jump over the hole", abs(h2r.cont_close.iloc[h2r.index[h2r.trade_date == T("2026-11-05")][0]] / h2r.cont_close.iloc[h2r.index[h2r.trade_date == T("2026-11-05")][0] - 1] - 1) < 1e-9)
check("a next contract that expires far after the near one (a missing month) is not treated as next",
      F.build_continuous(rf[rf.expiry_date != EXP_DEC], max_next_gap=45).query("trade_date == '2026-11-10'").next_expiry.isna().all())

# ================================================================ 7. basis details
days6 = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-24", "2026-12-28"]          # in date order: add_basis sorts by date
ct = pd.DataFrame({"stock_code": ["A"] * 6, "trade_date": pd.to_datetime(days6), "near_ok": True,
                   "near_close": [102.0, 102.0, 110.0, 118.0, 105.0, 150.0], "dte": [28, 27, 26, 25, 5, 1]})
cs_ = pd.DataFrame({"stock_code": "A", "ts": pd.to_datetime(days6), "close": [100.0] * 6, "price_ok": [True, False, True, True, True, True]})
bs = F.add_basis(ct, cs_)
check("basis_pct is near / cash - 1", math.isclose(bs.basis_pct.iloc[0], 0.02) and math.isclose(bs.basis_pct.iloc[4], 0.05))
check("a cash price flagged price_ok False is never used (the basis is blank)", np.isnan(bs.basis_pct.iloc[1]) and np.isnan(bs.cash_close.iloc[1]))
check("annualised basis is blank within 3 days of expiry, a number before that", np.isnan(bs.basis_ann.iloc[5]) and math.isclose(bs.basis_ann.iloc[0], 0.02 * 365 / 28) and math.isclose(bs.basis_ann.iloc[4], 0.05 * 365 / 5))
check("a basis beyond 12% is flagged suspect (18% and 50% yes; 10%, 5%, 2% and a blank one no)", list(bs.basis_suspect) == [False, False, False, True, False, True])
check("no cash at all gives blank basis columns without crashing", F.add_basis(ct, None).basis_pct.isna().all() and len(F.add_basis(ct, cs_.iloc[:0])) == 6)
check("an empty series gives an empty frame with the basis columns", len(F.add_basis(F._empty_cont(), cs_)) == 0)

# ================================================================ 8. robustness
check("empty futures: every function returns an empty, well-formed result", F.judge_events(fut.iloc[:0], events).empty and len(F.adjust_futures(fut.iloc[:0], dec)) == 0
      and list(F.build_continuous(fut.iloc[:0]).columns) == F.CONT_COLUMNS and F.level_break_days(fut.iloc[:0], events) == set())
check("empty events: no decisions, series still built", F.judge_events(fut, events.iloc[:0]).empty and F.judge_events(fut, None).empty and len(F.build_continuous(fut)) > 0)
snap_in = fut.copy()
F.build_features(snap_in, cash, events)
check("the inputs are never changed", snap_in.equals(fut))
bad = fut.copy(); bad.loc[bad.index[5], "close"] = 0.0; bad.loc[bad.index[6], "close"] = np.nan
check("rows with a zero or missing close are dropped, not turned into returns", len(F._prep_fut(bad)) == len(fut) - 2 and np.isfinite(F.build_continuous(bad).near_ret.dropna()).all())
for unit in ("s", "ms", "us", "ns"):
    fu = fut.copy()
    for c in ("expiry_date", "trade_date"):
        fu[c] = fu[c].astype(f"datetime64[{unit}]")
    ev_u = events.copy(); ev_u["ex_date"] = ev_u["ex_date"].astype(f"datetime64[{unit}]")
    f2, d2 = F.build_features(fu, cash, ev_u)
    check(f"datetime64[{unit}] dates give identical decisions and features", d2.equals(dec) and np.allclose(f2.cont_close.to_numpy(), feat.cont_close.to_numpy(), equal_nan=True)
          and np.allclose(f2.basis_pct.to_numpy(), feat.basis_pct.to_numpy(), equal_nan=True))
fs = fut.sample(frac=1.0, random_state=9).reset_index(drop=True)
f3, d3 = F.build_features(fs, cash, events)
check("shuffled input gives identical features and decisions", np.allclose(f3.cont_close.to_numpy(), feat.cont_close.to_numpy(), equal_nan=True) and d3.sort_values(["stock_code", "expiry_date", "ex_date"]).reset_index(drop=True).equals(
      dec.sort_values(["stock_code", "expiry_date", "ex_date"]).reset_index(drop=True)))
# dates given as plain python dates or text, as the database returns them
ft = fut.copy(); ft["trade_date"] = ft["trade_date"].dt.strftime("%Y-%m-%d"); ft["expiry_date"] = ft["expiry_date"].dt.strftime("%Y-%m-%d")
check("dates given as text work the same", F.judge_events(ft, events).equals(dec))
fd = fut.copy(); fd["trade_date"] = fd["trade_date"].dt.date; fd["expiry_date"] = fd["expiry_date"].dt.date
ev_d = events.copy(); ev_d["ex_date"] = ev_d["ex_date"].dt.date
f_d, d_d = F.build_features(fd, cash, ev_d)
check("dates given as plain python date objects, which is what DuckDB returns, work the same and give the same features",
      d_d.equals(dec) and np.allclose(f_d.cont_close.to_numpy(), feat.cont_close.to_numpy(), equal_nan=True) and np.allclose(f_d.basis_pct.to_numpy(), feat.basis_pct.to_numpy(), equal_nan=True))

# ================================================================ 9. overrides
with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp) / "o.csv"
    p.write_text("# forced decisions\nsymbol,ex_date,action\nAMB,2026-11-30,apply\nBON,2026-11-30,skip\n", encoding="utf-8")
    ov = F.load_overrides(p, events)
    check("overrides are read, keyed by Breeze code and date, comments allowed", ov == {("AMB", "2026-11-30"): "apply", ("BON", "2026-11-30"): "skip"})
    dv = F.judge_events(fut, events, ov)
    a2 = dv[(dv.stock_code == "AMB") & (dv.expiry_date == EXP_DEC)].iloc[0]; b2 = dv[(dv.stock_code == "BON") & (dv.expiry_date == EXP_DEC)].iloc[0]
    check("override apply forces both actions even where the evidence said check", (a2.price_action, a2.oi_action, a2.note) == ("apply", "apply", "override apply"))
    check("override skip prevents both, even where the evidence said apply", (b2.price_action, b2.oi_action, b2.status, b2.note) == ("none", "none", "consistent", "override skip"))
    check("an override applies to every contract of that stock and date", (dv[(dv.stock_code == "BON")].note == "override skip").all())
    check("a missing overrides file means no overrides", F.load_overrides(Path(tmp) / "nope.csv") == {})
    (Path(tmp) / "bad.csv").write_text("symbol,ex_date,action\nBON,2026-11-30,maybe\n", encoding="utf-8")
    try:
        F.load_overrides(Path(tmp) / "bad.csv", events); check("a bad action is refused", False)
    except F.FnoAdjustError as e:
        check("a bad action is refused and the row is shown", "maybe" in str(e))
    (Path(tmp) / "cols.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    try:
        F.load_overrides(Path(tmp) / "cols.csv"); check("wrong columns are refused", False)
    except F.FnoAdjustError as e:
        check("wrong columns are refused and the headers are shown", "symbol, ex_date, action" in str(e))

# ================================================================ 10. option chains across an event
snaps = pd.DataFrame({"stock_code": ["BON"] * 3 + ["VEN"] * 2 + ["DEM"] * 2, "snapshot_date": pd.to_datetime(["2026-11-27", "2026-11-30", "2026-12-01", "2026-11-27", "2026-11-28", "2026-12-01", "2026-12-03"])})
br = F.chain_event_breaks(snaps, events)
check("chain breaks: the pair of snapshots that straddles the ex-date is listed with its scales", len(br[br.stock_code == "BON"]) == 1
      and br[br.stock_code == "BON"].iloc[0].prev_snapshot == T("2026-11-27") and br[br.stock_code == "BON"].iloc[0].snapshot == T("2026-11-30")
      and br[br.stock_code == "BON"].iloc[0].strike_scale == 0.5 and br[br.stock_code == "BON"].iloc[0].oi_scale == 2.0)
check("the pair AFTER the event is not a break, and a stock whose snapshots do not straddle the date is not listed", (br.stock_code == "VEN").sum() == 0)
check("an ex-date on the second snapshot's own day counts, one on the first snapshot's day does not", T("2026-11-30") in set(br.ex_date) and len(br[br.stock_code == "BON"]) == 1)
check("a demerger between snapshots is a break with no scale", br[br.stock_code == "DEM"].iloc[0].kind == "demerger" and np.isnan(br[br.stock_code == "DEM"].iloc[0].strike_scale))
check("no events or no snapshots gives an empty frame with the columns", F.chain_event_breaks(snaps, events.iloc[:0]).empty and F.chain_event_breaks(snaps.iloc[:0], events).empty
      and list(F.chain_event_breaks(snaps.iloc[:0], events).columns) == ["stock_code", "prev_snapshot", "snapshot", "ex_date", "kind", "factor", "strike_scale", "oi_scale"])
prev = np.arange(1000, 2001, 50.0)
m = F.map_strikes(prev, 2.0, np.arange(500, 1001, 25.0))
check("map_strikes: yesterday's strikes halved land on today's finer grid, every one matched", m.attrs["match_rate"] == 1.0 and np.allclose(m.cur_strike, prev / 2))
m2 = F.map_strikes(prev, 2.0, np.arange(500, 1001, 50.0))
check("map_strikes: if today's grid is coarser, only the strikes that land on it match, and the match rate says so (0.5 here)", abs(m2.attrs["match_rate"] - 0.5) < 0.06 and m2.cur_strike.notna().sum() == int(np.sum(np.isclose(np.mod(prev / 2, 50), 0))))
m3 = F.map_strikes([100.0, 120.0], 1.5, [66.65, 80.0])
check("map_strikes: a target a little off the grid still matches within 0.5% (100/1.5 = 66.67 -> 66.65)", m3.cur_strike.iloc[0] == 66.65 and m3.cur_strike.iloc[1] == 80.0)
check("map_strikes: nothing within tolerance gives NaN, never a wrong neighbour", np.isnan(F.map_strikes([100.0], 2.0, [60.0, 40.0]).cur_strike.iloc[0]))
check("map_strikes copes with empty and single-strike grids", F.map_strikes([], 2.0, [1.0]).empty and np.isnan(F.map_strikes([100.0], 2.0, []).cur_strike.iloc[0])
      and F.map_strikes([100.0], 2.0, [50.0]).cur_strike.iloc[0] == 50.0)

# ================================================================ 11. through a database
con = duckdb.connect(":memory:")
con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, open_interest DOUBLE)")
con.execute("CREATE TABLE candles_cash (stock_code VARCHAR, interval VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
con.execute("CREATE TABLE corporate_actions (nse_symbol VARCHAR, ex_date DATE, kind VARCHAR, breeze_code VARCHAR, factor DOUBLE, purpose VARCHAR, status VARCHAR, observed DOUBLE, t_ratio DOUBLE, override VARCHAR, updated_at TIMESTAMP)")
for x in fut.itertuples(index=False):
    con.execute("INSERT INTO futures_daily VALUES (?,?,?,?,?,?,?,?,?)", [x.stock_code, x.expiry_date.strftime("%Y-%m-%d"), x.trade_date.strftime("%Y-%m-%d"), x.open, x.high, x.low, x.close, x.volume, x.open_interest])
for x in cash.itertuples(index=False):
    con.execute("INSERT INTO candles_cash VALUES (?,?,?,?,?,?,?,?)", [x.stock_code, "1day", x.ts.strftime("%Y-%m-%d 00:00:00"), x.close, x.close, x.close, x.close, 1000])
for x in events.itertuples(index=False):
    con.execute("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?,?,?,?,?)", [x.nse_symbol, x.ex_date.strftime("%Y-%m-%d"), x.kind, x.breeze_code, None if pd.isna(x.factor) else x.factor, x.purpose, "info", None, None, None, None])
lf, ld = F.load_futures_features(con)
check("load_futures_features reads everything from the database and matches the pure function",
      ld.reset_index(drop=True).equals(dec.reset_index(drop=True)) and np.allclose(lf.cont_close.to_numpy(), feat.cont_close.to_numpy(), equal_nan=True) and np.allclose(lf.basis_pct.to_numpy(), feat.basis_pct.to_numpy(), equal_nan=True))
lf1, ld1 = F.load_futures_features(con, ["BON"])
check("a subset of codes gives the same rows for those codes", set(lf1.stock_code) == {"BON"} and np.allclose(lf1.cont_close.to_numpy(), feat[feat.stock_code == "BON"].cont_close.to_numpy(), equal_nan=True))
check("reading never writes: the futures table is unchanged", con.execute("SELECT count(*) FROM futures_daily").fetchall()[0][0] == len(fut))
con2 = duckdb.connect(":memory:")
con2.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, open_interest DOUBLE)")
con2.execute("CREATE TABLE candles_cash (stock_code VARCHAR, interval VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
try:
    F.load_futures_features(con2); check("reading before the corporate_actions table exists gives the clear error", False)
except F.adjust.AdjustError:
    check("reading before the corporate_actions table exists gives the clear error", True)

print(f"\nAll {passed} checks passed.")
