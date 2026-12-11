"""Offline test of scripts/schedule.py. No network, no Breeze, no secrets, and your real database and data folder are never touched: every folder is a temporary one.

The main fixture is YOUR OWN LOG: the collection_log rows you pasted from 9-11 Dec (the same ids, jobs, times, rows and calls), so the numbers the tool learns - how long a chain run takes, when the
candle arrived - can be checked by hand against what you saw. Where your paste had no start time (it showed finish times only) a start time is filled in and the check says so.

The databases are created with the real `duckdb` package when it is installed (on your machine); otherwise a SQLite stand-in is used and the first line of output says so. Every check runs on both,
none is skipped, so the count is the same everywhere."""
import hashlib
import json
import statistics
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

import schedule as S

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s30_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def D(n): return date(2026, 12, n)
def T(n, hh=0, mm=0, ss=0): return datetime(2026, 12, n, hh, mm, ss)
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
# 2026-12-07 is a Monday: 10 Thu, 11 Fri (today in the fixture), 12 Sat, 13 Sun, 14 Mon, 15 Tue
FRI = T(11, 16, 10)


# ================================================================ your log, as the fixture
def dt(s): return S.parse_dt(s)
# (id, job, started, finished, status, rows, calls): ids 10-17 are exactly what you pasted (with started_at); the others have your finish time and rows/calls and an invented start time
LOG = [
 (10, "collect_chains", "2026-12-09 08:35:09.506475", "2026-12-09 08:45:50.906144", "ok", 50750, 947),
 (11, "collect_futures", "2026-12-09 08:45:50.911410", "2026-12-09 08:45:50.911674", "ok", 0, 0),
 (12, "download_history", "2026-12-09 16:10:21.027697", "2026-12-09 16:12:32.553616", "ok", 224, 225),
 (13, "collect_futures", "2026-12-09 16:12:40.713912", "2026-12-09 16:17:05.567593", "ok", 446, 447),
 (14, "collect_chains", "2026-12-09 16:34:49.397882", "2026-12-09 16:46:06.558054", "ok", 50810, 932),
 (15, "collect_futures", "2026-12-09 16:46:06.575833", "2026-12-09 16:46:06.576752", "ok", 0, 0),
 (16, "collect_chains", "2026-12-09 18:21:57.440433", "2026-12-09 18:32:48.949922", "ok", 50810, 948),
 (17, "collect_futures", "2026-12-09 18:32:48.981104", "2026-12-09 18:32:48.981845", "ok", 0, 0),
 (19, "collect_futures", "2026-12-10 15:55:10.000000", "2026-12-10 15:59:36.517814", "ok", 444, 447),                  # start invented (4m26s)
 (20, "collect_chains", "2026-12-10 16:29:50.000000", "2026-12-10 16:41:18.170185", "ok", 50928, 929),                  # start invented (11m28s)
 (21, "collect_futures", "2026-12-10 16:41:20.000000", "2026-12-10 16:45:45.795867", "ok", 0, 447),                      # start invented
 (22, "download_history", "2026-12-10 16:46:00.000000", "2026-12-10 16:48:13.786452", "ok", 0, 225),                     # start invented (2m14s)
 (23, "collect_futures", "2026-12-10 17:48:40.000000", "2026-12-10 17:53:03.291122", "ok", 0, 447),
 (24, "download_history", "2026-12-10 19:00:35.000000", "2026-12-10 19:02:51.470821", "ok", 0, 225),
 (25, "collect_futures", "2026-12-10 19:04:30.000000", "2026-12-10 19:08:52.962999", "ok", 0, 447),
 (26, "download_history", "2026-12-10 19:13:00.000000", "2026-12-10 19:15:19.905865", "ok", 0, 225),
 (27, "download_history", "2026-12-10 21:05:35.000000", "2026-12-10 21:07:50.111405", "ok", 0, 225),
 (28, "collect_futures", "2026-12-10 21:12:30.000000", "2026-12-10 21:16:55.084031", "ok", 0, 447),
 (29, "download_history", "2026-12-11 08:32:05.000000", "2026-12-11 08:34:19.385615", "ok", 224, 225),
 (30, "collect_futures", "2026-12-11 08:36:10.000000", "2026-12-11 08:40:32.593890", "ok", 445, 447),
]
def secs(a, b): return (dt(b) - dt(a)).total_seconds()
def make_world(name, log=LOG, calls=None, chain_days=(D(8), D(9), D(10)), prices=D(10), signals=(D(8), D(9), D(10)), backup=D(10), n_inst=224, with_db=True, intraday=None, probe=False, extra_runs=()):
    root = folder(name)
    data = root / "data"
    data.mkdir()
    db = data / "bzw.duckdb"
    if with_db:
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE collection_log (id INTEGER, job VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP, status VARCHAR, rows_written BIGINT, calls_used INTEGER, message VARCHAR)")
        for r in list(log) + list(extra_runs):
            con.execute("INSERT INTO collection_log VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [r[0], r[1], dt(r[2]), dt(r[3]), r[4], r[5], r[6], "x"])
        con.execute("CREATE TABLE api_calls_daily (day DATE, calls INTEGER)")
        for k, v in (calls or {D(10): 3000, D(11): 672}).items():
            con.execute("INSERT INTO api_calls_daily VALUES (?, ?)", [k, v])
        con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, close DOUBLE)')
        con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?)", [(f"I{i:03d}", "1day", datetime(2026, 12, 10), 1.0) for i in range(n_inst)] + [(f"I{i:03d}", "1day", datetime(2026, 12, 9), 1.0) for i in range(n_inst)]
                         + [(f"I{i:03d}", "5minute", datetime(2026, 12, 11, 9, 45), 1.0) for i in range(78)] + [(f"X{i:03d}", "5minute", datetime(2026, 12, 10, 10, 0), 1.0) for i in range(30)])
        con.execute("CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR)")
        con.executemany("INSERT INTO option_chain_snapshots VALUES (?, ?, ?)", [(d_.isoformat(), "eod", "NIFTY") for d_ in chain_days] + [("2026-12-11", "intraday_1015", "NIFTY")])
        con.close()
    if prices:
        (data / "snapshot").mkdir()
        (data / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "x", "dates": {"prices": prices.isoformat(), "futures": prices.isoformat(), "options": prices.isoformat()}}))
    (data / "signals").mkdir()
    for d_ in signals:
        (data / "signals" / f"signals_{d_.isoformat()}.parquet").write_bytes(b"x")
    if backup:
        (data / "backups" / "workspace").mkdir(parents=True)
        with zipfile.ZipFile(data / "backups" / "workspace" / "workspace_backup_20261211_083000.zip", "w") as z:
            z.writestr("manifest.json", json.dumps({"latest_signal_day": backup.isoformat(), "files": []}))
        with zipfile.ZipFile(data / "backups" / "workspace" / "workspace_backup_20261209_083000.zip", "w") as z:           # an OLDER backup that holds less: the newest one must be the one judged
            z.writestr("manifest.json", json.dumps({"latest_signal_day": (backup - timedelta(days=3)).isoformat(), "files": []}))
    for day, events in (intraday or {}).items():
        d = data / "intraday" / day.isoformat()
        d.mkdir(parents=True)
        with open(d / "events.jsonl", "ab") as f:
            for e in events:
                f.write((json.dumps(e) + "\n").encode())
    if probe == "empty":
        (data / "intraday" / "probe").mkdir(parents=True, exist_ok=True)
    elif probe:
        (data / "intraday" / "probe").mkdir(parents=True, exist_ok=True)
        (data / "intraday" / "probe" / "probe_x_CE.parquet").write_bytes(b"x")
    return root, data, db
def ev(kind, t, **kw): return {"kind": kind, "t": t.strftime("%Y-%m-%d %H:%M:%S"), **kw}
def session(day, last_poll=None, stop=None, polls=5, every=3, start=None):
    start = start or at(day, (9, 5))
    out = [ev("start", start, every=every)]
    out += [ev("poll", (last_poll or at(day, (9, 30))) - timedelta(minutes=every * (polls - 1 - i)), slot="09:15") for i in range(polls)]
    if stop: out.append(ev("stop", (last_poll or at(day, (9, 30))) + timedelta(minutes=1), reason=stop))
    return out
def at(d, hm): return datetime(d.year, d.month, d.day, hm[0], hm[1])
def facts_of(data, db, now=FRI): return S.gather(data, db, now)
def gsafe(data, db, now=FRI):
    try:
        return S.gather(data, db, now)
    except Exception as e:                                           # noqa: BLE001
        f = S.Facts(); f.notes.append(f"(gather crashed: {type(e).__name__}: {str(e)[:60]})"); f.intraday = {"crashed": 1}
        return f
def fw(name, now=FRI, **kw):
    r, d, b = make_world(name, **kw)
    return gsafe(d, b, now)
def learned_of(f, awake=S.DEFAULT_AWAKE): return S.learn(f.runs, f.n_inst, awake)
def items_at(now, f, L, holidays=(), days_ahead=1, lookback=3): return S.build_items(now, f, L, set(holidays), days_ahead, lookback)
def find(items, kind, day=None): return next((it for it in items if it.job.kind == kind and (day is None or it.job.day == day)), None)
def now_report(now, f=None, L_=None, holidays=(), **kw):
    its = items_at(now, f or F, L_ or Lm, holidays)
    return say_of(S.cmd_now, its, now, f or F)
def say_of(fn, *a, **k):
    out = []
    code = fn(*a, out.append, **k)
    return code, "\n".join(out)
def run_main(*args, now=FRI):
    out = []
    try:
        code = S.main(list(args), out=out.append, now=now)
    except BaseException as e:                                       # noqa: BLE001
        code = -99
        out.append(f"(the tool crashed: {type(e).__name__}: {str(e)[:80]})\n")
    return code, "".join(out)

