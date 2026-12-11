"""Offline test of scripts/candle_watch.py. No network, no Breeze, no secrets, and your real database is never opened: every database here is a small synthetic one in a temporary folder.

The databases are created with the real `duckdb` package when it is installed (on your machine); otherwise a SQLite stand-in is used, and the first line of output says which engine ran. Every check
runs on both engines (none is skipped for either), so the number of checks is the same everywhere. The one thing a Windows machine does differently - writing the csv file - is covered by checks on
the exact bytes of the file."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import candle_watch as W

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s27_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def D(n): return date(2026, 12, n)
def T(n, hh, mm=0, ss=0): return datetime(2026, 12, n, hh, mm, ss)
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def state_of(path):
    """W.read_state on a read-only connection; a crash inside the tool becomes an empty state with a 'crashed' error so the check using it FAILS by name."""
    try:
        con = duckdb.connect(str(path), read_only=True)
        try:
            return W.read_state(con)
        finally:
            con.close()
    except Exception as e:                                           # noqa: BLE001
        return {"newest_cash": "(crashed)", "cash_instruments": -1, "newest_futures": "(crashed)", "as_of": "(crashed)", "last_rows": None, "errors": [f"crashed: {type(e).__name__}: {str(e)[:60]}"]}
def lines_of(fn):
    out = []
    fn(out.append)
    return "\n".join(out)

# ================================================================ a synthetic database
def make_db(path, newest=D(9), n_inst=6, futures=D(9), downloads=((T(9, 16, 35), 224, "ok"),), five_min_on=D(10), no_log=False, no_futures=False, newest_n=None, dup_newest=False):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if Path(path).exists(): Path(path).unlink()
    con = duckdb.connect(str(path))
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, close DOUBLE)')
    rows = []
    for dd in range(1, newest.day + 1):
        day = D(dd)
        if day.weekday() >= 5: continue
        for i in range(n_inst if (newest_n is None or dd != newest.day) else newest_n):
            rows.append((f"S{i:02d}", "1day", datetime(2026, 12, dd), 100.0 + i))
            if dup_newest and dd == newest.day:
                rows.append((f"S{i:02d}", "1day", datetime(2026, 12, dd), 100.0 + i))
    if five_min_on:
        rows.append(("S00", "5minute", datetime(five_min_on.year, five_min_on.month, five_min_on.day, 9, 45), 1.0))   # an intraday row on a NEWER day: it must not count
    con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", rows)
    if not no_futures:
        con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, trade_date DATE, close DOUBLE)")
        con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?)", [("S00", D(dd), 1.0) for dd in range(1, futures.day + 1) if D(dd).weekday() < 5])
    if not no_log:
        con.execute("CREATE TABLE collection_log (id INTEGER, job VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP, status VARCHAR, rows_written BIGINT, message VARCHAR)")
        con.executemany("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?, ?)", [(i, "download_history", f, f, st, n, "x") for i, (f, n, st) in enumerate(downloads, 1)])
    con.close()
    return Path(path)

# ================================================================ 1. small helpers
check("parse_day reads a date, a timestamp and a string and gives None for rubbish", lambda: W.parse_day("2026-12-09") == D(9) and W.parse_day("2026-12-09 16:35:00.5") == D(9) and all(W.parse_day(x) is None for x in (None, "", "x", "2026-13-40", 5)))
check("parse_dt reads a datetime, 'YYYY-MM-DD HH:MM:SS', with fractions of a second (6 digits and others), with a 'T', and with minutes only; rubbish and empty give None; a time zone is dropped",
      lambda: W.parse_dt(T(9, 16, 35)) == T(9, 16, 35) and W.parse_dt("2026-12-09 16:35:12") == T(9, 16, 35, 12) and W.parse_dt("2026-12-09 16:12:32.553616") == datetime(2026, 12, 9, 16, 12, 32, 553616)
      and W.parse_dt("2026-12-09T16:35") == T(9, 16, 35) and W.parse_dt("2026-12-09 16:35:12.5") is not None and all(W.parse_dt(x) is None for x in (None, "", "soon", "2026-13-40 10:00"))
      and W.parse_dt(datetime(2026, 12, 9, 16, 35, tzinfo=__import__("datetime").timezone.utc)) == T(9, 16, 35))
check("expected_day follows the 16:00 rule of download_history: 15:59 gives yesterday, 16:00 gives today, Monday morning gives Friday, a weekend gives Friday", lambda: W.expected_day(T(10, 15, 59)) == D(9) and W.expected_day(T(10, 16, 0)) == D(10) and W.expected_day(T(7, 9, 0)) == date(2026, 12, 4) and W.expected_day(T(12, 20)) == D(11) and W.expected_day(T(13, 8)) == D(11))
check("display helpers: a day shows its weekday, a missing day says none, a missing time says unknown; spans are minutes below two hours and hours above", lambda: W.nice_day(D(10)) == "Thu 10 Dec 2026" and W.nice_day(None) == "none" and W.nice_time(T(9, 16, 35)) == "Wed 09 Dec 16:35" and W.nice_time(None) == "unknown"
      and W.span_text(T(9, 16, 35), T(9, 17, 5)) == "30 minute(s)" and W.span_text(T(9, 16, 35), T(9, 21, 4)) == "4.5 hour(s)")
check("identifiers are quoted with doubled quotes", lambda: W.qi("interval") == '"interval"' and W.qi('a"b') == '"a""b"')

# ================================================================ 2. reading the database
P1 = make_db(TMP / "p1" / "bzw.duckdb")
st = state_of(P1)
check("READING: newest daily candle is 9 Dec with 6 instruments; the 5-minute row stored for 10 Dec is NOT counted; newest futures candle 9 Dec; the data was last asked for at 16:35 on 9 Dec with 224 rows; no errors",
      lambda: st["newest_cash"] == D(9) and st["cash_instruments"] == 6 and st["newest_futures"] == D(9) and st["as_of"] == T(9, 16, 35) and st["last_rows"] == 224 and st["errors"] == [])
P2 = make_db(TMP / "p2" / "bzw.duckdb", downloads=((T(9, 16, 10), 224, "ok"), (T(9, 18, 40), 0, "error"), (T(9, 20, 5), 0, "failed"), (T(9, 17, 0), 7, "OK")))
st2 = state_of(P2)
check("ONLY A SUCCESSFUL download_history RUN COUNTS as the time the data was asked for: of four logged runs the newest finished ones at 20:05 and 18:40 failed, so the newest OK one (17:00, written 'OK' in capitals) is used", lambda: st2["as_of"] == T(9, 17, 0) and st2["last_rows"] == 7)
P3 = make_db(TMP / "p3" / "bzw.duckdb", no_log=True)
st3 = state_of(P3)
check("NO DOWNLOAD LOG: the candle facts are still read, the time the data was asked for is unknown, and the reason is listed - nothing crashes", lambda: st3["newest_cash"] == D(9) and st3["as_of"] is None and any("download log" in e for e in st3["errors"]))
P4 = make_db(TMP / "p4" / "bzw.duckdb", no_futures=True)
st4 = state_of(P4)
check("NO FUTURES TABLE: the cash facts and the log are still read; the futures date is unknown and the reason is listed", lambda: st4["newest_cash"] == D(9) and st4["newest_futures"] is None and st4["as_of"] == T(9, 16, 35) and any("futures" in e for e in st4["errors"]))
st_part = state_of(make_db(TMP / "part" / "bzw.duckdb", newest_n=4))
st_dup = state_of(make_db(TMP / "dup" / "bzw.duckdb", newest_n=4, dup_newest=True))
check("THE INSTRUMENT COUNT IS FOR THE NEWEST DAY ONLY: when earlier days have 6 instruments but the newest day has 4 (a partly published day), the count is 4, not 6", lambda: st_part["newest_cash"] == D(9) and st_part["cash_instruments"] == 4)
check("THE INSTRUMENT COUNT IS DISTINCT INSTRUMENTS: with every row of the newest day stored twice (8 rows, 4 instruments) the count is still 4", lambda: st_dup["cash_instruments"] == 4)
P5 = TMP / "p5" / "bzw.duckdb"; P5.parent.mkdir(); c5 = duckdb.connect(str(P5)); c5.execute("CREATE TABLE other (a INTEGER)"); c5.close()
st5 = state_of(P5)
check("A DATABASE WITH NONE OF THE TABLES gives an empty state with three reasons, not an exception", lambda: st5["newest_cash"] is None and st5["cash_instruments"] == 0 and st5["as_of"] is None and len(st5["errors"]) == 3)
before = md5(P1)
state_of(P1)
check("READ ONLY: reading the state leaves the database byte for byte unchanged", lambda: md5(P1) == before)
class Boom(Exception): pass
real_connect = duckdb.connect
duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(Boom("IO Error: Could not set lock on file X: Conflicting lock is held in python.exe (PID 1)"))
try:
    try:
        W.open_ro(P1); m_lock = None
    except W.WatchError as e:
        m_lock = str(e)
finally:
    duckdb.connect = real_connect
duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(Boom("something else went wrong"))
try:
    try:
        W.open_ro(P1); m_other = None
    except W.WatchError as e:
        m_other = str(e)
finally:
    duckdb.connect = real_connect
check("A LOCK in the engine's own words becomes a plain message (close the workspace and run again) with no raw engine text; any other open failure says it could not be opened and gives the type", lambda: "another program has the database open" in m_lock and "Conflicting" not in m_lock and "could not be opened read-only (Boom" in m_other)
def no_db():
    try:
        W.open_ro(TMP / "nowhere.duckdb")
    except W.WatchError as e:
        return str(e)
real_mod = sys.modules.get("duckdb"); sys.modules["duckdb"] = None
try:
    try:
        W.open_ro(P1); m_nopkg = None
    except W.WatchError as e:
        m_nopkg = str(e)
finally:
    sys.modules["duckdb"] = real_mod
check("a database file that does not exist: 'there is no database at ...'; without the duckdb package: 'pip install duckdb'", lambda: "there is no database at" in (no_db() or "") and "pip install duckdb" in (m_nopkg or ""))

# ================================================================ 3. the recorded table: exact bytes
CSV = folder("csv") / "candle_watch.csv"
row1 = W.make_row({"as_of": T(9, 16, 35), "newest_cash": D(9), "cash_instruments": 224, "newest_futures": D(9), "last_rows": 224, "errors": []}, T(10, 19, 2, 7), "ran ok")
W.append_row(CSV, row1)
raw1 = CSV.read_bytes()
check("THE CSV'S EXACT BYTES: a header and one row, every line ends with the csv module's own CR LF and never CR CR LF (the Windows trap: opening a csv file in text mode without newline='' doubles the CR)",
      lambda: raw1 == b"observed_at,as_of,newest_cash,cash_instruments,newest_futures,last_download_rows,fetch,note\r\n2026-12-10 19:02:07,2026-12-09 16:35:00,2026-12-09,224,2026-12-09,224,ran ok,\r\n" and b"\r\r\n" not in raw1)
W.append_row(CSV, W.make_row({"as_of": None, "newest_cash": None, "cash_instruments": 0, "newest_futures": None, "last_rows": None, "errors": []}, T(10, 21, 1), "no", "note, with a comma and \"quotes\""))
rows = W.read_rows(CSV)
check("a second row is appended without a second header; reading gives both rows oldest first with real dates, blanks as None, and a note with a comma and quotes survives intact", lambda: len(rows) == 2 and CSV.read_bytes().count(b"observed_at") == 1 and rows[0]["as_of"] == T(9, 16, 35) and rows[0]["newest_cash"] == D(9) and rows[0]["cash_instruments"] == 224
      and rows[1]["as_of"] is None and rows[1]["newest_cash"] is None and rows[1]["note"] == 'note, with a comma and "quotes"')
shutil.copy(CSV, TMP / "csv" / "copy.csv")
check("a file saved by Excel or Notepad with a byte-order mark, and with plain LF line ends, reads the same", lambda: (lambda p: (p.write_bytes(b"\xef\xbb\xbf" + CSV.read_bytes().replace(b"\r\n", b"\n")), [r["observed_at"] for r in W.read_rows(p)])[1])(TMP / "csv" / "bom.csv") == [T(10, 19, 2, 7), T(10, 21, 1)])
bad = TMP / "csv" / "bad.csv"; bad.write_bytes(b"observed_at,as_of,newest_cash\r\nnot a time,x,y\r\n2026-12-10 19:00:00,2026-12-09 16:35:00,2026-12-09\r\n\r\n,,\r\n")
check("A DAMAGED CSV never crashes: lines whose time can not be read are skipped, a short line is read with blanks, an empty file and a missing file give an empty list", lambda: [r["observed_at"] for r in W.read_rows(bad)] == [T(10, 19, 0)] and W.read_rows(TMP / "csv" / "none.csv") == [] and (lambda p: (p.write_bytes(b""), W.read_rows(p))[1])(TMP / "csv" / "empty.csv") == [])
check("the rows are sorted by the time they were recorded even when the file is not (a hand edit)", lambda: (lambda p: (p.write_bytes(b"observed_at,as_of,newest_cash\r\n2026-12-10 21:00:00,,\r\n2026-12-10 19:00:00,,\r\n"), [r["observed_at"].hour for r in W.read_rows(p)])[1])(TMP / "csv" / "unsorted.csv") == [19, 21])
check("append_row creates the folder when it does not exist, and writes the header again if the file is empty", lambda: (lambda p: (W.append_row(p, row1), (p.parent / "x" / "y").exists() or p.exists())[1])(TMP / "newfolder" / "deeper" / "w.csv") and (lambda p: (p.write_bytes(b""), W.append_row(p, row1), p.read_bytes().startswith(b"observed_at"))[2])(TMP / "csv" / "empty2.csv"))

# ================================================================ 4. the measurement
def R(obs, as_of, newest, n=224): return {"observed_at": obs, "as_of": as_of, "newest_cash": newest, "cash_instruments": n, "newest_futures": None, "last_download_rows": None, "fetch": "", "note": ""}
rows_a = [R(T(9, 16, 40), T(9, 16, 35), D(8)), R(T(9, 19, 2), T(9, 19, 0), D(8)), R(T(9, 21, 5), T(9, 21, 3), D(9)), R(T(10, 8, 31), T(10, 8, 30), D(9))]
wa = W.windows(rows_a)
check("THE WINDOW: 8 Dec's candle was already there at the first look (no earlier look shows it missing); 9 Dec's candle was NOT there when the data was asked for at 19:00 and WAS there at 21:03: published in that window",
      lambda: [w["day"] for w in wa] == [D(8), D(9)] and wa[0]["absent_as_of"] is None and wa[0]["present_as_of"] == T(9, 16, 35) and wa[1]["absent_as_of"] == T(9, 19, 0) and wa[1]["present_as_of"] == T(9, 21, 3))
check("the window is about when the data was ASKED FOR (as_of), not when the person looked (observed_at): the 19:02 look and the 21:05 look give 19:00 and 21:03", lambda: wa[1]["absent_as_of"] != T(9, 19, 2) and wa[1]["present_as_of"] != T(9, 21, 5))
rows_b = rows_a + [R(T(10, 8, 33), T(10, 8, 30), D(9))]
check("a repeated look with the same fetch time changes nothing", lambda: W.windows(rows_b) == wa)
rows_c = [R(T(9, 16, 40), T(9, 16, 35), D(8)), R(T(9, 17, 0), T(9, 16, 59), D(8)), R(T(9, 18, 0), T(9, 17, 59), D(8)), R(T(9, 19, 0), T(9, 18, 59), D(9)), R(T(9, 21, 0), T(9, 20, 59), D(9))]
wc = [w for w in W.windows(rows_c) if w["day"] == D(9)][0]
check("THE WINDOW NARROWS WITH MORE LOOKS: with fetches at 16:35, 16:59, 17:59 (missing) and 18:59 (there), the window is 17:59 to 18:59, the LATEST fetch that missed it and the EARLIEST that had it", lambda: wc["absent_as_of"] == T(9, 17, 59) and wc["present_as_of"] == T(9, 18, 59))
rows_d = [R(T(10, 9, 0), None, D(9)), R(T(10, 9, 5), T(10, 9, 3), None), R(T(10, 9, 6), T(10, 9, 3), D(9))]
check("lines without a fetch time, or without a candle date, are ignored by the measurement (they say nothing about when the provider was asked)", lambda: [w["day"] for w in W.windows(rows_d)] == [D(9)] and W.windows([]) == [] and W.windows([R(T(10, 9), None, None)]) == [])
rows_e = [R(T(9, 16, 40), T(9, 16, 35), D(9)), R(T(9, 15, 0), T(9, 15, 30), D(8))]
check("ORDER IN THE FILE DOES NOT MATTER and an inconsistent look (a fetch AFTER the day arrived that does not have it) is not used as a lower bound: 9 Dec seen at 16:35; a look 'without 9 Dec' at 15:30 is a valid lower bound, one at 17:00 would be ignored",
      lambda: [w for w in W.windows(rows_e) if w["day"] == D(9)][0]["absent_as_of"] == T(9, 15, 30) and [w for w in W.windows(rows_e + [R(T(9, 17, 5), T(9, 17, 0), D(8))]) if w["day"] == D(9)][0]["absent_as_of"] == T(9, 15, 30))
check("EACH LATER DAY INCLUDES THE EARLIER ONES: seeing 10 Dec as the newest means 9 Dec was there too (>=): a look showing only 10 Dec at 21:00 gives 9 Dec a 'present' time of 21:00 if nothing earlier showed it", lambda: [w for w in W.windows([R(T(10, 21, 5), T(10, 21, 0), D(10))]) if w["day"] == D(10)][0]["present_as_of"] == T(10, 21, 0))
same_t = T(9, 19, 0)
w_same = [w for w in W.windows([R(T(9, 19, 1), same_t, D(8)), R(T(9, 19, 2), same_t, D(9))]) if w["day"] == D(9)][0]
check("A MISS AT THE SAME INSTANT AS THE SIGHTING IS NOT A MISS: two looks with the identical fetch time, one without 9 Dec and one with it, give no 'absent' time (the strict rule: a miss must come strictly before the sighting)", lambda: w_same["absent_as_of"] is None and w_same["present_as_of"] == same_t)
w_inc = [w for w in W.windows([R(T(10, 10, 1), T(10, 10, 0), D(10)), R(T(10, 12, 1), T(10, 12, 0), D(9))]) if w["day"] == D(9)][0]
check("A CANDLE DOES NOT DISAPPEAR: if 10 Dec was seen at 10:00 and a later look (restored data?) shows 9 Dec as newest at 12:00, 9 Dec still counts as present from 10:00 (seeing a later day proves the earlier one was there)", lambda: w_inc["present_as_of"] == T(10, 10, 0))
# pending status
rows_p = [R(T(10, 16, 40), T(10, 16, 35), D(9)), R(T(10, 19, 2), T(10, 19, 0), D(9))]
sp = W.pending_status(rows_p, D(10))
check("WAITING: 10 Dec has not been seen: the status is 'missing', with the latest time the data was asked for (19:00) and the newest day stored (9 Dec)", lambda: sp["state"] == "missing" and sp["latest_as_of"] == T(10, 19, 0) and sp["newest"] == D(9))
check("the wanted day seen: 'seen' with its window; a NEWER day already stored: 'seen_later'; nothing usable recorded: 'unknown'", lambda: W.pending_status(rows_a, D(9))["state"] == "seen" and W.pending_status(rows_a, D(8))["state"] == "seen" and W.pending_status(rows_a + [R(T(11, 9), T(11, 8, 59), D(11))], D(10))["state"] == "seen_later"
      and W.pending_status([], D(10))["state"] == "unknown" and W.pending_status([R(T(10, 9), None, D(9))], D(10))["state"] == "unknown")

# ================================================================ 5. what is printed
tbl = lines_of(lambda o: W.render_table(rows_a, o))
check("THE TABLE: one line per look with the weekday, the time asked for, the newest candle and the instrument count; an unknown fetch time reads 'unknown'; no rows says so", lambda: tbl.count("\n") == 4 and "Wed 09 Dec 16:40" in tbl and "Wed 09 Dec 16:35" in tbl and "Tue 08 Dec 2026" in tbl and "Wed 09 Dec 2026" in tbl and "224" in tbl
      and "unknown" in lines_of(lambda o: W.render_table([R(T(10, 9), None, D(9))], o)) and "(nothing recorded yet)" in lines_of(lambda o: W.render_table([], o)))
wt = lines_of(lambda o: W.render_windows(rows_a, D(9), o))
check("THE WINDOWS TEXT says in plain words: 8 Dec was already there at the first look and its time of arrival is not known; 9 Dec was NOT there at 19:00 and was there at 21:03, so it was published at some point in those 2.0 hour(s); and that 9 Dec has arrived",
      lambda: "Tue 08 Dec 2026: was already there when the data was asked for at Wed 09 Dec 16:35" in wt and "when it appeared is not known yet" in wt and "Wed 09 Dec 2026: NOT there when the data was asked for at Wed 09 Dec 19:00, there at Wed 09 Dec 21:03" in wt and "so it was published at some point in those 2.0 hour(s)." in wt and "arrived" in wt)
wm = lines_of(lambda o: W.render_windows(rows_p, D(10), o))
check("WAITING TEXT: 'Waiting for Thu 10 Dec 2026: not there yet as of the last fetch (Thu 10 Dec 19:00; newest stored is Wed 09 Dec 2026). Fetch again later with --fetch.'", lambda: "Waiting for Thu 10 Dec 2026: not there yet as of the last fetch (Thu 10 Dec 19:00; newest stored is Wed 09 Dec 2026). Fetch again later with --fetch." in wm)
check("with nothing timeable the text says every line needs a 'data asked for' time; the 'seen later' and 'unknown' statuses each have their own sentence", lambda: "needs a 'data asked for' time" in lines_of(lambda o: W.render_windows([R(T(10, 9), None, D(9))], D(10), o)) and "a newer day is already stored" in lines_of(lambda o: W.render_windows(rows_a + [R(T(11, 9), T(11, 8, 59), D(11))], D(10), o))
      and "nothing recorded to tell yet" in lines_of(lambda o: W.render_windows([], D(10), o)))

# ================================================================ 6. the command line: observe, report, fetch
DATA = folder("run") / "data"; DATA.mkdir()
PR = make_db(DATA / "bzw.duckdb", newest=D(9), downloads=((T(9, 16, 35), 224, "ok"),))
def run_main(*args, now=T(10, 19, 2), runner=None):
    out = []
    try:
        code = W.main(list(args), out=out.append, now=now, runner=runner, clock=lambda: now - timedelta(minutes=2))
    except BaseException as e:                                       # noqa: BLE001
        code = -99
        out.append(f"(the tool crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, "\n".join(out)
dbhash = md5(PR)
c1, t1 = run_main("--db", str(PR), "--data", str(DATA))
check("OBSERVE: records one line, prints what was found (newest daily candle Wed 09 Dec with 6 instruments, futures Wed 09 Dec, the data last asked for at Wed 09 Dec 16:35), the table, the windows, and that 10 Dec is still being waited for (it is 19:02 on 10 Dec); exit 0",
      lambda: c1 == 0 and "newest daily candle Wed 09 Dec 2026 (6 instruments)" in t1 and "newest futures candle Wed 09 Dec 2026" in t1 and "last asked for at Wed 09 Dec 16:35" in t1 and "Waiting for Thu 10 Dec 2026" in t1 and len(W.read_rows(DATA / "candle_watch.csv")) == 1)
check("OBSERVE changes nothing but the csv: the database is byte for byte the same; the csv is in data/candle_watch.csv", lambda: md5(PR) == dbhash and (DATA / "candle_watch.csv").exists() and sorted(p.name for p in DATA.iterdir()) == ["bzw.duckdb", "candle_watch.csv"])
c2, t2 = run_main("--db", str(PR), "--data", str(DATA), now=T(10, 21, 1))
check("OBSERVE again appends a second line (two lines, one header); the file is never overwritten", lambda: c2 == 0 and len(W.read_rows(DATA / "candle_watch.csv")) == 2 and (DATA / "candle_watch.csv").read_bytes().count(b"observed_at") == 1)
c3, t3 = run_main("report", "--db", str(PR), "--data", str(DATA))
size_before = (DATA / "candle_watch.csv").stat().st_size
c4, t4 = run_main("report", "--db", str(PR), "--data", str(DATA))
check("REPORT prints the recorded table and the windows, records nothing (the file size is unchanged), and works even when the database does not exist", lambda: c3 == 0 and "Recorded observations in" in t3 and t3.count("Wed 09 Dec 2026") >= 2 and (DATA / "candle_watch.csv").stat().st_size == size_before
      and run_main("report", "--db", str(TMP / "nothere.duckdb"), "--data", str(DATA))[0] == 0)
check("REPORT with nothing recorded says so (exit 0), and an --expect date changes which day it waits for", lambda: "(nothing recorded yet)" in run_main("report", "--data", str(folder("emptydata")))[1] and "Waiting for Fri 11 Dec 2026" in run_main("report", "--data", str(DATA), "--expect", "2026-12-11")[1])
# fetching
calls = []
def good_runner(cmd): calls.append(cmd); return 0
def bad_runner(cmd): calls.append(cmd); return 3
def ctrl_c(cmd): raise KeyboardInterrupt()
(DATA / "scripts").mkdir(exist_ok=True)
root_fetch = folder("fetchroot"); (root_fetch / "scripts").mkdir(); (root_fetch / "scripts" / "download_history.py").write_text("print('x')\n"); (root_fetch / "data").mkdir()
PF = make_db(root_fetch / "data" / "bzw.duckdb")
cf, tf = run_main("--fetch", "--root", str(root_fetch), "--db", str(PF), runner=good_runner)
check("FETCH runs download_history.py FIRST (before the database is read) with the same Python, exactly once, from the project folder, and says it ran ok; then it records the observation with 'ran ok' in the fetch column",
      lambda: cf == 0 and len(calls) == 1 and calls[0][0] == sys.executable and calls[0][-1].endswith("download_history.py") and "download_history.py: ran ok" in tf and W.read_rows(root_fetch / "data" / "candle_watch.csv")[0]["fetch"] == "ran ok")
calls.clear()
cb, tb = run_main("--fetch", "--root", str(root_fetch), "--db", str(PF), runner=bad_runner)
check("A FAILED FETCH is reported (exit 2, 'failed (exit code 3)'), and the observation is STILL recorded with that note, so the table shows the failed attempt", lambda: cb == 2 and "failed (exit code 3)" in tb and [r["fetch"] for r in W.read_rows(root_fetch / "data" / "candle_watch.csv")][-1] == "failed (exit code 3)")
cc, tc = run_main("--fetch", "--root", str(root_fetch), "--db", str(PF), runner=ctrl_c)
check("CTRL+C DURING THE FETCH is caught: 'stopped with Ctrl+C' is shown and recorded, there is no traceback, and the observation is still taken; the exit code is 2 because the fetch did not finish", lambda: cc == 2 and "stopped with Ctrl+C" in tc and "Traceback" not in tc and [r["fetch"] for r in W.read_rows(root_fetch / "data" / "candle_watch.csv")][-1] == "stopped with Ctrl+C")
ORDER_ROOT = folder("orderroot"); (ORDER_ROOT / "scripts").mkdir(); (ORDER_ROOT / "scripts" / "download_history.py").write_text("print('x')\n"); (ORDER_ROOT / "data").mkdir()
ODB = ORDER_ROOT / "data" / "bzw.duckdb"; make_db(ODB, newest=D(9), downloads=((T(9, 16, 35), 224, "ok"),))
def fetching_runner(cmd):
    make_db(ODB, newest=D(10), downloads=((T(11, 8, 31), 224, "ok"),))            # the download 'stores' 10 Dec's candles while it runs
    return 0
co, to = run_main("--fetch", "--root", str(ORDER_ROOT), "--db", str(ODB), now=T(11, 8, 32), runner=fetching_runner)
ro_ = W.read_rows(ORDER_ROOT / "data" / "candle_watch.csv")
check("THE FETCH COMES BEFORE THE READING: a download that stores 10 Dec's candles while it runs is reflected in the line recorded right after it (newest candle 10 Dec, data asked for at 08:31) - not the state from before the fetch", lambda: co == 0 and len(ro_) == 1 and ro_[0]["newest_cash"] == D(10) and ro_[0]["as_of"] == T(11, 8, 31) and "newest daily candle Thu 10 Dec 2026" in to)
UNLOGGED_ROOT = folder("unlogged"); (UNLOGGED_ROOT / "scripts").mkdir(); (UNLOGGED_ROOT / "scripts" / "download_history.py").write_text("print('x')\n"); (UNLOGGED_ROOT / "data").mkdir()
UDB = make_db(UNLOGGED_ROOT / "data" / "bzw.duckdb", newest=D(9), downloads=((T(9, 16, 35), 224, "ok"),))
cu, tu = run_main("--fetch", "--root", str(UNLOGGED_ROOT), "--db", str(UDB), now=T(10, 19, 2), runner=good_runner)
ru = W.read_rows(UNLOGGED_ROOT / "data" / "candle_watch.csv")
check("A FETCH THE DATABASE'S LOG DOES NOT SHOW: the log's newest run is from yesterday 16:35 (before this fetch began at 19:00), so the time this fetch STARTED is recorded as the time the data was asked for, the line says so, and the window can therefore not be pinned to yesterday's run", lambda: cu == 0 and ru[0]["as_of"] == T(10, 19, 0) and "download_history left no finished log entry" in ru[0]["note"])
cuf, tuf = run_main("--fetch", "--root", str(UNLOGGED_ROOT), "--db", str(UDB), now=T(10, 21, 2), runner=bad_runner)
ruf = W.read_rows(UNLOGGED_ROOT / "data" / "candle_watch.csv")
check("a FAILED fetch does NOT replace the log's time with the clock (a failed fetch asked nothing reliable): the recorded time stays the log's 16:35 and there is no such note", lambda: ruf[-1]["as_of"] == T(9, 16, 35) and "left no finished log entry" not in ruf[-1]["note"])
cuo, tuo = run_main("--root", str(UNLOGGED_ROOT), "--db", str(UDB), now=T(10, 22, 2))
ruo = W.read_rows(UNLOGGED_ROOT / "data" / "candle_watch.csv")
check("without --fetch the time is always the log's, never the clock's", lambda: ruo[-1]["as_of"] == T(9, 16, 35) and ruo[-1]["fetch"] == "no")
cn, tn = run_main("--fetch", "--root", str(folder("noscript")), "--db", str(PF), runner=good_runner)
check("--fetch without scripts/download_history.py is a plain STOP (exit 1) naming the script, and nothing is recorded", lambda: cn == 1 and "scripts/download_history.py was not found" in tn and not (TMP / "noscript" / "data" / "candle_watch.csv").exists())
check("--fetch with 'report' is refused; a bad --expect is refused; both with a plain STOP and exit 1", lambda: run_main("report", "--fetch", "--data", str(DATA))[0] == 1 and "STOP" in run_main("report", "--fetch", "--data", str(DATA))[1] and run_main("--expect", "tomorrow", "--db", str(PR), "--data", str(DATA))[0] == 1)
cl_, tl = run_main("--db", str(TMP / "nowhere.duckdb"), "--data", str(DATA))
check("a database that does not exist: STOP 'there is no database' (exit 1) and nothing is recorded", lambda: cl_ == 1 and "STOP: there is no database" in tl and len(W.read_rows(DATA / "candle_watch.csv")) == 2)
junk = TMP / "junk.duckdb"; junk.write_bytes(b"this is not a database" * 100)
cj, tj = run_main("--db", str(junk), "--data", str(DATA))
check("a file that is not a database gives a plain STOP (exit 1), never a traceback, and nothing is recorded", lambda: cj == 1 and "STOP:" in tj and "Traceback" not in tj and len(W.read_rows(DATA / "candle_watch.csv")) == 2)
c_nt, t_nt = run_main("--db", str(P5), "--data", str(DATA))
check("A DATABASE THAT HAS NONE OF THE EXPECTED TABLES (not this project's database) is refused the same way: STOP, exit 1, 'Nothing was recorded', and the csv still has its 2 lines", lambda: c_nt == 1 and "none of the facts this tool needs could be read" in t_nt and "Nothing was recorded" in t_nt and len(W.read_rows(DATA / "candle_watch.csv")) == 2)
PNL = make_db(DATA / "nolog.duckdb", no_log=True)
cnl, tnl = run_main("--db", str(PNL), "--data", str(DATA), now=T(10, 22, 0))
check("A DATABASE WITHOUT THE DOWNLOAD LOG is recorded anyway, with the reason in the note and a line telling the user this observation can not be used to time a candle", lambda: cnl == 0 and "can not be used to time a candle" in tnl and "download log" in W.read_rows(DATA / "candle_watch.csv")[-1]["note"])

# ================================================================ 7. the whole story, over a simulated evening, through the real command
STORY = folder("story"); (STORY / "scripts").mkdir(); (STORY / "scripts" / "download_history.py").write_text("print('x')\n"); (STORY / "data").mkdir()
SDB = STORY / "data" / "bzw.duckdb"
def set_state(newest, fetched_at):
    make_db(SDB, newest=newest, downloads=((fetched_at, 224, "ok"),))
def step(newest, fetched_at, obs):
    set_state(newest, fetched_at)
    return run_main("--fetch", "--root", str(STORY), "--db", str(SDB), "--data", str(STORY / "data"), now=obs, runner=good_runner)
s1_ = step(D(9), T(10, 16, 40), T(10, 16, 41))
s2_ = step(D(9), T(10, 19, 1), T(10, 19, 2))
s3_ = step(D(9), T(10, 21, 2), T(10, 21, 3))
c_last, t_last = step(D(10), T(11, 8, 31), T(11, 8, 32))
check("THE WHOLE STORY: fetches at 16:40, 19:01 and 21:02 on 10 Dec find only 9 Dec; the one at 08:31 next morning finds 10 Dec. The final report says 10 Dec was NOT there at 21:02 and was there at 08:31: published overnight, in those 11.5 hours",
      lambda: c_last == 0 and "Thu 10 Dec 2026: NOT there when the data was asked for at Thu 10 Dec 21:02, there at Fri 11 Dec 08:31, so it was published at some point in those 11.5 hour(s)." in t_last and len(W.read_rows(STORY / "data" / "candle_watch.csv")) == 4)
check("...and while it was missing, each earlier run said so: the 19:02 and 21:03 runs name the wanted day (Thu 10 Dec) as 'not there yet' with the fetch time they just made; the final run does not wait any more",
      lambda: "Waiting for Thu 10 Dec 2026: not there yet as of the last fetch (Thu 10 Dec 19:01;" in s2_[1] and "Waiting for Thu 10 Dec 2026: not there yet as of the last fetch (Thu 10 Dec 21:02;" in s3_[1] and "Waiting for" not in t_last and "arrived" in t_last)
rows_story = W.read_rows(STORY / "data" / "candle_watch.csv")
check("the recorded table of that evening has the four fetch times in order and the newest candle 9, 9, 9, 10 Dec", lambda: [r["as_of"] for r in rows_story] == [T(10, 16, 40), T(10, 19, 1), T(10, 21, 2), T(11, 8, 31)] and [r["newest_cash"] for r in rows_story] == [D(9), D(9), D(9), D(10)] and all(r["fetch"] == "ran ok" for r in rows_story))

# ================================================================ 8. the command line as a real program, and what the tool must not do
def cli(*args):
    e = dict(os.environ); e["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, str(HERE / "candle_watch.py"), *args], capture_output=True, text=True, env=e, encoding="utf-8", errors="replace", timeout=120)
RC = folder("realcli"); (RC / "data").mkdir(); PRC = make_db(RC / "data" / "bzw.duckdb")
r1 = cli("--db", str(PRC), "--data", str(RC / "data")); r2 = cli("report", "--data", str(RC / "data"))
check("RUN AS A REAL COMMAND: observe records and prints (exit 0, no traceback), report prints the table without changing the file, an unknown command is refused by the argument parser (exit 2)", lambda: r1.returncode == 0 and "Recorded at" in r1.stdout and "Traceback" not in r1.stderr and r2.returncode == 0 and "Recorded observations in" in r2.stdout and cli("bogus").returncode == 2)
r3 = cli("--db", str(RC / "missing.duckdb"), "--data", str(RC / "data"))
check("RUN AS A REAL COMMAND: a missing database gives 'STOP: there is no database' and exit 1", lambda: r3.returncode == 1 and "STOP: there is no database" in r3.stdout)
src = (HERE / "candle_watch.py").read_text(encoding="utf-8")
check("the tool contains no Breeze call, no network call, no secrets file read and no SQL that changes data (no INSERT, UPDATE, DELETE, DROP, CREATE, ALTER); its only way to start another program is the single download_history.py call behind --fetch",
      lambda: all(w not in src for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "secrets.toml", "INSERT INTO", "UPDATE ", "DELETE ", "DROP ", "CREATE ", "ALTER ")) and src.count("subprocess.call(") == 1 and "read_only=True" in src and src.count("download_history.py") >= 3)
print(f"\nAll {passed} checks passed.")
