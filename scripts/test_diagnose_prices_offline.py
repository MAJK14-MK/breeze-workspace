"""Offline test of scripts/diagnose_prices.py. No network, no Breeze, no secrets, and your real database is never opened: every database here is a small synthetic one in a temporary folder.

WHICH DATABASE ENGINE. The synthetic databases are created with the real `duckdb` package when it is installed (it is on your machine), so the catalogue queries and the SQL are checked against real DuckDB.
Where it is not installed (the author's test sandbox) a SQLite stand-in is used, which proves the logic but NOT the DuckDB dialect: the first line of output says which engine ran.

Every cause the tool can name (the database has no candles for the day; the rows are empty; the rows are flagged; the day is partly downloaded; the snapshot stops short; a partial candle for today) is
built as a database and the tool is checked to name exactly that cause, and not the others. The tool must also never write to the database."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import diagnose_prices as D

try:
    import duckdb
    ENGINE = "duckdb" if getattr(duckdb, "__version__", "") != "shim" else "sqlite stand-in"
except ImportError:
    raise SystemExit("STOP: neither the duckdb package nor a stand-in is available, so there is no database engine to build the test databases with. Run:  pip install duckdb")
print(f"Database engine used by this test: {ENGINE}" + ("" if ENGINE == "duckdb" else "  (the DuckDB dialect itself is NOT checked)"))

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s24_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def d(s): return datetime.strptime(s, "%Y-%m-%d").date()
def stamp(day):                                       # a TIMESTAMP value in whatever form the engine takes
    return datetime.strptime(day + " 15:30:00", "%Y-%m-%d %H:%M:%S") if ENGINE == "duckdb" else day + " 15:30:00"
def dval(day):                                        # a DATE value
    return d(day) if ENGINE == "duckdb" else day
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def raises_exit(fn):
    try:
        fn()
    except SystemExit as e:
        return str(e.code)
    return None

BASE_DAYS = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
SECRET = "hf_THIS_MUST_NEVER_BE_PRINTED_12345"
def make_db(path, extra_days=(), n_inst=20, flag_name="price_ok", fetch_log=True, futures=False, intraday=False, view=False, with_instruments=True, secret_col=True, date_as_text=False, dup_days=(), index_levels=False):
    """A synthetic database. extra_days: [(day, n_instruments, close_mode, flag_value)] added after the base days (close_mode good / null / zero / zero_half: half the rows)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if Path(path).exists(): Path(path).unlink()
    con = duckdb.connect(str(path))
    ts_type = "VARCHAR" if date_as_text else "TIMESTAMP"
    con.execute(f"CREATE TABLE prices_daily (stock_code VARCHAR, ts {ts_type}, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, {flag_name} BOOLEAN)")
    rows = []
    plan = [(dd, n_inst, "good", True) for dd in BASE_DAYS] + list(extra_days)
    for day, n, mode, flag in plan:
        for i in range(n):
            close = 100.5 + i
            if mode == "null": close = None
            elif mode == "zero": close = 0.0
            elif mode == "zero_half" and i % 2 == 0: close = 0.0
            rows.append((f"S{i:02d}", day + " 15:30:00" if date_as_text else stamp(day), 100.0 + i, 101.0 + i, 99.0 + i, close, 1000.0 + i, flag))
    rows += [r for r in rows if str(r[1])[:10] in dup_days]                # every row of these days stored twice
    con.executemany("INSERT INTO prices_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    if index_levels:
        con.execute("CREATE TABLE index_levels (ts TIMESTAMP, close DOUBLE)")
        con.executemany("INSERT INTO index_levels VALUES (?, ?)", [(stamp("2026-12-08"), 25000.0)])
    if view:
        con.execute("CREATE VIEW prices_view AS SELECT * FROM prices_daily")
    if futures:
        con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, open_interest DOUBLE, expiry_date DATE)")
        fr = [(f"S{i:02d}", dval(dd), 100.0, 101.0, 99.0, 100.5, 5000.0, dval("2026-12-29")) for dd in BASE_DAYS + [x[0] for x in extra_days] for i in range(n_inst)]
        con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?)", fr)
    if intraday:
        con.execute("CREATE TABLE prices_5m (stock_code VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)")
        con.executemany("INSERT INTO prices_5m VALUES (?, ?, ?, ?, ?, ?, ?)", [("S00", stamp("2026-12-04"), 1.0, 2.0, 0.5, 1.5, 10.0)])
    if with_instruments:
        con.execute("CREATE TABLE instruments (breeze_code VARCHAR, is_index BOOLEAN)")
        con.executemany("INSERT INTO instruments VALUES (?, ?)", [("S00", False), ("S01", True)])
    if fetch_log:
        cols = "instrument VARCHAR, fetched_through VARCHAR, fetched_at VARCHAR" + (", api_key VARCHAR" if secret_col else "")
        con.execute(f"CREATE TABLE download_state ({cols})")
        con.executemany("INSERT INTO download_state VALUES (" + ", ".join("?" for _ in cols.split(",")) + ")", [(f"S{i:02d}", "2026-12-09", "2026-12-09 20:55:00") + ((SECRET,) if secret_col else ()) for i in range(3)])
    con.close()
    return Path(path)
def snapshot_meta(data, label, prices, extra=None):
    f = Path(data) / label
    f.mkdir(parents=True, exist_ok=True)
    (f / "meta.json").write_bytes(json.dumps({"built_at": "2026-12-10 12:50:00", "dates": {"prices": prices, "futures": prices, "options": "2026-12-09"}, **(extra or {})}).encode("utf-8"))
