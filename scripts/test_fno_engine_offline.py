"""Offline test of core/fno_metrics.py (the F&O engine: buildup, streaks, OI walls, PCR, max pain, rising floor, basis, IV rank, expected move, the overview and the swing verdict). No network, no Breeze, no database.

Every figure is worked out BY HAND from small constructed examples (the arithmetic is in each check's text), and the implied volatilities are checked against the volatility the test PLANTED in the option prices
(a chain is priced at a known volatility, so the right answer is known before the engine runs). A small world of four symbols over six days - one in a long buildup run with a rising floor, one in a short buildup with a
falling ceiling, one whose near-month future rolls to the next contract, one with no future at all - checks the whole overview end to end."""
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import fno_metrics as E
from core import opt_greeks as G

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
def close(a, b, tol=1e-9): return a is not None and b is not None and abs(a - b) <= tol
def nan(x): return x is None or (isinstance(x, float) and math.isnan(x))
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001 - a broken engine must FAIL a named check, not crash the test
        return default
def T(s): return pd.Timestamp(s)

# ================================================================ 1. buildup and streak
check("THE FOUR BUILDUPS, by the roadmap's table: price up + OI up = long buildup; price down + OI up = short buildup; price up + OI down = short covering; price down + OI down = long unwinding",
      lambda: E.buildup_type(1.0, 5.0) == "long_buildup" and E.buildup_type(-1.0, 5.0) == "short_buildup" and E.buildup_type(1.0, -5.0) == "short_covering" and E.buildup_type(-1.0, -5.0) == "long_unwinding")
check("NO SIGNAL when either change is empty (NaN, None) or exactly zero - a flat day is not a buildup", lambda: all(E.buildup_type(p, o) == "none" for p, o in ((0.0, 5.0), (1.0, 0.0), (float("nan"), 5.0), (1.0, float("nan")), (None, 5.0), (1.0, None), ("x", 1.0))))
check("STREAK: the run of the same type that ENDS the list: [long, long, short, short, short] is ('short', 3); [short, long, long] is ('long', 2); a 'none' last day breaks it to ('none', 0); an empty list is ('none', 0); a single day is a streak of 1",
      lambda: E.streak_of(["long_buildup", "long_buildup", "short_buildup", "short_buildup", "short_buildup"]) == ("short_buildup", 3) and E.streak_of(["short_buildup", "long_buildup", "long_buildup"]) == ("long_buildup", 2)
      and E.streak_of(["long_buildup", "none"]) == ("none", 0) and E.streak_of([]) == ("none", 0) and E.streak_of(["short_covering"]) == ("short_covering", 1) and E.streak_of(["long_buildup", "none", "long_buildup"]) == ("long_buildup", 1))

# ================================================================ 2. the near-month future
def fut(rows): return pd.DataFrame(rows, columns=["date", "symbol", "expiry", "close", "oi", "volume"]).assign(date=lambda d: pd.to_datetime(d["date"]), expiry=lambda d: pd.to_datetime(d["expiry"]))
DEC, JAN = "2026-12-05", "2026-12-29"
FUT = fut([("2026-12-01", "A", DEC, 100.0, 1000.0, 1), ("2026-12-01", "A", JAN, 101.0, 500.0, 1),
           ("2026-12-02", "A", DEC, 102.0, 1100.0, 1), ("2026-12-02", "A", JAN, 103.0, 500.0, 1),
           ("2026-12-03", "A", DEC, 101.0, 1210.0, 1), ("2026-12-03", "A", JAN, 102.0, 500.0, 1),
           ("2026-12-04", "A", DEC, 103.0, 1089.0, 1), ("2026-12-04", "A", JAN, 104.0, 500.0, 1),
           ("2026-12-05", "A", DEC, 100.0, 980.1, 1), ("2026-12-05", "A", JAN, 101.0, 500.0, 1),
           ("2026-12-08", "A", JAN, 104.0, 600.0, 1)])
NS = safely(lambda: E.near_futures_series(FUT), pd.DataFrame())
def row(d): return NS[NS["date"] == T(d)].iloc[0]
check("THE NEAR MONTH is the nearest contract that has not expired (expiry on or after the day, so the expiry day itself still counts): 6 rows for A, from the December contract until 5 Dec, then January; the January rows alongside it are not used",
      lambda: len(NS) == 6 and list(NS["expiry"].dt.strftime("%m-%d")) == ["12-05"] * 5 + ["12-29"] and row("2026-12-05")["close"] == 100.0 and row("2026-12-08")["close"] == 104.0)
check("THE CHANGES, by hand, against the SAME contract's previous day: 2 Dec price 102/100 - 1 = +2%, open interest 1100/1000 - 1 = +10%: long buildup; 3 Dec 101/102 - 1 = -0.9804%, OI +10%: short buildup; 4 Dec 103/101 - 1 = +1.9802%, OI 1089/1210 - 1 = -10%: short covering; 5 Dec 100/103 - 1 = -2.9126%, OI -10%: long unwinding",
      lambda: close(row("2026-12-02")["price_chg_pct"], 2.0, 1e-9) and close(row("2026-12-02")["oi_chg_pct"], 10.0, 1e-9) and row("2026-12-02")["buildup"] == "long_buildup" and close(row("2026-12-03")["price_chg_pct"], (101 / 102 - 1) * 100, 1e-9) and row("2026-12-03")["buildup"] == "short_buildup"
      and close(row("2026-12-04")["price_chg_pct"], (103 / 101 - 1) * 100, 1e-9) and close(row("2026-12-04")["oi_chg_pct"], -10.0, 1e-9) and row("2026-12-04")["buildup"] == "short_covering" and close(row("2026-12-05")["price_chg_pct"], (100 / 103 - 1) * 100, 1e-9) and row("2026-12-05")["buildup"] == "long_unwinding")
