"""Offline test of core/market_eod.py and scripts/market_eod.py (India VIX and the market_eod table). No network, no Breeze, no secrets: the Breeze client is a FAKE that records what it is asked and can return rows,
nothing, rows with strange columns, or raise; the database is a small synthetic one (the real duckdb package when installed, otherwise a SQLite stand-in: the first line says which)."""
import hashlib
import math
import os
import shutil
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import duckdb
    ENGINE = "duckdb" if getattr(duckdb, "__version__", "") != "shim" else "sqlite stand-in"
except ImportError:
    raise SystemExit("STOP: neither the duckdb package nor a stand-in is available. Run:  pip install duckdb")
print(f"Database engine used by this test: {ENGINE}" + ("" if ENGINE == "duckdb" else "  (the DuckDB dialect itself is NOT checked)"))
if ENGINE != "duckdb":
    import sqlite3
    sqlite3.register_adapter(date, lambda d_: d_.isoformat())
    sqlite3.register_adapter(datetime, lambda d_: d_.isoformat(" "))
from core import market_eod as M
import market_eod as S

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
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001 - a broken tool must FAIL a named check, not crash the test
        return default
TMP = Path(tempfile.mkdtemp(prefix="bzw_s33m_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def T(s): return pd.Timestamp(s)

# ================================================================ 1. reading Breeze's rows
RAW = pd.DataFrame({"datetime": ["2026-12-08 07:00:00", "2026-12-09 07:00:00", "2026-12-10 07:00:00", "2026-12-10 07:00:00", "garbage", "2026-12-11 07:00:00", "2026-12-14 07:00:00"],
                    "open": [1] * 7, "close": ["13.5", "1,425", "14.0", "14.1", "9", "0", "n/a"], "volume": [0] * 7})
vx = safely(lambda: M.parse_vix_rows(RAW), pd.DataFrame(columns=["date", "close"]))
check("BREEZE'S VIX ROWS BECOME A CLEAN TABLE: dates from the 'datetime' text, closes as numbers; a row whose close is a misread (the text '1,425' becomes 1425, far above any India VIX), a close of 0, text, and an unreadable date are all dropped; a day that appears twice keeps its LAST row (14.1)",
      lambda: list(vx.columns) == ["date", "close"] and list(vx["date"].dt.strftime("%m-%d")) == ["12-08", "12-10"] and vx.iloc[0]["close"] == 13.5 and vx.iloc[1]["close"] == 14.1)
check("THE COLUMN NAMES ARE MATCHED WITHOUT REGARD TO CASE: 'Date' and 'LTP' work", lambda: len(M.parse_vix_rows(pd.DataFrame({"Date": ["2026-12-08"], "LTP": [13.0]}))) == 1 and len(M.parse_vix_rows(pd.DataFrame({"TIMESTAMP": ["2026-12-08"], "Last": [13.0]}))) == 1)
def err_of(fn):
    try:
        fn()
    except M.MarketError as e:
        return str(e)
check("A TABLE WITH NO RECOGNISED COLUMNS raises MarketError that names the columns found", lambda: "no date or close column" in (err_of(lambda: M.parse_vix_rows(pd.DataFrame({"foo": [1], "bar": [2]}))) or "") and "foo, bar" in (err_of(lambda: M.parse_vix_rows(pd.DataFrame({"foo": [1], "bar": [2]}))) or ""))
old = pd.DataFrame({"date": pd.to_datetime(["2026-12-07", "2026-12-08"]), "close": [12.0, 13.0]})
new = pd.DataFrame({"date": pd.to_datetime(["2026-12-08", "2026-12-09"]), "close": [13.5, 14.0]})
mg = safely(lambda: M.merge_vix(old, new), pd.DataFrame())
check("MERGING KEEPS HISTORY AND TAKES THE NEWEST WORD: 7 Dec kept (12.0), 8 Dec replaced by the new 13.5, 9 Dec added; sorted; with no saved history the new rows alone", lambda: list(mg["close"]) == [12.0, 13.5, 14.0] and list(mg["date"].dt.strftime("%m-%d")) == ["12-07", "12-08", "12-09"] and len(M.merge_vix(None, new)) == 2 and len(M.merge_vix(old.iloc[0:0], new)) == 2)
D1 = folder("vixfile"); (D1 / "market").mkdir()
def vix_reads():
    empty_ok = safely(lambda: len(M.read_vix(D1)) == 0 and M.latest_vix(D1) is None, False)
    (D1 / M.VIX_FILE).write_bytes(b"not parquet")
    damaged_ok = safely(lambda: len(M.read_vix(D1)) == 0, False)
    mg.to_parquet(D1 / M.VIX_FILE, index=False)
    return empty_ok, damaged_ok
vr_ = vix_reads()
check("THE SAVED VIX IS READ SAFELY: a missing file and a damaged file each give an empty table; once saved, the newest value on or before a day: as of 9 Dec the 14.0 of 9 Dec, as of 8 Dec 13.5, before the first day None",
      lambda: vr_ == (True, True) and M.latest_vix(D1)[0] == 14.0 and M.latest_vix(D1, "2026-12-08")[0] == 13.5 and M.latest_vix(D1, "2026-12-09 15:00")[0] == 14.0 and M.latest_vix(D1, "2026-12-01") is None and M.latest_vix(D1)[1] == T("2026-12-09"))

# ================================================================ 2. the table
N = 30
days = pd.bdate_range("2026-10-01", periods=N)
def candles_world():
    rows = []
    for i, d in enumerate(days):
        rows.append(("NIFTY", d, 100.0 + i)); rows.append(("AAA", d, 50.0 + 2 * i)); rows.append(("BBB", d, 200.0 - i))
    return pd.DataFrame(rows, columns=["symbol", "date", "close"])
CW = candles_world()
vix_days = [d for i, d in enumerate(days) if i != 10]
VX = pd.DataFrame({"date": vix_days, "close": [10.0 + i for i in range(N) if i != 10]})
tab = safely(lambda: M.build_market_eod(CW, VX), pd.DataFrame(columns=M.COLUMNS))
def at(i): return tab.iloc[i]
check("THE TABLE HAS ONE ROW PER NIFTY DAY in the documented columns, in date order; the NIFTY close is the day's close", lambda: list(tab.columns) == M.COLUMNS and len(tab) == N and tab["date"].is_monotonic_increasing and at(7)["nifty_close"] == 107.0)
check("THE RETURNS, by hand, for a straight line from 100 (+1 a day): day 7 closes 107: the 1-day return is 1 / 106 = 0.9434%, the 5-day return is 5 / 102 = 4.9020%; the first day has no 1-day return and the first 5 days no 5-day return",
      lambda: close(at(7)["nifty_ret_1"], 100 / 106, 1e-9) and close(at(7)["nifty_ret_5"], 500 / 102, 1e-9) and pd.isna(at(0)["nifty_ret_1"]) and pd.isna(at(4)["nifty_ret_5"]) and not pd.isna(at(5)["nifty_ret_5"]))
check("THE EFFICIENCY RATIO of a straight line is exactly 1.0 once 20 days exist (day 25), empty before; with so little history (30 days) the regime is 'unknown' - it needs 60 days to rank the volatility - and every regime value is one of the four allowed",
      lambda: close(at(25)["er"], 1.0) and pd.isna(at(10)["er"]) and (tab["regime"] == "unknown").all() and set(tab["regime"]) <= {"trending", "range_bound", "volatile", "unknown"})
check("THE BREADTH, by hand: NIFTY and AAA rise (above their own 20-day average) and BBB falls (below it): 2 of 3 = 0.6667 on every day from the 20th (index 19); before that no average exists and the breadth is empty", lambda: close(at(25)["breadth"], 2 / 3, 1e-12) and close(at(19)["breadth"], 2 / 3, 1e-12) and pd.isna(at(18)["breadth"]) and close(at(29)["breadth"], 2 / 3, 1e-12))
check("THE VIX IS THE LATEST CLOSE ON OR BEFORE EACH DAY: day 3 has 13, day 10 (no VIX that day) carries day 9's 19.0 forward, day 11 has 21.0; and its 5-day change is by hand 25 / 20 - 1 = 25% for day 15 against day 10's carried 19: (25 - 19) / 19 = 31.58%",
      lambda: at(3)["vix"] == 13.0 and at(10)["vix"] == 19.0 and at(11)["vix"] == 21.0 and close(at(15)["vix_chg_5"], (25 / 19 - 1) * 100, 1e-9) and close(at(20)["vix_chg_5"], (30 / 25 - 1) * 100, 1e-9) and pd.isna(at(4)["vix_chg_5"]))
tab0 = M.build_market_eod(CW, None)
check("WITHOUT ANY VIX the table is still built and the VIX columns are empty (not zero); a VIX table that is empty is the same", lambda: len(tab0) == N and tab0["vix"].isna().all() and tab0["vix_chg_5"].isna().all() and M.build_market_eod(CW, VX.iloc[0:0])["vix"].isna().all())
check("A DATABASE WITHOUT NIFTY CANDLES gives an empty table with the columns (never an error); a symbol listed twice on a day keeps its last row", lambda: (lambda t: len(t) == 0 and list(t.columns) == M.COLUMNS)(M.build_market_eod(CW[CW.symbol != "NIFTY"], VX)) and len(M.build_market_eod(pd.concat([CW, CW.iloc[:3]]), VX)) == N)
check("ANOTHER INDEX can be named (index_symbol): with 'AAA' as the index the closes are AAA's (50 + 2 i)", lambda: M.build_market_eod(CW, VX, index_symbol="AAA").iloc[3]["nifty_close"] == 56.0)

# ================================================================ 3. the script: fetching the VIX
class Fake:
    def __init__(self, rows=None, raises=None): self.rows, self.raises, self.calls = rows, raises, []
    def historical(self, **kw):
        self.calls.append(kw)
        if self.raises: raise self.raises
        return self.rows
class CoreError(Exception): pass
CoreError.__module__ = "core.breeze_client"                          # looks like the project's own (safe-message) errors
NOW = datetime(2026, 12, 14, 8, 40)
GOODROWS = pd.DataFrame({"datetime": ["2026-12-10 07:00:00", "2026-12-11 07:00:00"], "close": [14.25, 14.60], "stock_code": ["INDVIX"] * 2})
def run(args, fake=None, factory=None, data=None):
    out = []
    d = data or folder("run_" + str(abs(hash((tuple(args), id(fake))))) )
    code = S.main(list(args) + ["--data", str(d)], out=out.append, client_factory=(factory or (lambda: fake)), now=NOW)
    return code, "\n".join(out), d
fk = Fake(GOODROWS)
c1, t1, d1 = run(["vix"], fk)
check("FETCHING THE VIX: exactly ONE history request, for the stock code INDVIX on NSE, product cash, daily candles, from two years back (14 Dec 2024) to now; the rows are saved to data/market/indiavix.parquet with a plain summary of the latest close; exit 0",
      lambda: c1 == 0 and len(fk.calls) == 1 and fk.calls[0]["stock_code"] == "INDVIX" and fk.calls[0]["exchange_code"] == "NSE" and fk.calls[0]["product_type"] == "cash" and fk.calls[0]["interval"] == "1day" and fk.calls[0]["to_date"] == NOW and fk.calls[0]["from_date"] == datetime(2024, 12, 14, 8, 40)
      and list(M.read_vix(d1)["close"]) == [14.25, 14.6] and "Saved 2 days of India VIX" in t1 and "Latest: 14.60 on Fri 11 Dec 2026" in t1 and "nothing saved yet" in t1)
fk2 = Fake(pd.DataFrame({"datetime": ["2026-12-11 07:00:00", "2026-12-14 07:00:00"], "close": [14.7, 15.1]}))
c2, t2, _ = run(["vix"], fk2, data=d1)
check("TOPPING UP: with data saved up to 11 Dec the request starts a week BEFORE that (4 Dec, so a corrected day is replaced), the new rows are merged (11 Dec replaced by 14.7, 14 Dec added: 3 days in all), and the summary says it was saved up to 11 Dec",
      lambda: c2 == 0 and fk2.calls[0]["from_date"] == datetime(2026, 12, 4, 0, 0) and list(M.read_vix(d1)["close"]) == [14.25, 14.7, 15.1] and "saved up to 11 Dec 2026" in t2)
fk3 = Fake(GOODROWS)
c3, t3, d3 = run(["vix", "--years", "9"], fk3)
fk3b = Fake(GOODROWS)
c3b, _, _ = run(["vix", "--years", "0"], fk3b)
check("--years is kept between 1 and 3: 9 asks for 3 years (1,095 days back: 15 Dec 2023) and 0 asks for 1 (365 days back: 14 Dec 2025)", lambda: fk3.calls[0]["from_date"] == datetime(2023, 12, 15, 8, 40) and c3 == 0 and fk3b.calls[0]["from_date"] == datetime(2025, 12, 14, 8, 40) and c3b == 0)
fk4 = Fake(GOODROWS)
c4, t4, d4 = run(["vix", "--dry-run"], fk4)
check("A DRY RUN fetches nothing and saves nothing (no request, no file) and says so", lambda: c4 == 0 and fk4.calls == [] and not (d4 / M.VIX_FILE).exists() and "Dry run: nothing was fetched and nothing was saved." in t4)
for label, fake, expect in (("NO ROWS", Fake(pd.DataFrame()), "Breeze returned no rows for INDVIX"), ("STRANGE COLUMNS", Fake(pd.DataFrame({"foo": [1]})), "no date or close column"), ("ROWS THAT CAN NOT BE READ", Fake(pd.DataFrame({"datetime": ["x"], "close": ["y"]})), "none of Breeze's rows could be read")):
    c, t, dd = run(["vix"], fake)
    check(f"{label}: STOP with the reason, exit 1, and NOTHING is saved", lambda c=c, t=t, dd=dd, expect=expect: c == 1 and t.splitlines()[-1].startswith("STOP:") and expect in t and not (dd / M.VIX_FILE).exists())
c5, t5, d5 = run(["vix"], Fake(raises=CoreError("Session key is expired or invalid. Update BZW_BREEZE_SESSION.")))
c6, t6, d6 = run(["vix"], Fake(raises=ValueError("surprise with SECRET-123")))
check("A FAILED REQUEST: the project's own error text is shown (safe by construction); any other error is named by its TYPE only (its text could hold a secret); exit 1; nothing saved", lambda: c5 == 1 and "the history could not be fetched (Session key is expired or invalid. Update BZW_BREEZE_SESSION.)" in t5 and c6 == 1 and "the history could not be fetched (ValueError)" in t6 and "SECRET-123" not in t6 and not (d5 / M.VIX_FILE).exists() and not (d6 / M.VIX_FILE).exists())
def bad_factory(): raise CoreError("Missing in secrets.toml: ['BZW_BREEZE_SESSION']")
def bad_factory2(): raise KeyError("API-SECRET-777")
c7, t7, _ = run(["vix"], factory=bad_factory); c8, t8, _ = run(["vix"], factory=bad_factory2)
check("A LOGIN THAT FAILS: the project's own message ('Missing in secrets.toml: [...]') is shown; any other error by type only (never the text, which could hold a secret); exit 1, no request", lambda: c7 == 1 and "STOP: Missing in secrets.toml: ['BZW_BREEZE_SESSION']" in t7 and c8 == 1 and t8.splitlines()[-1] == "STOP: KeyError" and "API-SECRET-777" not in t8)
d9 = folder("atomic"); real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        run(["vix"], Fake(GOODROWS), data=d9); err9 = None
    except OSError as e:
        err9 = str(e)
finally:
    os.replace = real_replace
check("A WRITE THAT FAILS AT THE LAST STEP leaves neither the file nor a .tmp (a half-written file is never mistaken for the history)", lambda: err9 == "disk full" and not (d9 / M.VIX_FILE).exists() and not list((d9 / "market").glob("*.tmp")))

# ================================================================ 4. the script: build and status
def make_db(name, with_nifty=True, rows=None):
    path = folder(name) / "t.duckdb"
    con = duckdb.connect(str(path))
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
    data = rows if rows is not None else [(r.symbol, "1day", r.date.to_pydatetime(), r.close, r.close, r.close, r.close, 1.0) for r in CW.itertuples() if with_nifty or r.symbol != "NIFTY"] + [("NIFTY", "5minute", datetime(2026, 11, 20, 9, 45), 1.0, 1.0, 1.0, 1.0, 0.0)]
    if data: con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", data)
    con.close()
    return path
DBP = make_db("db")
def run_build(db, data, extra=()):
    out = []
    code = safely(lambda: S.main(["build", "--data", str(data), "--db", str(db), *extra], out=out.append), -99)
    return code, "\n".join(out)
D2 = folder("build")
(D2 / "market").mkdir()
VX.to_parquet(D2 / M.VIX_FILE, index=False)                    # a VIX history that covers the candles' days
db_before = md5(DBP)
cb, tb = run_build(DBP, D2)
built = pd.read_parquet(D2 / M.EOD_FILE)
check("BUILD reads the daily candles from the database (the 5-minute row is never counted), works out the table with the saved VIX, saves data/market/market_eod.parquet (30 days) and prints the latest day with the NIFTY close, the regime, the breadth and the VIX; exit 0; the database is byte for byte unchanged",
      lambda: cb == 0 and len(built) == N and list(built.columns) == M.COLUMNS and "Built 30 days" in tb and "NIFTY 129.0" in tb and "regime unknown" in tb and "breadth 67%" in tb and "India VIX 39.00" in tb and md5(DBP) == db_before)
D3 = folder("build_novix")
cb2, tb2 = run_build(DBP, D3)
check("BUILD WITH NO VIX saved still works and says how to get it ('no VIX saved yet (run: python scripts/market_eod.py vix)')", lambda: cb2 == 0 and "no VIX saved yet (run: python scripts/market_eod.py vix)" in tb2)
cb3, tb3 = run_build(make_db("db_nonifty", with_nifty=False), folder("b3")); cb4, tb4 = run_build(make_db("db_empty", rows=[]), folder("b4")); cb5, tb5 = run_build(TMP / "nowhere.duckdb", folder("b5"))
check("BUILD THAT CAN NOT BUILD says why and exits 1 without writing anything: no NIFTY candles; no candles at all; no database", lambda: cb3 == 1 and "no daily candles for NIFTY" in tb3 and cb4 == 1 and "no daily candles in the database" in tb4 and cb5 == 1 and "there is no database at" in tb5 and not (TMP / "b3" / M.EOD_FILE).exists() and not (TMP / "b4" / M.EOD_FILE).exists())
out_s = []; cs = S.main(["status", "--data", str(D2)], out=out_s.append); out_e = []; ce = S.main(["status", "--data", str(folder("empty"))], out=out_e.append)
check("STATUS tells what is saved: the VIX days and range and latest close, the market table's size and newest day; and for an empty folder how to create each", lambda: cs == 0 and any("India VIX:   29 days" in l and "latest 39.00" in l for l in out_s) and any("market_eod:  30 days, newest" in l for l in out_s) and any("nothing saved (run: python scripts/market_eod.py vix)" in l for l in out_e) and any("not built yet (run: python scripts/market_eod.py build)" in l for l in out_e))
src = (ROOT / "scripts" / "market_eod.py").read_text(encoding="utf-8") + (ROOT / "core" / "market_eod.py").read_text(encoding="utf-8")
check("NO ORDER CAN BE PLACED AND NO SECRET IS READ OR PRINTED: no order call, no secrets file, no password, no printing of the exception text of an unknown error; the only request to Breeze is the single historical call; the database is only ever opened read-only (through core.fno_data)", lambda: all(w not in src for w in ("place_order", "square_off", "tomllib", "tomli", "read_text", "open(", "getpass", "input(", "duckdb.connect", "INSERT ", "UPDATE ", "DELETE ")) and src.count(".historical(") == 1)
print(f"\nAll {passed} checks passed.")