# ================================================================ 1. small helpers
check("parse_dt reads datetimes, 'YYYY-MM-DD HH:MM:SS', fractions of a second, a 'T', minutes only; rubbish gives None; a time zone is dropped", lambda: S.parse_dt("2026-12-11 08:34:19.385615") == datetime(2026, 12, 11, 8, 34, 19, 385615)
      and S.parse_dt("2026-12-11T08:34") == T(11, 8, 34) and S.parse_dt(T(11, 8, 34)) == T(11, 8, 34) and all(S.parse_dt(x) is None for x in (None, "", "soon", "2026-13-40 10:00")) and S.parse_dt(datetime(2026, 12, 11, 8, 34, tzinfo=__import__("datetime").timezone.utc)) == T(11, 8, 34))
check("parse_hhmm and parse_awake read '06:30' and '06:30-23:30'", lambda: S.parse_hhmm("06:30") == (6, 30) and S.parse_awake("06:30-23:30") == ((6, 30), (23, 30)) and S.parse_hhmm(" 9:05 ") == (9, 5))
def bad(fn, *a):
    try:
        fn(*a)
    except S.ScheduleError as e:
        return str(e)
    return None
check("...the refusals: parse_hhmm('25:00') and ('6h30'), parse_awake('23:30-06:30') and ('06:30') and ('06:30-06:30'), each a ScheduleError that shows the form to use", lambda: "is not a time like 06:30" in (bad(S.parse_hhmm, "25:00") or "") and "is not a time" in (bad(S.parse_hhmm, "6h30") or "")
      and all("--awake must" in (bad(S.parse_awake, a) or "") for a in ("23:30-06:30", "06:30", "06:30-06:30", "ab-cd")))
check("parse_holidays reads a comma list (spaces allowed), an empty text gives none, and a bad date or a date written another way (25-12-2026, 2026-12-5) is refused", lambda: S.parse_holidays("2026-12-25, 2027-01-26") == {date(2026, 12, 25), date(2027, 1, 26)} and S.parse_holidays("") == set()
      and all("--holidays" in (bad(S.parse_holidays, a) or "") for a in ("25-12-2026", "2026-12-5", "tomorrow", "2026-13-40")))
check("ceil5 rounds UP to the next 5 minutes and never down: 08:34:19 -> 08:35, 08:35:00 -> 08:35, 08:35:01 -> 08:40, 08:36 -> 08:40, 23:57 -> 00:00 the next day", lambda: S.ceil5(T(11, 8, 34, 19)) == T(11, 8, 35) and S.ceil5(T(11, 8, 35)) == T(11, 8, 35) and S.ceil5(T(11, 8, 35, 1)) == T(11, 8, 40)
      and S.ceil5(T(11, 8, 36)) == T(11, 8, 40) and S.ceil5(T(11, 23, 57)) == T(12, 0, 0))
HOL = {D(14)}
check("trading days: weekdays are trading days, weekends and listed holidays are not; next and previous skip them (Friday -> Monday; with Monday a holiday -> Tuesday; Tuesday back to Friday)", lambda: S.is_trading(D(11), set()) and not S.is_trading(D(12), set()) and not S.is_trading(D(14), HOL)
      and S.next_trading(D(11), set()) == D(14) and S.next_trading(D(11), HOL) == D(15) and S.prev_trading(D(15), HOL) == D(11) and S.prev_trading(D(14), set()) == D(11))
check("display helpers: weekday and date, 'none', '--:--', minutes; identifiers are quoted with doubled quotes", lambda: S.nice(D(11)) == "Fri 11 Dec" and S.nice(None) == "none" and S.hm(None) == "--:--" and S.hm(T(11, 8, 5)) == "08:05" and S.minutes_text(11.07) == "11 min" and S.qi('a"b') == '"a""b"')

# ================================================================ 2. reading your data
R1, DATA1, DB1 = make_world("w1")
F = facts_of(DATA1, DB1)
check("YOUR LOG IS READ: 20 runs, oldest first, each with job, start, finish, ok, rows and calls; the 5-minute rows in the candle table do not count towards the instrument count (224 instruments have the newest 1day candle)", lambda: len(F.runs) == 20 and F.runs[0]["job"] == "collect_chains" and F.runs[0]["finished"] == datetime(2026, 12, 9, 8, 45, 50, 906144)
      and F.runs[-1]["job"] == "collect_futures" and all(a["finished"] <= b["finished"] for a, b in zip(F.runs, F.runs[1:])) and F.n_inst == 224 and F.runs[1]["calls"] == 0 and F.runs[2]["rows"] == 224)
check("the other facts: the snapshot reaches 10 Dec; the signal log has 8, 9 and 10 Dec; the newest backup holds signals to 10 Dec; the stored chain days are 8, 9, 10 Dec (the 'intraday' label is not an end-of-day chain); today's calls are 672", lambda: F.prices_day == D(10) and F.signal_days == {D(8), D(9), D(10)} and F.backup_day == D(10)
      and F.chain_days == {D(8), D(9), D(10)} and F.calls[D(11)] == 672 and F.calls[D(10)] == 3000 and F.notes == [])
before = {p.relative_to(R1).as_posix(): md5(p) for p in R1.rglob("*") if p.is_file()}
facts_of(DATA1, DB1); run_main("now", "--data", str(DATA1), "--db", str(DB1)); run_main("week", "--data", str(DATA1), "--db", str(DB1)); run_main("learn", "--data", str(DATA1), "--db", str(DB1))
check("READ ONLY: gathering the facts and running now, week and learn leave every file of the data folder, the database included, byte for byte unchanged and add no file", lambda: {p.relative_to(R1).as_posix(): md5(p) for p in R1.rglob("*") if p.is_file()} == before)
R2, DATA2, DB2 = make_world("w2_nodb", with_db=False, prices=None, signals=(), backup=None)
F2 = S.gather(DATA2, None, FRI)
check("A FOLDER WITH NOTHING in it (no database, no snapshot, no signals, no backup) gives empty facts and no crash", lambda: F2.runs == [] and F2.prices_day is None and F2.signal_days == set() and F2.backup_day is None and F2.chain_days is None and F2.intraday == {} and not F2.probe_done)
R3, DATA3, DB3 = make_world("w3_odd", backup=None, prices=None)
(DATA3 / "snapshot").mkdir(exist_ok=True); (DATA3 / "snapshot" / "meta.json").write_text("[1, 2]")
(DATA3 / "backups" / "workspace").mkdir(parents=True); (DATA3 / "backups" / "workspace" / "workspace_backup_20261211_083000.zip").write_bytes(b"this is not a zip")
(DATA3 / "intraday" / "not-a-date").mkdir(parents=True); (DATA3 / "intraday" / "2026-12-1").mkdir(); (DATA3 / "intraday" / "2026-12-11").mkdir(parents=True)
(DATA3 / "intraday" / "2026-12-11" / "events.jsonl").write_bytes(b"not json\n[1,2]\n" + (json.dumps(ev("start", T(11, 9, 5), every=3)) + "\n").encode() + b"\xff\xfe broken bytes\n")
F3 = gsafe(DATA3, DB3, FRI)
check("DAMAGED OR ODD FILES never crash it: a snapshot meta that is a list, a backup that is not a zip, intraday folders with names that are not days, an event log with bad lines and invalid bytes are all skipped or read as far as possible",
      lambda: F3.prices_day is None and F3.backup_day is None and list(F3.intraday) == [D(11)] and F3.intraday[D(11)]["started"] and F3.intraday[D(11)]["polls"] == 0)
check("the intraday day is read from its event log: polls, the time of the last poll, the stop reason, the start time and the interval", lambda: (lambda f: f.intraday[D(14)] == {"polls": 5, "last": T(14, 9, 30), "stop": None, "stop_t": None, "started": True, "start_t": T(14, 9, 5), "every": 3, "calls": 0}
      and f.intraday[D(15)]["stop"] == "complete" and f.intraday[D(15)]["every"] == 15 and f.intraday[D(15)]["stop_t"] == T(15, 9, 31))(fw("w4", intraday={D(14): session(D(14)), D(15): session(D(15), stop="complete", every=15)})))
check("a probe is recognised from its raw files (and not from an empty probe folder)", lambda: fw("w5", probe=True).probe_done and not fw("w6").probe_done)
os.environ["SHIM_LOCKED"] = "1" if ENGINE != "duckdb" else ""
slept, slept_g = [], []
real_sleep = S._time.sleep
S._time.sleep = slept_g.append
if ENGINE == "duckdb":
    real_connect = duckdb.connect
    duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("IO Error: Could not set lock on file X: Conflicting lock is held in python.exe (PID 1)"))
try:
    F_lock = gsafe(DATA1, DB1, FRI)
    err_lock = bad(S.open_ro, DB1, 3, 2.0, slept.append)
finally:
    S._time.sleep = real_sleep
    os.environ.pop("SHIM_LOCKED", None)
    if ENGINE == "duckdb": duckdb.connect = real_connect
check("A LOCKED DATABASE (the workspace or a script has it open): after three tries with two waits of 2 seconds it gives a plain note ('another program has the database open') and the rest of the facts (snapshot, signals, backup) are still read - nothing crashes",
      lambda: "another program has the database open" in (err_lock or "") and "Conflicting" not in (err_lock or "") and slept == [2.0, 2.0] and slept_g == [2.0, 2.0] and F_lock.runs == [] and F_lock.prices_day == D(10) and any("another program has the database open" in n for n in F_lock.notes))
sys.modules["duckdb"] = None
try:
    m_nopkg = bad(S.open_ro, DB1)
finally:
    sys.modules["duckdb"] = duckdb
check("a missing database file is a plain ScheduleError ('there is no database at ...'); without the duckdb package the message says 'pip install duckdb'", lambda: "there is no database at" in (bad(S.open_ro, TMP / "nowhere.duckdb") or "") and "pip install duckdb" in (m_nopkg or ""))