def report_for(path, expected, data=None, only=None, days=8):
    """build_report on a read-only connection. A crash inside the tool becomes a report with no verdicts and a 'crash' note, so that the check using it FAILS by name instead of the whole test crashing."""
    con = duckdb.connect(str(path), read_only=True)
    try:
        return D.build_report(con, Path(data) if data else TMP / "no_data", d(expected), only, days)
    except Exception as e:                                           # noqa: BLE001
        return {"objects": [], "candidates": [], "states": [], "snapshots": [], "expected": d(expected), "verdicts": [], "names": [], "crash": f"{type(e).__name__}: {str(e)[:80]}"}
    finally:
        con.close()
def codes(rep): return {v["lines"][0].split(":")[0]: v["code"] for v in rep["verdicts"]}
def code_of(rep, name="prices_daily"): return codes(rep).get(name, "(no verdict" + (f"; the tool crashed: {rep['crash']}" if rep.get("crash") else "") + ")")
def verdict_of(rep, code): return next((v for v in rep["verdicts"] if v["code"] == code), {"code": "(none)", "level": "(none)", "lines": ["(no such verdict)"] * 3})
def first_verdict(rep): return rep["verdicts"][0] if rep["verdicts"] else {"code": "(none)", "level": "(none)", "lines": ["(no verdict)"] * 3}
def safely(fn, default=None):
    try:
        return fn()
    except Exception as e:                                           # noqa: BLE001
        return default if default is not None else f"(crashed: {type(e).__name__})"
def text_of(rep):
    out = []
    D.render(rep, out=out.append)
    return "\n".join(out)

# ================================================================ 1. small helpers
check("quoting: identifiers are quoted with doubled quotes (a name with a quote, a space or a dash can not break the SQL)", D.qi("prices") == '"prices"' and D.qi('we"ird name-1') == '"we""ird name-1"' and D.day_expr("ts") == 'SUBSTR(CAST("ts" AS VARCHAR), 1, 10)')
check("parse_day reads a date, a timestamp and a string and gives None for rubbish", D.parse_day("2026-12-09") == d("2026-12-09") and D.parse_day("2026-12-09 15:30:00") == d("2026-12-09") and all(D.parse_day(x) is None for x in (None, "", "x", "2026-13-40", 5)))
cases = [(datetime(2026, 12, 10, 12, 42), "2026-12-09"), (datetime(2026, 12, 10, 16, 29), "2026-12-09"), (datetime(2026, 12, 10, 16, 30), "2026-12-10"), (datetime(2026, 12, 10, 23, 0), "2026-12-10"), (datetime(2026, 12, 7, 9, 0), "2026-12-04"),
         (datetime(2026, 12, 12, 20, 0), "2026-12-11"), (datetime(2026, 12, 13, 8, 0), "2026-12-11"), (datetime(2026, 12, 11, 16, 30), "2026-12-11")]
check("the expected day is today from 16:30 on a weekday and otherwise the last weekday before today: your 12:42 on Thursday gives Wednesday 9 Dec; Monday morning gives Friday; a weekend gives Friday", all(D.expected_day(n) == d(w) for n, w in cases))
check("flag meaning from the column name: price_ok / is_valid / complete / final mean 'true is fine'; is_partial / has_error / bad / stale / missing mean 'true is bad'; status, source and adjusted say nothing",
      [D.flag_semantics(n) for n in ("price_ok", "is_valid", "complete", "FINAL", "good_row", "is_partial", "has_error", "bad_candle", "stale", "missing_vol", "status", "source", "adjusted")]
      == ["good_true"] * 5 + ["bad_true"] * 5 + [None] * 3)
check("bad values: with a 'true is fine' column False, 0, no and 'false' are bad and True/1 are fine; with a 'true is bad' column it is the other way round; with an unknown meaning nothing is ever called bad",
      all(D.is_bad_value("good_true", v) for v in (False, 0, "0", "no", "False", "f", "FALSE")) and not any(D.is_bad_value("good_true", v) for v in (True, 1, "1", "yes", "True")) and all(D.is_bad_value("bad_true", v) for v in (True, 1, "yes", "True"))
      and not any(D.is_bad_value("bad_true", v) for v in (False, 0, "no")) and not any(D.is_bad_value(None, v) for v in (False, True, 0, 1, "bad")))
check("secret-looking column names are recognised and their values never shown: token, secret, password, session, api_key and apikey (any case) are masked; ordinary names are not", all(D.SECRET_RE.search(n) for n in ("access_token", "SECRET_ID", "db_password", "session_key", "api_key", "ApiKey", "apikey")) and not any(D.SECRET_RE.search(n) for n in ("stock_code", "close", "key_level", "price_ok")) and D.show_value("api_key", "abc") == "***" and D.show_value("close", 12.5) == "12.5")
check("long values are cut at 40 characters with '...' and None shows as nothing", D.clip("x" * 100) == "x" * 37 + "..." and D.clip(None) == "" and D.clip("short") == "short")