check("THE FIRST DAY HAS NO CHANGE and THE ROLL DAY HAS NONE: 1 Dec (no previous day) and 8 Dec (the near month rolled from December to January: their open interest can not be compared) have empty changes and no buildup", lambda: nan(row("2026-12-01")["price_chg_pct"]) and row("2026-12-01")["buildup"] == "none" and nan(row("2026-12-08")["price_chg_pct"]) and nan(row("2026-12-08")["oi_chg_pct"]) and row("2026-12-08")["buildup"] == "none")
check("A PREVIOUS DAY WITH NO OPEN INTEREST (zero or missing) gives no open-interest change and no buildup (never a division by zero); the price change is still there",
      lambda: (lambda n: nan(n.iloc[1]["oi_chg_pct"]) and n.iloc[1]["buildup"] == "none" and close(n.iloc[1]["price_chg_pct"], 1.0, 1e-9))(E.near_futures_series(fut([("2026-12-01", "Z", JAN, 100.0, 0.0, 1), ("2026-12-02", "Z", JAN, 101.0, 50.0, 1)]))) and nan(E.near_futures_series(fut([("2026-12-01", "Z", JAN, 100.0, float("nan"), 1), ("2026-12-02", "Z", JAN, 101.0, 50.0, 1)])).iloc[1]["oi_chg_pct"]))
ZC = safely(lambda: E.near_futures_series(fut([("2026-12-01", "Z", JAN, 0.0, 10.0, 1), ("2026-12-02", "Z", JAN, 5.0, 11.0, 1)])), pd.DataFrame(columns=["price_chg_pct", "oi_chg_pct", "buildup"]))
check("A PREVIOUS CLOSE OF ZERO gives no price change and no buildup - never infinity: the second day's price change is empty (not inf) and its buildup is 'none' although the open interest rose 10%", lambda: len(ZC) == 2 and nan(ZC.iloc[1]["price_chg_pct"]) and not np.isinf(ZC["price_chg_pct"].astype(float)).any() and close(ZC.iloc[1]["oi_chg_pct"], 10.0, 1e-9) and ZC.iloc[1]["buildup"] == "none")
check("SYMBOLS ARE SEPARATE (the second symbol's first row has no change although the first symbol has a row the day before); contracts already expired on the day are ignored; an empty table gives an empty result",
      lambda: (lambda n: nan(n[(n.symbol == "B")].iloc[0]["price_chg_pct"]) and len(n[n.symbol == "B"]) == 1)(E.near_futures_series(fut([("2026-12-01", "A", JAN, 100.0, 10.0, 1), ("2026-12-02", "A", JAN, 101.0, 11.0, 1), ("2026-12-02", "B", JAN, 50.0, 5.0, 1), ("2026-12-02", "B", "2026-12-01", 49.0, 5.0, 1)])))
      and len(E.near_futures_series(fut([]))) == 0 and len(E.near_futures_series(fut([("2026-12-10", "A", "2026-12-01", 1.0, 1.0, 1)]))) == 0)

# ================================================================ 3. one day's chain: walls, PCR, max pain
def chain(rows): return pd.DataFrame(rows, columns=["strike", "side", "oi"]).assign(date=T("2026-12-07"), symbol="X", expiry=T(JAN), ltp=np.nan, spot=100.0)
C1 = chain([(90, "CE", 100), (90, "PE", 700), (100, "CE", 300), (100, "PE", 400), (110, "CE", 600), (110, "PE", 50)])
check("THE OI WALLS, by hand: the most put open interest is at 90 (700) - the support; the most call open interest is at 110 (600) - the resistance", lambda: E.oi_walls(C1, 100.0) == {"support": 90.0, "resistance": 110.0, "support_oi": 700.0, "resistance_oi": 600.0})
check("THE WALL WINDOW: with a spot of 100 and a window of +-5% only the strike 100 is considered (support 100 with 400, resistance 100 with 300); a stale far strike (150, with 9,000 call open interest) is ignored inside the default 15% window and counted when the window is switched off",
      lambda: E.oi_walls(C1, 100.0, 0.05) == {"support": 100.0, "resistance": 100.0, "support_oi": 400.0, "resistance_oi": 300.0} and E.oi_walls(pd.concat([C1, chain([(150, "CE", 9000)])]), 100.0)["resistance"] == 110.0 and E.oi_walls(pd.concat([C1, chain([(150, "CE", 9000)])]), 100.0, None)["resistance"] == 150.0)
check("A TIE goes to the strike NEARER THE SPOT, then to the lower strike: equal put open interest at 90 and 110 with the spot at 105 gives 110; at a spot of 100 (equally near) it gives 90",
      lambda: E.oi_walls(chain([(90, "PE", 500), (110, "PE", 500)]), 105.0, None)["support"] == 110.0 and E.oi_walls(chain([(90, "PE", 500), (110, "PE", 500)]), 100.0, None)["support"] == 90.0)
check("NO OPEN INTEREST gives no wall (None), never 0 or an error: an all-empty chain, an empty table, and a chain with only calls (no support)", lambda: E.oi_walls(chain([(90, "CE", float("nan")), (90, "PE", float("nan"))]), 100.0) == {"support": None, "resistance": None, "support_oi": None, "resistance_oi": None}
      and E.oi_walls(chain([]), 100.0)["support"] is None and E.oi_walls(chain([(100, "CE", 50)]), 100.0) == {"support": None, "resistance": 100.0, "support_oi": None, "resistance_oi": 50.0})
check("THE PUT/CALL RATIO, by hand: puts 700 + 400 + 50 = 1,150 over calls 100 + 300 + 600 = 1,000 = 1.15; no calls gives None", lambda: close(E.pcr(C1), 1.15) and E.pcr(chain([(100, "PE", 50)])) is None and E.pcr(chain([])) is None)
check("MAX PAIN, by hand (strikes 90, 100, 110; call OI 100, 300, 600; put OI 700, 400, 50): settling at 90 costs option buyers 400 x 10 + 50 x 20 = 5,000; at 100 it costs 100 x 10 + 50 x 10 = 1,500; at 110 it costs 100 x 20 + 300 x 10 = 5,000: the minimum is at 100",
      lambda: E.max_pain(C1, 100.0) == 100.0 and E.max_pain(chain([(100, "CE", 0), (100, "PE", 0)])) is None and E.max_pain(chain([])) is None)