# ================================================================ 3. what your log teaches
L = learned_of(F)
chain_secs = sorted(secs(r[2], r[3]) for r in LOG if r[1] == "collect_chains" and r[6] > 0)
exp_chain = (chain_secs[1] + chain_secs[2]) / 2 / 60
def med(job): return statistics.median([secs(r[2], r[3]) for r in LOG if r[1] == job and r[6] > 0]) / 60
check("HOW LONG THINGS TAKE, from your log by hand: the 4 chain runs took 641, 651, 677 and 688 seconds, the median 664 s = 11.07 minutes; the 7 futures runs that asked Breeze (calls > 0) and the 6 history runs are counted the same way from the raw rows; runs that made no calls (ids 11, 15, 17) are not counted",
      lambda: abs(L.minutes["chains"] - 11.07) < 0.01 and abs(L.minutes["chains"] - med("collect_chains")) < 1e-9 and abs(L.minutes["futures"] - med("collect_futures")) < 1e-9 and abs(L.minutes["history"] - med("download_history")) < 1e-9
      and L.sources == {"chains": 4, "futures": 7, "history": 6} and 4.3 < L.minutes["futures"] < 4.5 and 2.2 < L.minutes["history"] < 2.3)
check("WHAT THEY COST, the median calls of the runs that asked: chains 947, 932, 948, 929 -> 939.5 -> 939 calls; futures 447; history 225", lambda: L.calls == {"collect_chains": 939, "collect_futures": 447, "download_history": 225})
check("the morning routine's length is the sum of what it runs - history, futures, snapshot (2), backup (2) and 3 minutes of typing - about 14 minutes; the evening's is chains + the database copy (2) + typing", lambda: abs(L.morning_minutes - (L.minutes["history"] + L.minutes["futures"] + 2 + 2 + 3)) < 1e-9 and 13 < L.morning_minutes < 15)
check("THE CANDLE ARRIVAL, from your log: exactly ONE window - the candle of Thu 10 Dec was NOT there when the data was asked for at 21:07 on Thursday and WAS there at 08:34 on Friday; the earlier asks (16:48, 19:02, 19:15) all found nothing but only the LATEST miss counts; the 9 Dec 16:12 run has no earlier ask to bracket it",
      lambda: len(L.windows) == 1 and L.windows[0]["day"] == D(10) and L.windows[0]["lo"] == datetime(2026, 12, 10, 21, 7, 50, 111405) and L.windows[0]["hi"] == datetime(2026, 12, 11, 8, 34, 19, 385615) and abs(L.windows[0]["lo_h"] - 5.1306) < 0.001 and abs(L.windows[0]["hi_h"] - 16.5720) < 0.001)
check("THE MORNING START: the latest time the candle was seen there, 08:34:19, rounded UP to 08:35 - never earlier than the candle can exist; the basis says it is an upper bound and that only an extra look can tell more", lambda: L.ready == (8, 35) and "the latest time it was seen there" in L.ready_basis and "only an extra look can tell" in L.ready_basis and "1 timed day" in L.ready_basis)
check("THE BRACKET IS WIDE (5.1 to 16.6 hours after the close, 11.4 hours), so an extra look is worthwhile; the best hour for it is the awake time nearest the middle of the bracket: 23:30 tonight (7.5 hours after 16:00) - the middle (02:50) is not an awake hour, 23:30 is 3.3 hours from it, 06:30 would be 3.7 hours",
      lambda: L.unresolved and L.window_now == (L.windows[0]["lo_h"], L.windows[0]["hi_h"]) and L.ask_offset_h == 7.5)
check("with no download runs at all, everything is a DEFAULT and says so: 11 + 5 + 3 minutes, the default costs, morning start 08:30, no window, no extra look", lambda: (lambda l: l.windows == [] and l.ready == (8, 30) and "default" in l.ready_basis and l.minutes["chains"] == 11.0 and l.calls["collect_chains"] == 930 and l.sources == {"chains": 0, "futures": 0, "history": 0} and l.ask_offset_h is None and not l.unresolved)(S.learn([], None)))
def run_(job, fin, rows, calls, ok=True, mins=2):
    f = S.parse_dt(fin)
    return {"job": job, "started": f - timedelta(minutes=mins), "finished": f, "ok": ok, "rows": rows, "calls": calls}
H = lambda fin, rows, calls=225, ok=True: run_("download_history", fin, rows, calls, ok)
check("A FAILED run and a run that made NO calls are not asks: with the 21:07 run failed and a no-call run at 22:00, the last miss is the 19:15 run", lambda: S.candle_windows([H("2026-12-10 19:15:00", 0), H("2026-12-10 21:07:00", 0, ok=False), H("2026-12-10 22:00:00", 0, calls=0), H("2026-12-11 08:34:00", 224)], 224)[0]["lo"] == T(10, 19, 15))
check("a catch-up run that stored two days (448 rows for 224 instruments) is not used as an arrival (it would hide the real time); one day (224) and 1.2 days (268) are; with the instrument count unknown nothing is filtered",
      lambda: S.candle_windows([H("2026-12-10 21:00:00", 0), H("2026-12-11 08:30:00", 448)], 224) == [] and len(S.candle_windows([H("2026-12-10 21:00:00", 0), H("2026-12-11 08:30:00", 268)], 224)) == 1 and len(S.candle_windows([H("2026-12-10 21:00:00", 0), H("2026-12-11 08:30:00", 448)], None)) == 1)
check("THE 40-HOUR LIMIT, exactly: a bracket from Friday 16:00 (the close) to Sunday 08:00 is 40.0 hours and is kept; to Sunday 08:01 it is dropped as meaningless (a weekend with no asks); a bracket spanning a weekend to Monday 08:30 (64.5 hours) is dropped", lambda: len(S.candle_windows([H("2026-12-11 16:00:00", 0), H("2026-12-13 08:00:00", 224)], 224)) == 1 and S.candle_windows([H("2026-12-11 16:00:00", 0), H("2026-12-13 08:01:00", 224)], 224) == [] and S.candle_windows([H("2026-12-11 21:00:00", 0), H("2026-12-14 08:30:00", 224)], 224) == [])
w_morning = S.candle_windows([H("2026-12-10 10:00:00", 0), H("2026-12-10 21:30:00", 0), H("2026-12-11 08:30:00", 224)], 224)
w_early = S.candle_windows([H("2026-12-11 10:00:00", 0), H("2026-12-12 08:30:00", 224)], 224)
check("A MISS BEFORE THE CLOSE SAYS NOTHING: a zero ask at 10:00 on the day itself (before 16:00) can not mean the candle was not yet published - the bracket starts at the 16:00 close instead (lo = 16:00, offset 0); a Saturday arrival belongs to Friday's candle",
      lambda: w_early[0]["lo"] == T(11, 16, 0) and w_early[0]["day"] == D(11) and w_early[0]["lo_h"] == 0.0 and abs(w_early[0]["hi_h"] - 16.5) < 1e-9 and w_morning[0]["lo"] == T(10, 21, 30))
check("an arrival the SAME EVENING (not there at 17:00, there at 21:30) is credited to that day, and the morning start becomes the first awake hour: nothing is ever scheduled before the awake time, and the basis says it was there the same evening",
      lambda: (lambda l: l.ready == (6, 30) and "already there by 21:30 the same evening" in l.ready_basis and l.windows[0]["day"] == D(10))(S.learn([H("2026-12-10 17:00:00", 0), H("2026-12-10 21:30:00", 224)], 224)))
check("THE MORNING START USES ONLY THE LAST 5 TIMED DAYS: six days whose candle was first seen at 08:00, 08:00, 08:00, 08:00, 08:00 and a much older one at 12:00 give 08:00 (08:00 rounded up), not 12:00; a new late day moves it to the new latest",
      lambda: (lambda mk: S.learn(mk(["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"], ["13:30", "08:00", "08:00", "08:00", "08:00", "08:00"]), 224).ready == (8, 0))(
          lambda days, his: sum([[H(f"{d_} 21:00:00", 0), H(f"{(datetime.strptime(d_, '%Y-%m-%d') + timedelta(days=1)):%Y-%m-%d} {hi}:00", 224)] for d_, hi in zip(days, his)], [])))
two = [H("2026-12-10 21:00:00", 0), H("2026-12-11 09:00:00", 224), H("2026-12-14 21:30:00", 0), H("2026-12-15 08:00:00", 224)]
Lw = S.learn(two, 224)
check("TWO DAYS NARROW THE BRACKET: day 1 'not there at 21:00, there at 09:00', day 2 'not there at 21:30, there at 08:00' - the arrival must be between 21:30 and 08:00 on both: the common bracket is 5.5 to 16.0 hours after the close; the morning start uses the later of the two 'there' times (09:00)",
      lambda: len(Lw.windows) == 2 and Lw.window_now == (5.5, 16.0) and Lw.ready == (9, 0))
check("when two days do NOT overlap (day 1 arrived between 21:00 and 22:00, day 2 between 22:30 and 07:00) the brackets are not combined: the latest one is used and the arrival is understood to vary from day to day",
      lambda: (lambda l: l.window_now == (l.windows[-1]["lo_h"], l.windows[-1]["hi_h"]) and abs(l.window_now[1] - l.window_now[0]) > 0)(S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-10 22:00:00", 224), H("2026-12-14 22:30:00", 0), H("2026-12-15 07:00:00", 224)], 224)))
check("a bracket of 1.5 hours or less is RESOLVED: no extra looks; a bracket of 1.6 hours is not; and once 8 days have been timed no more looks are asked for", lambda: not S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-10 22:30:00", 224)], 224).unresolved and S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-10 22:36:00", 224)], 224).unresolved
      and not S.learn(sum([[H(f"2026-12-{d_:02d} 20:00:00", 0), H(f"2026-12-{d_ + 1:02d} 08:00:00", 224)] for d_ in (1, 2, 3, 4, 7, 8, 9, 10)], []), 224).unresolved)
check("THE BEST HOUR FOR AN EXTRA LOOK, by hand: a bracket (5.0, 16.0) has its middle at 10.5; the awake evening ends at 23:30 (7.5 after 16:00) and the awake morning starts at 06:30 (14.5): 7.5 is 3.0 away and 14.5 is 4.0 away, so 23:30; a bracket (6.0, 15.0): middle 10.5 -> 7.5 is 3.0 away, 14.5 is 4.0 away -> 23:30 again; (13.0, 16.0): middle 14.5, inside the awake morning -> exactly 06:30 (offset 14.5)",
      lambda: S.best_ask_offset(5.0, 16.0, S.DEFAULT_AWAKE) == 7.5 and S.best_ask_offset(6.0, 15.0, S.DEFAULT_AWAKE) == 7.5 and S.best_ask_offset(13.0, 16.0, S.DEFAULT_AWAKE) == 14.5)