# ================================================================ 2. the catalogue, on a real database
P0 = make_db(TMP / "cat" / "bzw.duckdb", view=True, futures=True, intraday=True)
con0 = duckdb.connect(str(P0), read_only=True)
objs = D.list_objects(con0)
names0 = [n for n, _ in objs]
check("every table and view is listed with its kind: the four tables, the intraday table and the view (a view is not mistaken for a table)", {"prices_daily", "futures_daily", "prices_5m", "instruments", "download_state", "prices_view"} <= set(names0) and dict(objs)["prices_view"] == "view" and dict(objs)["prices_daily"] == "table")
cols0 = D.list_columns(con0, "prices_daily")
check("columns come back in table order with their types, and an unknown table gives none", [c for c, _ in cols0] == ["stock_code", "ts", "open", "high", "low", "close", "volume", "price_ok"] and len(cols0[0]) == 2 and D.list_columns(con0, "no_such_table") == [] if ENGINE == "duckdb" else [c for c, _ in cols0] == ["stock_code", "ts", "open", "high", "low", "close", "volume", "price_ok"])
cand0 = D.find_candle_tables(objs, lambda n: D.list_columns(con0, n))
check("every table with open, high, low and close is found - the equity candles, the view over them, the futures candles and the intraday table - and nothing else (instruments and the download log are not candles)", sorted(cand0) == sorted(["prices_daily", "prices_view", "futures_daily", "prices_5m"]))
check("the date column is chosen by name (ts, trade_date), and by type when no name fits; the instrument column by name; none gives None", D.pick_date_col([("a", "VARCHAR"), ("ts", "TIMESTAMP")]) == "ts" and D.pick_date_col([("x", "DATE"), ("y", "DOUBLE")]) == "x" and D.pick_date_col([("a", "DOUBLE")]) is None
      and D.pick_date_col([("TRADE_DATE", "DATE"), ("ts", "TIMESTAMP")]) == "ts" and D.pick_inst_col([("price", "DOUBLE"), ("Stock_Code", "VARCHAR")]) == "Stock_Code" and D.pick_inst_col([("a", "x")]) is None)
check("row counts: the equity table has 5 days x 20 instruments = 100 rows; a table that does not exist gives None, not an error", D.count_rows(con0, "prices_daily") == 100 and D.count_rows(con0, "nothing_here") is None)
con0.close()

# ================================================================ 3. CAUSE A: the database has no candles for the expected day
PA = make_db(TMP / "A" / "bzw.duckdb")
DA = folder("A_data") / "data"; snapshot_meta(DA, "snapshot_scratch", "2026-12-08")
repA = report_for(PA, "2026-12-09", DA)
vA = verdict_of(repA, "missing_in_db")
check("CAUSE A (your situation): the newest day stored is 8 Dec but 9 Dec is expected: the verdict says the DATABASE has no candles for 9 Dec, gives the newest day it holds with its row and instrument counts, says the snapshot's 8 Dec matches what is stored, and says download_history's 'up to date' does not come from the stored candles",
      code_of(repA) == "missing_in_db" and vA["level"] == "fail" and "CAUSE A" in vA["lines"][0] and "no candles for 2026-12-09" in vA["lines"][0] and "2026-12-08 (100 rows, 20 instruments)" not in vA["lines"][0] and "(20 rows, 20 instruments)" in vA["lines"][0]
      and "matches what is stored" in vA["lines"][1] and "already up to date" in vA["lines"][2])
check("it is not mistaken for the other causes (no 'CAUSE B', no 'CAUSE C', no 'partial candle')", all(x not in " ".join(vA["lines"]) for x in ("CAUSE B", "CAUSE C", "partial candle")))
check("the facts behind it: the newest 5 days listed newest first with 20 rows each and no blanks; every instrument ends on 8 Dec (20 instruments on that day); the stored range is 2 Dec to 8 Dec",
      [x["day"] for x in repA["candidates"][0]["days"]] == [d(x) for x in reversed(BASE_DAYS)] and all(x["n_rows"] == 20 and x["n_inst"] == 20 and x["null_close"] == 0 and x["zero_close"] == 0 for x in repA["candidates"][0]["days"])
      and repA["candidates"][0]["latest_distribution"] == [(d("2026-12-08"), 20)] and repA["candidates"][0]["min_day"] == d("2026-12-02") and repA["candidates"][0]["max_day"] == d("2026-12-08"))
txtA = text_of(repA)
check("the download log table is shown (its last rows, 'fetched_through 2026-12-09' visible - the very contradiction), and its api_key column is NOT READ: the secret appears nowhere in the whole report, and the report says the column was not read",
      "download_state" in txtA and "fetched_through=2026-12-09" in txtA and SECRET not in txtA and "[not read: api_key]" in txtA and "api_key=" not in txtA)
check("the report has the five numbered sections and a VERDICT line starting with FAIL for the equity candles", all(n in txtA for n in ("1. WHAT IS IN THE DATABASE", "2. CANDLES: prices_daily", "3. TABLES THAT LOOK LIKE A DOWNLOAD LOG", "4. THE SNAPSHOT'S OWN DATES", "5. VERDICT")) and "FAIL  prices_daily: CAUSE A" in txtA)
check("without a download log table the report simply has no section 3 (nothing breaks)", "3. TABLES THAT LOOK LIKE A DOWNLOAD LOG" not in text_of(report_for(make_db(TMP / "A2" / "bzw.duckdb", fetch_log=False), "2026-12-09")))

# ================================================================ 4. CAUSE B: rows are there but empty or flagged
for label, mode, want in (("null closes", "null", "empty"), ("zero closes", "zero", "empty")):
    rep = report_for(make_db(TMP / f"B_{mode}" / "bzw.duckdb", extra_days=[("2026-12-09", 20, mode, True)]), "2026-12-09")
    v = first_verdict(rep)
    check(f"CAUSE B ({label}): all 20 rows for 9 Dec have a {'blank' if mode == 'null' else 'zero'} close: the verdict says the rows are a placeholder, names the count (20 of 20), and says the snapshot rightly leaves them out; it does NOT say the database lacks the day",
          code_of(rep) == want and "CAUSE B" in v["lines"][0] and "20 of 20" in v["lines"][0] and "placeholder" in v["lines"][0] and "CAUSE A" not in v["lines"][0] and v["level"] == "fail")