CA = chain([(90, "CE", 500), (100, "CE", 100), (110, "CE", 100), (90, "PE", 100), (100, "PE", 100), (110, "PE", 100)])
check("MAX PAIN ON AN UNBALANCED CHAIN, by hand (call OI 500, 100, 100 and put OI 100, 100, 100 at 90, 100, 110): settling at 90 costs the put buyers 100 x 10 + 100 x 20 = 3,000 (no calls below it); at 100 it costs the call buyers 500 x 10 = 5,000 plus the put buyers 100 x 10 = 1,000 = 6,000; at 110 it costs the call buyers 500 x 20 + 100 x 10 = 11,000: the minimum is 3,000 at 90 (a chain with calls and puts the wrong way round would answer 100)", lambda: E.max_pain(CA, 100.0) == 90.0 and E.max_pain(CA, 110.0) == 90.0)
check("MAX PAIN WITH A TIE, by hand: calls 100 at strike 100 and puts 100 at strike 110: settling at 100 costs the put buyers 100 x 10 = 1,000 and at 110 costs the call buyers 100 x 10 = 1,000 - a tie - so the strike NEARER THE SPOT is chosen: a spot of 108 gives 110, a spot of 101 gives 100",
      lambda: E.max_pain(chain([(100, "CE", 100), (110, "PE", 100)]), 108.0) == 110.0 and E.max_pain(chain([(100, "CE", 100), (110, "PE", 100)]), 101.0) == 100.0)
check("one strike alone is its own max pain; a strike present twice (two rows) adds its open interest", lambda: E.max_pain(chain([(100, "CE", 10), (100, "PE", 10)]), 100.0) == 100.0 and E.oi_walls(chain([(100, "PE", 100), (100, "PE", 250), (90, "PE", 300)]), 100.0)["support"] == 100.0)

# ================================================================ 4. implied volatility from a chain
def priced(spot, iv, d="2026-12-07", expiry=JAN, strikes=(90.0, 95.0, 100.0, 105.0, 110.0), drop=()):
    t = (T(expiry) - T(d)).days / 365.0
    rows = [{"date": T(d), "symbol": "X", "expiry": T(expiry), "strike": k, "side": s, "oi": 100.0, "ltp": G.bs_price(s, spot, k, t, iv, G.RATE), "spot": spot} for k in strikes for s in ("CE", "PE") if (k, s) not in drop]
    return pd.DataFrame(rows)
NOW = datetime(2026, 12, 7, 15, 30)
check("THE AT-THE-MONEY IV RECOVERS THE VOLATILITY THE PRICES WERE BUILT WITH: a chain priced at 18%, spot 101, 22 days out, gives 0.18 to 1e-7 (the strike nearest the spot is 100: its call and put volatilities are averaged)", lambda: close(E.atm_iv(priced(101.0, 0.18), 101.0, NOW, JAN), 0.18, 1e-7))
check("ONLY ONE SIDE PRICED at the nearest strike: the available side is used (still 0.18); a strike with a price on only one side is skipped in favour of one with both; a price of zero is not a price",
      lambda: close(E.atm_iv(priced(101.0, 0.18, drop=[(100.0, "PE")]), 101.0, NOW, JAN), 0.18, 1e-7) and close(E.atm_iv(priced(101.0, 0.18).assign(ltp=lambda d: d["ltp"].where(~((d.strike == 100.0) & (d.side == "CE")), 0.0)), 101.0, NOW, JAN), 0.18, 1e-7)
      and E.atm_iv(priced(101.0, 0.18).assign(ltp=0.0), 101.0, NOW, JAN) is None)
TWO = pd.concat([priced(102.5, 0.20, strikes=(100.0,)), priced(102.5, 0.30, strikes=(105.0,))])
check("A TIE BETWEEN TWO STRIKES EQUALLY NEAR THE SPOT goes to the LOWER one: strike 100 priced at 20% and strike 105 priced at 30%, with the spot at 102.5, gives 0.20; with the spot at 102.6 the 105 strike is nearer and the answer is 0.30",
      lambda: close(E.atm_iv(TWO, 102.5, NOW, JAN), 0.20, 1e-7) and close(E.atm_iv(pd.concat([priced(102.6, 0.20, strikes=(100.0,)), priced(102.6, 0.30, strikes=(105.0,))]), 102.6, NOW, JAN), 0.30, 1e-7))
ZERO_CE = pd.concat([priced(101.0, 0.18, strikes=(105.0,)), priced(101.0, 0.30, strikes=(100.0,)).assign(ltp=lambda d: d["ltp"].where(d["side"] != "CE", 0.0))])
check("A STRIKE WHOSE CALL HAS NO TRADED PRICE (0) IS NOT AT-THE-MONEY, even though it is the nearest: strike 100 (call price 0, put priced at 30%) is skipped, and strike 105 (both sides priced at 18%) gives 0.18 - had the zero been taken as a price the nearest strike would have answered 0.30", lambda: close(E.atm_iv(ZERO_CE, 101.0, NOW, JAN), 0.18, 1e-7))
CALLS_ONLY = priced(101.0, 0.18).query("side == 'CE'")
check("WHEN NO STRIKE HAS BOTH SIDES PRICED the nearest strike with any price is used: a chain of calls only gives 0.18 from the 100 call", lambda: close(E.atm_iv(CALLS_ONLY, 101.0, NOW, JAN), 0.18, 1e-7))
check("NO IV when it can not be known: the expiry day itself (no time left), an expiry already past, an unknown or zero spot, an empty chain", lambda: E.atm_iv(priced(101.0, 0.18, d="2026-12-29"), 101.0, datetime(2026, 12, 29, 15, 30), JAN) is None and E.atm_iv(priced(101.0, 0.18), 101.0, datetime(2027, 1, 5, 15, 30), JAN) is None
      and E.atm_iv(priced(101.0, 0.18), float("nan"), NOW, JAN) is None and E.atm_iv(priced(101.0, 0.18), 0.0, NOW, JAN) is None and E.atm_iv(priced(101.0, 0.18).iloc[0:0], 101.0, NOW, JAN) is None)
g2 = pd.concat([priced(101.0, 0.18, expiry="2026-12-08"), priced(101.0, 0.25, expiry=JAN)])
m2 = E.chain_metrics(g2, T("2026-12-07"))
check("CHAIN METRICS use the nearest expiry (8 Dec) for the walls and the PCR and the same expiry for the IV (18%); on the expiry day itself the walls still come from the expiring contract but the IV comes from the NEXT expiry (25%), because the expiring one has no time left",
      lambda: m2["expiry"] == T("2026-12-08") and close(m2["atm_iv"], 0.18, 1e-7) and (lambda m3: m3["expiry"] == T("2026-12-08") and close(m3["atm_iv"], 0.25, 1e-6))(E.chain_metrics(pd.concat([priced(101.0, 0.18, d="2026-12-08", expiry="2026-12-08"), priced(101.0, 0.25, d="2026-12-08", expiry=JAN)]), T("2026-12-08")))
      and E.chain_metrics(priced(101.0, 0.18, expiry="2026-12-01"), T("2026-12-07")) is None)

