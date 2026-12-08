"""Offline test of core/adjust.py. No network, no secrets; uses an in-memory database and
synthetic prices, so your real data is never touched. The wordings of the NSE purposes,
and the levels around some events, are taken from the real NSE file and your price data."""
import math
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
import numpy as np
import pandas as pd
from core import adjust as A

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

# ================================================================ parsing real NSE wordings
cases = [
    ("Bonus 1:1", ("factor", 2.0)), ("Bonus 1:2", ("factor", 1.5)), ("Bonus 2:1", ("factor", 3.0)),
    ("Bonus 3:1", ("factor", 4.0)), ("Bonus 1:3", ("factor", 4 / 3)), ("Bonus 1:4", ("factor", 1.25)),
    ("Bonus 4:1", ("factor", 5.0)), ("Bonus 1:10", ("factor", 1.1)), ("Bonus 13:10", ("factor", 2.3)),
    ("Bonus- 1:2", ("factor", 1.5)), ("Bonus 10:1", ("factor", 11.0)),
    ("Face Value Split (Sub-Division) - From Rs 2/- Per Share To Re 1/- Per Share", ("factor", 2.0)),
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", ("factor", 5.0)),
    ("Face Value Split (Sub-Division) - From RsN/- Per Share To Rs N/- Per Share".replace("N", "10", 1).replace("N", "5", 1), ("factor", 2.0)),
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", ("factor", 10.0)),
    ("Consolidation Of Equity Shares From Re 1 Per Share To Rs 10 Per Share", ("factor", 0.1)),
    ("Demerger", ("demerger", None)), ("Capital Reduction", ("capital_reduction", None)),
    ("Capital Reduction Pursuant To Nclt Order", ("capital_reduction", None)),
    ("Scheme Of Arrangement - Bonus Ncrps 4:1", ("ignore", None)), ("Bonus Ncrps 1:116", ("ignore", None)),
    ("Interim Dividend - Rs 7.10 Per Share", (None, None)), ("Annual General Meeting", (None, None)),
    ("Rights 1:5 at Premium Rs 100", (None, None)), ("Buyback", (None, None)), ("", (None, None)),
    ("Bonus 1:0", ("unparsed", None)), ("Bonus issue of shares", ("unparsed", None)),
    ("Face Value Split (Sub-Division)", ("unparsed", None)),
    ("Face Value Split (Sub-Division) - From Rs 5/- Per Share To Rs 5/- Per Share", ("unparsed", None)),
]
for text, (kind, fac) in cases:
    k, f = A.parse_purpose(text)
    ok = k == kind and ((f is None and fac is None) or (f is not None and fac is not None and math.isclose(f, fac, rel_tol=1e-9)))
    check(f"parse: {text[:62]!r} -> {kind}, {fac if fac is None else round(fac, 3)}", ok)

# ================================================================ NSE file reader
HEAD = '"SYMBOL","COMPANY NAME","SERIES","PURPOSE","FACE VALUE","EX-DATE","RECORD DATE","BOOK CLOSURE START DATE","BOOK CLOSURE END DATE"\n'
def nse_row(sym, purpose, ex):
    return f'"{sym}","{sym} Ltd","EQ","{purpose}","10","{ex}","{ex}","-","-"\n'
