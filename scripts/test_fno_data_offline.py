"""Offline test of core/fno_data.py (the layer that reads your option-chain, futures and candle tables WITHOUT assuming column names). No network, no Breeze, no secrets; every database is a small synthetic one in a
temporary folder (the real duckdb package when it is installed, otherwise a SQLite stand-in: the first line of output says which).

The point of the layer is that nobody has yet looked inside your real tables, so it is tested against SEVERAL shapes a table could plausibly have: the names the poller and the repair scripts use; another spelling of
every column; sides written as CE/PE, Call/Put or C/P; numbers stored as text with thousands commas; a table with no label column; a table with a required column missing; and a table that does not exist at all.
For each, the check is what comes out: clean tables when it can, and a plain report of what was found and what is missing when it can not."""
import hashlib
import os
import shutil
import sys
import tempfile
from datetime import datetime, date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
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
from core import fno_data as FD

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
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
TMP = Path(tempfile.mkdtemp(prefix="bzw_s33d_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001
        return default

def make_db(name, chain_ddl=None, chain_rows=(), fut_ddl=None, fut_rows=(), candle_rows=None, instruments=None, extra=()):
    path = folder(name) / "t.duckdb"
    con = duckdb.connect(str(path))
    if chain_ddl:
        con.execute(chain_ddl)
        if chain_rows: con.executemany(f"INSERT INTO option_chain_snapshots VALUES ({', '.join('?' * len(chain_rows[0]))})", list(chain_rows))
    if fut_ddl:
        con.execute(fut_ddl)
        if fut_rows: con.executemany(f"INSERT INTO futures_daily VALUES ({', '.join('?' * len(fut_rows[0]))})", list(fut_rows))
    if candle_rows is not None:
        con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
        if candle_rows: con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", candle_rows)
    if instruments is not None:
        con.execute("CREATE TABLE instruments (nse_symbol VARCHAR, breeze_code VARCHAR, is_index BOOLEAN, has_fno BOOLEAN)")
        if instruments: con.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?)", instruments)
    for sql in extra: con.execute(sql)
    con.close()
    return path

# ---- shape A: the names the poller and repair scripts use
DDL_A = "CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price DOUBLE, \"right\" VARCHAR, open_interest DOUBLE, ltp DOUBLE, spot_price DOUBLE, volume DOUBLE, ltp_percent_change DOUBLE)"
ROWS_A = [("2026-12-09", "eod", "NIFTY", "2026-12-15", 25800.0, "Call", 1200.0, 110.0, 25810.0, 5.0, 1.0), ("2026-12-09", "eod", "NIFTY", "2026-12-15", 25800.0, "Put", 900.0, 95.0, 25810.0, 5.0, 1.0),
          ("2026-12-10", "eod", "NIFTY", "2026-12-15", 25800.0, "call", 1300.0, 120.0, 25820.0, 5.0, 1.0), ("2026-12-10", "eod", "NIFTY", "2026-12-15", 25800.0, "put", 1000.0, 90.0, 25820.0, 5.0, 1.0),
          ("2026-12-10", "intraday_1015", "NIFTY", "2026-12-15", 25800.0, "CE", 9999.0, 1.0, 25999.0, 5.0, 1.0), ("2026-12-10", "eod", "RELIND", "2026-12-29", 1300.0, "CE", 50.0, 20.0, 1310.0, 5.0, 1.0),
          ("2026-12-10", "eod", "RELIND", "2026-12-29", 1300.0, "PE", 70.0, 18.0, 1310.0, 5.0, 1.0)]
PA = make_db("a", DDL_A, ROWS_A)
con = FD.open_ro(PA)
ch_a, rep_a = FD.load_chains(con)
con.close()
check("SHAPE A (the poller's own names): end-of-day chains only - the 'intraday_1015' row is NOT counted - 6 usable rows; Call/call/CE and Put/put/PE are all read as CE and PE; the columns are the clean ones, sorted by symbol, date, expiry, strike, side",
      lambda: len(ch_a) == 6 and list(ch_a.columns) == FD.CHAIN_COLUMNS and set(ch_a["side"]) == {"CE", "PE"} and 9999.0 not in set(ch_a["oi"]) and list(ch_a["symbol"]) == ["NIFTY"] * 4 + ["RELIND"] * 2 and ch_a.iloc[0]["date"] == pd.Timestamp("2026-12-09") and ch_a.equals(ch_a.sort_values(["symbol", "date", "expiry", "strike", "side"]).reset_index(drop=True)))
check("THE TYPES ARE CLEAN: dates and expiries are timestamps at midnight, strikes, open interest, prices and spots are floats, the spot of the first row is 25,810 and its call open interest 1,200", lambda: pd.api.types.is_datetime64_any_dtype(ch_a["date"]) and pd.api.types.is_datetime64_any_dtype(ch_a["expiry"]) and all(ch_a[c].dtype.kind == "f" for c in ("strike", "oi", "ltp", "spot"))
      and ch_a.iloc[0]["oi"] == 1200.0 and ch_a.iloc[0]["spot"] == 25810.0 and ch_a.iloc[0]["side"] == "CE" and ch_a.iloc[0]["expiry"] == pd.Timestamp("2026-12-15"))
check("THE REPORT says the table was found, lists its columns, how each fact was matched (date = snapshot_date, label = snapshot_label, symbol = stock_code, expiry = expiry_date, strike = strike_price, right = right, oi = open_interest, ltp = ltp, spot = spot_price) and that nothing required is missing",
      lambda: rep_a["found"] and rep_a["rows"] == 6 and rep_a["mapped"] == {"date": "snapshot_date", "label": "snapshot_label", "symbol": "stock_code", "expiry": "expiry_date", "strike": "strike_price", "right": "right", "oi": "open_interest", "ltp": "ltp", "spot": "spot_price"} and rep_a["missing_required"] == [] and "volume" in rep_a["columns"])
con = FD.open_ro(PA); ch_since, _ = FD.load_chains(con, "2026-12-10"); con.close()
check("THE 'SINCE' DAY keeps only chains on or after it: from 10 Dec there are 4 rows (NIFTY's two sides and RELIND's two) and none from 9 Dec", lambda: len(ch_since) == 4 and ch_since["date"].min() == pd.Timestamp("2026-12-10"))

# ---- shape B: other spellings, no label column, 'C'/'P' sides
DDL_B = "CREATE TABLE option_chain_snapshots (trade_date VARCHAR, symbol VARCHAR, expiry VARCHAR, strike DOUBLE, opt_type VARCHAR, oi DOUBLE, last_traded_price DOUBLE, underlying_price DOUBLE)"
ROWS_B = [("2026-12-10", "NIFTY", "2026-12-15", 25800.0, "C", 1300.0, 120.0, 25820.0), ("2026-12-10", "NIFTY", "2026-12-15", 25800.0, "P", 1000.0, 90.0, 25820.0), ("2026-12-10", "NIFTY", "2026-12-15", 25900.0, "X", 5.0, 1.0, 25820.0)]
con = FD.open_ro(make_db("b", DDL_B, ROWS_B)); ch_b, rep_b = FD.load_chains(con); con.close()
check("SHAPE B (every name different, no label column): matched by the alternative names (trade_date, symbol, expiry, strike, opt_type, oi, last_traded_price, underlying_price); 'C' and 'P' are read as CE and PE; a row whose side is neither (X) is dropped; with no label column every row is kept",
      lambda: len(ch_b) == 2 and list(ch_b["side"]) == ["CE", "PE"] and rep_b["mapped"] == {"date": "trade_date", "symbol": "symbol", "expiry": "expiry", "strike": "strike", "right": "opt_type", "oi": "oi", "ltp": "last_traded_price", "spot": "underlying_price"} and "label" in rep_b["missing_optional"] and ch_b.iloc[0]["ltp"] == 120.0)
check("COLUMN NAMES ARE MATCHED WITHOUT REGARD TO CASE (STRIKE_PRICE, Open_Interest, SNAPSHOT_DATE): the same tables are found", lambda: FD.map_columns(["SNAPSHOT_DATE", "STOCK_CODE", "EXPIRY_DATE", "STRIKE_PRICE", "RIGHT", "Open_Interest"], "chain")["missing_required"] == [] and FD.map_columns(["SNAPSHOT_DATE", "STOCK_CODE", "EXPIRY_DATE", "STRIKE_PRICE", "RIGHT", "Open_Interest"], "chain")["columns"]["oi"] == "Open_Interest")

# ---- shape C: a required column is missing
DDL_C = "CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price DOUBLE, \"right\" VARCHAR, ltp DOUBLE)"
con = FD.open_ro(make_db("c", DDL_C, [("2026-12-10", "eod", "NIFTY", "2026-12-15", 25800.0, "Call", 120.0)]))
ch_c, rep_c = safely(lambda: FD.load_chains(con), (pd.DataFrame({"x": [1]}), {"found": False, "missing_required": ["(crashed)"], "rows": -1}))
con.close()
check("SHAPE C (no open-interest column): NOTHING IS READ and the report says exactly what is missing ('oi') - an empty table with the clean columns, never a guess at another column and never an error", lambda: len(ch_c) == 0 and list(ch_c.columns) == FD.CHAIN_COLUMNS and rep_c["found"] and rep_c["missing_required"] == ["oi"] and rep_c["rows"] == 0)
con = FD.open_ro(make_db("d")); ch_d, rep_d = FD.load_chains(con); fu_d, rep_fd = FD.load_futures(con); ca_d, rep_cd = FD.load_candles(con); con.close()
check("SHAPE D (the tables do not exist at all): empty tables, 'found' false, and every required column reported missing; the candles report says the table is missing too", lambda: len(ch_d) == 0 and not rep_d["found"] and rep_d["missing_required"] == FD.REQUIRED["chain"] and len(fu_d) == 0 and not rep_fd["found"] and len(ca_d) == 0 and not rep_cd["found"] and rep_cd["missing_required"] == ["table"])

# ---- shape E: text numbers and odd dates
DDL_E = "CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price VARCHAR, \"right\" VARCHAR, open_interest VARCHAR, ltp VARCHAR, spot_price VARCHAR)"
ROWS_E = [("2026-12-10T00:00:00", "eod", "NIFTY ", "2026-12-15 00:00:00", "25,800.00", "Call", "1,234,500", "110.5", "25,810.25"), ("2026-12-10", "eod", "NIFTY", "2026-12-15", "25,850", "Put", "n/a", "", "25810"),
          ("not a date", "eod", "NIFTY", "2026-12-15", "25800", "Call", "1", "1", "1"), ("2026-12-10", "eod", "NIFTY", "2026-12-15", "oops", "Call", "1", "1", "1")]
con = FD.open_ro(make_db("e", DDL_E, ROWS_E)); ch_e, rep_e = FD.load_chains(con); con.close()
check("SHAPE E (everything stored as text): '25,800.00' is 25800, '1,234,500' is 1234500, '110.5' is 110.5, a timestamp-like date '2026-12-10T00:00:00' is the day 10 Dec; symbols are trimmed; 'n/a' and '' become empty numbers (the row is kept: an empty open interest is not an error); a row whose date or strike can not be read is DROPPED (2 usable rows)",
      lambda: len(ch_e) == 2 and ch_e.iloc[0]["strike"] == 25800.0 and ch_e.iloc[0]["oi"] == 1234500.0 and ch_e.iloc[0]["ltp"] == 110.5 and ch_e.iloc[0]["spot"] == 25810.25 and ch_e.iloc[0]["date"] == pd.Timestamp("2026-12-10") and ch_e.iloc[0]["symbol"] == "NIFTY"
      and ch_e.iloc[1]["strike"] == 25850.0 and pd.isna(ch_e.iloc[1]["oi"]) and pd.isna(ch_e.iloc[1]["ltp"]))

# ---- futures
DDL_F = "CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, open_interest DOUBLE)"
ROWS_F = [("NIFTY", date(2026, 12, 29), date(2026, 12, 9), 25800.0, 25900.0, 25700.0, 25850.0, 1000.0, 5000.0), ("NIFTY", date(2026, 12, 29), date(2026, 12, 10), 25850.0, 25950.0, 25750.0, 25900.0, 1100.0, 5200.0), ("NIFTY", date(2027, 1, 26), date(2026, 12, 10), 25900.0, 26000.0, 25800.0, 25950.0, 100.0, 300.0)]
con = FD.open_ro(make_db("f", fut_ddl=DDL_F, fut_rows=ROWS_F)); fu, rep_f = FD.load_futures(con); fu2, _ = FD.load_futures(con, "2026-12-10"); con.close()
check("FUTURES: 3 rows with the clean columns (date, symbol, expiry, close, oi, volume), dates as timestamps, sorted; 'since' keeps the 2 rows of 10 Dec; the report matches trade_date to date and open_interest to oi", lambda: len(fu) == 3 and list(fu.columns) == FD.FUTURES_COLUMNS and fu.iloc[0]["date"] == pd.Timestamp("2026-12-09") and fu.iloc[0]["oi"] == 5000.0 and fu.iloc[1]["close"] == 25900.0 and len(fu2) == 2
      and rep_f["mapped"]["date"] == "trade_date" and rep_f["mapped"]["oi"] == "open_interest" and rep_f["missing_required"] == [])
DDL_F2 = "CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, close DOUBLE)"
con = FD.open_ro(make_db("f2", fut_ddl=DDL_F2, fut_rows=[("NIFTY", date(2026, 12, 29), date(2026, 12, 9), 25850.0)])); fu3, rep_f2 = FD.load_futures(con); con.close()
check("A FUTURES TABLE WITH NO OPEN INTEREST still loads (the close is all that is required): oi is empty, and the report says oi is missing and what it was for (the open-interest buildup)", lambda: len(fu3) == 1 and pd.isna(fu3.iloc[0]["oi"]) and "oi" in rep_f2["missing_optional"] and any("oi, used for the open-interest buildup" in l for l in FD.describe({"futures": rep_f2})))

# ---- candles and instruments
CAND = [("NIFTY", "1day", datetime(2026, 12, 9), 1.0, 2.0, 0.5, 1.5, 10.0), ("NIFTY", "1day", datetime(2026, 12, 10), 1.5, 2.5, 1.0, 2.0, 11.0), ("NIFTY", "5minute", datetime(2026, 12, 10, 9, 45), 9.0, 9.0, 9.0, 9.0, 0.0), ("RELIND", "1day", datetime(2026, 12, 10), 10.0, 11.0, 9.0, 10.5, 100.0)]
con = FD.open_ro(make_db("g", candle_rows=CAND, instruments=[("RELIANCE", "RELIND", False, True), ("NIFTY", "NIFTY", True, True)])); ca, rep_ca = FD.load_candles(con); ca2, _ = FD.load_candles(con, "2026-12-10"); sm = FD.symbol_map(con); con.close()
check("CANDLES: only 1day candles (the 5-minute row is never counted: 3 rows), in the clean columns, sorted by symbol and date; 'since' keeps 2; the instruments table gives the NSE symbol to Breeze code map (RELIANCE to RELIND)", lambda: len(ca) == 3 and list(ca.columns) == FD.CANDLE_COLUMNS and list(ca["symbol"]) == ["NIFTY", "NIFTY", "RELIND"] and 9.0 not in set(ca["close"]) and len(ca2) == 2 and sm == {"RELIANCE": "RELIND", "NIFTY": "NIFTY"} and rep_ca["rows"] == 3)
con = FD.open_ro(make_db("h")); sm0 = FD.symbol_map(con); con.close()
check("NO INSTRUMENTS TABLE gives an empty map, not an error", lambda: sm0 == {})

# ---- load_all, locks, damage
PALL = make_db("all", DDL_A, ROWS_A, DDL_F, ROWS_F, CAND, [("RELIANCE", "RELIND", False, True)])
NOW = datetime(2026, 12, 11, 9, 0)
LA = FD.load_all(PALL, history_days=60, now=NOW)
check("LOAD_ALL reads everything once: chains (6), futures (3), candles (3), the symbol map and a report for each; no error", lambda: LA["error"] is None and len(LA["chains"]) == 6 and len(LA["futures"]) == 3 and len(LA["candles"]) == 3 and LA["symbols"] == {"RELIANCE": "RELIND"} and set(LA["report"]) == {"chains", "futures", "candles"})
LA2 = FD.load_all(PALL, history_days=1, now=NOW)
check("THE LOOK-BACK IS IN CALENDAR DAYS from now: with 1 day (since 10 Dec) only 10 Dec's chains and futures and candles are read", lambda: LA2["chains"]["date"].min() == pd.Timestamp("2026-12-10") and LA2["futures"]["date"].min() == pd.Timestamp("2026-12-10") and LA2["candles"]["date"].min() == pd.Timestamp("2026-12-10"))
before = md5(PALL)
FD.load_all(PALL, now=NOW)
class SpyCon:
    """Wraps a real connection and records whether it was closed (a connection left open would block your scripts on the real DuckDB; the stand-in database could not show that)."""
    def __init__(self, con): self.con, self.closed = con, False
    def execute(self, *a, **k): return self.con.execute(*a, **k)
    def close(self): self.closed = True; self.con.close()
spies = []
real_open_ro = FD.open_ro
FD.open_ro = lambda *a, **k: (spies.append(SpyCon(real_open_ro(*a, **k))), spies[-1])[1]
try:
    FD.load_all(PALL, now=NOW)
    FD.load_all(TMP / "nowhere.duckdb", now=NOW)
finally:
    FD.open_ro = real_open_ro
check("EVERY CONNECTION IS CLOSED AFTER READING: a spy around the connection shows that load_all closes it (the one successful read opened one connection and it is closed)", lambda: len(spies) == 1 and spies[0].closed)
def writer_can_open():
    w = duckdb.connect(str(PALL))
    w.execute("CREATE TABLE zz (a INTEGER)")
    w.close()
    return True
check("READ ONLY, and the connection is released: reading changes the database not at all (byte for byte), and a WRITER can open it straight afterwards (a connection left open would block your scripts)", lambda: md5(PALL) == before and writer_can_open())
sleeps = []
os.environ["SHIM_LOCKED"] = "1" if ENGINE != "duckdb" else ""
real_connect = duckdb.connect
if ENGINE == "duckdb":
    duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("IO Error: Could not set lock on file X: Conflicting lock is held in python.exe (PID 1)"))