# ================================================================ 5. trends, rank and expected move
check("THE FLOOR STATE over the last 3 values: rising (90, 95, 95: never falls, ends higher), falling (100, 95, 95), flat (90, 90, 90), mixed (90, 100, 95), unknown with fewer than 3 usable values (empty values are skipped); only the LAST 3 count (a fall earlier does not matter)",
      lambda: E.trend_state([90, 95, 95]) == "rising" and E.trend_state([100, 95, 95]) == "falling" and E.trend_state([90, 90, 90]) == "flat" and E.trend_state([90, 100, 95]) == "mixed" and E.trend_state([90, 95]) == "unknown" and E.trend_state([90, float("nan"), 95, 100]) == "rising"
      and E.trend_state([200, 90, 95, 100]) == "rising" and E.trend_state([None, None, 90]) == "unknown" and E.trend_state([90, 95, 100, 105], n=4) == "rising")
check("THE BASIS TREND over 3 observations (fractions of the spot): 0.003 now against 0.001 three observations ago is widening (+0.002 beyond the 0.0005 tolerance); 0.0010 against 0.0020 is narrowing, while a fall of only 0.0003 (0.0010 against 0.0013) is inside the tolerance and flat; a change exactly equal to the tolerance is flat (0.5 against 0 with a tolerance of 0.5) and one just beyond it is not (tolerance 0.49: widening); fewer than 4 observations is unknown",
      lambda: E.basis_trend([0.001, 0.002, 0.003, 0.003]) == "widening" and E.basis_trend([0.0020, 0.0018, 0.0015, 0.0010]) == "narrowing" and E.basis_trend([0.0013, 0.0012, 0.0011, 0.0010]) == "flat" and E.basis_trend([0.0, 0.0, 0.0, 0.5], tol=0.5) == "flat" and E.basis_trend([0.0, 0.0, 0.0, 0.5], tol=0.49) == "widening" and E.basis_trend([0.001, 0.002, 0.003]) == "unknown")
HIST = [(10 + i) / 100 for i in range(20)]
r1 = E.iv_rank(20 / 100, HIST)
check("THE IV RANK, by hand: 20 saved days from 0.10 to 0.29 and today's 0.20: rank = (0.20 - 0.10) / (0.29 - 0.10) = 52.63; percentile = the 11 days at or below 0.20 (0.10 to 0.20) out of 20 = 55%; today above the highest is rank 100 and below the lowest is 0; all history equal gives 50",
      lambda: close(r1["rank"], 100 * 0.10 / 0.19, 1e-9) and close(r1["percentile"], 55.0) and r1["days"] == 20 and E.iv_rank(0.5, HIST)["rank"] == 100.0 and E.iv_rank(0.01, HIST)["rank"] == 0.0 and E.iv_rank(0.2, [0.2] * 20)["rank"] == 50.0)
check("THE IV RANK NEEDS 20 DAYS: 19 saved days give None (the roadmap: for stocks it needs months of saved data), 20 give a rank; empty values in the history are not counted as days; no IV today gives None", lambda: E.iv_rank(0.2, HIST[:19]) is None and E.iv_rank(0.2, HIST[:19] + [float("nan")]) is None and E.iv_rank(0.2, HIST[:19] + [None, 0.3]) is not None and E.iv_rank(None, HIST) is None and E.iv_rank(float("nan"), HIST) is None)
check("THE EXPECTED MOVE, by hand: 20% IV over 15 days is 0.20 x sqrt(15 / 365) x 100 = 4.0544%; over 0 or negative days it is 0; no IV gives NaN", lambda: close(E.expected_move_pct(0.20, 15), 20 * math.sqrt(15 / 365), 1e-9) and round(E.expected_move_pct(0.20, 15), 4) == 4.0544 and E.expected_move_pct(0.2, 0) == 0.0 and E.expected_move_pct(0.2, -3) == 0.0 and math.isnan(E.expected_move_pct(None, 5)))

# ================================================================ 6. a small world, end to end
DAYS = pd.to_datetime(["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"])
EXP = T("2026-12-29")
def day_chain(sym, d, spot, sup, res, iv=0.20, expiry=EXP):
    t = (expiry - d).days / 365.0
    return [{"date": d, "symbol": sym, "expiry": expiry, "strike": k, "side": s, "ltp": G.bs_price(s, spot, k, t, iv, G.RATE), "spot": spot,
             "oi": float(100 + (800 if (s == "PE" and k == sup) else 0) + (600 if (s == "CE" and k == res) else 0))} for k in (90.0, 100.0, 110.0) for s in ("CE", "PE")]
BASIS = [0.002, 0.002, 0.003, 0.004, 0.005, 0.006]
UPF, DNF = [100, 101, 102, 103, 104, 105], [100, 99, 98, 97, 96, 95]
UPS = [UPF[i] / (1 + BASIS[i]) for i in range(6)]
rows_c, rows_f = [], []
for i, d in enumerate(DAYS):
    rows_c += day_chain("UP", d, UPS[i], [90, 90, 90, 90, 90, 100][i], 110)
    rows_c += day_chain("DN", d, DNF[i] / 1.001, 90, [110, 110, 110, 110, 110, 100][i])
    rows_c += day_chain("RL", d, 100.0, 90, 110)
    rows_c += day_chain("NOF", d, 100.0, 90, 110)
    rows_f += [(d, "UP", EXP, float(UPF[i]), 1000.0 + 100 * i, 1), (d, "DN", EXP, float(DNF[i]), 1000.0 + 100 * i, 1)]
    if i <= 3:
        rows_f += [(d, "RL", T("2026-12-10"), 100.0 + i, 1000.0, 1), (d, "RL", EXP, 101.0 + i, 500.0, 1)]