BONUS = "Bonus 1:1"
SPLIT2 = "Face Value Split (Sub-Division) - From Rs 2/- Per Share To Re 1/- Per Share"
nse_text = HEAD + "".join([
    nse_row("NESTLEIND", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", "05-Jan-2024"),
    nse_row("BAJFINANCE", SPLIT2, "16-Jun-2025"), nse_row("BAJFINANCE", "Bonus 4:1", "16-Jun-2025"),
    nse_row("TATASTEEL", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", "28-Jul-2022"),
    nse_row("VBL", "Bonus 1:2", "06-Jun-2022"), nse_row("VEDL", "Demerger", "30-Apr-2026"),
    nse_row("IPOSTOCK", BONUS, "10-Mar-2024"), nse_row("DIVCO", "Interim Dividend - Rs 5 Per Share", "10-Mar-2024"),
    nse_row("NCRPSCO", "Scheme Of Arrangement - Bonus Ncrps 4:1", "10-Mar-2024"),
    nse_row("ODD", "Bonus issue of shares", "10-Mar-2024"),
    nse_row("EARLY", "Bonus 1:1", "05-Dec-2021"), nse_row("LATE", "Bonus 1:1", "01-Dec-2027"),
    nse_row("GHOST", "Bonus 1:1", "10-Mar-2024"),
])
with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp) / "nse.csv"; p.write_text("\ufeff" + nse_text, encoding="utf-8")
    ev, rep = A.load_nse_events(p)
    by = {(r.nse_symbol, str(r.ex_date.date()), r.kind): r for r in ev.itertuples()}
    check("reader copes with the BOM and quoted headers", rep["rows"] == 13)
    check("same-day split and bonus are multiplied (2 x 5 = 10)", math.isclose(by[("BAJFINANCE", "2025-06-16", "factor")].factor, 10.0))
    check("both wordings are kept in the purpose text", "Bonus 4:1" in by[("BAJFINANCE", "2025-06-16", "factor")].purpose
          and "From Rs 2/-" in by[("BAJFINANCE", "2025-06-16", "factor")].purpose)
    check("demerger kept without a factor", ("VEDL", "2026-04-30", "demerger") in by and pd.isna(by[("VEDL", "2026-04-30", "demerger")].factor))
    check("dividends and NCRPS schemes are not events", not any(k[0] in ("DIVCO", "NCRPSCO") for k in by))
    check("text that looks like a bonus but cannot be read is reported, not guessed",
          not any(k[0] == "ODD" for k in by) and rep["unparsed"] and rep["unparsed"][0][0] == "ODD")
    check("report counts", rep["factor_events"] == 8 and rep["demergers"] == 1 and rep["ignored_ncrps_or_scheme"] == 1)
    bad = Path(tmp) / "bad.csv"; bad.write_text(HEAD + "".join(nse_row(f"S{i}", BONUS, "soon") for i in range(10)), encoding="utf-8")
    try:
        A.load_nse_events(bad); check("unreadable ex-dates stop the run", False)
    except A.AdjustError as e:
        check("unreadable ex-dates stop the run and show samples", "soon" in str(e))
    nocol = Path(tmp) / "nocol.csv"; nocol.write_text('"A","B"\n"1","2"\n', encoding="utf-8")
    try:
        A.load_nse_events(nocol); check("missing columns stop the run", False)
    except A.AdjustError as e:
        check("missing columns stop the run and show headers", "Headers found" in str(e))
    try:
        A.load_nse_events(Path(tmp) / "none.csv"); check("missing file reported", False)
    except A.AdjustError:
        check("missing file reported", True)

# ================================================================ judging
J = A.judge
check("full drop of a 10:1 split -> unadjusted", J(10, [27150] * 3, [2665.5] * 3)[0] == "unadjusted")
check("no drop for a 10:1 split -> already_adjusted", J(10, [130.0] * 3, [130.6] * 3)[0] == "already_adjusted")
check("a 1:2 bonus drop (1.48 for 1.5) -> unadjusted", J(1.5, [1101.9] * 3, [744.0] * 3)[0] == "unadjusted")
check("a 1:4 bonus with no drop -> already_adjusted", J(1.25, [100.0] * 3, [100.5] * 3)[0] == "already_adjusted")
check("1:4 bonus and a 10% fall (t is about 0.5, genuinely ambiguous) -> check, not guessed", J(1.25, [100.0] * 3, [90.0] * 3)[0] == "check")
check("1:4 bonus and a 6% fall is still read as already adjusted (t = 0.28)", J(1.25, [100.0] * 3, [94.0] * 3)[0] == "already_adjusted")
check("price rose through a split -> check", J(2, [100.0] * 3, [150.0] * 3)[0] == "check")
check("drop larger than the factor -> check", J(2, [100.0] * 3, [20.0] * 3)[0] == "check")
check("a consolidation (factor 0.1, price x10) -> unadjusted", J(0.1, [10.0] * 3, [100.0] * 3)[0] == "unadjusted")
check("COCHINSHIP-style: split 2 but the stock rose 15% that day (1.67 seen) -> still unadjusted", J(2, [1338.0] * 3, [802.8] * 3)[0] == "unadjusted")
check("ADANIPOWER-style: split 5, 4.17 seen -> unadjusted", J(5, [709.4] * 3, [170.25] * 3)[0] == "unadjusted")
check("nothing before or after -> no_price_data", J(2, [], [10.0])[0] == "no_price_data" and J(2, [10.0], [])[0] == "no_price_data")
check("a stray spike candle among the closes before does not fool the median", J(5, [100.0, 500.0, 100.0], [20.0] * 3)[0] == "unadjusted")

# ================================================================ table from synthetic prices
DATES = pd.bdate_range("2021-12-09", periods=1239)
def steady(level, n): return level * (1 + 0.004 * np.sin(np.arange(n) * 1.3))

def build(sym_levels):
    """sym_levels: {code: array of closes starting 2021-12-09}"""
    rows = []
    for code, closes in sym_levels.items():
        for d, c in zip(DATES[:len(closes)], closes):
            rows.append((code, d, c * 0.99, c * 1.01, c * 0.98, c, 1000))
    return pd.DataFrame(rows, columns=["stock_code", "ts", "open", "high", "low", "close", "volume"])

def at(date_str):  # index of a business day
    return int(np.flatnonzero(DATES == pd.Timestamp(date_str))[0])

def series_with_drop(level, factor, ex, n=1239, apply_drop=True):
    i = at(ex)
    pre = steady(level, i)
    post = steady(level / factor if apply_drop else level, n - i)
    return np.concatenate([pre, post])

closes = {
    "NESIND": series_with_drop(27150, 10, "2024-01-05"),                       # unadjusted
    "TATSTE": series_with_drop(130, 10, "2022-07-28", apply_drop=False),        # already adjusted
    "VARBEV": series_with_drop(1101.9, 1.5, "2022-06-06"),                      # 1:2 bonus, unadjusted
    "BAJFI": series_with_drop(9331, 10, "2025-06-16"),                          # split + bonus, unadjusted
    "VEDLIM": series_with_drop(773.6, 2.85, "2026-04-30"),                      # demerger
    "QUIET": steady(300, 1239),
}
candles = build(closes)
inst = pd.DataFrame({"nse_symbol": ["NESTLEIND", "TATASTEEL", "VBL", "BAJFINANCE", "VEDL", "QUIET", "NOEVENTS"],
                     "breeze_code": ["NESIND", "TATSTE", "VARBEV", "BAJFI", "VEDLIM", "QUIET", "NOEV"]})
with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp) / "nse.csv"; p.write_text(nse_text, encoding="utf-8")
    events, _ = A.load_nse_events(p)