try:
    LL = FD.load_all(PALL, now=NOW, retries=3, wait=2.0, sleep=sleeps.append)
finally:
    os.environ.pop("SHIM_LOCKED", None)
    if ENGINE == "duckdb": duckdb.connect = real_connect
check("A LOCKED DATABASE (the workspace or a script has it open): tried 3 times with two waits of 2 seconds, then a plain message - 'another program has the database open ... Close it and try again' - empty tables, and no engine text and no exception",
      lambda: sleeps == [2.0, 2.0] and "another program has the database open" in LL["error"] and "Conflicting" not in LL["error"] and len(LL["chains"]) == 0 and list(LL["chains"].columns) == FD.CHAIN_COLUMNS and LL["report"] == {})
LM = FD.load_all(TMP / "nowhere.duckdb", now=NOW)
junk = TMP / "junk.duckdb"; junk.write_bytes(b"this is not a database" * 100)
LJ = safely(lambda: FD.load_all(junk, now=NOW), {"error": None, "chains": pd.DataFrame({"x": [1]}), "report": {"x": 1}})
check("A MISSING DATABASE and a FILE THAT IS NOT A DATABASE each give a plain error and empty tables (never a traceback); a damaged file is reported as a read problem, NOT mistaken for 'the tables do not exist'", lambda: "there is no database at" in LM["error"] and len(LM["chains"]) == 0 and LJ["error"] is not None and "Traceback" not in LJ["error"] and len(LJ["chains"]) == 0 and LJ["report"] == {} and ("could not be" in LJ["error"]))
real_lc = FD.load_chains
FD.load_chains = lambda con, since=None: (_ for _ in ()).throw(KeyError("surprise"))
try:
    LS = safely(lambda: FD.load_all(PALL, now=NOW), {"error": "(crashed)", "chains": pd.DataFrame({"x": [1]})})