rows_f += [(DAYS[4], "RL", EXP, 104.0, 700.0, 1), (DAYS[5], "RL", EXP, 105.0, 770.0, 1)]
CH = pd.DataFrame(rows_c)
FU = fut(rows_f)
OV, NOTES = safely(lambda: E.build_overview(CH, FU), (pd.DataFrame(columns=E.OVERVIEW_COLUMNS), ["(crashed)"]))
def ov(sym, df=None):
    d = OV if df is None else df
    return d[d.symbol == sym].iloc[0]
check("THE OVERVIEW HAS ONE ROW PER SYMBOL on the newest day (14 Dec), in the documented columns and in symbol order", lambda: list(OV.columns) == E.OVERVIEW_COLUMNS and list(OV["symbol"]) == ["DN", "NOF", "RL", "UP"] and (OV["date"] == T("2026-12-14")).all())
u = ov("UP")
check("UP, THE LONG-BUILDUP SYMBOL, by hand: price rose every day and open interest rose every day, so a LONG BUILDUP of 5 days (the first day has no change); today's price change 105/104 - 1 = +0.9615%, open interest 1500/1400 - 1 = +7.1429%; the future closes at 105",
      lambda: u["buildup"] == "long_buildup" and u["streak"] == 5 and close(u["price_chg_pct"], (105 / 104 - 1) * 100, 1e-9) and close(u["oi_chg_pct"], (1500 / 1400 - 1) * 100, 1e-9) and u["fut_close"] == 105.0)
check("UP'S WALLS: put open interest peaks at 100 (900) so the support is 100 and moved UP 10 from 90 the day before; the call peak stays at 110 (700) so the resistance is 110 and did not move; the support was 90, 90, 100 over the last 3 days: a RISING FLOOR; the resistance never moved: a FLAT ceiling",
      lambda: u["support"] == 100.0 and u["support_shift"] == 10.0 and u["resistance"] == 110.0 and u["resistance_shift"] == 0.0 and u["floor"] == "rising" and u["ceiling"] == "flat")
check("UP'S PCR AND MAX PAIN, by hand: puts 100 + 900 + 100 = 1,100 over calls 100 + 100 + 700 = 900 = 1.2222; settling at 90 costs 9,000 + 2,000 = 11,000, at 100 costs 1,000 + 1,000 = 2,000, at 110 costs 2,000 + 1,000 = 3,000: max pain 100", lambda: close(u["pcr"], 1100 / 900, 1e-12) and u["max_pain"] == 100.0)
check("UP'S IMPLIED VOLATILITY is the 20% its prices were built with; its IV RANK IS EMPTY (only 5 earlier days are saved, 20 are needed) and the overview says how many days it has; its expiry is 29 Dec, 15 days away, and the expected move to it is 20% x sqrt(15 / 365) = 4.0544%",
      lambda: close(u["atm_iv"], 0.20, 1e-7) and nan(u["iv_rank"]) and nan(u["iv_percentile"]) and u["iv_days"] == 5 and u["expiry"] == EXP and u["days_to_expiry"] == 15 and close(u["em_pct"], 20 * math.sqrt(15 / 365), 1e-6))
check("UP'S BASIS, by hand: the future's premium over the spot rose from 0.2% to 0.6% over the 4 days of the same contract: today's basis is (105 - 105/1.006) / (105/1.006) = 0.006, and 0.006 against 0.003 three days earlier is WIDENING", lambda: close(u["basis_pct"], 0.006, 1e-9) and u["basis_trend"] == "widening")
d = ov("DN")
check("DN, THE SHORT-BUILDUP SYMBOL: price fell and open interest rose every day: a SHORT BUILDUP of 5 days; the resistance dropped from 110 to 100 today (shift -10) after 110, 110: a FALLING CEILING; the support held at 90 (a flat floor); the basis stayed at 0.1%: flat",
      lambda: d["buildup"] == "short_buildup" and d["streak"] == 5 and close(d["price_chg_pct"], (95 / 96 - 1) * 100, 1e-9) and d["resistance"] == 100.0 and d["resistance_shift"] == -10.0 and d["ceiling"] == "falling" and d["support"] == 90.0 and d["floor"] == "flat" and d["basis_trend"] == "flat")
r = ov("RL")
check("RL, WHOSE NEAR MONTH ROLLED: its December contract expired on 10 Dec; on 11 Dec the near month became the next contract (no change that day), and on 14 Dec the change is measured against 11 Dec's same contract: price 105/104 - 1, open interest 770/700 - 1 = +10%: a long buildup of 1 day (the roll day broke the run)",
      lambda: r["buildup"] == "long_buildup" and r["streak"] == 1 and close(r["oi_chg_pct"], 10.0, 1e-9) and close(r["fut_close"], 105.0))
OV11, NOTES11 = E.build_overview(CH, FU, asof="2026-12-11")
check("ON THE ROLL DAY ITSELF (asof 11 Dec) RL has no buildup (its open-interest change is empty because the contract changed) and the notes say so; a past day can be asked for and gives that day's figures (UP on 11 Dec: price 104/103 - 1, the support still 90, a long-buildup run of 4 days - later days are never counted)",
      lambda: ov("RL", OV11)["buildup"] == "none" and nan(ov("RL", OV11)["oi_chg_pct"]) and any("no previous-day open interest" in n for n in NOTES11) and close(ov("UP", OV11)["price_chg_pct"], (104 / 103 - 1) * 100, 1e-9) and ov("UP", OV11)["support"] == 90.0 and ov("UP", OV11)["streak"] == 4 and ov("UP", OV11)["buildup"] == "long_buildup" and (OV11["date"] == T("2026-12-11")).all())
n_ = ov("NOF")
check("NOF, WITH NO FUTURE STORED: its chain figures are there (support 90, resistance 110, PCR 1.2222, IV 20%) and its buildup, streak, price change and basis are empty - the notes count it - nothing is invented",
      lambda: n_["support"] == 90.0 and n_["resistance"] == 110.0 and close(n_["atm_iv"], 0.20, 1e-7) and n_["buildup"] == "none" and n_["streak"] == 0 and nan(n_["fut_close"]) and nan(n_["price_chg_pct"]) and nan(n_["basis_pct"]) and n_["basis_trend"] == "unknown" and any("1 symbol(s) have no future stored for 14 Dec 2026" in x for x in NOTES))