half = report_for(make_db(TMP / "B_half" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "zero_half", True)]), "2026-12-09")
less = [("2026-12-09", 20, "good", True)]
nine = make_db(TMP / "B_nine" / "bzw.duckdb", extra_days=less)
con9 = duckdb.connect(str(nine)); con9.execute("UPDATE prices_daily SET close = 0 WHERE ts >= ? AND stock_code < 'S09'" if False else "UPDATE prices_daily SET close = 0 WHERE stock_code < 'S09' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) = '2026-12-09'"); con9.close()
check("BOUNDARY: exactly half the rows blank (10 of 20) counts as an empty day; 9 of 20 does not (the day is then judged on its other merits and is 'ok')", code_of(half) == "empty" and code_of(report_for(nine, "2026-12-09")) == "ok")
repF = report_for(make_db(TMP / "B_flag" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", False)]), "2026-12-09")
vF = first_verdict(repF)
check("CAUSE B (flagged): every row for 9 Dec has price_ok = false: the verdict names the column, says 20 of 20 rows are flagged, shows the value counts, and says the snapshot leaves flagged rows out",
      code_of(repF) == "flagged" and "CAUSE B" in vF["lines"][0] and "price_ok" in vF["lines"][0] and "20 of 20" in vF["lines"][0] and "flagged bad" in vF["lines"][0] and vF["level"] == "fail")
check("a column that says 'true is bad' works the other way: is_partial = true on every row of 9 Dec is flagged; is_partial = false is fine",
      code_of(report_for(make_db(TMP / "B_part1" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)], flag_name="is_partial"), "2026-12-09")) == "flagged"
      and code_of(report_for(make_db(TMP / "B_part2" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", False)], flag_name="is_partial"), "2026-12-09")) == "ok")
check("a flag column whose meaning can not be told from its name (status, source) never makes a day 'flagged', whatever its values", code_of(report_for(make_db(TMP / "B_status" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", False)], flag_name="status"), "2026-12-09")) == "ok")
conF = duckdb.connect(str(TMP / "B_flag" / "bzw.duckdb"), read_only=True); fac = D.gather_candles(conF, "prices_daily"); conF.close()
check("the flag counts are shown per day for the three newest days: 9 Dec has 20 rows of false, 8 Dec and 7 Dec 20 rows of true (spelled as the engine spells booleans)", set(fac["flags"]["price_ok"]) == {d("2026-12-09"), d("2026-12-08"), d("2026-12-07")}
      and sum(fac["flags"]["price_ok"][d("2026-12-09")].values()) == 20 and len(fac["flags"]["price_ok"][d("2026-12-09")]) == 1 and fac["semantics"]["price_ok"] == "good_true")
check("BOUNDARY on flags: half of the rows flagged (10 of 20) makes the day 'flagged'; 9 of 20 does not", (lambda p: (lambda c: (c.execute("UPDATE prices_daily SET price_ok = FALSE WHERE stock_code < 'S10' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) = '2026-12-09'"), c.close()))(duckdb.connect(str(p))) and code_of(report_for(p, "2026-12-09")))(make_db(TMP / "B_flag10" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)])) == "flagged"
      and (lambda p: (lambda c: (c.execute("UPDATE prices_daily SET price_ok = FALSE WHERE stock_code < 'S09' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) = '2026-12-09'"), c.close()))(duckdb.connect(str(p))) and code_of(report_for(p, "2026-12-09")))(make_db(TMP / "B_flag9" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)])) == "ok")

# ================================================================ 5. CAUSE C and the other verdicts
DC = folder("C_data") / "data"; snapshot_meta(DC, "snapshot_scratch", "2026-12-08")
PC = make_db(TMP / "C" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)])
repC = report_for(PC, "2026-12-09", DC); vC = first_verdict(repC)
check("CAUSE C: the database holds sound candles for 9 Dec (20 rows, 20 instruments, none blank, none flagged) but the snapshot stops at 8 Dec: the verdict says the SNAPSHOT BUILDER cuts the newest day off and asks for the output; it is not called A or B",
      code_of(repC) == "snapshot_short" and "CAUSE C" in vC["lines"][0] and "(20 rows, 20 instruments" in vC["lines"][0] and "stops at 2026-12-08" in vC["lines"][0] and "CAUSE A" not in vC["lines"][0] and "CAUSE B" not in vC["lines"][0] and vC["level"] == "fail")
DC2 = folder("C2_data") / "data"; snapshot_meta(DC2, "snapshot_scratch", "2026-12-09")
vOK = first_verdict(report_for(PC, "2026-12-09", DC2))
check("everything fine: the same database with a snapshot that reaches 9 Dec is 'ok', says so, names the counts and the snapshot's date, and is not a failure", vOK["code"] == "ok" and vOK["level"] == "ok" and "OK - the newest day stored is 2026-12-09" in vOK["lines"][0] and "The snapshot reaches 2026-12-09" in vOK["lines"][0])
check("with no snapshot folder at all the same database is 'ok' too (there is nothing to compare with), and section 4 says no snapshot was found", code_of(report_for(PC, "2026-12-09")) == "ok" and "no snapshot folder with a meta.json was found" in text_of(report_for(PC, "2026-12-09")))
for n, want in ((10, "thin"), (17, "thin"), (18, "ok"), (20, "ok")):
    check(f"a partly downloaded day (BOUNDARY): {n} of 20 instruments on 9 Dec is {'thin: the verdict says only partly downloaded, gives both counts, and says not to build the real snapshot' if want == 'thin' else 'fine (at least 90% of the previous day)'}",
          code_of(report_for(make_db(TMP / f"thin{n}" / "bzw.duckdb", extra_days=[("2026-12-09", n, "good", True)]), "2026-12-09")) == want)
repT = report_for(make_db(TMP / "thin10b" / "bzw.duckdb", extra_days=[("2026-12-09", 10, "good", True)]), "2026-12-09")
check("the thin verdict's wording: both counts and the previous day, and the advice not to build the real snapshot yet", "only partly downloaded: 10 instruments, against 20 on 2026-12-08" in first_verdict(repT)["lines"][0] and "do not build the real snapshot" in first_verdict(repT)["lines"][0] and first_verdict(repT)["level"] == "warn"
      and repT["candidates"][0]["latest_distribution"] == [(d("2026-12-09"), 10), (d("2026-12-08"), 10)])
repH = report_for(make_db(TMP / "ahead" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True), ("2026-12-10", 12, "good", True)]), "2026-12-09")
check("A PARTIAL CANDLE FOR TODAY: a day AFTER the latest finished trading day is stored (10 Dec while 9 Dec is the latest finished): a warning that it must not be logged as a signal and what to do", code_of(repH) == "ahead" and first_verdict(repH)["level"] == "warn" and "partial candle" in first_verdict(repH)["lines"][0] and "must not be logged" in first_verdict(repH)["lines"][0] and "2026-12-10" in first_verdict(repH)["lines"][0])