check("the extra look is placed strictly INSIDE the bracket with a quarter-hour margin: a bracket (7.4, 14.6) has no awake hour inside it at all after the margins (7.4+0.25 > 7.5? 7.65 > 7.5, and 14.6-0.25 = 14.35 < 14.5): None; widening the evening by waking later (--awake 06:30-23:59) makes 23:45 possible",
      lambda: S.best_ask_offset(7.4, 14.6, S.DEFAULT_AWAKE) is None and S.best_ask_offset(5.0, 16.0, ((6, 30), (23, 59))) == 7.75 and S.best_ask_offset(5.0, 16.0, ((6, 30), (23, 0))) == 7.0)
check("the result is on a quarter of an hour that is INSIDE the awake hours: --awake 06:30-23:59 gives 23:45 (7.75), never 24:00 (rounding goes down); --awake 08:00-22:00 puts the evening look at 22:00 (6.0); --awake 06:40-23:30 never goes before 06:40 in the morning interval", lambda: S.best_ask_offset(5.0, 16.0, ((8, 0), (22, 0))) == 6.0 and S.best_ask_offset(13.0, 16.0, ((6, 40), (23, 30))) == 14.75 and all((S.best_ask_offset(5.0, 16.0, aw) * 4) % 1 == 0 for aw in (((6, 30), (23, 59)), ((8, 0), (22, 0)))))

# ================================================================ 4. the timetable, job by job
Lm = learned_of(F)
check("THE MORNING WINDOW: the candle of Thursday is processed on Friday from 08:35 until 09:10 that day; Friday's candle on SATURDAY from 08:35 until MONDAY 09:10 (no session to hurry for on a weekend); with Monday a holiday the deadline moves to Tuesday 09:10",
      lambda: (lambda a, b, c: a.start == T(11, 8, 35) and a.deadline == T(11, 9, 10) and b.start == T(12, 8, 35) and b.deadline == T(14, 9, 10) and c.deadline == T(15, 9, 10))(S.morning_job(D(10), Lm, set()), S.morning_job(D(11), Lm, set()), S.morning_job(D(11), Lm, HOL)))
check("the morning job costs history + futures calls (225 + 447 = 672) and takes the learned 14 minutes; it needs the session key", lambda: S.morning_job(D(10), Lm, set()).calls == 672 and abs(S.morning_job(D(10), Lm, set()).minutes - Lm.morning_minutes) < 1e-9 and S.morning_job(D(10), Lm, set()).session)
def lm(ready): return S.Learned(minutes=dict(Lm.minutes), calls=dict(Lm.calls), ready=ready, morning_minutes=14.0)
check("TIGHT: with the candle first seen at 08:55 and a 14-minute run it ends at 09:09 - not tight; at 08:56 it ends at 09:10 - not tight (09:10 is the deadline itself); at 08:57 it would end at 09:11 - TIGHT, with a note; the same start on a weekend is never tight",
      lambda: not S.morning_job(D(10), lm((8, 55)), set()).tight and not S.morning_job(D(10), lm((8, 56)), set()).tight and S.morning_job(D(10), lm((8, 57)), set()).tight and "TIGHT" in S.morning_job(D(10), lm((8, 57)), set()).note and not S.morning_job(D(11), lm((8, 57)), set()).tight)
jobs_fri = S.jobs_for(D(11), Lm, set(), F)
check("A TRADING DAY'S JOBS: the intraday poll 09:00 to 15:30 (1,008 calls, advice to start by 09:10), the evening routine from 16:30 (earliest 16:00; 939 calls), the morning routine for that candle the next day, and - because the candle's arrival is still unresolved - one optional extra look at 23:30 (225 calls) with the bracket in its note",
      lambda: [j.kind for j in jobs_fri] == ["intraday", "evening", "morning", "ask"] and jobs_fri[0].start == T(11, 9, 0) and jobs_fri[0].deadline == T(11, 15, 30) and jobs_fri[0].calls == 1008 and jobs_fri[1].start == T(11, 16, 30) and jobs_fri[1].earliest == T(11, 16, 0) and jobs_fri[1].calls == 939
      and jobs_fri[3].start == T(11, 23, 30) and jobs_fri[3].optional and jobs_fri[3].calls == 225 and "not there at 21:07, there at 08:34" in jobs_fri[3].note and jobs_fri[1].deadline == T(11, 23, 59))
L_res = S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-10 22:00:00", 224)], 224)
check("no extra look is offered once the arrival is resolved or never timed", lambda: "ask" not in [j.kind for j in S.jobs_for(D(11), L_res, set(), F)] and "ask" not in [j.kind for j in S.jobs_for(D(11), S.learn([], None), set(), F)])

def stat(kind, day, now, f=None, L_=None, holidays=(), lookback=3, days_ahead=2):
    f = f or F
    its = items_at(now, f, L_ or Lm, holidays, days_ahead, lookback)
    it = find(its, kind, day)
    return (it.status, it.text) if it else (None, None)
check("EVENING, THE WHOLE DAY: at 16:10 on Friday 'LATER from 16:30 (allowed from 16:00 with a warning that the closing figures may still be settling)'; at 16:30 'DUE NOW'; at 23:58 still due; at 23:59:01 MISSED with what it costs (the chain was not taken and normally can not be recovered)",
      lambda: stat("evening", D(11), T(11, 16, 10)) == ("LATER", "from 16:30 (allowed from 16:00 with a warning that the closing figures may still be settling)") and stat("evening", D(11), T(11, 16, 30))[0] == "DUE NOW" and stat("evening", D(11), T(11, 23, 58))[0] == "DUE NOW"
      and stat("evening", D(11), T(11, 23, 59, 1))[0] == "MISSED" and "normally can not be recovered" in stat("evening", D(11), T(11, 23, 59, 1))[1] and stat("evening", D(11), T(11, 15, 0)) == ("LATER", "from 16:30"))
check("EVENING DONE is read from the STORED CHAINS first: the chain for Thursday 10 Dec is stored, so it is DONE ('the chain for Thu 10 Dec is stored') even though no run of yours finished that day after 16:00 would be needed; Tuesday 8 Dec - whose chain was stored by a MORNING run on the 9th - is also DONE, not a false 'missed'",
      lambda: stat("evening", D(10), FRI) == ("DONE", "the chain for Thu 10 Dec is stored") and stat("evening", D(8), FRI)[0] == "DONE")
F_nochain = fw("w7", chain_days=(D(8), D(9)))
F_nochain.chain_days = None
F_run = F_nochain
check("without the chain table the evening falls back to the log: a chain run with rows that finished after 16:00 that day (Thursday 16:41) counts - 'chain stored at 16:41' - and one that finished BEFORE 16:00 (the 08:45 run on 9 Dec) does not", lambda: stat("evening", D(10), FRI, F_run) == ("DONE", "chain stored at 16:41") and stat("evening", D(9), FRI, F_run)[0] == "DONE" and stat("evening", D(8), FRI, F_run)[0] == "MISSED")
F_ev = fw("w8", chain_days=(D(8), D(9), D(10), D(11)))
check("tonight's chain once stored: the evening job is DONE", lambda: stat("evening", D(11), T(11, 17, 0), F_ev) == ("DONE", "the chain for Fri 11 Dec is stored"))
check("MORNING: the candle of Thursday is fully processed (snapshot, signals and backup all reach 10 Dec): DONE; the candle of Friday: LATER on Saturday morning ('from 08:35'); and from 08:35 on Saturday 'DUE NOW'",
      lambda: stat("morning", D(10), FRI) == ("DONE", "snapshot, signals and backup reach Thu 10 Dec") and stat("morning", D(11), FRI) == ("LATER", "from 08:35") and stat("morning", D(11), T(12, 8, 34))[0] == "LATER" and stat("morning", D(11), T(12, 8, 35))[0] == "DUE NOW"
      and stat("morning", D(11), T(12, 12, 0))[0] == "DUE NOW" and stat("morning", D(11), T(13, 22, 0))[0] == "DUE NOW")
check("a MORNING NOT DONE BY THE DEADLINE is MISSED: Friday's candle still unprocessed on Monday at 09:10:01 - with the cost 'the signals were not logged before the open (they can still be logged late)'; at 09:10 exactly it is still due",
      lambda: stat("morning", D(11), T(14, 9, 10))[0] == "DUE NOW" and stat("morning", D(11), T(14, 9, 10, 1))[0] == "MISSED" and "can still be logged late" in stat("morning", D(11), T(14, 9, 10, 1))[1])
F_part = fw("w9", prices=D(10), signals=(D(8), D(9)), backup=D(9))
F_part2 = fw("w10", prices=D(9), signals=(D(8), D(9)), backup=D(9))
check("PARTLY DONE says what is missing: the snapshot reaches Thursday but the signals and the backup do not -> still open with 'missing: signals, backup'; nothing reaches it -> open with no list; one missing item is named alone", lambda: stat("morning", D(10), T(11, 7, 0), F_part)[0] == "LATER" and S.is_done(S.morning_job(D(10), Lm, set()), F_part) == ("open", "missing: signals, backup")
      and S.is_done(S.morning_job(D(10), Lm, set()), F_part2) == ("open", "") and S.is_done(S.morning_job(D(10), Lm, set()), fw("w11", signals=(D(8), D(9)))) == ("open", "missing: signals"))
check("a morning is done only when ALL THREE reach the day: backup one day behind -> open ('missing: backup'); signals logged for a LATER day only (a hole on the day itself) -> open ('missing: signals')", lambda: S.is_done(S.morning_job(D(10), Lm, set()), fw("w12", backup=D(9))) == ("open", "missing: backup")
      and S.is_done(S.morning_job(D(10), Lm, set()), fw("w13", signals=(D(8), D(9), D(11)))) == ("open", "missing: signals"))

# intraday
def intra(now, events=None, day=D(14), holidays=(), ever=True):
    evs = dict(events or {})
    if ever and day not in evs and D(11) not in evs: evs[D(11)] = session(D(11), stop="complete")
    f = fw("i" + str(abs(hash((str(now), str(sorted((k, len(v)) for k, v in evs.items())), day, ever)))), intraday=evs)
    return stat("intraday", day, now, f, holidays=holidays, days_ahead=4)