check("THE NOTES also say the IV rank is empty and why ('it needs 20 days of saved chains and there are 6')", lambda: any("The IV rank is empty: it needs 20 days of saved chains and there are 6." in x for x in NOTES))
def iv_world(n_days, last_iv=None):
    ds = pd.bdate_range("2026-11-02", periods=n_days)
    rows = []
    for i, d in enumerate(ds):
        rows += day_chain("IVR", d, 100.0, 90, 110, iv=(last_iv if (last_iv is not None and i == n_days - 1) else 0.10 + 0.01 * i), expiry=T("2027-01-28"))
    return pd.DataFrame(rows)
o20, o21 = E.build_overview(iv_world(20), FU.iloc[0:0])[0], E.build_overview(iv_world(21), FU.iloc[0:0])[0]
E1, E2 = T("2026-12-10"), EXP
rows_x = []
for i, d_ in enumerate(DAYS):
    if i <= 3: rows_x += day_chain("EXR", d_, 100.0, 110, 110, expiry=E1) + day_chain("EXR", d_, 100.0, 100, 110, expiry=E2)
    else: rows_x += day_chain("EXR", d_, 100.0, 90, 110, expiry=E2)
ovx = safely(lambda: E.build_overview(pd.DataFrame(rows_x), FU.iloc[0:0])[0], pd.DataFrame(columns=E.OVERVIEW_COLUMNS))
check("THE FLOOR USES ONE EXPIRY ONLY: a symbol whose nearest expiry rolled from 10 Dec (support 110 on the first four days) to 29 Dec (support 90 on 11 and 14 Dec) has only TWO days of the current expiry, so its floor is 'unknown' - a mixed list [110, 110, 90, 90] would read 'falling' and mislead; its support shift is 0 (90 against 90 the day before, the same expiry)",
      lambda: len(ovx) == 1 and ovx.iloc[0]["floor"] == "unknown" and ovx.iloc[0]["support"] == 90.0 and ovx.iloc[0]["support_shift"] == 0.0 and ovx.iloc[0]["expiry"] == EXP)
check("THE IV RANK APPEARS WHEN THE HISTORY REACHES 20 DAYS: with 20 chain days only 19 earlier days exist - empty; with 21 days 20 earlier days exist - a value (today's 0.30 is the highest ever: rank 100, percentile 100, 20 days)",
      lambda: nan(ov("IVR", o20)["iv_rank"]) and ov("IVR", o20)["iv_days"] == 19 and close(ov("IVR", o21)["iv_rank"], 100.0, 1e-4) and close(ov("IVR", o21)["iv_percentile"], 100.0, 1e-4) and ov("IVR", o21)["iv_days"] == 20)
omid = E.build_overview(iv_world(21, last_iv=0.205), FU.iloc[0:0])[0]
check("A MIDDLE RANK, by hand: 20 saved days at 0.10, 0.11, ... 0.29 and today's 0.205: rank (0.205 - 0.10) / 0.19 = 55.26%; percentile 11 of 20 = 55%", lambda: close(ov("IVR", omid)["iv_rank"], 100 * 0.105 / 0.19, 1e-3) and close(ov("IVR", omid)["iv_percentile"], 55.0, 1e-9))
o_hist = E.build_overview(CH, FU, history_days=2)[0]
check("HISTORY_DAYS LIMITS THE LOOK-BACK: with only the last 2 days the floor needs 3 values and is unknown, while today's figures are unchanged", lambda: ov("UP", o_hist)["floor"] == "unknown" and ov("UP", o_hist)["support"] == 100.0 and ov("UP", o_hist)["iv_days"] == 1)
check("NOTHING TO WORK FROM is said plainly, never an error: no chains; an 'asof' day that has no chain; chains with a future but no futures table at all (buildups empty)", lambda: (lambda r_: len(r_[0]) == 0 and "no option chains" in r_[1][0])(E.build_overview(CH.iloc[0:0], FU)) and (lambda r_: len(r_[0]) == 0 and "No option chain is stored for 20 Dec 2026" in r_[1][0])(E.build_overview(CH, FU, asof="2026-12-20"))
      and (lambda r_: len(r_[0]) == 4 and (r_[0]["buildup"] == "none").all())(E.build_overview(CH, FU.iloc[0:0])))
check("A SYMBOL WHOSE EXPIRIES HAVE ALL PASSED has no row (nothing to measure), and the others are unaffected", lambda: (lambda r_: list(r_[0]["symbol"]) == ["UP"])(E.build_overview(pd.concat([CH[CH.symbol == "UP"], CH[CH.symbol == "DN"].assign(expiry=T("2026-12-01"))]), FU)))
hist = safely(lambda: E.symbol_history(CH, FU, "UP"), pd.DataFrame())
check("A SYMBOL'S HISTORY lists its 6 days in order with the walls, the buildup and the future's close: the support 90, 90, 90, 90, 90, 100; the buildup none, then long_buildup 5 times; the last future close 105; an unknown symbol gives an empty table", lambda: len(hist) == 6 and list(hist["support"]) == [90.0] * 5 + [100.0] and list(hist["buildup"]) == ["none"] + ["long_buildup"] * 5 and hist.iloc[-1]["fut_close"] == 105.0 and len(E.symbol_history(CH, FU, "ZZZ")) == 0)

# ================================================================ 7. the swing verdict
UPROW = dict(buildup="long_buildup", streak=5, floor="rising", ceiling="flat", support=100.0, resistance=110.0, atm_iv=0.20)
def v(idea, row=UPROW, **kw): return safely(lambda: E.swing_verdict(idea, row, **kw), {"verdict": "(crashed)", "score": None, "factors": []})
LONG = dict(direction=1, entry=100.0, stop=95.0, t1=108.0, t2=115.0)
pts = lambda res: {n: p for n, p, _ in res["factors"]}
r_a = v(LONG)
check("A LONG IN THE LONG-BUILDUP SYMBOL, by hand: buildup +1; the support strike is rising +1; the resistance wall at 110 is beyond target 1 (108): the path is clear +1; target 1 is 8 away and one standard move over 5 days is 100 x 0.20 x sqrt(5 / 365) = 2.34, so 3.4 times it: a stretch -1; total +2: 'supports' (exactly the threshold)",
      lambda: pts(r_a) == {"buildup": 1, "floor": 1, "wall": 1, "expected move": -1} and r_a["score"] == 2 and r_a["verdict"] == "supports" and "3.4 times it" in dict((n, tx) for n, _, tx in r_a["factors"])["expected move"] and "one standard move over 5 days is 2" in dict((n, tx) for n, _, tx in r_a["factors"])["expected move"])
