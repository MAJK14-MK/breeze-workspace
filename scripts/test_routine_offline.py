"""Offline test of scripts/routine.py. No network, no Breeze, no secrets, and your real database is never opened: every project here is a small synthetic one in a temporary folder whose Breeze
scripts are FAKES. A fake download_history.py stores the day's candles only when the simulated provider has 'published' them, the fake collect_fno.py logs chains and futures, and so on, so
what is checked is the routine's behaviour: the order of the steps, the gates, the budget guard, the refusals, the exit codes and what is written to its log.

It uses the REAL scripts/evening.py (Step 23) for running steps and for the closing check. The databases are created with the real `duckdb` package when it is installed (on your machine);
otherwise a SQLite stand-in is used and the first line of output says so. Every check runs on both engines, none is skipped, so the number of checks is the same everywhere."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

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
    SHIM_DIR = str(Path(duckdb.__file__).resolve().parent)
    os.environ["PYTHONPATH"] = SHIM_DIR + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")   # the fake step scripts import it too

import evening as EV
import routine as R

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s28_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def D(n): return date(2026, 12, n)
def T(n, hh=0, mm=0, ss=0): return datetime(2026, 12, n, hh, mm, ss)
# 2026-12-07 is a Monday, 08 Tue, 09 Wed, 10 Thu, 11 Fri, 12 Sat, 13 Sun, 14 Mon
def md5(p):
    import hashlib
    return hashlib.md5(Path(p).read_bytes()).hexdigest()
def say_of(fn):
    out = []
    code = fn(out.append)
    return code, "".join(out)


# ================================================================ 1. small helpers
check("parse_dt reads datetimes, 'YYYY-MM-DD HH:MM:SS', fractions of a second, a 'T', minutes only; rubbish gives None", lambda: R.parse_dt("2026-12-11 08:34:19.385615") == datetime(2026, 12, 11, 8, 34, 19, 385615) and R.parse_dt("2026-12-11T08:34") == T(11, 8, 34)
      and R.parse_dt(T(11, 8, 34)) == T(11, 8, 34) and all(R.parse_dt(x) is None for x in (None, "", "soon", "2026-13-40 10:00")))
cases = [(T(11, 8, 30), D(10)), (T(11, 15, 59), D(10)), (T(11, 16, 0), D(11)), (T(11, 23, 59), D(11)), (T(7, 9, 0), date(2026, 12, 4)), (T(12, 8, 30), D(11)), (T(13, 20, 0), D(11)), (T(14, 8, 30), D(11)), (T(14, 16, 0), D(14))]
check("the expected day follows the 16:00 rule of download_history: Friday 08:30 gives Thursday, 15:59 still Thursday, 16:00 gives Friday itself; Monday 08:30 gives Friday; Saturday and Sunday give Friday", lambda: all(R.expected_day(n) == w for n, w in cases))
check("display helpers: weekday and date, 'none', 'unknown', minutes below two hours and hours above, quoted identifiers", lambda: R.nice_day(D(10)) == "Thu 10 Dec 2026" and R.nice_day(None) == "none" and R.nice_time(T(11, 8, 34)) == "Fri 11 Dec 08:34" and R.nice_time(None) == "unknown"
      and R.span_text(T(10, 21, 7, 50), T(11, 8, 34, 19)) == "11.4 hours" and R.span_text(T(10, 21, 0), T(10, 21, 30)) == "30 minute(s)" and R.qi('a"b') == '"a""b"')
check("the budget constants are the documented ones: 5,000 calls a day, a warning from 4,000, and the profiles' normal costs", lambda: R.DAILY_LIMIT == 5000 and R.WARN_FROM == 4000 and R.EVENING_COST == 1000 and R.MORNING_COST == 700 and R.GATE_NOT_READY == 3)

# ================================================================ a synthetic project
FAKE_HEAD = '''
import datetime as _dt, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = json.load(open(os.path.join(ROOT, "world.json")))
open(os.path.join(ROOT, "marks.txt"), "a").write((os.path.basename(__file__) + " " + " ".join(sys.argv[1:])).strip() + "\\n")
import duckdb
if getattr(duckdb, "__version__", "") == "shim":
    import sqlite3
    sqlite3.register_adapter(_dt.date, lambda d: d.isoformat())
    sqlite3.register_adapter(_dt.datetime, lambda d: d.isoformat(" "))
DB = os.path.join(ROOT, "data", "bzw.duckdb")
NOW = _dt.datetime.strptime(W["now"], "%Y-%m-%d %H:%M")
def fail(name):
    if name in W.get("fail", []):
        print("simulated failure of " + name); sys.exit(1)
def day(s): return _dt.datetime.strptime(s, "%Y-%m-%d").date()
def log(con, job, calls, rows, status="ok"):
    n = con.execute("SELECT COALESCE(MAX(id), 0) FROM collection_log").fetchall()[0][0] + 1
    when = NOW + _dt.timedelta(seconds=n)
    con.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?)", [n, job, when, status, rows, calls])
    r = con.execute("SELECT calls FROM api_calls_daily WHERE CAST(day AS VARCHAR) = ?", [NOW.date().isoformat()]).fetchall()
    if r: con.execute("UPDATE api_calls_daily SET calls = ? WHERE CAST(day AS VARCHAR) = ?", [r[0][0] + calls, NOW.date().isoformat()])
    else: con.execute("INSERT INTO api_calls_daily VALUES (?, ?)", [NOW.date(), calls])
def weekdays_after(d, last):
    out, x = [], d + _dt.timedelta(days=1)
    while x <= last:
        if x.weekday() < 5: out.append(x)
        x += _dt.timedelta(days=1)
    return out
'''
FAKES = {
 "download_history.py": '''
fail("download_history")
con = duckdb.connect(DB)
newest = day(con.execute("SELECT MAX(SUBSTR(CAST(ts AS VARCHAR), 1, 10)) FROM candles_cash WHERE CAST(\\"interval\\" AS VARCHAR) = '1day'").fetchall()[0][0])
pub = day(W["published"]); stored = 0
days = weekdays_after(newest, pub)
for d in days:
    n = W.get("partial_inst", W.get("instruments", 6)) if d == days[-1] else W.get("instruments", 6)
    for i in range(n):
        con.execute("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", ["S%02d" % i, "1day", _dt.datetime(d.year, d.month, d.day), 100.0]); stored += 1
if W.get("hist_calls", 225) > 0: log(con, "download_history", W.get("hist_calls", 225), stored)
print("Instruments: 6 | stored", stored)
con.close()
if W.get("break_db"): open(DB, "wb").write(b"this is no longer a database " * 50)
''',
 "collect_fno.py": '''
mode = sys.argv[1] if len(sys.argv) > 1 else "all"
fail("collect_" + mode)
con = duckdb.connect(DB)
if mode == "chains":
    log(con, "collect_chains", 929, W.get("chains_rows", 50928), W.get("chain_status", "ok"))
    print("chains done")
else:
    newest = con.execute("SELECT MAX(SUBSTR(CAST(trade_date AS VARCHAR), 1, 10)) FROM futures_daily").fetchall()[0][0]
    pub = day(W.get("futures_published", W["published"])); stored = 0
    for d in weekdays_after(day(newest), pub):
        for i in range(3):
            con.execute("INSERT INTO futures_daily VALUES (?, ?, ?)", ["S%02d" % i, d, 1.0]); stored += 1
    log(con, "collect_futures", 447, stored)
    print("futures done", stored)
con.close()
''',
 "build_snapshot.py": '''
fail("build_snapshot")
con = duckdb.connect(DB)
cash = con.execute("SELECT MAX(SUBSTR(CAST(ts AS VARCHAR), 1, 10)) FROM candles_cash WHERE CAST(\\"interval\\" AS VARCHAR) = '1day'").fetchall()[0][0]
fut = con.execute("SELECT MAX(SUBSTR(CAST(trade_date AS VARCHAR), 1, 10)) FROM futures_daily").fetchall()[0][0]
con.close()
chain = W.get("chain_day", cash)
data = os.path.join(ROOT, "data")
for sub in ("snapshot", "fno", "outcomes", "signals"): os.makedirs(os.path.join(data, sub), exist_ok=True)
json.dump({"built_at": "x", "dates": {"prices": cash, "futures": fut, "options": chain}}, open(os.path.join(data, "snapshot", "meta.json"), "w"))
json.dump({"strike_days": [chain]}, open(os.path.join(data, "fno", "meta.json"), "w"))
json.dump({"asof": cash}, open(os.path.join(data, "outcomes", "meta.json"), "w"))
open(os.path.join(data, "signals", "signals_%s.parquet" % cash), "wb").write(b"x")
print("snapshot built to", cash, "futures", fut)
''',
 "backup_workspace.py": '''
fail("backup_workspace")
import zipfile, glob
data = os.path.join(ROOT, "data")
sig = sorted(glob.glob(os.path.join(data, "signals", "signals_*.parquet")))
latest = os.path.basename(sig[-1])[len("signals_"):-len(".parquet")] if sig else None
os.makedirs(os.path.join(data, "backups", "workspace"), exist_ok=True)
with zipfile.ZipFile(os.path.join(data, "backups", "workspace", "workspace_backup_%s.zip" % NOW.strftime("%Y%m%d_%H%M%S")), "w") as z:
    z.writestr("manifest.json", json.dumps({"latest_signal_day": latest, "files": []}))
print("backup written")
''',
 "sync_to_hf.py": '''
fail("sync_to_hf")
print("synced")
''',
}
def write_world(root, **kw):
    p = Path(root) / "world.json"
    w = json.loads(p.read_text()) if p.exists() else {}
    w.update(kw)
    p.write_text(json.dumps(w))
def fake_project(name, cash_through=D(9), futures_through=None, used_calls=0, now=T(11, 8, 30), n_inst=6, runs=(), **world):
    root = folder(name)
    (root / "scripts").mkdir(); (root / "data").mkdir()
    shutil.copy(HERE / "routine.py", root / "scripts" / "routine.py")
    shutil.copy(HERE / "evening.py", root / "scripts" / "evening.py")
    for fn, body in FAKES.items():
        (root / "scripts" / fn).write_text(FAKE_HEAD + body, encoding="utf-8")
    con = duckdb.connect(str(root / "data" / "bzw.duckdb"))
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, close DOUBLE)')
    con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, trade_date DATE, close DOUBLE)")
    con.execute("CREATE TABLE collection_log (id INTEGER, job VARCHAR, finished_at TIMESTAMP, status VARCHAR, rows_written BIGINT, calls_used INTEGER)")
    con.execute("CREATE TABLE api_calls_daily (day DATE, calls INTEGER)")
    d = D(1)
    while d <= cash_through:
        if d.weekday() < 5:
            con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", [(f"S{i:02d}", "1day", datetime(d.year, d.month, d.day), 100.0) for i in range(n_inst)])
        d += timedelta(days=1)
    d, ft = D(1), futures_through or cash_through
    while d <= ft:
        if d.weekday() < 5:
            con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?)", [(f"S{i:02d}", d, 1.0) for i in range(3)])
        d += timedelta(days=1)
    if used_calls:
        con.execute("INSERT INTO api_calls_daily VALUES (?, ?)", [now.date(), used_calls])
    for k, (job, when, st, rows, calls) in enumerate(runs, 1):
        con.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?)", [k, job, when, st, rows, calls])
    con.close()
    w = {"now": now.strftime("%Y-%m-%d %H:%M"), "published": cash_through.isoformat(), "instruments": n_inst}
    w.update(world)                                                  # the test may say the provider has published MORE than is stored (or less)
    write_world(root, **w)
    return root
def marks(root):
    p = Path(root) / "marks.txt"
    return p.read_text().splitlines() if p.exists() else []
def db_of(root): return Path(root) / "data" / "bzw.duckdb"
def q_db(root, sql, params=()):
    con = duckdb.connect(str(db_of(root)), read_only=True)
    try:
        return con.execute(sql, list(params)).fetchall()
    finally:
        con.close()
def run(root, profile, *extra, now=T(11, 8, 30)):
    """routine.main in this process, output collected. A crash inside the tool becomes exit code -99 and a 'crashed' line, so the check using it FAILS by name."""
    out = []
    try:
        code = R.main([profile, "--root", str(root), "--db", str(db_of(root)), "--workspace-port", "1", *extra], out=out.append, now=now)
    except BaseException as e:                                       # noqa: BLE001
        code = -99
        out.append(f"(the tool crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, "".join(out)
def set_now(root, now): write_world(root, now=now.strftime("%Y-%m-%d %H:%M"))
def seed_sample_log(path):
    """The twelve rows of YOUR log from 10-11 Dec (the output you pasted), plus the candles that go with them."""
    con = duckdb.connect(str(path))
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, close DOUBLE)')
    con.execute("CREATE TABLE collection_log (id INTEGER, job VARCHAR, finished_at TIMESTAMP, status VARCHAR, rows_written BIGINT, calls_used INTEGER)")
    for dd in (8, 9, 10):
        con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", [(f"I{i:03d}", "1day", datetime(2026, 12, dd), 1.0) for i in range(224)])
    con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", [(f"I{i:03d}", "5minute", datetime(2026, 12, 11, 9, 45), 1.0) for i in range(78)])     # intraday rows on a newer day: never count
    rows = [(30, "collect_futures", "2026-12-11 08:40:32.59389", "ok", 445, 447), (29, "download_history", "2026-12-11 08:34:19.385615", "ok", 224, 225), (28, "collect_futures", "2026-12-10 21:16:55.084031", "ok", 0, 447),
            (27, "download_history", "2026-12-10 21:07:50.111405", "ok", 0, 225), (26, "download_history", "2026-12-10 19:15:19.905865", "ok", 0, 225), (25, "collect_futures", "2026-12-10 19:08:52.962999", "ok", 0, 447),
            (24, "download_history", "2026-12-10 19:02:51.470821", "ok", 0, 225), (23, "collect_futures", "2026-12-10 17:53:03.291122", "ok", 0, 447), (22, "download_history", "2026-12-10 16:48:13.786452", "ok", 0, 225),
            (21, "collect_futures", "2026-12-10 16:45:45.795867", "ok", 0, 447), (20, "collect_chains", "2026-12-10 16:41:18.170185", "ok", 50928, 929), (19, "collect_futures", "2026-12-10 15:59:36.517814", "ok", 444, 447)]
    for r in rows:
        con.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?)", [r[0], r[1], R.parse_dt(r[2]), r[3], r[4], r[5]])
    con.close()

# ================================================================ 2. reading the database
RW = fake_project("reading", cash_through=D(10), futures_through=D(9), used_calls=4064, now=T(11, 8, 30), runs=[("download_history", T(10, 21, 7, 50), "ok", 0, 225)])
con = duckdb.connect(str(db_of(RW)))
con.execute("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", ["S00", "5minute", datetime(2026, 12, 11, 9, 45), 1.0])
con.close()
before = md5(db_of(RW))
con = R.open_ro(db_of(RW))
days = R.cash_days(con, 3); fut = R.futures_newest(con); cd = R.calls_today(con, D(11)); cd_none = R.calls_today(con, D(12)); runs_ = R.read_runs(con, "download_history")
con.close()
check("READING: the newest daily candle is 10 Dec with 6 instruments (the 5-minute row stored for 11 Dec is never counted), the days come newest first, futures end 9 Dec", lambda: days[0] == (D(10), 6) and [d for d, n in days] == [D(10), D(9), D(8)] and fut == D(9))
check("the call count for a day is read from api_calls_daily (4,064 for 11 Dec); a day with no row is 0; a database without that table gives None, not an error", lambda: cd == 4064 and cd_none == 0
      and (lambda p: (lambda c: (c.execute("CREATE TABLE x (a INTEGER)"), c.close()))(duckdb.connect(str(p))) and (lambda c: (R.calls_today(c, D(11)), c.close())[0])(duckdb.connect(str(p), read_only=True)))(TMP / "nocalls.duckdb") is None)
check("download runs are read newest first with a real time, an ok flag, the rows and the calls; another job's runs are not mixed in", lambda: len(runs_) == 1 and runs_[0]["when"] == T(10, 21, 7, 50) and runs_[0]["ok"] and runs_[0]["rows"] == 0 and runs_[0]["calls"] == 225 and R.read_runs(duckdb.connect(str(db_of(RW)), read_only=True), "collect_chains") == [])
con_s = duckdb.connect(str(db_of(RW)))
con_s.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?)", [90, "download_history", datetime(2026, 12, 10, 22, 0), "OK", 5, 10]); con_s.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?)", [91, "download_history", datetime(2026, 12, 10, 22, 5), " ok ", 6, 10]); con_s.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?)", [92, "download_history", datetime(2026, 12, 10, 22, 9), "error", 0, 10]); con_s.close()
before = md5(db_of(RW))                                              # the byte check below is taken after these test writes, and then everything read here must leave it unchanged
runs_s = {r["id"]: r for r in R.read_runs(duckdb.connect(str(db_of(RW)), read_only=True), "download_history")}
check("a run's status is read leniently - 'OK' in capitals and ' ok ' with spaces are ok, 'error' is not - and the newest runs come first", lambda: runs_s[90]["ok"] and runs_s[91]["ok"] and not runs_s[92]["ok"] and [r["id"] for r in R.read_runs(duckdb.connect(str(db_of(RW)), read_only=True), "download_history")][:3] == [92, 91, 90])
check("READ ONLY: reading leaves the database byte for byte unchanged, and read_db closes its connection so that a WRITER can open the database right afterwards (an open connection would block the next script)", lambda: md5(db_of(RW)) == before and R.read_db(db_of(RW), lambda c: 1) == 1
      and (lambda c: (c.execute("INSERT INTO api_calls_daily VALUES (?, ?)", [D(13), 1]), c.close(), True)[2])(duckdb.connect(str(db_of(RW)))))
class SpyCon:
    def __init__(self, real): self.real, self.closed = real, 0
    def execute(self, *a, **k): return self.real.execute(*a, **k)
    def close(self): self.closed += 1; self.real.close()
real_open_ro = R.open_ro
spies = []
def spy_open(db):
    sp = SpyCon(real_open_ro(db)); spies.append(sp); return sp
R.open_ro = spy_open
try:
    R.read_db(db_of(RW), lambda c: 1)
    try:
        R.read_db(db_of(RW), lambda c: (_ for _ in ()).throw(ValueError("fn failed")))
    except ValueError:
        pass
finally:
    R.open_ro = real_open_ro
check("read_db CLOSES its connection every time - after a normal read and after the reading function raised - so the next script can open the database for writing", lambda: len(spies) == 2 and [sp.closed for sp in spies] == [1, 1])
class Boom(Exception): pass
real_connect = duckdb.connect
def failing(msg):
    duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(Boom(msg))
    try:
        try:
            R.open_ro(db_of(RW)); return None
        except R.RoutineError as e:
            return str(e)
    finally:
        duckdb.connect = real_connect
m_lock, m_other = failing("IO Error: Could not set lock on file X: Conflicting lock is held in python.exe (PID 1)"), failing("something else went wrong")
real_mod = sys.modules.get("duckdb"); sys.modules["duckdb"] = None
try:
    try:
        R.open_ro(db_of(RW)); m_nopkg = None
    except R.RoutineError as e:
        m_nopkg = str(e)
finally:
    sys.modules["duckdb"] = real_mod
def no_db():
    try:
        R.open_ro(TMP / "nowhere.duckdb")
    except R.RoutineError as e:
        return str(e)
check("A LOCK in the engine's own words becomes 'another program has the database open ... close it' (no raw engine text); another open failure gives its type; a missing database and a missing duckdb package each have their plain message",
      lambda: "another program has the database open" in m_lock and "Conflicting" not in m_lock and "could not be opened read-only (Boom" in m_other and "there is no database at" in (no_db() or "") and "pip install duckdb" in (m_nopkg or ""))

# ================================================================ 3. the gates
GC = fake_project("gate_c", cash_through=D(9), n_inst=10)
def gate(root, what, expect, db=None):
    out = []
    code = R.main(["gate", what, "--expect", expect.isoformat(), "--db", str(db or db_of(root))], out=out.append)
    return code, "".join(out)
c1, t1 = gate(GC, "candles", D(9))
check("CANDLE GATE OK: the expected day is stored for all 10 instruments: exit 0 and it says so with the day and the count", lambda: c1 == 0 and "Candle check OK: the newest daily candle is Wed 09 Dec 2026 (10 instruments), as expected." in t1)
c2, t2 = gate(GC, "candles", D(10))
check("CANDLE GATE NOT READY: 10 Dec is expected but the newest candle is 9 Dec: exit 3, it names both days, says Breeze has not published it, says nothing was lost and what was not touched, points to 'routine.py when', and gives the holiday way out with the previous weekday (--expect 2026-12-09)",
      lambda: c2 == 3 and "NOT READY: the newest daily candle in the database is Wed 09 Dec 2026, but Thu 10 Dec 2026 is expected" in t2 and "has not published it yet" in t2 and "nothing was lost" in t2 and "futures, the snapshot and the signal log were not touched" in t2
      and "routine.py when" in t2 and "--expect 2026-12-09" in t2)
check("a newer candle than expected is fine (the day after was stored too; the user passed an older --expect): exit 0", lambda: gate(GC, "candles", D(8))[0] == 0)
def partial_db(name, today_n, prev_n=10):
    root = fake_project(name, cash_through=D(9), n_inst=prev_n)
    con = duckdb.connect(str(db_of(root)))
    con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", [(f"S{i:02d}", "1day", datetime(2026, 12, 10), 100.0) for i in range(today_n)])
    con.close()
    return root
for n_today, want in ((9, 0), (8, 3), (10, 0), (5, 3)):
    check(f"BOUNDARY on a partly published day: {n_today} of 10 instruments have 10 Dec's candle (the day before had 10): " + ("accepted (at least 90%)" if want == 0 else "refused: 'only partly published' - signals logged now would miss stocks for good"),
          lambda n_today=n_today, want=want: (lambda r: r[0] == want and (want == 0 or ("only partly published" in r[1] and f"{n_today} instruments have its candle, against 10" in r[1])))(gate(partial_db(f"part{n_today}", n_today), "candles", D(10))))
def dup_db(name):
    root = fake_project(name, cash_through=D(9), n_inst=10)
    con = duckdb.connect(str(db_of(root)))
    for _ in range(2):
        con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", [(f"S{i:02d}", "1day", datetime(2026, 12, 10), 100.0) for i in range(5)])
    con.close()
    return root
dg = gate(dup_db("part_dup"), "candles", D(10))
check("INSTRUMENTS ARE COUNTED DISTINCT: when 10 Dec's candles for 5 instruments are stored twice (10 rows, 5 instruments), the day is still 'partly published' (5 of 10), not complete because 10 rows were counted", lambda: dg[0] == 3 and "only partly published: 5 instruments have its candle, against 10" in dg[1])
GF = fake_project("gate_f", cash_through=D(10), futures_through=D(9))
f1, ft1 = gate(GF, "futures", D(10)); f2, ft2 = gate(GF, "futures", D(9))
check("FUTURES GATE: futures end 9 Dec and 10 Dec is expected: exit 3, 'The snapshot was NOT built', and the reason (the log never rewrites a row); with 9 Dec expected: exit 0", lambda: f1 == 3 and "NOT READY: the newest futures candle in the database is Wed 09 Dec 2026, but Thu 10 Dec 2026 is expected" in ft1 and "The snapshot was NOT built" in ft1 and "never rewrites a row" in ft1
      and f2 == 0 and "Futures check OK" in ft2)
GE = fake_project("gate_e", cash_through=D(9))
cx = duckdb.connect(str(db_of(GE))); cx.execute("DELETE FROM candles_cash"); cx.execute("DELETE FROM futures_daily"); cx.close()
check("an EMPTY database fails both gates with exit 3 and a plain reason (no candles at all / no futures at all), not a crash", lambda: gate(GE, "candles", D(9))[0] == 3 and "no daily candles in the database at all" in gate(GE, "candles", D(9))[1] and gate(GE, "futures", D(9))[0] == 3 and "no futures candles in the database at all" in gate(GE, "futures", D(9))[1])
g_miss = gate(GC, "candles", D(9), db=TMP / "nowhere.duckdb"); g_bad = (lambda out: (R.main(["gate", "candles", "--expect", "2026-12-09", "--db", str(TMP / "junk.duckdb")], out=out.append), "".join(out)))([]) if (TMP / "junk.duckdb").write_bytes(b"this is not a database" * 50) else None
check("A MISSING DATABASE and a FILE THAT IS NOT A DATABASE give 'STOP:' and exit 1 (not 3: an error is not 'not ready'), never a traceback", lambda: g_miss[0] == 1 and "STOP: there is no database" in g_miss[1] and g_bad[0] == 1 and "STOP:" in g_bad[1] and "Traceback" not in g_bad[1])
check("gate without --expect, with an unknown name, or with a bad date is refused with exit 1 and a plain STOP", lambda: (lambda o: (R.main(["gate", "candles", "--db", str(db_of(GC))], out=o.append), "".join(o)))([])[0] == 1
      and (lambda o: (R.main(["gate", "options", "--expect", "2026-12-09", "--db", str(db_of(GC))], out=o.append), "".join(o)))([])[0] == 1 and (lambda o: (R.main(["gate", "candles", "--expect", "tomorrow", "--db", str(db_of(GC))], out=o.append), "".join(o)))([])[0] == 1)
def cli(*args, cwd=None):
    e = dict(os.environ); e["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, str(HERE / "routine.py"), *args], capture_output=True, text=True, env=e, encoding="utf-8", errors="replace", timeout=180, cwd=cwd)
r0, r3, r1 = cli("gate", "candles", "--expect", "2026-12-09", "--db", str(db_of(GC))), cli("gate", "candles", "--expect", "2026-12-10", "--db", str(db_of(GC))), cli("gate", "candles", "--expect", "2026-12-09", "--db", str(TMP / "nowhere.duckdb"))
check("THE GATE AS A REAL COMMAND (this is how the routine runs it): exit codes 0 (ready), 3 (not ready) and 1 (error) come back through the operating system", lambda: (r0.returncode, r3.returncode, r1.returncode) == (0, 3, 1) and "NOT READY" in r3.stdout and "Traceback" not in r0.stderr + r3.stderr + r1.stderr)

# ================================================================ 4. when did the candle arrive?
SW = TMP / "when" / "bzw.duckdb"; SW.parent.mkdir(); seed_sample_log(SW)
w_out = []
w_code = R.main(["when", "--db", str(SW)], out=w_out.append)
wt = "".join(w_out)
check("YOUR OWN LOG, READ BY THE TOOL: the five download runs are listed newest first - 08:34 stored 224 rows = 1.0 day(s) of candles for 224 instruments, the four before asked Breeze (225 calls each) and found nothing - and the futures runs are not mixed in; exit 0",
      lambda: w_code == 0 and wt.index("Fri 11 Dec 08:34") < wt.index("Thu 10 Dec 21:07") < wt.index("Thu 10 Dec 19:15") < wt.index("Thu 10 Dec 16:48") and "stored 224 rows = 1.0 day(s) of candles for 224 instruments" in wt
      and wt.count("asked Breeze, nothing new") == 4 and wt.count("225 calls") == 5 and "447" not in wt)
check("THE WINDOW, exactly as you can verify by hand: the newest candle stored is Thu 10 Dec 2026, it arrived with the run at Fri 11 Dec 08:34, the last run before it that found nothing was at Thu 10 Dec 21:07, so it was published between those times: a window of 11.4 hours",
      lambda: "Newest candle stored: Thu 10 Dec 2026. It arrived with the run at Fri 11 Dec 08:34 (224 rows = 1.0 day(s) of candles for 224 instruments)." in wt and "The last run before it that asked Breeze and found nothing was at Thu 10 Dec 21:07" in wt
      and "between Thu 10 Dec 21:07 and Fri 11 Dec 08:34, a window of 11.4 hours." in wt)
def run_(when, rows, calls, ok=True): return {"id": 0, "when": when, "ok": ok, "rows": rows, "calls": calls}
A = [run_(T(10, 16, 48), 0, 225), run_(T(10, 19, 2), 0, 225), run_(T(10, 21, 7), 0, 225), run_(T(11, 8, 34), 224, 225)]
wa = R.arrival_window(A)
check("arrival_window: the arrival is the latest run that stored rows, the miss is the run just before it (21:07, not the earlier ones), and nothing came after", lambda: wa["state"] == "arrived" and wa["arrival"]["when"] == T(11, 8, 34) and wa["miss"]["when"] == T(10, 21, 7) and wa["after_misses"] == [] and not wa["before_stored"])
check("the order of the runs in the list does not matter (a reversed list gives the same window)", lambda: R.arrival_window(A[::-1])["miss"]["when"] == T(10, 21, 7) and R.arrival_window(A[::-1])["arrival"]["when"] == T(11, 8, 34))
check("a FAILED run (status not ok) and a run that made NO calls are not asks: with the 21:07 run failed and a no-call run at 22:00, the last miss is 19:02", lambda: R.arrival_window([A[0], A[1], run_(T(10, 21, 7), 0, 225, ok=False), run_(T(10, 22, 0), 0, 0), A[3]])["miss"]["when"] == T(10, 19, 2))
check("if the run before the arrival had stored rows too (two arrivals in a row) there is no miss to bracket it: the window is not known and the state says so", lambda: (lambda w: w["miss"] is None and w["before_stored"] is True)(R.arrival_window([run_(T(10, 10), 224, 225), run_(T(11, 8, 34), 224, 225)])))
check("a single arrival with no earlier ask logged has no miss and no 'before stored'; only misses logged is 'none_stored' with the count; no runs at all is 'no_runs'",
      lambda: (lambda w: w["miss"] is None and not w["before_stored"])(R.arrival_window([run_(T(11, 8, 34), 224, 225)])) and R.arrival_window([run_(T(10, 19), 0, 225), run_(T(10, 21), 0, 225)]) == {"state": "none_stored", "last": run_(T(10, 21), 0, 225), "misses": 2}
      and R.arrival_window([]) == {"state": "no_runs"})
wb = R.arrival_window(A + [run_(T(11, 12, 0), 0, 225), run_(T(11, 21, 5), 0, 225)])
check("asks AFTER the arrival that found nothing are counted: two later misses (12:00 and 21:05) are listed as 'the next candle has not been published as of then'", lambda: len(wb["after_misses"]) == 2 and wb["arrival"]["when"] == T(11, 8, 34))
buf = []
R.render_when(A + [run_(T(11, 21, 5), 0, 225)], [(D(10), 224)], 12, lambda s="": buf.append(s + "\n"))
bt = "".join(buf)
check("the text for a later miss: 'Since then 1 ask(s) found nothing newer; the latest was at Fri 11 Dec 21:05: the next candle was not published as of then.'", lambda: "Since then 1 ask(s) found nothing newer; the latest was at Fri 11 Dec 21:05: the next candle was not published as of then." in bt)
buf2 = []
R.render_when([run_(T(11, 8, 34), 448, 225), run_(T(10, 21, 7), 0, 225)], [(D(10), 224)], 12, lambda s="": buf2.append(s + "\n"))
check("a run that stored two days of rows (448 for 224 instruments) says '2.0 day(s)' and adds the note that the window applies to the newest of the days it stored", lambda: "448 rows = 2.0 day(s) of candles for 224 instruments" in "".join(buf2) and "the window applies to the newest of the days it stored" in "".join(buf2))
buf3 = []
R.render_when([], [], 12, lambda s="": buf3.append(s + "\n"))
check("with no runs logged it says so and that nothing can be timed yet", lambda: "(no download_history runs are logged)" in "".join(buf3) and "Nothing can be timed yet" in "".join(buf3))
import re
cw_miss = (lambda o: (R.main(["when", "--db", str(TMP / "nowhere.duckdb")], out=o.append), "".join(o)))([])
sw_before = md5(SW)
two = (lambda o: (R.main(["when", "--db", str(SW), "--runs", "2"], out=o.append), "".join(o))[1])([])
check("'when' on a missing database stops plainly (exit 1); --runs limits how many runs are listed (2 here: the two newest, 08:34 and 21:07); and reading the log leaves the database byte for byte unchanged",
      lambda: cw_miss[0] == 1 and "STOP: there is no database" in cw_miss[1] and len(re.findall(r"(?m)^  \w{3} \d\d \w{3} \d\d:\d\d +[\d,]+ calls", two)) == 2 and "Fri 11 Dec 08:34" in two and "Thu 10 Dec 19:15" not in two.split("Newest candle stored")[0] and md5(SW) == sw_before)

# ================================================================ 5. the two profiles
ev = R.evening_steps()
check("THE EVENING PROFILE IS CHAINS AND THE DATABASE COPY ONLY: 'collect_fno.py chains --chain-scope all --max-calls 2500' then sync_to_hf.py - and NO futures (they were the 447-call re-fetches that found nothing four times on 10 Dec)",
      lambda: [s.name for s in ev] == ["chains", "sync"] and R.command_line(ev[0]) == "python scripts/collect_fno.py chains --chain-scope all --max-calls 2500" and R.command_line(ev[1]) == "python scripts/sync_to_hf.py" and not any("futures" in " ".join(s.args) for s in ev) and ev[0].breeze and not ev[1].breeze)
mo = R.morning_steps(D(10), Path("data/bzw.duckdb"))
check("THE MORNING PROFILE, in order: history, the candle gate, futures, the futures gate, the snapshot, the backup; each gate is the routine's own gate command with the expected day and the database path",
      lambda: [s.name for s in mo] == ["history", "candles_ready", "futures", "futures_ready", "snapshot", "backup"] and R.command_line(mo[0]) == "python scripts/download_history.py" and R.command_line(mo[1]) == "python scripts/routine.py gate candles --expect 2026-12-10 --db " + str(Path("data/bzw.duckdb"))
      and R.command_line(mo[3]).startswith("python scripts/routine.py gate futures --expect 2026-12-10 --db") and R.command_line(mo[2]) == "python scripts/collect_fno.py futures --max-calls 1000" and R.command_line(mo[5]) == "python scripts/backup_workspace.py --hf")
check("WHAT EACH MORNING STEP DEPENDS ON: the futures step and its gate only run if the candle gate passed; the SNAPSHOT needs BOTH gates; history, the gates themselves and the backup need nothing (the backup of the signal log is cheap and always worth doing)",
      lambda: {s.name: s.needs for s in mo} == {"history": (), "candles_ready": (), "futures": ("candles_ready",), "futures_ready": ("candles_ready",), "snapshot": ("candles_ready", "futures_ready"), "backup": ()} and [s.name for s in mo if s.breeze] == ["history", "futures"])
check("--calls changes the limit given to collect_fno.py in both profiles; --no-hf drops --hf from the backup", lambda: "--max-calls 800" in R.command_line(R.evening_steps(800)[0]) and "--max-calls 300" in R.command_line(R.morning_steps(D(10), "d", 300)[2]) and R.command_line(R.morning_steps(D(10), "d", hf=False)[5]) == "python scripts/backup_workspace.py")

# ================================================================ 6. refusals: time of day, week, budget
def pf(profile, now, **kw):
    kw.setdefault("used", 0)                                           # a known call total of 0 unless a check says otherwise
    try:
        return R.preflight(profile, now, **kw)
    except Exception as e:                                           # noqa: BLE001 - a broken tool must FAIL a named check, not crash the test
        return {"notes": [("crash", f"{type(e).__name__}: {str(e)[:60]}")], "stop": "(crashed)", "stop_code": -99}
EVE = {"15:59": pf("evening", T(11, 15, 59)), "16:00": pf("evening", T(11, 16, 0)), "16:29": pf("evening", T(11, 16, 29)), "16:30": pf("evening", T(11, 16, 30)), "sat": pf("evening", T(12, 18, 0)), "sat_force": pf("evening", T(12, 18, 0), force=True)}
check("EVENING BOUNDARIES: 15:59 on a weekday is refused (the market may be open; exit 0 - the wrong time is not an error); 16:00 is allowed with a warning that the closing figures may still be settling; 16:29 the same; 16:30 allowed with no warning",
      lambda: "market may still be open" in EVE["15:59"]["stop"] and EVE["15:59"]["stop_code"] == 0 and EVE["16:00"]["stop"] == "" and any(l == "warn" and "16:30 or later is safer" in t for l, t in EVE["16:00"]["notes"]) and any(l == "warn" for l, _ in EVE["16:29"]["notes"])
      and EVE["16:30"]["stop"] == "" and not any(l == "warn" for l, _ in EVE["16:30"]["notes"]))
check("the evening routine does not run on a Saturday or Sunday (no chain to take; exit 0); --force runs it", lambda: "Saturday" in EVE["sat"]["stop"] and EVE["sat"]["stop_code"] == 0 and EVE["sat_force"]["stop"] == "" and "Sunday" in pf("evening", T(13, 18, 0))["stop"])
MOR = {"8:30": pf("morning", T(11, 8, 30)), "9:14": pf("morning", T(11, 9, 14)), "9:15": pf("morning", T(11, 9, 15)), "15:59": pf("morning", T(11, 15, 59)), "16:00": pf("morning", T(11, 16, 0)), "16:00f": pf("morning", T(11, 16, 0), force=True),
       "sat": pf("morning", T(12, 8, 30)), "sun_eve": pf("morning", T(13, 20, 0)), "mon": pf("morning", T(14, 8, 30))}
check("MORNING BOUNDARIES: 08:30 and 09:14 are clean; from 09:15 the market is open and the warning says signals are no longer logged before the open; 15:59 still warns; from 16:00 on a weekday it is REFUSED (today's candle is not published until overnight: about 225 calls to find nothing) unless --force",
      lambda: MOR["8:30"]["notes"] == [] and MOR["9:14"]["notes"] == [] and any(l == "warn" and "no longer logged before the open" in t for l, t in MOR["9:15"]["notes"]) and any(l == "warn" for l, _ in MOR["15:59"]["notes"])
      and "not published until overnight" in MOR["16:00"]["stop"] and "225" in MOR["16:00"]["stop"] and MOR["16:00"]["stop_code"] == 0 and MOR["16:00f"]["stop"] == "")
check("the morning routine is fine on a Saturday (Friday's candle arrives overnight), a Sunday evening and a Monday morning: no refusal and no warning", lambda: all(MOR[k]["stop"] == "" and MOR[k]["notes"] == [] for k in ("sat", "sun_eve", "mon")))
BUD = {"low": pf("evening", T(11, 16, 45), used=0), "edge_ok": pf("evening", T(11, 16, 45), used=4000), "warn": pf("evening", T(11, 16, 45), used=4001), "exact": pf("evening", T(11, 16, 45), used=4000), "over": pf("evening", T(11, 16, 45), used=4001 + 0), "full": pf("evening", T(11, 16, 45), used=4100),
       "force": pf("evening", T(11, 16, 45), used=4100, force=True), "none": pf("evening", T(11, 16, 45), used=None), "morning_ok": pf("morning", T(11, 8, 30), used=4300), "morning_over": pf("morning", T(11, 8, 30), used=4301)}
check("THE BUDGET GUARD (evening needs about 1,000 of the 5,000 a day): at 0 or 4,000 used it starts (at 4,000 with a warning); at 4,001 it is REFUSED with exit 1 naming both numbers and that the evening chain can not be recovered; --force overrides (with the warning); an unreadable total is only a note",
      lambda: BUD["low"]["stop"] == "" and not BUD["low"]["notes"] and BUD["edge_ok"]["stop"] == "" and any(l == "warn" and "4,000 of 5,000" in t for l, t in BUD["edge_ok"]["notes"]) and "4,001 Breeze calls are already used today" in BUD["warn"]["stop"] and "5,000-a-day limit" in BUD["warn"]["stop"]
      and "can not be recovered" in BUD["warn"]["stop"] and BUD["warn"]["stop_code"] == 1 and BUD["force"]["stop"] == "" and any(l == "warn" for l, _ in BUD["force"]["notes"]) and any(l == "info" and "could not be read" in t for l, t in BUD["none"]["notes"]) and BUD["none"]["stop"] == "")
check("the morning profile needs about 700: 4,300 used starts (with a warning, 5,000 exactly), 4,301 is refused", lambda: BUD["morning_ok"]["stop"] == "" and BUD["morning_over"]["stop"] != "" and BUD["morning_over"]["stop_code"] == 1)
check("a time-of-day refusal wins over the budget one (it is shown first and keeps exit code 0), and a missing script is a 'fail' note that makes the run stop with exit code 1", lambda: pf("evening", T(11, 15, 0), used=4900)["stop_code"] == 0 and "market may still be open" in pf("evening", T(11, 15, 0), used=4900)["stop"]
      and (lambda r: any(l == "fail" and "sync_to_hf.py" in t for l, t in r["notes"]) and r["stop_code"] == 1)(R.preflight("evening", T(11, 16, 45), root=folder("noscripts"), steps=R.evening_steps())))
import socket
sl = socket.socket(); sl.bind(("127.0.0.1", 0)); sl.listen(1); busy_port = sl.getsockname()[1]
pb = pf("morning", T(11, 8, 30), port=busy_port)
sl.close()
check("a program listening on the workspace's port (the workspace is open) gets a warning to close it first; nothing listening does not", lambda: any(l == "warn" and str(busy_port) in t and "workspace" in t for l, t in pb["notes"]) and not R.port_in_use(busy_port) and not pf("morning", T(11, 8, 30), port=busy_port)["notes"])

# ================================================================ 7. the whole routine, end to end, with fake Breeze scripts
EVEROOT = fake_project("evening_ok", cash_through=D(10), now=T(11, 16, 45), used_calls=0)
e_code, e_text = run(EVEROOT, "evening", now=T(11, 16, 45))
check("EVENING, a normal run: chains first, then the database copy - exactly those two commands - exit 0, the closing check says today's chain was stored at 16:45 with its row count, and the closing line tells you what to run tomorrow morning",
      lambda: e_code == 0 and marks(EVEROOT) == ["collect_fno.py chains --chain-scope all --max-calls 2500", "sync_to_hf.py"] and "OK    Option chain: Today's chain was stored at 16:45 (50,928 rows)." in e_text and "today's option chain is stored" in e_text and "python scripts/routine.py morning" in e_text)
check("...the summary lists both steps OK, the calls line says 929 of 5,000 (the chain's calls, read from the database after the run), and a log file was written under data/routine_logs/ holding the same text", lambda: e_text.count("OK  ") >= 2 and "Breeze calls used today: 929 of 5,000." in e_text
      and len(list((EVEROOT / "data" / "routine_logs").glob("routine_20261211_164500_evening.log"))) == 1 and "SUMMARY" in next((EVEROOT / "data" / "routine_logs").glob("routine_*.log")).read_text(encoding="utf-8"))
EVEF = fake_project("evening_fail", cash_through=D(10), now=T(11, 16, 45), fail=["collect_chains"])
f_code, f_text = run(EVEF, "evening", now=T(11, 16, 45))
check("EVENING, the chain step fails (an expired session): exit 1, the failure is named, the database copy STILL runs (copying what exists is worth doing), and the closing check is not run on a failed day", lambda: f_code == 1 and "1 step(s) failed: chains" in f_text and marks(EVEF) == ["collect_fno.py chains --chain-scope all --max-calls 2500", "sync_to_hf.py"] and "CHECK" not in f_text)
EVE0 = fake_project("evening_zero", cash_through=D(10), now=T(11, 16, 45), chains_rows=0)
z_code, z_text = run(EVE0, "evening", now=T(11, 16, 45))
check("EVENING, the script exits 0 but stored NO chain rows (the log says rows 0): the routine does not call that a success: exit 2 and a WARN that no successful chain is logged for today, with the reason it matters", lambda: z_code == 2 and "WARN  Option chain: No successful chain collection is logged for today after 16:00" in z_text and "can not be collected later" in z_text)
EVEBUD = fake_project("evening_budget", cash_through=D(10), now=T(11, 16, 45), used_calls=4500)
b_code, b_text = run(EVEBUD, "evening", now=T(11, 16, 45))
check("EVENING with 4,500 calls already used: refused before anything runs (exit 1), no step started, the message names both numbers", lambda: b_code == 1 and marks(EVEBUD) == [] and "4,500 Breeze calls are already used today" in b_text and "Nothing was run" in b_text)
EVEFORCE = fake_project("evening_force", cash_through=D(10), now=T(11, 16, 45), used_calls=4500)
fo_code, fo_text = run(EVEFORCE, "evening", "--force", now=T(11, 16, 45))
check("...and --force runs it anyway, with the warning in the output", lambda: len(marks(EVEFORCE)) == 2 and "WARN: 4,500 of 5,000 Breeze calls are already used today" in fo_text)
EVEEARLY = fake_project("evening_early", cash_through=D(10), now=T(11, 14, 0))
ee_code, ee_text = run(EVEEARLY, "evening", now=T(11, 14, 0))
check("EVENING at 14:00: nothing is run (exit 0), the reason is given; no log file is created for a run that did not happen", lambda: ee_code == 0 and marks(EVEEARLY) == [] and "market may still be open" in ee_text and not (EVEEARLY / "data" / "routine_logs").exists())

EVEY = fake_project("evening_yesterday", cash_through=D(10), now=T(11, 16, 45), chains_rows=0, runs=[("collect_chains", T(10, 16, 41), "ok", 50928, 929)])
ey_code, ey_text = run(EVEY, "evening", now=T(11, 16, 45))
check("EVENING: YESTERDAY'S SUCCESSFUL CHAIN DOES NOT COUNT AS TODAY'S: the log holds a good chain from 10 Dec 16:41, today's run stored no rows: exit 2 and the WARN that nothing is logged for today", lambda: ey_code == 2 and "WARN  Option chain: No successful chain collection is logged for today" in ey_text)
EVES = fake_project("evening_status", cash_through=D(10), now=T(11, 16, 45), chain_status="error")
es_code, es_text = run(EVES, "evening", now=T(11, 16, 45))
check("EVENING: A CHAIN RUN THE LOG MARKS AS FAILED DOES NOT COUNT even though it wrote 50,928 rows and the script exited 0: exit 2 and the WARN", lambda: es_code == 2 and "WARN  Option chain: No successful chain collection is logged for today" in es_text)
MR = fake_project("morning_ok", cash_through=D(9), futures_through=D(9), published=D(10).isoformat(), chain_day=D(10).isoformat(), now=T(11, 8, 30), used_calls=1000)
m_code, m_text = run(MR, "morning", now=T(11, 8, 30))
order = [m_text.index(f"[{i}/6] {n}:") for i, n in enumerate(("history", "candles_ready", "futures", "futures_ready", "snapshot", "backup"), 1)] if all(f"[{i}/6]" in m_text for i in range(1, 7)) else []
check("MORNING, the candle has arrived: all six steps run in order (history, candle gate, futures, futures gate, snapshot, backup), the four Breeze-side scripts are started with exactly their arguments, and both gates are the routine's own command with the expected day 2026-12-10",
      lambda: m_code == 0 and order == sorted(order) and len(order) == 6 and marks(MR) == ["download_history.py", "collect_fno.py futures --max-calls 1000", "build_snapshot.py", "backup_workspace.py --hf"]
      and "python scripts/routine.py gate candles --expect 2026-12-10 --db" in m_text and "python scripts/routine.py gate futures --expect 2026-12-10 --db" in m_text)
check("...the output shows each gate's verdict and the closing check lists every line OK (candles 10 Dec, chain, F&O files, signal log, outcomes, backup 0 hours old), with no WARN anywhere, and the closing line says everything is up to date; exit 0",
      lambda: "Candle check OK: the newest daily candle is Thu 10 Dec 2026 (6 instruments)" in m_text and "Futures check OK" in m_text and "OK    Candles: Newest candles are for Thu 10 Dec 2026" in m_text and "OK    Backup: The newest backup is 0 hour(s) old" in m_text
      and "WARN" not in m_text and "Every step worked and everything is up to date." in m_text)
check("...and the summary lists all six steps as OK", lambda: all(f"OK          {n}" in m_text for n in ("history", "candles_ready", "futures", "futures_ready", "snapshot", "backup")))
check("...and the day's signals are in place: the snapshot saw candles AND futures to 10 Dec, and the 10 Dec signal file exists (what the snapshot writes only after both gates passed)", lambda: (MR / "data" / "signals" / "signals_2026-12-10.parquet").exists() and "snapshot built to 2026-12-10 futures 2026-12-10" in m_text)
check("the calls line counts what this run spent: 1,000 before + 225 (history) + 447 (futures) = 1,672 of 5,000", lambda: "Breeze calls used today: 1,672 of 5,000." in m_text)

MBR = fake_project("morning_break_db", cash_through=D(9), futures_through=D(9), published=D(10).isoformat(), now=T(11, 8, 30), break_db=True)
br_code, br_text = run(MBR, "morning", now=T(11, 8, 30))
check("A GATE THAT CAN NOT READ THE DATABASE IS AN ERROR, NOT 'NOT READY': history leaves the database unreadable, the candle gate exits 1 (STOP: the database could not be read), the routine reports '1 step(s) failed: candles_ready' with exit 1 - not the friendly 'try again later' of exit 3 - and nothing downstream ran",
      lambda: br_code == 1 and "1 step(s) failed: candles_ready" in br_text and "NOT READY: the data this routine waits for" not in br_text and "STOP:" in br_text and "not published yet" not in br_text.split("SUMMARY")[1] and "build_snapshot.py" not in " ".join(marks(MBR)))
MN = fake_project("morning_notready", cash_through=D(9), futures_through=D(9), published=D(9).isoformat(), now=T(11, 8, 30))
n_code, n_text = run(MN, "morning", now=T(11, 8, 30))
check("MORNING, THE CANDLE HAS NOT ARRIVED: history runs (225 calls, nothing stored) and the candle gate fails; NOTHING ELSE that depends on it runs - no futures call, no futures gate, no snapshot - and the backup still does; exit code 3",
      lambda: n_code == 3 and marks(MN) == ["download_history.py", "backup_workspace.py --hf"] and "[2/6] candles_ready: FAILED" in n_text and "[3/6] futures: not run" in n_text and "[4/6] futures_ready: not run" in n_text and "[5/6] snapshot: not run" in n_text and "[6/6] backup: OK" in n_text)
check("...the output says so in plain words: the gate's own NOT READY text, 'not published yet' in the summary (not 'exit code 3'), the three skipped steps with the reason, 'nothing was logged on stale data', how to run again, and that the signal log was not touched",
      lambda: "NOT READY: the newest daily candle in the database is Wed 09 Dec 2026, but Thu 10 Dec 2026 is expected" in n_text and "not published yet" in n_text.split("SUMMARY")[1] and "exit code 3" not in n_text.split("SUMMARY")[1] and n_text.split("SUMMARY")[0].count("not run: 'candles_ready' failed and this step needs it") == 3 and n_text.split("SUMMARY")[1].count("not run: 'candles_ready' failed and this step needs it") == 3
      and "Nothing was lost and nothing was logged on stale data" in n_text and "routine.py morning" in n_text and not (MN / "data" / "signals").exists())
check("...and it spent only what it had to: 225 calls (history), not the 447 more of the futures, so the day's total is 225", lambda: "Breeze calls used today: 225 of 5,000." in n_text)
MPART = fake_project("morning_partial", cash_through=D(9), published=D(10).isoformat(), partial_inst=4, now=T(11, 8, 30))
p_code, p_text = run(MPART, "morning", now=T(11, 8, 30))
check("MORNING, THE DAY IS ONLY PARTLY PUBLISHED (4 of 6 instruments have 10 Dec): the gate refuses it ('only partly published'), exit 3, no futures call and no snapshot", lambda: p_code == 3 and "only partly published: 4 instruments have its candle, against 6" in p_text and "build_snapshot.py" not in " ".join(marks(MPART)) and "collect_fno.py" not in " ".join(marks(MPART)))
MF = fake_project("morning_futures_late", cash_through=D(9), futures_through=D(9), published=D(10).isoformat(), futures_published=D(9).isoformat(), chain_day=D(10).isoformat(), now=T(11, 8, 30))
mf_code, mf_text = run(MF, "morning", now=T(11, 8, 30))
check("MORNING, the candle is there but the FUTURES are not (the provider is a day behind on them): the futures gate fails, THE SNAPSHOT IS NOT BUILT (signals would use yesterday's futures and the log never rewrites a row), the backup still runs, exit 3, and the text says the snapshot was not built",
      lambda: mf_code == 3 and "build_snapshot.py" not in " ".join(marks(MF)) and "The snapshot was NOT built" in mf_text and marks(MF) == ["download_history.py", "collect_fno.py futures --max-calls 1000", "backup_workspace.py --hf"] and "[2/6] candles_ready: OK" in mf_text and "[4/6] futures_ready: FAILED" in mf_text and "[5/6] snapshot: not run" in mf_text)
MH = fake_project("morning_hist_fail", cash_through=D(9), futures_through=D(9), published=D(9).isoformat(), now=T(11, 8, 30), fail=["download_history"])
h_code, h_text = run(MH, "morning", now=T(11, 8, 30))
check("MORNING, history FAILS (an expired session) and the candle is not there: exit 1 (a real failure comes before 'not ready'), the failed step is named first and the not-ready note is added, nothing downstream ran", lambda: h_code == 1 and "step(s) failed: history" in h_text and "also not published yet" in h_text and "build_snapshot.py" not in " ".join(marks(MH)))
MCC = fake_project("morning_ctrl_c", cash_through=D(9), published=D(10).isoformat(), now=T(11, 8, 30))
real_run_steps = EV.run_steps
EV.run_steps = lambda steps, root, sinks, timeout, stop_on_error=False, env=None: [EV.StepResult("history", "interrupted", 1.0, None, "stopped with Ctrl+C")] + [EV.StepResult(x.name, "skipped", 0.0, None, "not run: interrupted") for x in steps[1:]]
try:
    cc_code, cc_text = run(MCC, "morning", now=T(11, 8, 30))
finally:
    EV.run_steps = real_run_steps
check("CTRL+C: when the step runner reports an interrupted step the routine ends with exit code 130 and 'Stopped with Ctrl+C.', prints no closing check on a half-finished day and no 'NOT READY' guess", lambda: cc_code == 130 and "Stopped with Ctrl+C." in cc_text and "CHECK" not in cc_text and "NOT READY" not in cc_text and "INTERRUPTED" in cc_text)
MHP = fake_project("morning_hist_fail_but_there", cash_through=D(10), futures_through=D(10), published=D(10).isoformat(), chain_day=D(10).isoformat(), now=T(11, 8, 30), fail=["download_history"])
hp_code, hp_text = run(MHP, "morning", now=T(11, 8, 30))
check("MORNING, history FAILS but the candle is already stored (an earlier run fetched it): the gate looks at the DATA, passes, and the rest runs - but the failure is still reported (exit 1, 'history' named), because a failed step is never hidden", lambda: hp_code == 1 and "build_snapshot.py" in " ".join(marks(MHP)) and "step(s) failed: history" in hp_text)
MHOL = fake_project("morning_holiday", cash_through=D(9), futures_through=D(9), published=D(9).isoformat(), chain_day=D(9).isoformat(), now=T(11, 8, 30))
ho_code, ho_text = run(MHOL, "morning", "--expect", "2026-12-09", now=T(11, 8, 30))
check("MORNING with --expect 2026-12-09 (10 Dec was an exchange holiday): the gate accepts 9 Dec, and the routine goes ahead with that day; the header says which day it waits for", lambda: "gate candles --expect 2026-12-09" in ho_text and "waiting for the candle of Wed 09 Dec 2026" in ho_text and "build_snapshot.py" in " ".join(marks(MHOL)) and ho_code == 0)
check("...and its closing check expects THAT day too, so there are no false warnings: Candles OK for Wed 09 Dec, the chain OK, 'Everything is up to date', while the backup's age is measured on the real clock ('0 hour(s) old', never a negative age)",
      lambda: "WARN" not in ho_text and "OK    Candles: Newest candles are for Wed 09 Dec 2026" in ho_text and "OK    Backup: The newest backup is 0 hour(s) old" in ho_text and "Every step worked and everything is up to date." in ho_text and "-" not in ho_text.split("Backup: The newest backup is ")[1].split(" ")[0])
MSAT = fake_project("morning_sat", cash_through=D(10), futures_through=D(10), published=D(11).isoformat(), futures_published=D(11).isoformat(), chain_day=D(11).isoformat(), now=T(12, 8, 30))
sa_code, sa_text = run(MSAT, "morning", now=T(12, 8, 30))
check("MORNING on a SATURDAY picks up Friday's candle: the expected day is Friday 11 Dec, all six steps run, signals are logged for Friday", lambda: sa_code == 0 and "waiting for the candle of Fri 11 Dec 2026" in sa_text and (MSAT / "data" / "signals" / "signals_2026-12-11.parquet").exists())
MLATE = fake_project("morning_evening_time", cash_through=D(10), now=T(11, 19, 0))
la_code, la_text = run(MLATE, "morning", now=T(11, 19, 0))
check("MORNING run at 19:00 on a weekday: refused (exit 0), nothing run, nothing spent; with --force it looks anyway (history and the gate run)", lambda: la_code == 0 and marks(MLATE) == [] and "not published until overnight" in la_text and run(MLATE, "morning", "--force", now=T(11, 19, 0))[0] == 3 and marks(MLATE)[0] == "download_history.py")
MDRY = fake_project("morning_dry", cash_through=D(9), published=D(10).isoformat(), now=T(11, 8, 30))
dr_code, dr_text = run(MDRY, "morning", "--dry-run", now=T(11, 8, 30))
check("--dry-run lists the six steps with their commands, marks the steps that need Breeze and that depend on the gates, says 'Nothing was run', exit 0, and runs and logs nothing", lambda: dr_code == 0 and marks(MDRY) == [] and "Would run, in this order:" in dr_text and dr_text.count("[needs Breeze]") == 2 and "[only if candles_ready and futures_ready passed]" in dr_text and "Nothing was run." in dr_text and not (MDRY / "data" / "routine_logs").exists())
MMISS = fake_project("morning_missing", cash_through=D(9), published=D(10).isoformat(), now=T(11, 8, 30)); (MMISS / "scripts" / "build_snapshot.py").unlink()
mi_code, mi_text = run(MMISS, "morning", now=T(11, 8, 30))
check("a missing step script stops everything BEFORE anything runs (a half routine is worse than none): exit 1, the script is named, no step ran", lambda: mi_code == 1 and marks(MMISS) == [] and "scripts/build_snapshot.py was not found" in mi_text and "STOP: a script is missing" in mi_text)
MCUS = fake_project("morning_custom_db", cash_through=D(9), futures_through=D(9), published=D(10).isoformat(), chain_day=D(10).isoformat(), now=T(11, 8, 30))
check("the gates are given the SAME database path as the routine's own reading (the path appears in the gate command that ran)", lambda: (lambda r: r[0] == 0 and r[1].count(f"--expect 2026-12-10 --db {db_of(MCUS)}") == 2)(run(MCUS, "morning", now=T(11, 8, 30))))

# ================================================================ 8. logs, the command line, safety
LG = folder("logs") / "routine_logs"; LG.mkdir()
for i in range(40): (LG / f"routine_2026{10 + i // 28:02d}{i % 28 + 1:02d}_083000_morning.log").write_text("old")
(LG / "notes.txt").write_text("mine")
gone = R.prune_logs(LG, 30)
left = sorted(p.name for p in LG.glob("routine_*.log"))
check("LOG PRUNING keeps the newest 30 by name (the 10 oldest go), never touches another file, and deletes nothing for a bigger limit or a missing folder", lambda: gone == 10 and len(left) == 30 and left[0] == "routine_20261011_083000_morning.log" and (LG / "notes.txt").read_text() == "mine" and R.prune_logs(LG, 100) == 0 and R.prune_logs(TMP / "nowhere") == 0)
cli1 = cli("evening", "--root", str(EVEEARLY), "--db", str(db_of(EVEEARLY)), "--now", "2026-12-11 14:00", "--workspace-port", "1")
cli2 = cli("morning", "--root", str(MDRY), "--db", str(db_of(MDRY)), "--now", "2026-12-11 08:30", "--dry-run", "--workspace-port", "1")
check("AS A REAL COMMAND: a refused evening run exits 0 with its reason, a dry run exits 0 listing the plan, no traceback", lambda: cli1.returncode == 0 and "market may still be open" in cli1.stdout and cli2.returncode == 0 and "Would run, in this order:" in cli2.stdout and "Traceback" not in cli1.stderr + cli2.stderr)
MREAL = fake_project("morning_real_cli", cash_through=D(9), futures_through=D(9), published=D(9).isoformat(), now=T(11, 8, 30))
cli3 = cli("morning", "--root", str(MREAL), "--db", str(db_of(MREAL)), "--now", "2026-12-11 08:30", "--workspace-port", "1")
check("AS A REAL COMMAND, NOT READY gives exit code 3 through the operating system (this is what lets a script or a scheduler tell 'try later' from a failure)", lambda: cli3.returncode == 3 and "NOT READY" in cli3.stdout and "Traceback" not in cli3.stderr)
bad = [cli("morning", "--now", "later"), cli("morning", "--timeout-minutes", "0"), cli("morning", "--calls", "0"), cli("morning", "--expect", "tomorrow", "--root", str(MDRY), "--db", str(db_of(MDRY)), "--now", "2026-12-11 08:30"), cli("evening", "extra"), cli("bogus")]
check("bad options are refused with a plain STOP (exit 1; an unknown command exit 2 from the argument parser) and no traceback, and nothing is run", lambda: [b.returncode for b in bad] == [1, 1, 1, 1, 1, 2] and all("Traceback" not in b.stderr for b in bad) and all("STOP:" in b.stdout for b in bad[:5]))
src = (HERE / "routine.py").read_text(encoding="utf-8")
check("the routine contains no Breeze call, no network call, no secrets file read and no SQL that changes data (no INSERT, UPDATE, DELETE, DROP, CREATE, ALTER); it opens the database read-only only",
      lambda: all(w not in src for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "secrets.toml", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ", "ALTER ")) and src.count("duckdb.connect(") == 1 and "read_only=True" in src)
guard = TMP / "noevening"; (guard / "scripts").mkdir(parents=True); shutil.copy(HERE / "routine.py", guard / "scripts" / "routine.py")
g = subprocess.run([sys.executable, str(guard / "scripts" / "routine.py"), "when"], capture_output=True, text=True, encoding="utf-8", errors="replace")
bad_ev = TMP / "badevening"; (bad_ev / "scripts").mkdir(parents=True); shutil.copy(HERE / "routine.py", bad_ev / "scripts" / "routine.py"); (bad_ev / "scripts" / "evening.py").write_text("x = 1\n")
g2 = subprocess.run([sys.executable, str(bad_ev / "scripts" / "routine.py"), "when"], capture_output=True, text=True, encoding="utf-8", errors="replace")
check("WITHOUT THE STEP 23 evening.py next to it, or with one that is not the Step 23 version, the routine stops at once with a plain message saying what to extract (the routine borrows its step runner and its closing check)", lambda: g.returncode != 0 and "evening.py was not found" in g.stdout + g.stderr and g2.returncode != 0 and "not the Step 23 version" in g2.stdout + g2.stderr and "Step" in g2.stdout + g2.stderr)
print(f"\nAll {passed} checks passed.")