check("INTRADAY THE WHOLE DAY (Monday): at 08:00 'LATER from 09:00'; 09:00 'DUE NOW'; 09:10 still plain 'DUE NOW'; 09:11 'DUE NOW' with the late-start note (the polls before now are recorded as a gap); 15:29 still due; 15:31 not done: MISSED ('no intraday data for that day')",
      lambda: intra(T(14, 8, 0)) == ("LATER", "from 09:00") and intra(T(14, 9, 0)) == ("DUE NOW", "") and intra(T(14, 9, 10)) == ("DUE NOW", "") and "late start" in intra(T(14, 9, 11))[1] and intra(T(14, 15, 29))[0] == "DUE NOW" and intra(T(14, 15, 31))[0] == "MISSED" and "no intraday data" in intra(T(14, 15, 31))[1])
check("AN INTRADAY DAY THAT IS NOT RUN is MISSED only if the poll had already been used on an EARLIER day: with a first session on Friday, Monday (nothing run) is MISSED while Thursday - before the first day - is 'NOT SET UP'; with no session ever, every day is 'NOT SET UP' (not a missed day)",
      lambda: intra(T(14, 16, 0), ever=False) == ("NOT SET UP", "the intraday poll had not been used yet on that day") and intra(T(14, 16, 0), ever=True)[0] == "MISSED" and intra(T(14, 16, 0), ever=True, day=D(10))[0] == "NOT SET UP" and intra(T(14, 16, 0), ever=True, day=D(11))[0] == "DONE")
sessions = {D(14): session(D(14), last_poll=T(14, 10, 0))}
check("RUNNING: a poll 2 minutes ago and no stop line: RUNNING with the time of the last poll; a poll 7 minutes ago with 3-minute polling is still RUNNING (the limit is 10 minutes); 11 minutes ago it is PARTIAL - 'no poll since 10:00 and no stop line: is it still running?' - with the way out",
      lambda: intra(T(14, 10, 2), sessions) == ("RUNNING", "last poll 10:00") and intra(T(14, 10, 7), sessions)[0] == "RUNNING" and intra(T(14, 10, 11), sessions)[0] == "PARTIAL" and "no poll since 10:00 and no stop line: is it still running?" in intra(T(14, 10, 11), sessions)[1]
      and "does not repeat polls already collected" in intra(T(14, 10, 11), sessions)[1])
sessions15 = {D(14): session(D(14), last_poll=T(14, 10, 0), every=15)}
check("the freshness limit follows the poll interval: with 15-minute polling a poll 25 minutes ago is still RUNNING (twice the interval is 30), 31 minutes ago PARTIAL", lambda: intra(T(14, 10, 25), sessions15)[0] == "RUNNING" and intra(T(14, 10, 31), sessions15)[0] == "PARTIAL")
check("a session that FINISHED ('complete'), that stopped on a FROZEN market (a holiday) or on the BUDGET is DONE, each with its own words; one that stopped on a SESSION expiry, the daily limit, errors or Ctrl+C is PARTIAL with the time and reason while the day is still open",
      lambda: intra(T(14, 16, 0), {D(14): session(D(14), stop="complete", polls=126, last_poll=T(14, 15, 30))}) == ("DONE", "126 polls to the close") and "frozen" in intra(T(14, 16, 0), {D(14): session(D(14), stop="frozen")})[1] and intra(T(14, 16, 0), {D(14): session(D(14), stop="budget")})[0] == "DONE"
      and all(intra(T(14, 11, 0), {D(14): session(D(14), stop=r_, last_poll=T(14, 10, 30))})[0] == "PARTIAL" for r_ in ("session", "daily_limit", "errors", "interrupted")) and "stopped at 10:31 (session); 5 polls so far" in intra(T(14, 11, 0), {D(14): session(D(14), stop="session", last_poll=T(14, 10, 30))})[1])
check("a day that stopped early and is NOT restarted by 15:30 is PARTIAL (not missed: some data exists); polls with no stop line, seen after the session ended, count as DONE with a note (the window was closed after the session)", lambda: intra(T(14, 16, 0), {D(14): session(D(14), stop="session", last_poll=T(14, 10, 30))})[0] == "PARTIAL"
      and (lambda r_: r_[0] == "DONE" and "no stop line was written" in r_[1])(intra(T(14, 17, 0), {D(14): session(D(14), last_poll=T(14, 15, 30), polls=126)})))
check("HOLIDAYS: with Monday a holiday there is no intraday poll, no evening routine and no morning routine due for it; Tuesday's morning job covers Friday's candle (deadline Tuesday 09:10)", lambda: stat("intraday", D(14), T(14, 9, 30), holidays=[D(14)], days_ahead=3)[0] is None and stat("evening", D(14), T(14, 17, 0), holidays=[D(14)], days_ahead=3)[0] is None
      and (lambda a: a is not None and a.job.deadline == T(15, 9, 10))(find(items_at(T(14, 12, 0), F, Lm, [D(14)], 3, 3), "morning", D(11))))
# ask and probe
F_ask = fw("w14", extra_runs=[(40, "download_history", "2026-12-11 23:25:00", "2026-12-11 23:27:00", "ok", 0, 225)])
check("THE OPTIONAL EXTRA LOOK: LATER before 23:30; DUE NOW from 23:30; DONE ('asked at 23:27') when a download run that made calls finished within 30 minutes before to 90 minutes after the planned time; still offered after midnight while its 90 minutes last (until 01:00 Saturday) and not offered after that",
      lambda: stat("ask", D(11), T(11, 20, 0)) == ("LATER", "from 23:30") and stat("ask", D(11), T(11, 23, 30))[0] == "DUE NOW" and stat("ask", D(11), T(11, 23, 40), F_ask) == ("DONE", "asked at 23:27") and stat("ask", D(11), T(12, 0, 30))[0] == "DUE NOW" and stat("ask", D(11), T(12, 1, 0))[0] == "DUE NOW" and stat("ask", D(11), T(12, 1, 1)) == (None, None))
L_early = S.Learned(minutes=dict(Lm.minutes), calls=dict(Lm.calls), ready=(8, 35), morning_minutes=14.0, window_now=(5.0, 16.0), unresolved=True, ask_offset_h=5.5)
check("a passed optional look is SKIPPED, not 'done': a look planned for 21:30 (offset 5.5) has 90 minutes, to 23:00; at 23:00 it is still due, at 23:01 SKIPPED and the 'now' report does not list it; a look for a day before today whose window has passed is not offered at all",
      lambda: stat("ask", D(11), T(11, 21, 29), L_=L_early)[0] == "LATER" and stat("ask", D(11), T(11, 23, 0), L_=L_early)[0] == "DUE NOW" and stat("ask", D(11), T(11, 23, 1), L_=L_early)[0] == "SKIPPED" and "Optional" not in now_report(T(11, 23, 1), L_=L_early)[1]
      and stat("ask", D(10), T(11, 12, 0)) == (None, None))
check("with the awake day ending at 21:30 the tool puts the look at 06:30 next morning instead (it is nearer the middle of the bracket than 21:30 is): offset 14.5", lambda: learned_of(F, ((6, 30), (21, 30))).ask_offset_h == 14.5)
check("never more than 3 trading days of extra looks are offered (Fri, Mon, Tue here), so the calls stay bounded", lambda: [it.job.day for it in items_at(FRI, F, Lm, (), 12, 0) if it.job.kind == "ask"] == [D(11), D(14), D(15)])
check("THE PROBE: with an evening still to come today it is scheduled right after it ('from 16:46: so you type the session key once'); with the evening done or no evening today (weekend) it is DUE NOW; once the probe files exist it is not listed", lambda: (lambda it: it.status == "LATER" and it.text == "from 16:46" and "type the session key once" in it.job.note)(find(items_at(FRI, F, Lm), "probe"))
      and (lambda it: it.status == "DUE NOW")(find(items_at(T(12, 10, 0), F, Lm), "probe")) and (lambda it: it.status == "DUE NOW")(find(items_at(T(11, 17, 0), F_ev, Lm), "probe")) and find(items_at(FRI, fw("w15", probe=True), Lm), "probe") is None)

# ================================================================ 5. the 'now' report
c1, t1 = now_report(FRI)
check("NOW, Friday 16:10 (your real situation): the header; the morning of Thursday's candle DONE; the evening routine LATER 'from 16:30 (allowed from 16:00 ...)' with its command; Friday's morning LATER from 08:35 on Saturday; the probe LATER after the evening; the optional look at 23:30 marked optional; 'NEXT: at Fri 16:30: python scripts/routine.py evening'; calls used today 672 of 5,000; exit 0",
      lambda: c1 == 0 and t1.startswith("Now: Fri 11 Dec 2026 16:10") and "DONE      Morning routine" in t1 and "python scripts/routine.py evening" in t1 and "LATER     Evening routine" in t1 and "for Fri 11 Dec | Fri 11 Dec 16:30" in t1 and "from 08:35" in t1
      and "LATER     One-time look at a real option chain" in t1 and "[optional]" in t1 and "NEXT: at Fri 11 Dec 16:30: python scripts/routine.py evening   (Evening routine" in t1 and "Breeze calls used today so far: 672 of 5,000." in t1)
check("...and it does not list noise: no 'NOT SET UP' intraday line for the days before its first use, no intraday line at all, and only the one DONE line that belongs to today (Thursday's morning routine)", lambda: "NOT SET UP" not in t1 and "Intraday poll" not in t1 and "Thu 10 Dec 16:30" not in t1 and "SKIPPED" not in t1 and t1.count("DONE ") == 1)
c2, t2 = now_report(T(11, 16, 35))
check("NOW at 16:35: 'DUE NOW Evening routine' and 'NEXT: python scripts/routine.py evening'", lambda: "DUE NOW   Evening routine" in t2 and "NEXT: python scripts/routine.py evening" in t2 and c2 == 0)
F_after = fw("w16", chain_days=(D(8), D(9), D(10), D(11)))
c3, t3 = now_report(T(11, 17, 5), F_after)
check("NOW at 17:05 with tonight's chain stored: the evening DONE ('the chain for Fri 11 Dec is stored'), the probe DUE NOW (nothing earlier to wait for) and it is the NEXT action", lambda: "DONE      Evening routine" in t3 and "DUE NOW   One-time look" in t3 and "NEXT: python scripts/intraday.py probe" in t3)
c4, t4 = now_report(T(11, 23, 59, 30))
check("NOW after the evening deadline with no chain: MISSED, with the cost, the exit code is 2 (a script can tell something needs attention) - but it is NOT recommended as the next action (a past evening can not be redone): the next action is the probe, which can be done now",
      lambda: "MISSED    Evening routine" in t4 and "normally can not be recovered" in t4 and "NEXT: python scripts/routine.py evening" not in t4 and "NEXT: python scripts/intraday.py probe" in t4 and c4 == 2)