check("TARGET 2 IS MENTIONED when it lies beyond a clear wall (target 1 108 and 2 at 115, the wall at 110: 'Target 2 115 lies beyond that wall'), and not when it does not (target 2 at 109)", lambda: "Target 2 115 lies beyond that wall" in dict((n, t) for n, _, t in r_a["factors"])["wall"] and "Target 2" not in dict((n, t) for n, _, t in v(dict(LONG, t2=109.0))["factors"])["wall"])
check("THE EXPECTED-MOVE FACTOR AT ITS EDGES: target 1 within one standard move (102: 0.85 times it) +1; exactly at the limit of 2 times the move is 0 and beyond it -1; (the move is 2.3408: targets 102.3408 -> 1.0 times and 104.6816 -> 2.0 times)",
      lambda: pts(v(dict(LONG, t1=102.0)))["expected move"] == 1 and pts(v(dict(LONG, t1=100 + 2.3408 * 0.999)))["expected move"] == 1 and pts(v(dict(LONG, t1=100 + 2.3408 * 1.001)))["expected move"] == 0 and pts(v(dict(LONG, t1=100 + 2.3408 * 1.999)))["expected move"] == 0 and pts(v(dict(LONG, t1=100 + 2.3408 * 2.001)))["expected move"] == -1)
check("THE HOLDING PERIOD CHANGES THE MOVE: over 20 days one standard move is 4.68 so target 1 at 108 is 1.7 times it: 0 instead of -1 (and the verdict becomes 'supports' with a total of 3)", lambda: pts(v(LONG, hold_days=20))["expected move"] == 0 and v(LONG, hold_days=20)["score"] == 3)
check("A WALL BETWEEN THE ENTRY AND TARGET 1 counts against: resistance at 105 between 100 and 108 is -1 and says so with the three prices; a wall AT target 1 (108) is 'beyond' (+1); a wall at or below the entry (98, 100) means price is already past it: 0",
      lambda: pts(v(LONG, dict(UPROW, resistance=105.0)))["wall"] == -1 and "stands between the entry 100 and target 1 108" in dict((n, t) for n, _, t in v(LONG, dict(UPROW, resistance=105.0))["factors"])["wall"] and pts(v(LONG, dict(UPROW, resistance=108.0)))["wall"] == 1 and pts(v(LONG, dict(UPROW, resistance=98.0)))["wall"] == 0 and pts(v(LONG, dict(UPROW, resistance=100.0)))["wall"] == 0)
check("A SHORT MIRRORS IT: in the short-buildup symbol (buildup short, ceiling falling, support wall 90, IV 20%) a short from 100 with stop 105 and target 1 at 92 scores buildup +1, ceiling +1, the support wall at 90 beyond target 1 +1, an 8-point target 3.4 moves away -1: total 2, 'supports'; with the support at 95 (between 92 and 100) the wall is -1 and the total 0: 'neutral'",
      lambda: (lambda row, idea: pts(v(idea, row)) == {"buildup": 1, "ceiling": 1, "wall": 1, "expected move": -1} and v(idea, row)["verdict"] == "supports" and pts(v(idea, dict(row, support=95.0)))["wall"] == -1 and v(idea, dict(row, support=95.0))["verdict"] == "neutral")(dict(buildup="short_buildup", streak=5, floor="flat", ceiling="falling", support=90.0, resistance=110.0, atm_iv=0.20), dict(direction=-1, entry=100.0, stop=105.0, t1=92.0)))
check("THE OTHER BUILDUPS: short covering and long unwinding are on the side they imply (short covering supports a long, long unwinding a short); the opposite types count against; 'none' is 0",
      lambda: pts(v(LONG, dict(UPROW, buildup="short_covering")))["buildup"] == 1 and pts(v(LONG, dict(UPROW, buildup="short_buildup")))["buildup"] == -1 and pts(v(LONG, dict(UPROW, buildup="long_unwinding")))["buildup"] == -1 and pts(v(LONG, dict(UPROW, buildup="none")))["buildup"] == 0
      and pts(v(dict(direction=-1, entry=100.0, stop=105.0, t1=92.0), dict(UPROW, buildup="long_unwinding")))["buildup"] == 1 and pts(v(dict(direction=-1, entry=100.0, stop=105.0, t1=92.0), dict(UPROW, buildup="long_buildup")))["buildup"] == -1)
check("A RUN OF 3 OR MORE DAYS is said in the words ('A run of 3 or more.') for a supporting buildup and not for a run of 2", lambda: "A run of 3 or more." in dict((n, t) for n, _, t in v(LONG)["factors"])["buildup"] and "A run of 3" not in dict((n, t) for n, _, t in v(LONG, dict(UPROW, streak=2))["factors"])["buildup"])
check("THE FLOOR (a long) AND THE CEILING (a short): a rising floor +1, falling -1, flat, mixed and unknown 0; for a short a falling ceiling +1 and a rising one -1", lambda: [pts(v(LONG, dict(UPROW, floor=s)))["floor"] for s in ("rising", "falling", "flat", "mixed", "unknown")] == [1, -1, 0, 0, 0]
      and [pts(v(dict(direction=-1, entry=100.0, stop=105.0, t1=92.0), dict(UPROW, ceiling=s)))["ceiling"] for s in ("falling", "rising", "flat")] == [1, -1, 0])
check("THE THRESHOLDS: a total of +2 is 'supports', +1 'neutral', 0 'neutral', -1 'neutral', -2 'against' (and -4 'against'); built from rows that give exactly those totals",
      lambda: [v(LONG, dict(UPROW, floor=f, buildup=b))["score"] for f, b in (("rising", "long_buildup"), ("flat", "long_buildup"), ("flat", "none"), ("flat", "short_buildup"), ("falling", "short_buildup"))] == [2, 1, 0, -1, -2]
      and [v(LONG, dict(UPROW, floor=f, buildup=b))["verdict"] for f, b in (("rising", "long_buildup"), ("flat", "long_buildup"), ("flat", "none"), ("flat", "short_buildup"), ("falling", "short_buildup"))] == ["supports", "neutral", "neutral", "neutral", "against"]
      and v(LONG, dict(UPROW, buildup="short_buildup", floor="falling", resistance=104.0))["verdict"] == "against" and v(LONG, dict(UPROW, buildup="short_buildup", floor="falling", resistance=104.0))["score"] == -4)