table, dropped = A.build_table(events, candles.rename(columns={"stock_code": "code"}), inst)
st = {(r.nse_symbol, str(r.ex_date), r.kind): r for r in table.itertuples()}
check("NESTLEIND 10:1 split is unadjusted", st[("NESTLEIND", "2024-01-05", "factor")].status == "unadjusted")
check("TATASTEEL 10:1 split (no drop in the data) is already_adjusted", st[("TATASTEEL", "2022-07-28", "factor")].status == "already_adjusted")
check("VBL 1:2 bonus is unadjusted", st[("VBL", "2022-06-06", "factor")].status == "unadjusted")
check("BAJFINANCE split + bonus (factor 10) is unadjusted", st[("BAJFINANCE", "2025-06-16", "factor")].status == "unadjusted")
check("demerger is info with no factor", st[("VEDL", "2026-04-30", "demerger")].status == "info" and pd.isna(st[("VEDL", "2026-04-30", "demerger")].factor))
check("events for stocks we do not hold are dropped and counted", dropped == 4 and not any(k[0] in ("GHOST", "IPOSTOCK", "EARLY", "LATE", "ODD") for k in st))
check("observed ratio is stored", abs(st[("NESTLEIND", "2024-01-05", "factor")].observed - 10) < 0.5)
flag = [A.mismatch_flag(r) for _, r in table.iterrows()]
check("clean synthetic events do not trip the mismatch flag", not any(flag))
check("mismatch flag fires when the drop differs from the factor by more than 10%",
      A.mismatch_flag({"status": "unadjusted", "factor": 5.0, "observed": 4.17}) and not A.mismatch_flag({"status": "unadjusted", "factor": 5.0, "observed": 4.9}))