finally:
    FD.load_chains = real_lc
check("A SURPRISE WHILE READING never crashes a page: it becomes 'the data could not be read (KeyError: \'surprise\')' with empty tables", lambda: "the data could not be read (KeyError: 'surprise')" in LS["error"] and len(LS["chains"]) == 0)
sys.modules["duckdb"] = None
try:
    try:
        FD.open_ro(PALL); no_pkg = None
    except FD.DataError as e:
        no_pkg = str(e)
finally:
    sys.modules["duckdb"] = duckdb
check("NO DUCKDB PACKAGE gives the install instruction ('pip install duckdb') as a plain DataError", lambda: no_pkg is not None and "pip install duckdb" in no_pkg)
lines = FD.describe(LA["report"])
check("DESCRIBE gives plain lines: each table with its row count and columns, what was matched to what, and - for a shape with something missing - the missing fact and what it is used for",
      lambda: any(l.startswith("option_chain_snapshots: 6 usable rows; columns: snapshot_date") for l in lines) and any(l.strip().startswith("matched: date = snapshot_date, label = snapshot_label") for l in lines) and any(l.startswith("futures_daily: 3 usable rows") for l in lines) and any(l.startswith("candles_cash: 3 usable rows") for l in lines)
      and any("MISSING (needed): oi" in l for l in FD.describe({"chains": rep_c})) and any("does not exist" in l for l in FD.describe({"chains": rep_d})) and any("not found (optional): label, used for keeping only end-of-day chains" in l for l in FD.describe({"chains": rep_b})))
src = (ROOT / "core" / "fno_data.py").read_text(encoding="utf-8")
check("THE LAYER ONLY READS: the database is opened read-only; no INSERT, UPDATE, DELETE, DROP or CREATE; no file writes; no Breeze library, no network library, no secrets file", lambda: src.count("read_only=True") == 1 and all(w not in src for w in ("INSERT", "UPDATE ", "DELETE", "DROP ", "CREATE ", "ALTER ", "write_text", "write_bytes", "to_parquet", "breeze_connect", "requests", "urllib", "http://", "https://", "secrets.toml")))
print(f"\nAll {passed} checks passed.")