check("a MISSED MORNING routine IS recommended as the next action (the day's signals can still be logged late): Monday 09:30 with Friday's candle unprocessed", lambda: (lambda c_, t_: "MISSED    Morning routine" in t_ and "NEXT: python scripts/routine.py morning" in t_ and c_ == 2)(*now_report(T(14, 9, 30), F_after)))
c5, t5 = now_report(T(12, 9, 0), F_after)
check("NOW, Saturday 09:00: 'DUE NOW Morning routine' for Fri 11 Dec with its window (Sat 08:35 until Monday 09:10) and 'NEXT: python scripts/routine.py morning'", lambda: "DUE NOW   Morning routine" in t5 and "for Fri 11 Dec | Sat 12 Dec 08:35 - Mon 14 Dec 09:10" in t5 and "NEXT: python scripts/routine.py morning" in t5 and c5 == 0)
F_run_i = fw("w17", intraday={D(14): session(D(14), last_poll=T(14, 11, 0)), D(11): session(D(11), stop="complete")}, prices=D(11), signals=(D(8), D(9), D(10), D(11)), backup=D(11), chain_days=(D(8), D(9), D(10), D(11)))
c6, t6 = now_report(T(14, 11, 2), F_run_i)
check("NOW during a running session: 'RUNNING Intraday poll ... last poll 11:00'; the next thing is the evening routine at 16:30 (a running session is not 'to do'), exit 0", lambda: "RUNNING   Intraday poll" in t6 and "last poll 11:00" in t6 and "NEXT: at Mon 14 Dec 16:30: python scripts/routine.py evening" in t6 and c6 == 0)
F_tight = learned_of(F)
Lt = S.Learned(minutes=dict(Lm.minutes), calls=dict(Lm.calls), ready=(8, 58), morning_minutes=14.0)
F_coll = fw("w19", prices=D(9), signals=(D(8), D(9)), backup=D(9))
c7, t7 = say_of(S.cmd_now, items_at(T(11, 8, 0), F_coll, Lt), T(11, 8, 0), F_coll)
check("A WARNING WHEN THE TWO JOBS COLLIDE: with Thursday's candle still to process, the morning routine from 08:58 (14 minutes) and the intraday poll at 09:00, 'now' warns that the morning routine would still be running when the poll should start",
      lambda: "WARNING: the morning routine (08:58 + about 14 min) would still be running when the intraday poll should start (09:00)." in t7)
check("S.overlaps finds the pair when both are still to do, finds nothing once the morning routine is DONE (even from 08:58), and nothing when it would end before the poll starts (ready 08:35, 14 minutes -> 08:49)", lambda: len(S.overlaps(items_at(T(11, 8, 0), F_coll, Lt))) == 1 and S.overlaps(items_at(T(11, 8, 0), F, Lt)) == [] and S.overlaps(items_at(T(11, 8, 0), F_coll, Lm)) == [])

# ================================================================ 6. the week
def week_text(now=FRI, f=None, L_=None, holidays=(), days=7):
    out = []
    code = S.cmd_week(now, f or F, L_ or Lm, set(holidays), days, out.append)
    return code, "\n".join(out)
cw, tw = week_text()
check("THE WEEK from Friday 16:10: every day is listed with its kind (trading day, weekend), Friday has the evening routine and the optional look, Saturday the morning routine for Friday's candle, Monday the intraday poll and the evening routine, Tuesday the morning routine for Monday's candle too; the header gives the learned durations", lambda: cw == 0 and "Fri 11 Dec 2026 (trading day)" in tw and "Sat 12 Dec 2026 (weekend)" in tw and "Sun 13 Dec 2026 (weekend)" in tw and "Mon 14 Dec 2026 (trading day)" in tw
      and f"16:30-{S.hm(T(11, 16, 30) + timedelta(minutes=Lm.minutes['chains'] + 2 + 3))}  Evening routine" in tw and f"08:35-{S.hm(T(12, 8, 35) + timedelta(minutes=Lm.morning_minutes))}  Morning routine" in tw and "09:00-15:30  Intraday poll" in tw and "chains 11 min" in tw and "history 2 min" in tw)
check("...THE CALLS OF EACH DAY: Friday 939 (+225 for the optional look), Saturday 672, Sunday nothing, Monday 1,008 + 939 = 1,947 (+225), Tuesday 672 + 1,008 + 939 = 2,619 (+225); every day is far under 5,000", lambda: "calls planned: 939 of 5,000 (+225 if you do the optional look)" in tw and "calls planned: 672 of 5,000" in tw and "calls planned: 1,947 of 5,000 (+225" in tw and "calls planned: 2,619 of 5,000 (+225" in tw and "OVER THE LIMIT" not in tw)
check("a weekend day with nothing due says 'nothing to run'; the extra looks are listed only for the first three trading days; the probe is reported once, at the end, with its command; holidays are explained at the end", lambda: "Sun 13 Dec 2026 (weekend)\n  nothing to run." in tw and tw.count("Optional extra look") == 3 and "Not yet done, once: python scripts/intraday.py probe" in tw and "add them with --holidays" in tw)
Lbig = S.Learned(minutes=dict(Lm.minutes), calls={"collect_chains": 3500, "collect_futures": 447, "download_history": 225}, ready=(8, 35), morning_minutes=14.0)
wb = week_text(L_=Lbig)[1]
check("OVER THE LIMIT is flagged: if the chain run cost 3,500 calls, Monday's 1,008 + 3,500 = 4,508 is under 5,000 and NOT flagged, but Tuesday's 672 (morning) + 1,008 + 3,500 = 5,180 is, on every such day (Tue, Wed, Thu)",
      lambda: "calls planned: 4,508 of 5,000\n" in wb + "\n" and "4,508 of 5,000   OVER" not in wb and wb.count("calls planned: 5,180 of 5,000   OVER THE LIMIT") == 3)
cwh, twh = week_text(holidays=[D(14)])
check("WITH MONDAY A HOLIDAY: Monday is shown as a holiday with nothing to run, Tuesday has no intraday poll for Monday and no evening routine for Monday, and the morning routine for Friday's candle is on Saturday as before; Tuesday's intraday and evening are for Tuesday itself", lambda: "Mon 14 Dec 2026 (holiday)\n  nothing to run." in twh and "Tue 15 Dec 2026 (trading day)" in twh and twh.split("Tue 15 Dec 2026")[1].split("Wed 16 Dec 2026")[0].count("Intraday poll") == 1)
cw1, tw1 = week_text(days=1)
check("--days limits the plan: 1 day shows only today", lambda: "Sat 12 Dec" not in tw1 and "Fri 11 Dec 2026" in tw1)
cwt, twt = week_text(now=T(11, 16, 10), L_=Lt, f=fw("w20", prices=D(9), signals=(D(8), D(9)), backup=D(9)))
check("the plan warns about a collision for the days it shows (morning 08:58 + 14 minutes against the poll at 09:00)", lambda: "WARNING" in twt and "would still be running when the intraday poll should start" in twt)

# ================================================================ 7. the learn report
cl, tl = say_of(S.cmd_learn, Lm, F)
check("LEARN prints what your log says: chains about 11 min and 939 calls (median of 4 runs), futures and history the same way, the morning routine's total, the one timed window ('candle of Thu 10 Dec: not there at 21:07 (Thu), there at 08:34 (Fri) - a window of 11.4 hours'), the morning start 08:35 with its basis, and the best next extra look (23:30 that night)",
      lambda: cl == 0 and "chains   takes about  11 min and 939 calls  (median of 4 successful run(s))" in tl and "history  takes about   2 min and 225 calls  (median of 6 successful run(s))" in tl and "futures  takes about   4 min and 447 calls  (median of 7 successful run(s))" in tl and "needs about 14 min" in tl
      and "candle of Thu 10 Dec: not there at 21:07 (Thu), there at 08:34 (Fri) - a window of 11.4 hours" in tl and "Morning start used: 08:35 - the latest time it was seen there" in tl and "Best next extra look: 23:30 that night (225 calls)" in tl)