r_miss = v(LONG, dict(UPROW, resistance=float("nan"), atm_iv=float("nan")))
check("MISSING FIGURES SCORE 0 AND SAY WHY: with no resistance wall and no implied volatility both factors are 0 and their texts say what was missing; the verdict still comes from the rest (buildup +1, floor +1: total 2, supports); an empty streak (NaN) does not stop it either",
      lambda: pts(r_miss) == {"buildup": 1, "floor": 1, "wall": 0, "expected move": 0} and r_miss["verdict"] == "supports" and "No resistance wall is known" in dict((n, tx) for n, _, tx in r_miss["factors"])["wall"] and "No implied volatility is known" in dict((n, tx) for n, _, tx in r_miss["factors"])["expected move"]
      and v(LONG, dict(UPROW, streak=float("nan")))["verdict"] == "supports" and v(LONG, dict(UPROW, streak=float("nan")))["score"] == 2)
check("INVALID IDEAS ARE NOT SCORED: a long whose stop is above the entry, a long whose target is below the entry, a short whose stop is below, an equal stop, a missing price (NaN), no direction, direction 0",
      lambda: all(v(i)["verdict"] == "invalid" for i in (dict(LONG, stop=105.0), dict(LONG, t1=95.0), dict(direction=-1, entry=100.0, stop=95.0, t1=92.0), dict(LONG, stop=100.0), dict(LONG, entry=float("nan")), dict(LONG, direction=None), dict(LONG, direction=0), dict(entry=100.0, stop=95.0, t1=108.0))) and "other side of the entry" in v(dict(LONG, stop=105.0))["factors"][0][2])
check("NO DATA FOR THE SYMBOL is 'no_data' (None row or an empty row), not a guess; a pandas row works like a dict", lambda: v(LONG, None)["verdict"] == "no_data" and v(LONG, pd.Series(dtype=object))["verdict"] == "no_data" and v(LONG, pd.Series(UPROW))["verdict"] == "supports" and v(LONG, pd.Series(UPROW))["score"] == 2)
check("THE VERDICT READS A REAL OVERVIEW ROW: a long on UP (entry 104, stop 100, target 1 at 108.5) scores buildup +1, rising floor +1, the wall at 110 beyond the target +1, and the 4.5-point target is 4.5 / (104 x 0.20 x sqrt(5 / 365) = 2.43) = 1.85 standard moves: 0 - total 3, 'supports'",
      lambda: (lambda r_: pts(r_) == {"buildup": 1, "floor": 1, "wall": 1, "expected move": 0} and r_["score"] == 3 and r_["verdict"] == "supports")(v(dict(direction=1, entry=104.0, stop=100.0, t1=108.5), u)))

# ================================================================ 8. the record of the verdicts
CK = pd.DataFrame({"swing_verdict": ["supports"] * 4 + ["neutral"] * 3 + ["against"] * 2 + ["no_data"], "label": [1, 1, 0, np.nan, 1, 0, 0, 0, 0, np.nan], "r_multiple": [2.0, 2.0, -1.0, np.nan, 2.0, -1.0, -1.0, -1.0, -1.0, np.nan]})
vr = safely(lambda: E.verdict_report(CK, min_n=3), pd.DataFrame()).set_index("verdict")
check("THE RECORD, by hand: 'supports' has 4 signals of which 3 have an outcome (2 targets, 1 stop): hit rate 2/3, mean R (2 + 2 - 1) / 3 = 1.0 minus the 0.05 cost = 0.95; 'neutral' 3 of 3: hit 1/3, mean R (2 - 1 - 1) / 3 = 0, after cost -0.05; 'against' 2 of 2: hit 0, mean R -1, after cost -1.05; 'no_data' has 1 signal and no outcome",
      lambda: list(vr.index) == ["supports", "neutral", "against", "no_data", "all"] and vr.loc["supports", "signals"] == 4 and vr.loc["supports", "with_outcome"] == 3 and close(vr.loc["supports", "hit_rate"], 2 / 3) and close(vr.loc["supports", "mean_r_after_cost"], 0.95) and close(vr.loc["neutral", "hit_rate"], 1 / 3) and close(vr.loc["neutral", "mean_r_after_cost"], -0.05)
      and vr.loc["against", "hit_rate"] == 0.0 and close(vr.loc["against", "mean_r_after_cost"], -1.05) and vr.loc["no_data", "signals"] == 1 and vr.loc["no_data", "with_outcome"] == 0 and math.isnan(vr.loc["no_data", "hit_rate"]))
check("ALL SIGNALS TOGETHER: 10 signals, 8 with an outcome, 3 targets: hit rate 3/8; and 'enough' is true only where there are at least min_n outcomes (min_n 3: supports, neutral yes; against no; all yes); with the default of 30 nothing here is enough - the figures are noise and are labelled so",
      lambda: vr.loc["all", "signals"] == 10 and vr.loc["all", "with_outcome"] == 8 and close(vr.loc["all", "hit_rate"], 3 / 8) and list(vr["enough"]) == [True, True, False, False, True] and not E.verdict_report(CK)["enough"].any())
check("AN EMPTY RECORD is four empty rows and 'all', with no error", lambda: (lambda r_: len(r_) == 5 and (r_["signals"] == 0).all() and r_["hit_rate"].isna().all() and not r_["enough"].any())(E.verdict_report(CK.iloc[0:0])))
src = (ROOT / "core" / "fno_metrics.py").read_text(encoding="utf-8")
check("THE ENGINE ONLY COMPUTES: no order call, no Breeze library, no network library, no database, no file access", lambda: all(w not in src for w in ("place_order", "breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "duckdb", "sqlite", "open(", "write_text", "to_parquet", "read_parquet", "to_csv", "pickle")))
print(f"\nAll {passed} checks passed.")