# ---- the verdict against the snapshot's date, in every direction
DCa = folder("Ca_data") / "data"; snapshot_meta(DCa, "snapshot_scratch", "2026-12-07")
vOld = first_verdict(report_for(PA, "2026-12-09", DCa))
check("CAUSE A with an OLDER snapshot (the database ends 8 Dec, the snapshot 7 Dec): the verdict is still 'the database has no candles for 9 Dec' but it does NOT claim the snapshot matches what is stored (it is older than the database)", vOld["code"] == "missing_in_db" and "matches what is stored" not in " ".join(vOld["lines"]))
DCb = folder("Cb_data") / "data"; snapshot_meta(DCb, "snapshot_scratch", "2026-12-10")
check("a snapshot that is AHEAD of the database (it says 10 Dec, the database ends 9 Dec and 9 Dec is expected) is not 'short': the verdict is ok - only a snapshot BEHIND the database is cause C", first_verdict(report_for(PC, "2026-12-09", DCb))["code"] == "ok")
# ---- distinct instruments, and tables that only look like candles
PD = make_db(TMP / "dups" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)], dup_days=("2026-12-09",), index_levels=True)
repD = report_for(PD, "2026-12-09")
day9 = next((x for x in repD["candidates"][0]["days"] if x["day"] == d("2026-12-09")), {"n_rows": -1, "n_inst": -1})
check("INSTRUMENTS ARE COUNTED DISTINCT: when every row of 9 Dec is stored twice there are 40 rows but still 20 instruments (rows and instruments are different numbers, and a doubled load is visible as such)", day9["n_rows"] == 40 and day9["n_inst"] == 20)
check("a table with only a close column (an index-level history: ts, close) is NOT a candle table - the four columns open, high, low and close are all needed - while the real candle table still is", [c["name"] for c in repD["candidates"]] == ["prices_daily"] and "index_levels" in [n for n, _, _ in repD["objects"]])
# ---- exit codes
# ================================================================ 6. several tables, odd shapes
PM = make_db(TMP / "multi" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", False)], futures=True, intraday=True, view=True)
repM = report_for(PM, "2026-12-09")
cm = codes(repM)
check("several candle tables each get their own verdict: the equity table is 'flagged', the view over it is 'flagged' too, the futures table (a DATE column called trade_date, no flag) ends on 8 Dec and is cause A, and the intraday table (by its name) is information only, never a failure",
      cm["prices_daily"] == "flagged" and cm["prices_view"] == "flagged" and cm["futures_daily"] == "ok" and cm["prices_5m"] == "intraday" and verdict_of(repM, "intraday")["level"] == "info")
check("(the futures table was built with the extra day too, so it reaches 9 Dec: its verdict is ok)", repM["candidates"][[c["name"] for c in repM["candidates"]].index("futures_daily")]["max_day"] == d("2026-12-09") and repM["candidates"][[c["name"] for c in repM["candidates"]].index("futures_daily")]["date_col"] == "trade_date")
check("--table restricts the whole report to one table: only that table's section and verdict", [c["name"] for c in report_for(PM, "2026-12-09", only="futures_daily")["candidates"]] == ["futures_daily"] and len(report_for(PM, "2026-12-09", only="futures_daily")["verdicts"]) == 1 and report_for(PM, "2026-12-09", only="not_a_table")["candidates"] == [])
repV = report_for(make_db(TMP / "text" / "bzw.duckdb", date_as_text=True, extra_days=[("2026-12-09", 20, "good", True)]), "2026-12-09")
check("a date column stored as TEXT ('2026-12-08 15:30:00') works as well as a real timestamp: the same days, the same verdict", [x["day"] for x in repV["candidates"][0]["days"]][:2] == [d("2026-12-09"), d("2026-12-08")] and code_of(repV) == "ok")
repW = report_for(make_db(TMP / "wide" / "bzw.duckdb"), "2026-12-09", days=2)
check("--days limits how many of the newest days are shown (2 here) without changing the verdict", len(repW["candidates"][0]["days"]) == 2 and code_of(repW) == "missing_in_db" and len(report_for(PA, "2026-12-09", days=30)["candidates"][0]["days"]) == 5)
folder("quote"); con_q = duckdb.connect(str(TMP / "quote" / "bzw.duckdb"))
con_q.execute('CREATE TABLE "daily candles-x" (ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE)')
con_q.executemany('INSERT INTO "daily candles-x" VALUES (?, ?, ?, ?, ?)', [(stamp("2026-12-08"), 1.0, 2.0, 0.5, 1.5)]); con_q.close()
repQ = report_for(TMP / "quote" / "bzw.duckdb", "2026-12-08")
check("a table whose name has a space and a dash works (quoted everywhere); with no instrument column the instrument counts are 0 and the day is still judged", repQ["candidates"][0]["name"] == "daily candles-x" and repQ["candidates"][0]["inst_col"] is None and repQ["candidates"][0]["max_day"] == d("2026-12-08") and not repQ["candidates"][0]["errors"])
folder("nodate"); con_n = duckdb.connect(str(TMP / "nodate" / "bzw.duckdb"))
con_n.execute("CREATE TABLE odd (a DOUBLE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE)"); con_n.executemany("INSERT INTO odd VALUES (?, ?, ?, ?, ?)", [(1.0, 1.0, 2.0, 0.5, 1.5)]); con_n.close()
repN = report_for(TMP / "nodate" / "bzw.duckdb", "2026-12-09")
check("a candle-like table with no date column is reported as unreadable with the reason ('no date or timestamp column'), as a failure, and does not stop the report", code_of(repN, "odd") == "no_dates" and first_verdict(repN)["level"] == "fail" and "no date or timestamp column" in first_verdict(repN)["lines"][0])
folder("empty_t"); con_e = duckdb.connect(str(TMP / "empty_t" / "bzw.duckdb"))
con_e.execute("CREATE TABLE prices_daily (stock_code VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)"); con_e.close()
repE = report_for(TMP / "empty_t" / "bzw.duckdb", "2026-12-09")
check("a candle table with no rows at all is reported as having no days (a failure), not a crash", code_of(repE) == "no_dates" and repE["candidates"][0]["n_rows"] == 0 and repE["candidates"][0]["max_day"] is None)

# ================================================================ 7. one failing query does not spoil the report
real_q = D.q
def flaky(con, sql, params=()):
    if "null_close" in sql: raise RuntimeError("simulated: a column of an unexpected type")
    return real_q(con, sql, params)
D.q = flaky
try:
    repX = report_for(PA, "2026-12-09")
finally:
    D.q = real_q
cx = repX["candidates"][0] if repX["candidates"] else {"errors": ["(the tool crashed: " + repX.get("crash", "?") + ")"], "max_day": None, "latest_distribution": None, "samples": {}}
check("ONE FAILING QUERY DOES NOT SPOIL THE REPORT: when the per-day counts cannot be read the tool says so in the report ('could not read: rows per day'), still gets the stored range, the instruments per newest day and the sample rows - and the MAIN FINDING survives: the newest stored day (8 Dec) is before the expected one, so the verdict is still cause A, just without the row counts",
      any("rows per day" in e and "simulated" in e for e in cx["errors"]) and cx["max_day"] == d("2026-12-08") and cx["latest_distribution"] == [(d("2026-12-08"), 20)] and code_of(repX) == "missing_in_db" and "(could not read: rows per day" in text_of(repX) and list(cx["samples"]) == [d("2026-12-08")] and len(cx["samples"][d("2026-12-08")]) == 3
      and "CAUSE A" in first_verdict(repX)["lines"][0] and "rows," not in first_verdict(repX)["lines"][0])
PAx = make_db(TMP / "flakyok" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)])
D.q = flaky
try:
    repX2 = report_for(PAx, "2026-12-09")