# ex-date after the last candle, and before the first candle
short = {"SHORT": steady(100, 100)}
t2, _ = A.build_table(pd.DataFrame({"nse_symbol": ["S1", "S1"], "ex_date": pd.to_datetime(["2030-01-01", "2020-01-01"]),
                                    "kind": ["factor", "factor"], "factor": [2.0, 2.0], "purpose": ["Bonus 1:1"] * 2}),
                      build(short).rename(columns={"stock_code": "code"}), pd.DataFrame({"nse_symbol": ["S1"], "breeze_code": ["SHORT"]}))
check("ex-date after the last candle is not_yet", t2.loc[0, "status"] == "not_yet")
check("ex-date before the first candle is no_price_data", t2.loc[1, "status"] == "no_price_data")
gap = build({"G": np.concatenate([steady(100, 50), steady(100, 50)])})
gap = gap[(gap["ts"] < DATES[40]) | (gap["ts"] > DATES[80])]     # candles missing around the ex-date
t3, _ = A.build_table(pd.DataFrame({"nse_symbol": ["G1"], "ex_date": [DATES[60]], "kind": ["factor"], "factor": [2.0], "purpose": ["Bonus 1:1"]}),
                      gap.rename(columns={"stock_code": "code"}), pd.DataFrame({"nse_symbol": ["G1"], "breeze_code": ["G"]}))
check("first candle more than 5 days after the ex-date is no_price_data (a gap)", t3.loc[0, "status"] == "no_price_data")

# ================================================================ storing, overrides, applying
con = duckdb.connect(":memory:")
n = A.store_table(con, table)
check("table stored", n == len(table) and len(A.read_table(con)) == len(table))
apply1 = A.events_to_apply(A.read_table(con))
check("only unadjusted factor events are applied by default",
      set(apply1["nse_symbol"]) == {"NESTLEIND", "VBL", "BAJFINANCE"})
con.execute("UPDATE corporate_actions SET override = 'skip' WHERE nse_symbol = 'VBL'")
con.execute("UPDATE corporate_actions SET override = 'apply' WHERE nse_symbol = 'TATASTEEL'")
A.store_table(con, table)                                           # a re-run must keep the overrides
rt = A.read_table(con).set_index("nse_symbol")
check("re-running keeps a person's overrides", rt.loc["VBL", "override"] == "skip" and rt.loc["TATASTEEL", "override"] == "apply")
apply2 = A.events_to_apply(A.read_table(con))
check("override skip removes an event and override apply adds one",
      set(apply2["nse_symbol"]) == {"NESTLEIND", "BAJFINANCE", "TATASTEEL"})
check("demergers are never applied even with an override",
      "VEDL" not in set(A.events_to_apply(A.read_table(con).assign(override="apply"))["nse_symbol"]))
con.execute("UPDATE corporate_actions SET override = NULL")
A.store_table(con, table)

# ================================================================ adjusting
ap = A.events_to_apply(A.read_table(con))
adj = A.adjust_candles(candles, ap)
def row(df, code, d): return df[(df.stock_code == code) & (df.ts == pd.Timestamp(d))].iloc[0]
raw_before, raw_after = row(candles, "NESIND", "2024-01-04"), row(candles, "NESIND", "2024-01-05")
a_before, a_after = row(adj, "NESIND", "2024-01-04"), row(adj, "NESIND", "2024-01-05")
check("raw data shows the 10x fall", raw_before.close / raw_after.close > 9)
check("adjusted data has no fall: the ratio across the ex-date is about 1", abs(a_before.close / a_after.close - 1) < 0.02)
check("prices before the ex-date are divided by exactly the factor", math.isclose(a_before.close, raw_before.close / 10, rel_tol=1e-9))
check("prices on and after the ex-date are untouched", math.isclose(a_after.close, raw_after.close) and a_after.adj_factor == 1.0)
check("open, high and low are adjusted the same way", math.isclose(a_before.high, raw_before.high / 10, rel_tol=1e-9)
      and math.isclose(a_before.low, raw_before.low / 10, rel_tol=1e-9))
check("volume before the ex-date is multiplied by the factor (more shares)", math.isclose(a_before.volume, 10000.0))
check("the first ever candle carries the full factor", row(adj, "NESIND", "2021-12-09").adj_factor == 10.0)
check("a stock with no applied events is unchanged", np.allclose(adj[adj.stock_code == "QUIET"]["close"], candles[candles.stock_code == "QUIET"]["close"])
      and (adj[adj.stock_code == "QUIET"]["adj_factor"] == 1.0).all())