cl0, tl0 = say_of(S.cmd_learn, S.learn([], None), S.Facts())
check("LEARN with nothing logged says so for every figure ('default: no successful run is logged'), explains how to time the candle (two download runs at different times), and shows the default start", lambda: tl0.count("(default: no successful run is logged)") == 3 and "nothing has been timed yet" in tl0 and "Morning start used: 08:30 - default" in tl0)
cl2, tl2 = say_of(S.cmd_learn, S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-10 22:00:00", 224)], 224), S.Facts())
check("LEARN with a resolved bracket says no extra looks are scheduled", lambda: "narrow enough" in tl2 and "Best next extra look" not in tl2)

# ================================================================ 8. the calendar file
raw = S.build_ics(FRI, Lm)
text = raw.decode("utf-8")
unfolded = text.replace("\r\n ", "")
def parse_ics(t):
    cur, events, stack = None, [], []
    for line in t.split("\r\n"):
        if not line: continue
        if line == "BEGIN:VEVENT": cur = {"alarms": []}
        elif line == "END:VEVENT": events.append(cur); cur = None
        elif line == "BEGIN:VALARM": stack.append({})
        elif line == "END:VALARM": cur["alarms"].append(stack.pop())
        elif cur is not None:
            k, _, v = line.partition(":")
            (stack[-1] if stack else cur)[k] = v
    return events
EVS = parse_ics(unfolded)
check("THE CALENDAR FILE: starts and ends as a calendar, uses only CR LF line ends (checked on the exact bytes: a bare LF anywhere would break strict importers), has 3 events, each with a unique stable UID, a stamp, a start before its end, a weekly rule and one 10-minute display reminder",
      lambda: text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n") and raw.count(b"\r\n") == raw.count(b"\n") and len(EVS) == 3 and len({e["UID"] for e in EVS}) == 3 and all(e["UID"].endswith("@breeze-workspace") for e in EVS)
      and all(e["DTSTART"] < e["DTEND"] and e["RRULE"].startswith("FREQ=WEEKLY;BYDAY=") and len(e["alarms"]) == 1 and e["alarms"][0]["TRIGGER"] == "-PT10M" and e["alarms"][0]["ACTION"] == "DISPLAY" and e["DTSTAMP"] == "20261211T161000Z" for e in EVS))
by_uid = {e["UID"].split("@")[0].replace("bzw-", ""): e for e in EVS}
check("THE EVENTS: the evening routine Mon-Fri at 16:30 for the learned 16 minutes, the morning routine Tue-Sat at the learned 08:35 for 14 minutes, the intraday poll Mon-Fri 09:00 to 15:30; each first occurrence falls on a day the rule includes (Friday 11 Dec for all three: Friday is in each rule)",
      lambda: by_uid["evening"]["DTSTART"] == "20261211T163000" and by_uid["evening"]["RRULE"].endswith("MO,TU,WE,TH,FR") and by_uid["evening"]["DTEND"] == (T(11, 16, 30) + timedelta(minutes=Lm.minutes["chains"] + Lm.minutes["sync"] + S.PROMPT_MINUTES)).strftime("%Y%m%dT%H%M%S") and by_uid["morning"]["DTSTART"] == "20261211T083500" and by_uid["morning"]["RRULE"].endswith("TU,WE,TH,FR,SA")
      and by_uid["morning"]["DTEND"] == (T(11, 8, 35) + timedelta(minutes=Lm.morning_minutes)).strftime("%Y%m%dT%H%M%S") and by_uid["intraday"]["DTSTART"] == "20261211T090000" and by_uid["intraday"]["DTEND"] == "20261211T153000")
raw_sun = S.build_ics(T(13, 10, 0), Lm).decode()
ev_sun = {e["UID"].split("@")[0].replace("bzw-", ""): e for e in parse_ics(raw_sun.replace("\r\n ", ""))}
check("THE FIRST OCCURRENCE FOLLOWS THE RULE: generated on a Sunday, the morning event (Tue-Sat) starts on Tuesday 15 Dec and the others (Mon-Fri) on Monday 14 Dec - never on a day their own rule excludes", lambda: ev_sun["morning"]["DTSTART"].startswith("20261215") and ev_sun["evening"]["DTSTART"].startswith("20261214") and ev_sun["intraday"]["DTSTART"].startswith("20261214"))
UN = unfolded.replace("\\,", ",").replace("\\;", ";").replace("\\n", "\n")
check("the descriptions (read back with the escapes removed) carry the command and the warnings: the morning one the command, 'NOT READY' advice and the holiday note; the evening one that the chain cannot be taken later; every one says a session key is needed", lambda: "python scripts/routine.py morning" in UN and "If it says NOT READY, wait and run it again" in UN and "Skip it on a day after an exchange holiday" in UN and "normally can not be taken later" in UN and UN.count("session key") >= 3 and "NOT READY\\, wait" in unfolded)
check("TEXT ESCAPING per RFC 5545: a backslash, semicolon, comma and a new line in a value become \\\\, \\;, \\, and \\n - so a command with a comma can not split a field", lambda: S.ics_escape("a\\b;c,d\ne\r\nf") == "a\\\\b\\;c\\,d\\ne\\nf" and "\n" not in S.ics_escape("x\ny") and S.ics_escape("plain") == "plain")
long_line = "DESCRIPTION:" + "₹" * 40 + " " + "x" * 120
folded = S.ics_fold(long_line)
parts = folded.split("\r\n")
check("LINE FOLDING: no physical line is longer than 75 octets; continuation lines start with exactly one space; unfolding restores the original text exactly; a multi-byte character (the rupee sign, 3 octets) is never split in two; a short line is untouched",
      lambda: all(len(p.encode("utf-8")) <= 75 for p in parts) and all(p.startswith(" ") for p in parts[1:]) and "".join([parts[0]] + [p[1:] for p in parts[1:]]) == long_line and S.ics_fold("SHORT:line") == "SHORT:line" and all(p.encode("utf-8").decode("utf-8") for p in parts) and len(parts) >= 3)
check("every physical line of the real file is within 75 octets", lambda: all(len(l.encode("utf-8")) <= 75 for l in text.split("\r\n")))
DI = folder("ics_run")
cics, tics = run_main("ics", "--data", str(DI), "--db", str(DB1), "--out", str(DI / "my.ics"))
cics2, tics2 = run_main("ics", "--data", str(DI), "--db", str(DB1))
check("THE ICS COMMAND writes the file (the --out path, or data/schedule.ics by default), atomically (no .tmp left), says what is in it with the learned times and how to import it, and exits 0; running it twice gives the identical file",
      lambda: cics == 0 and (DI / "my.ics").exists() and (DI / "schedule.ics").exists() and not list(DI.glob("*.tmp")) and "evening routine at 16:30 (Mon-Fri), morning routine at 08:35 (Tue-Sat), intraday poll at 09:00 (Mon-Fri)" in tics and "Import it:" in tics and "delete that day's occurrence" in tics
      and md5(DI / "my.ics") == md5(DI / "schedule.ics"))
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        S.cmd_ics(type("A", (), {"out": str(DI / "x.ics")})(), DI, FRI, Lm, lambda s: None); err = None
    except OSError as e:
        err = str(e)
finally:
    os.replace = real_replace
check("a write that fails at the last step raises and leaves neither the target nor a .tmp file", lambda: err == "disk full" and not (DI / "x.ics").exists() and not list(DI.glob("*.tmp")))

# ================================================================ 9. the command line
cn, tn = run_main("--data", str(DATA1), "--db", str(DB1))
check("THE DEFAULT COMMAND is 'now'", lambda: cn == 0 and tn.startswith("Now: Fri 11 Dec 2026 16:10"))
cnd, tnd = run_main("now", "--data", str(DATA2), "--db", str(DATA2 / "none.duckdb"))
check("WITH NO DATABASE the tool still works from defaults and says so ('there is no database at ... durations, costs and candle timing are defaults'); the evening is still shown with its command; with nothing recorded the earlier days read as MISSED, so the exit code is 2", lambda: cnd == 2 and "there is no database at" in tnd and "defaults" in tnd and "python scripts/routine.py evening" in tnd)
check("bad options are refused with a plain STOP and exit 1: --days 0 and 61, --holidays 25-12-2026, --awake 25:00-26:00, and --now tomorrow (with the real clock, not an injected one)",
      lambda: all(run_main(*a)[0] == 1 and "STOP:" in run_main(*a)[1] for a in (("week", "--days", "0"), ("week", "--days", "61"), ("now", "--holidays", "25-12-2026"), ("now", "--awake", "25:00-26:00")))
      and (lambda o: (S.main(["now", "--now", "tomorrow"], out=o.append, now=None), "".join(o)))([])[0] == 1)
def cli(*args):
    e = dict(os.environ); e["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, str(HERE / "schedule.py"), *args], capture_output=True, text=True, env=e, encoding="utf-8", errors="replace", timeout=120)
r1 = cli("now", "--data", str(DATA1), "--db", str(DB1), "--now", "2026-12-11 16:10")
r2 = cli("week", "--data", str(DATA1), "--db", str(DB1), "--now", "2026-12-11 16:10")
r3 = cli("learn", "--data", str(DATA1), "--db", str(DB1), "--now", "2026-12-11 16:10")
r4 = cli("ics", "--data", str(DI), "--db", str(DB1), "--now", "2026-12-11 16:10")
r5 = cli("bogus")
check("AS A REAL PROGRAM: now, week, learn and ics each exit 0 with the right output and no traceback; an unknown command is refused by the argument parser (exit 2)", lambda: all(r.returncode == 0 and "Traceback" not in r.stderr for r in (r1, r2, r3, r4)) and "NEXT:" in r1.stdout and "calls planned" in r2.stdout and "needs about" in r3.stdout and "Written:" in r4.stdout and r5.returncode == 2)
r6 = cli("now", "--data", str(DATA1), "--db", str(DB1), "--now", "2026-12-12 00:05")
check("'now' exits 2 when something is MISSED (here, five minutes after midnight, Friday's evening chain is not stored) and 0 when nothing is (Friday 16:10) - what a script or a scheduled task can test", lambda: r6.returncode == 2 and "MISSED    Evening routine" in r6.stdout and r1.returncode == 0)
src = (HERE / "schedule.py").read_text(encoding="utf-8")
check("THE TOOL MAKES NO BREEZE CALL AND CHANGES NO DATA: no Breeze library, no network library, no secrets file, no SQL that changes data, no subprocess; the database is opened read-only only; the only file it writes is the calendar file",
      lambda: all(w not in src for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "secrets.toml", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ", "ALTER ", "subprocess", "place_order")) and src.count("duckdb.connect(") == 1 and "read_only=True" in src and src.count("write_bytes(") == 1)
# ================================================================ 10. gaps found by breaking the tool
check("parse_hhmm refuses 24:00 (a day has no hour 24)", lambda: "is not a time" in (bad(S.parse_hhmm, "24:00") or ""))
RX = [(41, "collect_chains", "2026-12-11 17:00:00", "2026-12-11 17:12:00", "OK", 50000, 900), (42, "collect_chains", "2026-12-11 18:00:00", "2026-12-11 18:12:00", " ok ", 0, 0), (43, "collect_chains", "2026-12-11 19:00:00", "2026-12-11 19:12:00", "error", 0, 900),
      (44, "download_history", None, "2026-12-11 20:00:00", "ok", 0, 225)]
RUNS_X = S.read_runs(make_world("wx", extra_runs=RX)[2])[-4:]
check("A RUN'S STATUS IS READ LENIENTLY ('OK' in capitals and ' ok ' with spaces are ok, 'error' is not) and a run with NO START TIME is read as starting when it finished (zero length) instead of failing", lambda: [r["ok"] for r in RUNS_X] == [True, True, False, True] and RUNS_X[3]["started"] == RUNS_X[3]["finished"])
check("THE INSTRUMENT COUNT IS FOR THE 1DAY CANDLES ONLY: 30 five-minute-only instruments on the newest day are not added to the 224 (and the 78 five-minute rows of a newer day do not move the day)", lambda: F.n_inst == 224)
check("THE NEWEST BACKUP IS THE ONE JUDGED: with an older backup that holds signals only to 7 Dec next to the newest (to 10 Dec), the backup day is 10 Dec", lambda: F.backup_day == D(10) and fw("wb", backup=D(12)).backup_day == D(12))
check("an EMPTY probe folder is not a probe", lambda: not fw("wp", probe="empty").probe_done and fw("wp2", probe=True).probe_done)
check("a corrupt event log is read as far as it goes (the bad lines are skipped and the good start line is kept)", lambda: F3.intraday.get(D(11), {}).get("started") is True and "crashed" not in F3.intraday)
check("TROUBLE IN THE DATABASE (here: a file that is not a database) becomes a note and defaults, never a crash, and the file facts are still read", lambda: (lambda f: f.runs == [] and f.prices_day == D(10) and any("could not be read" in n or "could not be opened" in n for n in f.notes))(
      (lambda dd: (dd.write_bytes(b"this is not a database" * 50), gsafe(DATA1, dd))[1])(TMP / "junk.duckdb")))
LF = [(50, "collect_chains", "2026-12-11 17:00:00", "2026-12-11 17:30:00", "error", 99999, 3000), (51, "download_history", "2026-12-11 17:00:00", "2026-12-11 18:00:00", "error", 0, 900)]
Lf = learned_of(fw("wf", extra_runs=LF))
check("FAILED RUNS TEACH NOTHING: a failed 30-minute chain run with 3,000 calls and a failed hour-long history run leave the learned durations, costs and counts exactly as before", lambda: Lf.minutes == Lm.minutes and Lf.calls == Lm.calls and Lf.sources == Lm.sources)
check("A WINDOW NEEDS AN EARLIER MISS: two stored runs in a row (17:00 on Thursday, 08:30 on Friday, no zero in between) bracket nothing", lambda: S.candle_windows([H("2026-12-10 17:00:00", 224), H("2026-12-11 08:30:00", 224)], 224) == [])
check("AN ARRIVAL AT NIGHT never schedules the morning run before you are up: a candle first seen at 02:00 gives the first awake hour 06:30 with a basis that says 'by 02:00 (night)' and is NOT the same-evening wording; one seen at 21:30 says 'the same evening'",
      lambda: (lambda l, e: l.ready == (6, 30) and "by 02:00 (night)" in l.ready_basis and "same evening" not in l.ready_basis and "same evening" in e.ready_basis)(S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-11 02:00:00", 224)], 224), S.learn([H("2026-12-10 17:00:00", 0), H("2026-12-10 21:30:00", 224)], 224))
      and S.learn([H("2026-12-10 21:00:00", 0), H("2026-12-11 08:00:00", 224)], 224).ready == (8, 0))
old_new = S.learn([H("2026-12-07 22:00:00", 0), H("2026-12-08 02:00:00", 224), H("2026-12-10 21:00:00", 0), H("2026-12-11 08:00:00", 224)], 224)
check("BRACKETS ARE COMBINED when they overlap: an older day 'not there at 22:00, there at 02:00' (6.0 to 10.0 hours after the close) and a newer day 'not at 21:00, there at 08:00' (5.0 to 16.0) together say 6.0 to 10.0 - narrower than the latest day alone", lambda: old_new.window_now == (6.0, 10.0))
check("THE LOOK MAY BE PLACED ANY TIME YOU ARE AWAKE AFTER THE EVENING RUN, not only late at night: a bracket of 16:30 to 19:00 (0.5 to 3.0 hours after the close) gets its look at 17:45 (1.75); a bracket 16:00 to 17:30 (16.0 to 17.5 hours: 08:00 to 09:30 next morning) gets 08:30 (16.5), never later than 08:30 so the morning routine can still follow",
      lambda: S.best_ask_offset(0.5, 3.0, S.DEFAULT_AWAKE) == 1.75 and S.best_ask_offset(16.0, 17.5, S.DEFAULT_AWAKE) == 16.5 and S.best_ask_offset(0.5, 0.9, S.DEFAULT_AWAKE) is None)
# evening done from the log only (no chain table)
def only_runs(drop_ids=(), extra=()):
    f = fw("wo" + str(abs(hash((tuple(drop_ids), tuple(extra))))), log=[r for r in LOG if r[0] not in drop_ids], extra_runs=extra)
    f.chain_days = None
    return f
check("WITHOUT THE CHAIN TABLE a chain run counts as the evening's only if it finished AFTER 16:00 that day and stored rows: for 9 Dec with only the 08:45 morning run (the 16:34 and 18:21 runs removed) the evening is NOT done; a 17:00 run with 0 rows on 11 Dec is NOT done; the same run with rows IS done",
      lambda: stat("evening", D(9), FRI, only_runs(drop_ids=(14, 16)))[0] == "MISSED" and stat("evening", D(11), T(11, 17, 30), only_runs(extra=[(60, "collect_chains", "2026-12-11 16:50:00", "2026-12-11 17:00:00", "ok", 0, 900)]))[0] == "DUE NOW"
      and stat("evening", D(11), T(11, 17, 30), only_runs(extra=[(61, "collect_chains", "2026-12-11 16:50:00", "2026-12-11 17:00:00", "ok", 50000, 900)]))[0] == "DONE")
Fq1 = fw("wq1", extra_runs=[(70, "download_history", "2026-12-11 21:45:00", "2026-12-11 21:47:00", "ok", 0, 225)])
Fq2 = fw("wq2", extra_runs=[(71, "download_history", "2026-12-11 23:27:00", "2026-12-11 23:28:00", "ok", 0, 0)])
Fq3 = fw("wq3", extra_runs=[(72, "download_history", "2026-12-11 23:05:00", "2026-12-11 23:06:00", "ok", 0, 225)])
check("THE EXTRA LOOK'S WINDOW IS EXACT: a run at 21:47 (nearly two hours before the planned 23:30) and a run at 23:28 that made NO calls do not count; a real run at 23:06 (24 minutes before) does", lambda: stat("ask", D(11), T(11, 23, 40), Fq1)[0] == "DUE NOW" and stat("ask", D(11), T(11, 23, 40), Fq2)[0] == "DUE NOW" and stat("ask", D(11), T(11, 23, 40), Fq3)[0] == "DONE")
its_sorted = items_at(T(11, 12, 0), F, Lm, (), 4, 3)
check("THE LIST IS IN TIME ORDER (start, then job)", lambda: [(i.job.start, i.job.kind) for i in its_sorted] == sorted((i.job.start, i.job.kind) for i in its_sorted) and len(its_sorted) > 6)
F_full = fw("wfull", intraday={D(11): session(D(11), stop="session", last_poll=T(11, 10, 30))}, prices=D(11), signals=(D(8), D(9), D(10), D(11)), backup=D(11), chain_days=(D(8), D(9), D(10), D(11)))
cp1, tp1 = now_report(T(12, 12, 0), F_full)
check("A STOPPED SESSION OF A PAST DAY is shown (PARTIAL) but is NOT the recommended next action - it can not be redone: on Saturday noon, with Friday's session stopped by a session expiry, the next action is the probe",
      lambda: "PARTIAL   Intraday poll" in tp1 and "NEXT: python scripts/intraday.py probe" in tp1 and "NEXT: python scripts/intraday.py run" not in tp1 and cp1 == 2)
c_tm, t_tm = now_report(T(14, 11, 2), F_run_i)
check("'NOW' SHOWS TODAY'S JOBS ONLY (and the morning run for today's candle that starts tomorrow): in the middle of Monday there is no line for Tuesday's jobs", lambda: "for Tue 15 Dec" not in t_tm and "for Mon 14 Dec" in t_tm and "RUNNING   Intraday poll" in t_tm)
cwd, twd = week_text(now=T(11, 17, 30), f=F_ev)
check("THE CALLS PLANNED FOR A DAY EXCLUDE WHAT IS ALREADY DONE: on Friday at 17:30 with the chain stored the evening shows [DONE] and Friday's plan is 0 calls (+225 for the optional look)", lambda: "[DONE]" in twd and "calls planned: 0 of 5,000 (+225 if you do the optional look)" in twd)
Lbig2 = S.Learned(minutes=dict(Lm.minutes), calls={"collect_chains": 3892, "collect_futures": 447, "download_history": 225}, ready=(8, 35), morning_minutes=14.0, window_now=(5.0, 16.0), unresolved=True, ask_offset_h=7.5)
wb2 = week_text(L_=Lbig2)[1]
check("THE OPTIONAL LOOK COUNTS TOWARDS THE LIMIT WARNING: a Monday of 1,008 + 3,892 = 4,900 is within 5,000 but with the optional 225 it is not, and the line says so", lambda: "calls planned: 4,900 of 5,000 (+225 if you do the optional look)   OVER THE LIMIT" in wb2 and "calls planned: 3,892 of 5,000 (+225 if you do the optional look)" in wb2 and "OVER THE LIMIT" not in wb2.split("Mon 14 Dec")[0])
check("ICS FOLDING AT THE EXACT LIMIT: a 75-octet line is left alone; a 76-octet line is folded (two physical lines, each within 75 octets, unfolding to the original)", lambda: S.ics_fold("A" * 75) == "A" * 75 and "\r\n " in S.ics_fold("A" * 76) and all(len(p.encode()) <= 75 for p in S.ics_fold("A" * 76).split("\r\n")) and S.ics_fold("A" * 76).replace("\r\n ", "") == "A" * 76 and "\r\n " not in S.ics_fold("A" * 70))

print(f"\nAll {passed} checks passed.")