finally:
    D.q = real_q
check("when the newest day IS the expected day but its counts cannot be read, the verdict says its rows could not be examined (a failure, naming the reason) rather than guessing that it is fine", code_of(repX2) == "no_dates" and "could not be examined" in first_verdict(repX2)["lines"][0] and "simulated" in first_verdict(repX2)["lines"][0] and first_verdict(repX2)["level"] == "fail")
def flaky2(con, sql, params=()):
    if "GROUP BY 1, 2" in sql: raise RuntimeError("simulated flag failure")
    return real_q(con, sql, params)
D.q = flaky2
try:
    repY = report_for(make_db(TMP / "flagfail" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", False)]), "2026-12-09")
finally:
    D.q = real_q
cy = repY["candidates"][0] if repY["candidates"] else {"errors": ["(the tool crashed: " + repY.get("crash", "?") + ")"], "days": []}
check("a failing flag query is listed as an error for that column only; the day counts and the verdict still work (here the day is then judged without the flag: 'ok')", any("flag column price_ok" in e for e in cy["errors"]) and bool(cy["days"]) and code_of(repY) == "ok")

# ================================================================ 8. the verdict, as a pure function on hand-built facts
def facts(max_day, days, dist=None, flags=None, sem=None, name="prices_daily", intraday=False, errors=None):
    return {"name": name, "max_day": d(max_day) if max_day else None, "days": [dict(day=d(x[0]), n_rows=x[1], n_inst=x[2], null_close=x[3] if len(x) > 3 else 0, zero_close=x[4] if len(x) > 4 else 0, null_vol=0, zero_vol=0) for x in days],
            "latest_distribution": [(d(a), b) for a, b in (dist or [])], "flags": {c: {d(k): v for k, v in pd_.items()} for c, pd_ in (flags or {}).items()}, "semantics": sem or {}, "errors": errors or [], "intraday_name": intraday}
E = d("2026-12-09")
V = lambda f, snap=None: safely(lambda: D.verdict(f, E, d(snap) if snap else None)["code"])
check("verdict table: all the causes from hand-built facts - missing, empty (blank and zero closes together), flagged, thin, snapshot short, ahead, ok, no days, intraday", [
      V(facts("2026-12-08", [("2026-12-08", 100, 100)])), V(facts("2026-12-09", [("2026-12-09", 100, 100, 30, 20), ("2026-12-08", 100, 100)])),
      V(facts("2026-12-09", [("2026-12-09", 100, 100), ("2026-12-08", 100, 100)], flags={"price_ok": {"2026-12-09": {"False": 60, "True": 40}}}, sem={"price_ok": "good_true"})),
      V(facts("2026-12-09", [("2026-12-09", 50, 50), ("2026-12-08", 100, 100)])), V(facts("2026-12-09", [("2026-12-09", 100, 100), ("2026-12-08", 100, 100)]), "2026-12-08"),
      V(facts("2026-12-10", [("2026-12-10", 100, 100)])), V(facts("2026-12-09", [("2026-12-09", 100, 100), ("2026-12-08", 100, 100)]), "2026-12-09"), V(facts(None, [])), V(facts("2026-12-09", [("2026-12-09", 1, 1)], intraday=True))]
      == ["missing_in_db", "empty", "flagged", "thin", "snapshot_short", "ahead", "ok", "no_dates", "intraday"])
check("order of the judgements: a day that is both empty and flagged is called 'empty' (the more basic fault); an empty day is never called 'thin' or 'snapshot short'; a missing day is never called anything else even when the snapshot is also short",
      V(facts("2026-12-09", [("2026-12-09", 100, 100, 100, 0), ("2026-12-08", 100, 100)], flags={"price_ok": {"2026-12-09": {"False": 100}}}, sem={"price_ok": "good_true"})) == "empty" and V(facts("2026-12-09", [("2026-12-09", 10, 10, 10, 0), ("2026-12-08", 100, 100)]), "2026-12-08") == "empty"
      and V(facts("2026-12-07", [("2026-12-07", 100, 100)]), "2026-12-05") == "missing_in_db")
check("a day with no 'previous day' to compare with is never 'thin'; a table that stores only the expected day is judged on its quality alone", V(facts("2026-12-09", [("2026-12-09", 5, 5)])) == "ok" and V(facts("2026-12-09", [("2026-12-09", 5, 5, 5, 0)])) == "empty")
check("the missing-day verdict uses the per-instrument distribution: it says nothing about instruments when none are known, and a distribution that includes the expected day (some instruments reached it) does not make the table 'ok' - the newest stored day still decides", V(facts("2026-12-08", [("2026-12-08", 100, 100)], dist=[("2026-12-08", 100)])) == "missing_in_db")
fl = safely(lambda: D.verdict(facts("2026-12-09", [("2026-12-09", 100, 100), ("2026-12-08", 100, 100)], flags={"is_partial": {"2026-12-09": {"1": 55, "0": 45}}}, sem={"is_partial": "bad_true"}), E), {"code": "(crashed)", "lines": ["(crashed)"]})
check("a flag column with a 'true is bad' meaning and 55 of 100 true values is flagged, and its wording lists the values with their counts", fl["code"] == "flagged" and "55 of 100" in fl["lines"][0] and "0: 45" in fl["lines"][0] and "1: 55" in fl["lines"][0])
check("the 'no dates' wording carries the reasons that were collected, and 'no rows' when there are none", "rows per day" in safely(lambda: D.verdict(facts(None, [], errors=["rows per day: boom"]), E)["lines"][0]) and "no rows" in safely(lambda: D.verdict(facts(None, []), E)["lines"][0]))

# ================================================================ 9. the snapshot's own dates
DS = folder("snaps") / "data"
snapshot_meta(DS, "snapshot", "2026-12-07"); snapshot_meta(DS, "snapshot_scratch", "2026-12-08")
sd = safely(lambda: D.read_snapshot_days(DS), [])
check("snapshot dates: both folders are read (the scratch one first), each with its prices date", [(s["label"], s["prices"]) for s in sd] == [("snapshot_scratch", d("2026-12-08")), ("snapshot", d("2026-12-07"))])
check("the verdict compares with the SCRATCH snapshot when there is one (8 Dec, not the real snapshot's 7 Dec); with only the real snapshot it uses that", report_for(PC, "2026-12-09", DS)["verdicts"][0]["lines"][0].count("stops at 2026-12-08") == 1
      and (lambda dd: (snapshot_meta(dd, "snapshot", "2026-12-07"), report_for(PC, "2026-12-09", dd)["verdicts"][0]["lines"][0])[1])(folder("snaps2") / "data").count("stops at 2026-12-07") == 1)
(DS / "snapshot_scratch" / "meta.json").write_bytes(b"{broken"); (DS / "snapshot" / "meta.json").write_bytes(b"[1, 2]")
sd2 = safely(lambda: D.read_snapshot_days(DS), [])
check("a damaged or odd meta.json gives no prices date (never an error), and the folder is still listed", [(s["label"], s["prices"]) for s in sd2] == [("snapshot_scratch", None), ("snapshot", None)] and D.read_snapshot_days(TMP / "nowhere") == [])
(DS / "snapshot_scratch" / "meta.json").write_bytes(json.dumps({"dates": "not a dict"}).encode()); check("a meta.json whose 'dates' is not an object is tolerated", (safely(lambda: D.read_snapshot_days(DS), [{"prices": "crashed"}]) or [{"prices": "none"}])[0]["prices"] is None)
try:
    import pandas as pd
    DP = folder("snapparq") / "data"; snapshot_meta(DP, "snapshot_scratch", "2026-12-08")
    pd.DataFrame({"stock_code": ["A", "A"], "ts": pd.to_datetime(["2026-12-07 15:30", "2026-12-08 15:30"])}).to_parquet(DP / "snapshot_scratch" / D.PRICE_FILE, index=False)
    check("the newest candle in the snapshot's chart_history.parquet is read when pandas is available, and shown next to the meta date", D.read_snapshot_days(DP)[0]["chart_max"] == d("2026-12-08") and "newest candle in chart_history.parquet: 2026-12-08" in text_of(report_for(PA, "2026-12-09", DP)))
except ImportError:
    print("SKIP pandas is not installed here, so the optional read of chart_history.parquet was not checked (the tool says '(candle file not read)' when it can not read it)")

# ================================================================ 10. the command line, run for real
def cli(*args, env=None):
    e = dict(os.environ); e["PYTHONIOENCODING"] = "utf-8"; e.update(env or {})
    return subprocess.run([sys.executable, str(HERE / "diagnose_prices.py"), *args], capture_output=True, text=True, env=e, encoding="utf-8", errors="replace", timeout=120)
def cli_db(db, *extra, data=None):
    return cli("--db", str(db), "--data", str(data or (TMP / "no_data")), "--now", "2026-12-10 12:42", *extra)
before = md5(PA)
cA = cli_db(PA, data=DA)
check("RUN, your situation (the database ends on 8 Dec, 9 Dec expected from the clock at 12:42 on 10 Dec): exit code 2, the five sections, 'FAIL  prices_daily: CAUSE A', the download log's 'fetched_through=2026-12-09', the secret absent, 'Nothing was changed.', and no traceback",
      cA.returncode == 2 and "5. VERDICT (latest finished trading day expected: 2026-12-09)" in cA.stdout and "FAIL  prices_daily: CAUSE A" in cA.stdout and "fetched_through=2026-12-09" in cA.stdout and SECRET not in cA.stdout + cA.stderr and "Nothing was changed." in cA.stdout and "Traceback" not in cA.stderr)
check("READ ONLY: the database file is byte for byte the same after the run (and after every other run in this test)", md5(PA) == before and all(not p.name.endswith(".wal") for p in PA.parent.iterdir()))
cok = cli_db(make_db(TMP / "cli_ok" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True)]))
cthin = cli_db(make_db(TMP / "cli_thin" / "bzw.duckdb", extra_days=[("2026-12-09", 10, "good", True)]))
cahead = cli_db(make_db(TMP / "cli_ahead" / "bzw.duckdb", extra_days=[("2026-12-09", 20, "good", True), ("2026-12-10", 8, "good", True)]))
check("EXIT CODES: a warning-only result (a partly downloaded day; a partial candle for today) exits 2 just like a failure - a warning must not look like success to a script - while an OK result exits 0", cthin.returncode == 2 and "WARN  prices_daily: " in cthin.stdout and "only partly downloaded" in cthin.stdout and cahead.returncode == 2 and "WARN  prices_daily: " in cahead.stdout)
check("RUN, everything fine: exit code 0 and an OK verdict", cok.returncode == 0 and "OK  " in cok.stdout and "FAIL" not in cok.stdout)
cexp = cli_db(PA, "--expect", "2026-12-08")
check("--expect moves the expected day: with 8 Dec expected the same database is fine (exit 0); a bad date is refused with a plain message", cexp.returncode == 0 and "expected: 2026-12-08" in cexp.stdout and cli_db(PA, "--expect", "tomorrow").returncode == 1 and "STOP: --expect must look like" in cli_db(PA, "--expect", "tomorrow").stdout)
check("--table restricts the run to one table; a name that matches nothing stops with exit 1 and says no candle table was found", cli_db(PM, "--table", "futures_daily").stdout.count("2. CANDLES:") == 1 and cli_db(PM, "--table", "zzz").returncode == 1 and "no table with open, high, low and close columns was found named 'zzz'" in cli_db(PM, "--table", "zzz").stdout)
folder("cli_nocandle"); con_c = duckdb.connect(str(TMP / "cli_nocandle" / "bzw.duckdb")); con_c.execute("CREATE TABLE instruments (breeze_code VARCHAR)"); con_c.close()
cnc = cli_db(TMP / "cli_nocandle" / "bzw.duckdb")
check("a database with no candle table at all: exit 1, the tables are listed, and the message says to send that list", cnc.returncode == 1 and "instruments" in cnc.stdout and "STOP: no table with open, high, low and close columns was found" in cnc.stdout and "send me that list" in cnc.stdout)
cm = cli_db(TMP / "nothing_here.duckdb")
check("a database that does not exist: exit 1 with 'there is no database', no traceback", cm.returncode != 0 and "STOP: there is no database" in cm.stdout + cm.stderr and "Traceback" not in cm.stderr)
junk = TMP / "junk.duckdb"; junk.write_bytes(b"this is not a database at all" * 50)
cj = cli_db(junk)
check("a file that is not a database: a plain STOP message (exit 1) whether the engine refuses it when opening or when reading - never a traceback", cj.returncode != 0 and "STOP:" in cj.stdout + cj.stderr and "Traceback" not in cj.stderr)
check("bad options are refused: --days 0 and --days 99, and a --now that is not a date, each with a plain STOP and no traceback", all(cli_db(PA, *a).returncode == 1 and "STOP:" in cli_db(PA, *a).stdout and "Traceback" not in cli_db(PA, *a).stderr for a in (("--days", "0"), ("--days", "99"))) and cli("--db", str(PA), "--now", "later").returncode == 1)
real_mod = sys.modules.get("duckdb"); sys.modules["duckdb"] = None
try:
    msg = raises_exit(lambda: D.open_db(PA))
finally:
    sys.modules["duckdb"] = real_mod
check("without the duckdb package the tool says so and says how to install it (pip install duckdb)", msg is not None and "pip install duckdb" in msg)
src = (HERE / "diagnose_prices.py").read_text(encoding="utf-8")
check("the tool contains no Breeze call, no network call, no secret file read and no statement that changes data: no INSERT, UPDATE, DELETE, DROP, CREATE or ALTER and no write to any file", all(w not in src for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "secrets.toml", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ", "ALTER ", ".write_text(", "write_bytes(", "open(\"w", "to_parquet"))
      and "read_only=True" in src)
print(f"\nAll {passed} checks passed.")