check("an already_adjusted event is not applied a second time",
      np.allclose(adj[adj.stock_code == "TATSTE"]["close"], candles[candles.stock_code == "TATSTE"]["close"]))
check("a demerger is not adjusted", np.allclose(adj[adj.stock_code == "VEDLIM"]["close"], candles[candles.stock_code == "VEDLIM"]["close"]))
check("input DataFrame was not changed", candles[candles.stock_code == "NESIND"]["close"].iloc[0] > 20000)
check("row count and order are unchanged", len(adj) == len(candles) and (adj["ts"].to_numpy() == candles["ts"].to_numpy()).all())

# two events on one stock: factors multiply for dates before both
two = series_with_drop(1000.0, 2, "2023-01-02")
two = np.concatenate([two[:at("2023-01-02")], two[at("2023-01-02"):]])
i2 = at("2024-06-03")
two = np.concatenate([two[:i2], two[i2:] / 5])
cd = build({"TWO": two})
ev2 = pd.DataFrame({"breeze_code": ["TWO", "TWO"], "ex_date": pd.to_datetime(["2023-01-02", "2024-06-03"]), "factor": [2.0, 5.0]})
a2 = A.adjust_candles(cd, ev2)
check("two events: dates before both are divided by 2 x 5 = 10", row(a2, "TWO", "2022-05-02").adj_factor == 10.0)
check("two events: dates between them are divided by 5", row(a2, "TWO", "2023-06-01").adj_factor == 5.0)
check("two events: dates after both are untouched", row(a2, "TWO", "2025-01-01").adj_factor == 1.0)
check("two events: the series is continuous across both ex-dates",
      all(abs(row(a2, "TWO", b).close / row(a2, "TWO", a).close - 1) < 0.03
          for a, b in (("2022-12-30", "2023-01-02"), ("2024-05-31", "2024-06-03"))))
check("unsorted events give the same result", np.allclose(A.adjust_candles(cd, ev2.iloc[::-1])["close"], a2["close"]))
check("an event on a date with no candle still splits the series correctly (a weekend ex-date)",
      row(A.adjust_candles(cd, pd.DataFrame({"breeze_code": ["TWO"], "ex_date": [pd.Timestamp("2024-06-01")], "factor": [5.0]})), "TWO", "2024-05-31").adj_factor == 5.0)
check("no events at all returns the data unchanged", np.allclose(A.adjust_candles(cd, ev2.iloc[:0])["close"], cd["close"]))
check("a consolidation (factor 0.1) multiplies earlier prices by 10",
      math.isclose(A.adjust_candles(cd, pd.DataFrame({"breeze_code": ["TWO"], "ex_date": [pd.Timestamp("2024-06-03")], "factor": [0.1]})).iloc[0].close, cd.iloc[0].close * 10))

# ================================================================ end to end through the database
con2 = duckdb.connect(":memory:")
con2.execute("CREATE TABLE candles_cash (stock_code VARCHAR, interval VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
for r in candles[candles.stock_code.isin(["NESIND", "QUIET"])].itertuples():
    con2.execute("INSERT INTO candles_cash VALUES (?,?,?,?,?,?,?,?)", [r.stock_code, "1day", r.ts.strftime("%Y-%m-%d %H:%M:%S"), r.open, r.high, r.low, r.close, r.volume])
try:
    A.load_adjusted_daily(con2); check("reading before matching gives a clear error", False)
except A.AdjustError as e:
    check("reading before matching gives a clear error", "match_corporate_actions" in str(e))
A.store_table(con2, table)
out = A.load_adjusted_daily(con2)
out["ts"] = pd.to_datetime(out["ts"])
check("load_adjusted_daily returns adjusted prices straight from the database",
      abs(row(out, "NESIND", "2024-01-04").close / row(out, "NESIND", "2024-01-05").close - 1) < 0.02)
check("load_adjusted_daily can be limited to some codes", set(A.load_adjusted_daily(con2, ["QUIET"])["stock_code"]) == {"QUIET"})

print(f"\nAll {passed} checks passed.")
