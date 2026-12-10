"""Offline test of the Step 26 fix: core/history.py and core/fno.py must never record a 'checked up to' day that the stored candles do not support.

No network, no Breeze, no secrets, and your real database is never opened: every database is a small synthetic one in a temporary folder. It exercises YOUR patched core/history.py and core/fno.py (the real
functions run_sync, sync_instrument, plan_calls, update_status, run_futures, sync_future, futures_needs_call ...) against a SIMULATED data provider that can publish a day late, skip a holiday, suspend one
instrument, return nothing, or return bad rows. Only the parts around them are replaced for the test: the call that turns Breeze's raw columns into candles, and the call that writes them (your own
core.transform and core.db are not exercised here - they are covered by their own tests).

WHICH DATABASE ENGINE. The databases are created with the real `duckdb` package when it is installed (on your machine), so the SQL in your two modules is checked against real DuckDB. Where it is not
installed (the author's sandbox) a SQLite stand-in is used: the first line of output says which engine ran.

It also checks the patcher (scripts/apply_step26.py) on small synthetic copies of the files: it changes only what it should, refuses anything unexpected, keeps backups, and puts your files back when the patched
ones cannot be imported."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

import pandas as pd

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

from core import history as H
from core import fno as F
if not (hasattr(H, "supported_marker") and hasattr(F, "_marker_supported")):
    raise SystemExit("STOP: core/history.py and core/fno.py do not have the Step 26 fix yet. Run  python scripts/apply_step26.py  first.")

passed = 0
def check(name, fn):
    """fn is called with no arguments and must return True. A crash inside it is a failure of THIS check (with the reason), never a crash of the whole test."""
    global passed
    try:
        ok = bool(fn())
        why = ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s26_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def D(m, d_): return date(2026, m, d_)
def NOW(m, d_, hh=16, mm=10): return datetime(2026, m, d_, hh, mm)
# 2026-12-07 is a Monday: Dec 8 Tue, Dec 9 Wed, Dec 10 Thu, Dec 11 Fri, Dec 12 Saturday
DEC = {n: D(12, n) for n in range(1, 31)}


# ================================================================ a simulated provider and database
def tdays(a, b, holidays=()):
    out, d = [], a
    while d <= b:
        if d.weekday() < 5 and d not in holidays:
            out.append(d)
        d += timedelta(days=1)
    return out
CASH_COLS = ["ts", "open", "high", "low", "close", "volume"]
FUT_COLS = ["trade_date", "expiry_date", "open", "high", "low", "close", "volume", "open_interest"]
class Market:
    """What the provider has. published: the newest day it has published (it can lag the clock). holidays: no candles that day. last_day: instrument (or (instrument, expiry)) -> its last candle day
    (a suspended or illiquid one). empty_all: every request gets an empty answer. bad: rows come back with a zero close. wrong_expiry: futures answers are for another contract."""
    def __init__(self, published, holidays=(), last_day=None, empty_all=False, bad=False, wrong_expiry=False):
        self.published, self.holidays, self.last_day, self.empty_all, self.bad, self.wrong_expiry = published, set(holidays), last_day or {}, empty_all, bad, wrong_expiry
class Client:
    def __init__(self, market, fail=None):
        self.m, self.calls_this_run, self.log, self.fail = market, 0, [], fail
    def historical(self, **kw):
        self.calls_this_run += 1
        self.log.append((kw["stock_code"], kw.get("expiry_date"), kw["from_date"], kw["to_date"]))
        if self.fail:
            raise self.fail
        fut = kw.get("product_type") == "futures"
        cols = FUT_COLS if fut else CASH_COLS
        key = (kw["stock_code"], kw.get("expiry_date")) if fut else kw["stock_code"]
        if self.m.empty_all:
            return pd.DataFrame(columns=cols)
        end = min(kw["to_date"], self.m.published, self.m.last_day.get(key, date.max), kw["expiry_date"] if fut else date.max)
        rows = []
        for d in tdays(kw["from_date"], end, self.m.holidays):
            px = 100.0 + d.day
            row = {"ts": pd.Timestamp(d), "open": px, "high": px + 1, "low": px - 1, "close": 0.0 if self.m.bad else px + 0.5, "volume": 1000.0}
            if fut:
                row = {"trade_date": pd.Timestamp(d), "expiry_date": pd.Timestamp(kw["expiry_date"] if not self.m.wrong_expiry else kw["expiry_date"] + timedelta(days=28)),
                       "open": px, "high": px + 1, "low": px - 1, "close": 0.0 if self.m.bad else px + 0.5, "volume": 1000.0, "open_interest": 10.0}
            rows.append(row)
        return pd.DataFrame(rows, columns=cols)
def _py(v):
    return v.to_pydatetime() if isinstance(v, pd.Timestamp) else v
def fake_upsert(con, table, df):
    if table == "candles_cash":
        for r in df.to_dict("records"):
            con.execute('DELETE FROM candles_cash WHERE stock_code = ? AND "interval" = ? AND ts = ?', [r["stock_code"], r["interval"], _py(r["ts"])])
            con.execute('INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)', [r["stock_code"], r["interval"], _py(r["ts"]), r["open"], r["high"], r["low"], r["close"], r["volume"]])
    else:
        for r in df.to_dict("records"):
            ed, td = _py(r["expiry_date"]).date(), _py(r["trade_date"]).date()
            con.execute("DELETE FROM futures_daily WHERE stock_code = ? AND expiry_date = ? AND trade_date = ?", [r["stock_code"], ed, td])
            con.execute("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [r["stock_code"], ed, td, r["open"], r["high"], r["low"], r["close"], r["volume"], r["open_interest"]])
    return len(df)
FAKE_DB = SimpleNamespace(upsert=fake_upsert)
FAKE_TR = SimpleNamespace(cash_candles=lambda raw, bar: raw.assign(interval=bar), futures_daily=lambda raw: raw.copy())
@contextmanager
def patched():
    saved = (H.db, H.transform, F.db, F.transform)
    H.db, H.transform, F.db, F.transform = FAKE_DB, FAKE_TR, FAKE_DB, FAKE_TR
    try:
        yield
    finally:
        H.db, H.transform, F.db, F.transform = saved
def new_con(name):
    p = folder(name) / "t.duckdb"
    con = duckdb.connect(str(p))
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
    con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, open_interest DOUBLE)")
    H.ensure_tables(con)
    F.ensure_tables(con)
    return con
CODES = ["C00", "C01", "C02", "C03"]
INSTR = [{"symbol": "SYM" + c[1:], "code": c} for c in CODES]
def seed_cash(con, code, through, start=DEC[1], marker="through", done=True, holidays=()):
    for d in tdays(start, through, holidays):
        con.execute('INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)', [code, "1day", datetime(d.year, d.month, d.day), 100.0 + d.day, 101.0 + d.day, 99.0 + d.day, 100.5 + d.day, 1000.0])
    mk = through if marker == "through" else marker
    con.execute("INSERT OR REPLACE INTO history_status (stock_code, bar_interval, backfill_done, checked_through, updated_at) VALUES (?, ?, ?, ?, ?)", [code, "1day", done, mk, datetime(2026, 12, 9, 16, 10)])
def markers(con):
    return {r[0]: H._to_date(r[1]) for r in con.execute("SELECT stock_code, checked_through FROM history_status ORDER BY stock_code").fetchall()}
def newest_by_code(con):
    return {r[0]: H._to_date(r[1]) for r in con.execute('SELECT stock_code, max(ts) FROM candles_cash WHERE "interval" = \'1day\' GROUP BY stock_code ORDER BY stock_code').fetchall()}
def n_rows(con, table="candles_cash"):
    return int(con.execute(f"SELECT count(*) FROM {table}").fetchall()[0][0])
def run_cash(con, market, now, max_calls=None, instruments=INSTR, fail=None):
    cl = Client(market, fail)
    with patched():
        res = H.run_sync(cl, con, instruments, now, years=0.02, chunk_days=30, max_calls=max_calls)
    return res, cl
def fut_universe(): return INSTR
EXPIRIES = {c: {"fut": [D(12, 29), date(2027, 1, 25)]} for c in CODES}
def seed_fut(con, code, expiry, through, start=DEC[1], marker="through"):
    for d in tdays(start, min(through, expiry)):
        con.execute("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [code, expiry, d, 100.0, 101.0, 99.0, 100.5, 1000.0, 10.0])
    if marker is not None:
        mk = through if marker == "through" else marker
        con.execute("INSERT OR REPLACE INTO futures_status (stock_code, expiry_date, checked_through, updated_at) VALUES (?, ?, ?, ?)", [code, expiry, mk, datetime(2026, 12, 9, 16, 12)])
def fmarkers(con):
    return {(r[0], H._to_date(r[1])): H._to_date(r[2]) for r in con.execute("SELECT stock_code, expiry_date, checked_through FROM futures_status ORDER BY 1, 2").fetchall()}
def fnewest(con):
    return {(r[0], H._to_date(r[1])): H._to_date(r[2]) for r in con.execute("SELECT stock_code, expiry_date, max(trade_date) FROM futures_daily GROUP BY 1, 2 ORDER BY 1, 2").fetchall()}
def run_fut(con, market, exp, fail=None, max_calls=None):
    cl = Client(market, fail)
    jobs, _ = F.plan_futures(con, fut_universe(), EXPIRIES, exp, 2)
    with patched():
        res = F.run_futures(cl, con, jobs, exp, lookback_days=100, max_calls=max_calls)
    return res, cl, jobs
def seeded_cash(name, through=DEC[8], marker="through", codes=CODES, **kw):
    con = new_con(name)
    for c in codes:
        seed_cash(con, c, through, marker=marker, **kw)
    return con
def seeded_fut(name, through=DEC[8], marker="through"):
    con = new_con(name)
    for c in CODES:
        for e in EXPIRIES[c]["fut"]:
            seed_fut(con, c, e, through, marker=marker)
    return con
ALL = lambda d_: {c: d_ for c in CODES}
FALL = lambda d_: {(c, e): d_ for c in CODES for e in EXPIRIES[c]["fut"]}


# ================================================================ 1. the marker rule, on its own
con = seeded_cash("rule", through=DEC[8])
check("supported_marker: a marker LATER than the newest candle stored for the instrument is cut back to that candle's day (9 Dec becomes 8 Dec)", lambda: H.supported_marker(con, "C00", DEC[9]) == DEC[8])
check("supported_marker: a marker equal to the newest candle, or earlier, is left alone (8 Dec stays, 5 Dec stays), and no marker stays no marker", lambda: H.supported_marker(con, "C00", DEC[8]) == DEC[8] and H.supported_marker(con, "C00", DEC[5]) == DEC[5] and H.supported_marker(con, "C00", None) is None)
check("supported_marker: an instrument with no candles at all keeps the marker it is given (nothing to compare with)", lambda: H.supported_marker(con, "NOPE", DEC[9]) == DEC[9])
con.execute('INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)', ["C00", "5minute", datetime(2026, 12, 9, 9, 45), 1.0, 2.0, 0.5, 1.5, 0.0])
check("5-MINUTE ROWS DO NOT COUNT: with a 5-minute candle stored for 9 Dec, the newest DAILY candle is still 8 Dec and the marker is still cut back to 8 Dec", lambda: H.supported_marker(con, "C00", DEC[9]) == DEC[8])
con.execute("UPDATE history_status SET checked_through = ? WHERE stock_code = 'C00'", [DEC[9]])
def heal_via_done():
    H.update_status(con, "C00", done=True)
    return markers(con)["C00"] == DEC[8]
check("update_status never writes more than the data supports: asked to keep a marker that is ahead (9 Dec) while only setting 'done', it writes 8 Dec - so every instrument a run touches heals itself", heal_via_done)
def clamp_on_write():
    H.update_status(con, "C01", checked=DEC[11])
    return markers(con)["C01"] == DEC[8]
check("update_status(checked=11 Dec) on an instrument whose newest candle is 8 Dec stores 8 Dec; update_status(checked=5 Dec) stores 5 Dec (behind is allowed)", lambda: clamp_on_write() and (H.update_status(con, "C02", checked=DEC[5]), markers(con)["C02"])[1] == DEC[5])
con.close()

# ================================================================ 2. THE BUG, end to end (daily candles)
def scenario_bug():
    con = seeded_cash("bug", through=DEC[8])
    mk = Market(published=DEC[8])
    r1, c1 = run_cash(con, mk, NOW(12, 9, 16, 10))
    m1, n1, rows1 = markers(con), c1.calls_this_run, n_rows(con)
    r2, c2 = run_cash(con, mk, NOW(12, 9, 20, 0))
    m2, n2 = markers(con), c2.calls_this_run
    mk.published = DEC[9]
    r3, c3 = run_cash(con, mk, NOW(12, 10, 8, 45))
    m3, n3, new3 = markers(con), c3.calls_this_run, newest_by_code(con)
    r4, c4 = run_cash(con, mk, NOW(12, 10, 8, 50))
    return dict(m1=m1, n1=n1, m2=m2, n2=n2, m3=m3, n3=n3, new3=new3, n4=c4.calls_this_run, res1=r1, rows=rows1, rows_end=n_rows(con))
S = scenario_bug()
check("THE BUG: at 16:10 on 9 Dec the provider has published only to 8 Dec. The old code recorded 9 Dec as the marker for all 4 instruments; now the marker stays at 8 Dec (what is stored), one call per instrument was made, and nothing new was stored", lambda: S["m1"] == ALL(DEC[8]) and S["n1"] == 4 and S["rows"] == 4 * len(tdays(DEC[1], DEC[8])) and S["rows_end"] == 4 * len(tdays(DEC[1], DEC[9])))
check("THE MISSING DAY IS ASKED FOR AGAIN: a second run that evening (still unpublished) asks again - 4 calls, markers still 8 Dec - instead of saying 'already up to date'", lambda: S["n2"] == 4 and S["m2"] == ALL(DEC[8]))
check("THE DAY ARRIVES AND IS FETCHED: once the provider has published 9 Dec, the next run (next morning, when 9 Dec is still the latest finished day) stores 9 Dec for all 4 instruments and the markers become 9 Dec", lambda: S["m3"] == ALL(DEC[9]) and S["new3"] == ALL(DEC[9]) and S["n3"] == 4)
check("AND THEN IT IS REALLY UP TO DATE: the run after that makes no calls at all", lambda: S["n4"] == 0)
check("the run result still reports each instrument with its status and call count (what download_history.py prints is unchanged in shape)", lambda: len(S["res1"]["results"]) == 4 and all(r["status"] == "ok" and r["calls"] == 1 and r["code"] in CODES for r in S["res1"]["results"]) and S["res1"]["exp"] == DEC[9] and S["res1"]["stopped"] is None)

# ================================================================ 3. markers that are ALREADY ahead (your database today)
def scenario_ahead(published):
    con = seeded_cash("ahead_" + str(published.day), through=DEC[8], marker=DEC[9])
    exp = H.expected_complete(NOW(12, 10, 13, 25))
    target = H.target_start(DEC[10], 0.02)
    planned = {c: H.plan_calls(con, c, exp, target, 30) for c in CODES}
    mk = Market(published=published)
    res, cl = run_cash(con, mk, NOW(12, 10, 13, 25))
    return dict(planned=planned, calls=cl.calls_this_run, markers=markers(con), new=newest_by_code(con), exp=exp)
SA = scenario_ahead(DEC[9])
check("YOUR DATABASE TODAY: markers say 9 Dec, candles end 8 Dec. The plan no longer says 'already up to date' - plan_calls counts one call for each instrument (it was 0 before)", lambda: SA["exp"] == DEC[9] and SA["planned"] == {c: 1 for c in CODES})
check("...and with no repair at all, one run corrects them: if 9 Dec has been published since, all 4 instruments fetch it (4 calls), 9 Dec is stored, the markers are 9 Dec", lambda: SA["calls"] == 4 and SA["new"] == ALL(DEC[9]) and SA["markers"] == ALL(DEC[9]))
SB = scenario_ahead(DEC[8])
check("...and if 9 Dec is STILL not published, the run lowers the markers to 8 Dec (the truth), stores nothing, and will ask again next time", lambda: SB["calls"] == 4 and SB["markers"] == ALL(DEC[8]) and SB["new"] == ALL(DEC[8]))
def scenario_mixed():
    con = new_con("mixed")
    seed_cash(con, "C00", DEC[8], marker=DEC[5]); seed_cash(con, "C01", DEC[8], marker=DEC[8]); seed_cash(con, "C02", DEC[8], marker=DEC[9]); seed_cash(con, "C03", DEC[8], marker=DEC[12])
    exp = H.expected_complete(NOW(12, 9, 16, 10))
    planned = {c: H.plan_calls(con, c, exp, H.target_start(DEC[9], 0.02), 30) for c in CODES}
    res, cl = run_cash(con, Market(published=DEC[9]), NOW(12, 9, 16, 10))
    return planned, markers(con)
SM = scenario_mixed()
check("MIXED MARKERS (5 Dec behind, 8 Dec right, 9 Dec ahead, 12 Dec far ahead) with data to 8 Dec and 9 Dec published: every one needs a call and all end at 9 Dec", lambda: SM[0] == {c: 1 for c in CODES} and SM[1] == ALL(DEC[9]))
def scenario_uptodate():
    con = seeded_cash("uptodate", through=DEC[9])
    exp = H.expected_complete(NOW(12, 9, 16, 10))
    planned = {c: H.plan_calls(con, c, exp, H.target_start(DEC[9], 0.02), 30) for c in CODES}
    res, cl = run_cash(con, Market(published=DEC[9]), NOW(12, 9, 16, 10))
    return planned, cl.calls_this_run, markers(con)
SU = scenario_uptodate()
check("A GENUINELY UP-TO-DATE DATABASE STAYS QUIET: markers and candles both at 9 Dec, exp 9 Dec: plan_calls is 0 for every instrument and the run makes no calls (the fix does not create pointless calls)", lambda: SU[0] == {c: 0 for c in CODES} and SU[1] == 0 and SU[2] == ALL(DEC[9]))

# ================================================================ 4. holidays, suspended instruments, first-time instruments, weekends
def scenario_holiday():
    con = seeded_cash("holiday", through=DEC[8])
    mk = Market(published=DEC[9], holidays={DEC[9]})
    r1, c1 = run_cash(con, mk, NOW(12, 9, 16, 10)); m1 = markers(con)
    r2, c2 = run_cash(con, mk, NOW(12, 9, 20, 0))
    mk.published = DEC[10]
    r3, c3 = run_cash(con, mk, NOW(12, 10, 16, 10))
    r4, c4 = run_cash(con, mk, NOW(12, 10, 16, 20))
    return dict(m1=m1, n1=c1.calls_this_run, n2=c2.calls_this_run, m3=markers(con), n3=c3.calls_this_run, n4=c4.calls_this_run, new=newest_by_code(con), rows=n_rows(con))
SH = scenario_holiday()
check("A MARKET HOLIDAY (9 Dec has no candles for anyone): the marker stays at the last trading day (8 Dec), and each run asks again (4 calls, finds nothing). This is the stated price of the fix: before, such a run was silent and also lost real days", lambda: SH["m1"] == ALL(DEC[8]) and SH["n1"] == 4 and SH["n2"] == 4)
check("...and on the next trading day (10 Dec) the holiday is stepped over: 10 Dec is stored, the markers are 10 Dec, nothing is stored for the holiday, and the following run makes no calls", lambda: SH["m3"] == ALL(DEC[10]) and SH["new"] == ALL(DEC[10]) and SH["n3"] == 4 and SH["n4"] == 0 and SH["rows"] == 4 * len(tdays(DEC[1], DEC[10], {DEC[9]})))
def scenario_suspended():
    con = new_con("suspended")
    for c in CODES[:3]:
        seed_cash(con, c, DEC[8])
    seed_cash(con, "C03", DEC[3])
    mk = Market(published=DEC[9], last_day={"C03": DEC[3]})
    r1, c1 = run_cash(con, mk, NOW(12, 10, 8, 45)); m1 = markers(con); n1 = c1.calls_this_run
    r2, c2 = run_cash(con, mk, NOW(12, 10, 8, 50))
    return m1, n1, c2.calls_this_run, [x[0] for x in c2.log], newest_by_code(con)
SS = scenario_suspended()
check("A SUSPENDED INSTRUMENT (no candles after 3 Dec) keeps a marker of 3 Dec, not 9 Dec - the marker never claims more than is stored - while the other three move to 9 Dec", lambda: SS[0] == {"C00": DEC[9], "C01": DEC[9], "C02": DEC[9], "C03": DEC[3]} and SS[4]["C03"] == DEC[3] and SS[4]["C00"] == DEC[9])
check("...the trade-off, stated: that instrument is asked for again on every run (1 call, the other three make none) until it trades again", lambda: SS[1] == 4 and SS[2] == 1 and SS[3] == ["C03"])
def scenario_first():
    con = new_con("first")
    mk = Market(published=DEC[8])
    res, cl = run_cash(con, mk, NOW(12, 9, 16, 10), instruments=INSTR[:1])
    return markers(con), newest_by_code(con), res, H.get_status(con, "C00")
SF = scenario_first()
check("A NEW INSTRUMENT (nothing stored) fetched at 16:10 on 9 Dec with the provider at 8 Dec: its candles are stored to 8 Dec and its marker is 8 Dec, not 9 Dec", lambda: SF[0] == {"C00": DEC[8]} and SF[1] == {"C00": DEC[8]} and SF[2]["results"][0]["rows"] > 0)
check("...and the backfill decision of the first-time branch is untouched: the instrument is marked as backfilled", lambda: SF[3][0] is True)
def scenario_weekend(published):
    con = seeded_cash("weekend_" + str(published.day), through=DEC[10], marker=DEC[10])
    res, cl = run_cash(con, Market(published=published), datetime(2026, 12, 12, 10, 0))
    return res["exp"], markers(con), cl.calls_this_run
SW1, SW2 = scenario_weekend(DEC[11]), scenario_weekend(DEC[10])
check("WEEKENDS: on Saturday 12 Dec the latest finished day is Friday 11 Dec; with Friday published every marker becomes 11 Dec; with only Thursday published they become 10 Dec (not Friday)", lambda: SW1[0] == DEC[11] and SW1[1] == ALL(DEC[11]) and SW1[2] == 4 and SW2[1] == ALL(DEC[10]) and SW2[2] == 4)
check("the date rule itself is unchanged: before 16:00 the latest finished day is the previous weekday, from 16:00 it is today, on a weekend it is Friday", lambda: H.expected_complete(NOW(12, 9, 15, 59)) == DEC[8] and H.expected_complete(NOW(12, 9, 16, 0)) == DEC[9] and H.expected_complete(NOW(12, 7, 9, 0)) == D(12, 4) and H.expected_complete(datetime(2026, 12, 13, 10, 0)) == DEC[11])

# ================================================================ 5. the run machinery is unchanged
def scenario_cap():
    con = seeded_cash("cap", through=DEC[8])
    res, cl = run_cash(con, Market(published=DEC[9]), NOW(12, 9, 16, 10), max_calls=2)
    return res["stopped"], markers(con), len(res["results"])
SC = scenario_cap()
check("THE CALL LIMIT STILL WORKS: with --max-calls 2 the run stops cleanly ('run_cap'), the first two instruments are brought up to 9 Dec and the other two keep their old marker (8 Dec) so the next run still picks them up", lambda: SC[0] == "run_cap" and SC[1] == {"C00": DEC[9], "C01": DEC[9], "C02": DEC[8], "C03": DEC[8]} and SC[2] == 2)
def scenario_errors():
    con = seeded_cash("errors", through=DEC[8])
    from core.breeze_client import BreezeError
    res, cl = run_cash(con, Market(published=DEC[9]), NOW(12, 9, 16, 10), fail=BreezeError("boom"))
    return res["stopped"], markers(con), [r["status"] for r in res["results"]]
SE = scenario_errors()
check("A FAILING PROVIDER IS HANDLED AS BEFORE: every call raises an error, the run stops after five in a row ('errors') when there are enough instruments, markers are not advanced; with 4 instruments all 4 are reported as errors", lambda: SE[1] == ALL(DEC[8]) and SE[2] == ["error"] * 4 and SE[0] is None)
def scenario_session():
    con = seeded_cash("session", through=DEC[8])
    from core.breeze_client import SessionExpired
    res, cl = run_cash(con, Market(published=DEC[9]), NOW(12, 9, 16, 10), fail=SessionExpired("expired"))
    return res["stopped"], markers(con)
SX = scenario_session()
check("AN EXPIRED SESSION STOPS THE RUN AT ONCE, as before ('session'), with no marker changed", lambda: SX[0] == "session" and SX[1] == ALL(DEC[8]))
def scenario_bad_rows():
    con = seeded_cash("badrows", through=DEC[8])
    res, cl = run_cash(con, Market(published=DEC[9], bad=True), NOW(12, 9, 16, 10))
    return markers(con), [r["bad"] for r in res["results"]], newest_by_code(con)
SBR = scenario_bad_rows()
check("CANDLES THAT FAIL THE CLEANING (zero close) are dropped as before, and because none was stored the marker is NOT advanced to 9 Dec", lambda: SBR[0] == ALL(DEC[8]) and SBR[2] == ALL(DEC[8]) and all(b > 0 for b in SBR[1]))
def scenario_no_dup():
    con = seeded_cash("nodup", through=DEC[8])
    run_cash(con, Market(published=DEC[9]), NOW(12, 10, 8, 45))
    run_cash(con, Market(published=DEC[9]), NOW(12, 10, 8, 46))
    return int(con.execute("SELECT count(*) FROM (SELECT stock_code, ts, count(*) c FROM candles_cash GROUP BY 1, 2 HAVING count(*) > 1) t").fetchall()[0][0]), n_rows(con)
SD = scenario_no_dup()
def scenario_overlap():
    con = seeded_cash("overlap", through=DEC[8])
    res, cl = run_cash(con, Market(published=DEC[9]), NOW(12, 10, 8, 45))
    return cl.log
SO = scenario_overlap()
check("THE LAST STORED DAY IS ASKED FOR AGAIN: each request starts at the newest stored day (8 Dec), not the day after, so a candle that was provisional when it was stored is replaced by the final one (and the request ends at the latest finished day, 9 Dec)", lambda: len(SO) == 4 and all(x[2] == DEC[8] and x[3] == DEC[9] for x in SO))
check("NO DUPLICATE CANDLES: fetching the same days again (the overlap day is always re-requested) leaves exactly one row per instrument and day", lambda: SD[0] == 0 and SD[1] == 4 * len(tdays(DEC[1], DEC[9])))

# ================================================================ 6. futures
cf = seeded_fut("frule", through=DEC[8])
check("_supported_day (futures): a marker later than the newest candle stored for THAT CONTRACT is cut back to it (9 Dec becomes 8 Dec); equal or earlier is left alone; a contract with no candles keeps what it is given; None stays None",
      lambda: F._supported_day(cf, "C00", D(12, 29), DEC[9]) == DEC[8] and F._supported_day(cf, "C00", D(12, 29), DEC[8]) == DEC[8] and F._supported_day(cf, "C00", D(12, 29), DEC[5]) == DEC[5]
      and F._supported_day(cf, "NOPE", D(12, 29), DEC[9]) == DEC[9] and F._supported_day(cf, "C00", D(12, 29), None) is None)
check("_marker_supported: true when the stored candles reach the marker (8 Dec marker, 8 Dec candle), false when they do not (9 Dec marker), false for a contract with no candles", lambda: F._marker_supported(cf, "C00", D(12, 29), DEC[8]) and not F._marker_supported(cf, "C00", D(12, 29), DEC[9]) and not F._marker_supported(cf, "NOPE", D(12, 29), DEC[8]))
def fut_set_clamps():
    F._set_fut_checked(cf, "C00", D(12, 29), DEC[11])
    a = fmarkers(cf)[("C00", D(12, 29))]
    F._set_fut_checked(cf, "C01", D(12, 29), DEC[5])
    return a == DEC[8] and fmarkers(cf)[("C01", D(12, 29))] == DEC[5]
check("_set_fut_checked never writes more than the contract's candles support: asked for 11 Dec it stores 8 Dec; asked for 5 Dec it stores 5 Dec", fut_set_clamps)
cf.close()
def scenario_fut_bug():
    con = seeded_fut("fbug", through=DEC[8])
    mk = Market(published=DEC[8])
    r1, c1, j1 = run_fut(con, mk, DEC[9]); m1, n1 = fmarkers(con), c1.calls_this_run
    r2, c2, j2 = run_fut(con, mk, DEC[9]); m2, n2 = fmarkers(con), c2.calls_this_run
    mk.published = DEC[9]
    r3, c3, j3 = run_fut(con, mk, DEC[9]); m3, n3, new3 = fmarkers(con), c3.calls_this_run, fnewest(con)
    r4, c4, j4 = run_fut(con, mk, DEC[9])
    return dict(m1=m1, n1=n1, m2=m2, n2=n2, need2=[j["needs_call"] for j in j2], m3=m3, n3=n3, new3=new3, n4=c4.calls_this_run, need4=[j["needs_call"] for j in j4], res1=r1)
SFB = scenario_fut_bug()
check("FUTURES, THE BUG: 8 contracts (4 instruments x 2 expiries), the provider at 8 Dec, exp 9 Dec: the old code wrote 9 Dec as every contract's marker; now the markers stay 8 Dec and one call per contract was made", lambda: SFB["m1"] == FALL(DEC[8]) and SFB["n1"] == 8)
check("...the next run asks for them again (plan_futures says every contract needs a call, 8 calls) instead of skipping them as up to date", lambda: SFB["need2"] == [True] * 8 and SFB["n2"] == 8 and SFB["m2"] == FALL(DEC[8]))
check("...once 9 Dec is published the contracts fetch it (8 calls), 9 Dec is stored for all 8, the markers become 9 Dec; then no contract needs a call and the run makes none", lambda: SFB["m3"] == FALL(DEC[9]) and SFB["new3"] == FALL(DEC[9]) and SFB["n3"] == 8 and SFB["need4"] == [False] * 8 and SFB["n4"] == 0)
check("the futures run result keeps its shape: one entry per contract with symbol, code, expiry, status ok and 1 call; nothing skipped on the first run", lambda: len(SFB["res1"]["results"]) == 8 and all(r["status"] == "ok" and r["calls"] == 1 and r["expiry"] in (D(12, 29), date(2027, 1, 25)) for r in SFB["res1"]["results"]) and SFB["res1"]["skipped"] == 0 and SFB["res1"]["stopped"] is None)
def scenario_fut_ahead(published):
    con = seeded_fut("fahead_" + str(published.day), through=DEC[8], marker=DEC[9])
    jobs, _ = F.plan_futures(con, fut_universe(), EXPIRIES, DEC[9], 2)
    need = [j["needs_call"] for j in jobs]
    res, cl, _ = run_fut(con, Market(published=published), DEC[9])
    return need, cl.calls_this_run, fmarkers(con), fnewest(con)
SFA, SFA2 = scenario_fut_ahead(DEC[9]), scenario_fut_ahead(DEC[8])
check("YOUR FUTURES TODAY: markers 9 Dec, candles 8 Dec. plan_futures now says every contract needs a call (it said none), and with 9 Dec published one run fetches it for all 8 contracts and sets the markers right - no repair needed", lambda: SFA[0] == [True] * 8 and SFA[1] == 8 and SFA[2] == FALL(DEC[9]) and SFA[3] == FALL(DEC[9]))
check("...and if 9 Dec is still unpublished the run lowers the markers to 8 Dec, stores nothing, and will ask again", lambda: SFA2[1] == 8 and SFA2[2] == FALL(DEC[8]) and SFA2[3] == FALL(DEC[8]))
def scenario_fut_empty():
    con = seeded_fut("fempty", through=DEC[8], marker=DEC[9])
    res, cl, _ = run_fut(con, Market(published=DEC[9], empty_all=True), DEC[9])
    return fmarkers(con), [r["status"] for r in res["results"]], fnewest(con)
SFE = scenario_fut_empty()
check("AN EMPTY ANSWER (the old code's 'a holiday: nothing new' branch) no longer writes the clock's day: with markers ahead at 9 Dec, an empty answer for every contract leaves them at 8 Dec, the day the data reaches", lambda: SFE[0] == FALL(DEC[8]) and SFE[1] == ["ok"] * 8 and SFE[2] == FALL(DEC[8]))
def scenario_fut_bad():
    con = seeded_fut("fbad", through=DEC[8], marker=DEC[8])
    res, cl, _ = run_fut(con, Market(published=DEC[9], bad=True), DEC[9])
    return fmarkers(con), [r["bad"] for r in res["results"]], fnewest(con)
SFD = scenario_fut_bad()
check("AN ANSWER THAT FAILS THE CLEANING (zero closes) stores nothing and no longer advances the marker to 9 Dec", lambda: SFD[0] == FALL(DEC[8]) and SFD[2] == FALL(DEC[8]) and all(b > 0 for b in SFD[1]))
def scenario_fut_wrong():
    con = seeded_fut("fwrong", through=DEC[8], marker=DEC[8])
    res, cl, _ = run_fut(con, Market(published=DEC[9], wrong_expiry=True), DEC[9])
    return fmarkers(con), [r["status"] for r in res["results"]], fnewest(con)
SFW = scenario_fut_wrong()
check("A RESPONSE FOR THE WRONG CONTRACT is still rejected as before (status 'mismatch'), stores nothing and leaves the marker alone", lambda: SFW[1] == ["mismatch"] * 8 and SFW[0] == FALL(DEC[8]) and SFW[2] == FALL(DEC[8]))
def scenario_fut_illiquid():
    con = new_con("fillq")
    for c in CODES:
        for e in EXPIRIES[c]["fut"]:
            seed_fut(con, c, e, DEC[3] if (c, e) == ("C03", date(2027, 1, 25)) else DEC[8])
    mk = Market(published=DEC[9], last_day={("C03", date(2027, 1, 25)): DEC[3]})
    r1, c1, _ = run_fut(con, mk, DEC[9]); m1, n1 = fmarkers(con), c1.calls_this_run
    r2, c2, _ = run_fut(con, mk, DEC[9])
    return m1, n1, c2.calls_this_run, [x[:2] for x in c2.log]
SFI = scenario_fut_illiquid()
check("A CONTRACT THAT STOPPED TRADING (no candles after 3 Dec) keeps a marker of 3 Dec while the other 7 move to 9 Dec; it is asked for again every run (1 call) until it trades - the stated trade-off", lambda: SFI[0][("C03", date(2027, 1, 25))] == DEC[3] and sum(1 for k, v in SFI[0].items() if v == DEC[9]) == 7 and SFI[1] == 8 and SFI[2] == 1 and SFI[3] == [("C03", date(2027, 1, 25))])
def scenario_fut_expired():
    con = new_con("fexp")
    exp_day = D(12, 4)
    seed_fut(con, "C00", exp_day, exp_day, marker=None)
    needs = F.futures_needs_call(con, "C00", exp_day, DEC[9])
    return needs, F.pick_expiries([exp_day, D(12, 29)], DEC[9], 2)
SFX = scenario_fut_expired()
check("EXPIRED CONTRACTS ARE STILL LEFT ALONE: a contract whose last candle is its expiry day needs no call even with no marker, and expiries that have passed are not picked", lambda: SFX[0] is False and SFX[1] == [D(12, 29)])
def scenario_fut_behind():
    con = new_con("fbehind")
    for c in CODES:
        for e in EXPIRIES[c]["fut"]:
            seed_fut(con, c, e, DEC[8], marker=DEC[5])
    res, cl, _ = run_fut(con, Market(published=DEC[9]), DEC[9])
    return fmarkers(con), cl.calls_this_run
SFBH = scenario_fut_behind()
check("A MARKER BEHIND THE DATA (5 Dec, candles to 8 Dec) still needs a call and ends at 9 Dec when 9 Dec is published", lambda: SFBH[1] == 8 and SFBH[0] == FALL(DEC[9]))
def scenario_fut_quiet():
    con = seeded_fut("fquiet", through=DEC[9])
    jobs, _ = F.plan_futures(con, fut_universe(), EXPIRIES, DEC[9], 2)
    res, cl, _ = run_fut(con, Market(published=DEC[9]), DEC[9])
    return [j["needs_call"] for j in jobs], cl.calls_this_run
SFQ = scenario_fut_quiet()
check("UP-TO-DATE FUTURES STAY QUIET: markers and candles at 9 Dec: no contract needs a call and the run makes none", lambda: SFQ[0] == [False] * 8 and SFQ[1] == 0)

# ================================================================ 7. the change is exactly what was intended
import difflib
def changed_lines(a, b):
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return [(tag, a[i1:i2], b[j1:j2]) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
H_SRC, F_SRC = Path(H.__file__).read_text(encoding="utf-8").splitlines(), Path(F.__file__).read_text(encoding="utf-8").splitlines()
check("THE PATCHED MODULES CONTAIN THE FIX AND NO OLD CALL SITE IS LEFT UNGUARDED: history.update_status clamps, plan_calls and sync_instrument carry the 'checked > mx' rule; futures_needs_call checks the data reaches the marker; _set_fut_checked clamps",
      lambda: "supported_marker(con, code, checked)" in "\n".join(H_SRC) and sum("checked > mx" in l for l in H_SRC) == 2 and "_marker_supported(con, code, expiry, checked)" in "\n".join(F_SRC) and "_write_fut_checked(con, code, expiry, _supported_day(con, code, expiry, d))" in "\n".join(F_SRC))
check("every place the INSERT OR REPLACE of a marker is written goes through the clamp: the only writers of history_status and futures_status are update_status and _write_fut_checked, and they are reached only through supported_marker and _supported_day",
      lambda: sum("INSERT OR REPLACE INTO history_status" in l for l in H_SRC) == 1 and sum("INSERT OR REPLACE INTO futures_status" in l for l in F_SRC) == 1 and sum("_write_fut_checked(" in l for l in F_SRC) == 2)

# ================================================================ 8. the patcher, on small synthetic copies of the two files
PATCHER = HERE / "apply_step26.py"
MINI_H = '''from datetime import datetime
def get_range(con, code):
    return None, None, 0
def get_status(con, code):
    return False, None
def update_status(con, code: str, done=None, checked=None) -> None:
    cur_done, cur_checked = get_status(con, code)
    done = cur_done if done is None else done
    checked = cur_checked if checked is None else checked
    con.execute("X", [code, done, checked])
def plan_calls(con, code, exp):
    mn, mx, _ = get_range(con, code)
    done, checked = get_status(con, code)
    calls = 0
    if mx is not None:
        if checked is None or checked < exp:
            calls += 1
    return calls
def sync_instrument(con, code, exp):
    mn, mx, _ = get_range(con, code)
    if mx is None:
        pass
    elif checked is None or checked < exp:          # update to the latest finished day
        update_status(con, code, checked=exp)
'''
MINI_F = '''from datetime import datetime
def _fut_range(con, code, expiry):
    return None, None, 0
def _fut_checked(con, code, expiry):
    return None
def _set_fut_checked(con, code, expiry, d):
    con.execute("INSERT OR REPLACE INTO futures_status VALUES (?, ?, ?, ?)", [code, expiry, d, datetime.now()])
def futures_needs_call(con, code, expiry, exp):
    checked = _fut_checked(con, code, expiry)
    if checked is not None and checked >= exp:
        return False
    return True
'''
def mini_project(name, crlf=False, hist=MINI_H, fno=MINI_F):
    root = folder(name)
    (root / "core").mkdir(); (root / "scripts").mkdir()
    (root / "core" / "__init__.py").write_text("")
    for rel, text in (("core/history.py", hist), ("core/fno.py", fno)):
        (root / rel).write_bytes((text.replace("\n", "\r\n") if crlf else text).encode())
    shutil.copy(PATCHER, root / "scripts" / "apply_step26.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step26.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def digest(root): return {rel: hashlib.md5((root / rel).read_bytes()).hexdigest() for rel in ("core/history.py", "core/fno.py")}
P1 = mini_project("p1"); before = digest(P1); orig_h, orig_f = (P1 / "core/history.py").read_text().splitlines(), (P1 / "core/fno.py").read_text().splitlines()
code1, out1 = patch(P1)
ph, pf = (P1 / "core/history.py").read_text().splitlines(), (P1 / "core/fno.py").read_text().splitlines()
ch_h, ch_f = changed_lines(orig_h, ph), changed_lines(orig_f, pf)
check("PATCHER: succeeds on the two files, says each was changed with a backup, and the import check passed", lambda: code1 == 0 and "Changed core/history.py" in out1 and "Changed core/fno.py" in out1 and "Import check passed" in out1 and len(list((P1 / "data/backups").glob("*.bak"))) == 2)
check("PATCHER changes only what it should: in history.py exactly two existing lines are replaced (the two 'checked < exp' tests) and one line and one block are added; in fno.py one existing line is replaced and two blocks are added (the helpers, and the wrapper that splits the writer in two); nothing else differs",
      lambda: [(t, a, b) for t, a, b in ch_h if t == "replace"] == [("replace", ["        if checked is None or checked < exp:"], ["        if checked is None or checked < exp or checked > mx:"]),
                                                                     ("replace", ["    elif checked is None or checked < exp:          # update to the latest finished day"], ["    elif checked is None or checked < exp or checked > mx:          # update to the latest finished day"])]
      and sum(1 for t, a, b in ch_h if t == "insert") == 2 and not [x for x in ch_h if x[0] == "delete"] and [(t, a) for t, a, b in ch_f if t == "replace"] == [("replace", ["    if checked is not None and checked >= exp:"])] and sum(1 for t, a, b in ch_f if t == "insert") == 2 and not [x for x in ch_f if x[0] == "delete"])
check("PATCHER backups are byte-identical to the originals", lambda: sorted(hashlib.md5(p.read_bytes()).hexdigest() for p in (P1 / "data/backups").glob("*.bak")) == sorted(before.values()))
after = digest(P1); code2, out2 = patch(P1)
check("PATCHER run a second time says 'Already applied', changes nothing and makes no new backup", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups").glob("*.bak"))) == 2)
P2 = mini_project("p2_crlf", crlf=True); code3, out3 = patch(P2)
P2u = mini_project("p2_lf"); patch(P2u)
check("PATCHER with Windows line endings: patched, every line ending in both files is still Windows-style, and the result equals the Unix result once the endings are normalised", lambda: code3 == 0 and all((P2 / r).read_bytes().count(b"\r\n") == (P2 / r).read_bytes().count(b"\n") for r in ("core/history.py", "core/fno.py"))
      and all((P2 / r).read_bytes().replace(b"\r\n", b"\n") == (P2u / r).read_bytes() for r in ("core/history.py", "core/fno.py")))
P3 = mini_project("p3_edited", hist=MINI_H.replace("        if checked is None or checked < exp:\n", "        if checked is None or checked <  exp:\n")); snap3 = digest(P3); code4, out4 = patch(P3)
check("PATCHER: when one expected line was edited by hand it stops (exit 1), names the file and the line, and changes NOTHING - not even the other file", lambda: code4 == 1 and "STOP. Nothing was changed." in out4 and "core/history.py" in out4 and "was not found" in out4 and "checked < exp" in out4 and digest(P3) == snap3 and not (P3 / "data/backups").exists())
P4 = mini_project("p4_twice", hist=MINI_H + "\ndef again(con, code, exp):\n    if True:\n        if checked is None or checked < exp:\n            return 1\n"); snap4 = digest(P4); code5, out5 = patch(P4)
check("PATCHER: text that appears twice where it must appear once is refused, not guessed", lambda: code5 == 1 and "appears 2 times" in out5 and digest(P4) == snap4)
P5 = mini_project("p5_missing"); (P5 / "core/fno.py").unlink(); code6, out6 = patch(P5)
check("PATCHER: a missing file is a plain stop naming it, nothing changed", lambda: code6 == 1 and "core/fno.py was not found" in out6 and (P5 / "core/history.py").read_bytes() == MINI_H.encode())
P6 = mini_project("p6_syntax", fno=MINI_F + "\ndef broken(:\n"); snap6 = digest(P6); code7, out7 = patch(P6)
check("PATCHER: a file that is already not valid Python is refused with the file named, and nothing is written", lambda: code7 == 1 and digest(P6) == snap6)
P7 = mini_project("p7_import", hist=MINI_H.replace("from datetime import datetime", "from datetime import datetime\nimport a_package_that_does_not_exist_anywhere")); code8, out8 = patch(P7)
check("PATCHER: if the modules could not be imported even before the change (the wrong Python), the files are still patched and the output says the import could not be tested and which Python to use", lambda: code8 == 0 and "could not be imported even BEFORE" in out8 and "(.venv)" in out8)
P8 = mini_project("p8_rollback"); snap8 = digest(P8)
src8 = (HERE / "apply_step26.py").read_text(encoding="utf-8").replace('assert callable(h.supported_marker) and callable(f._marker_supported) and callable(f._write_fut_checked)', 'assert callable(h.this_function_does_not_exist)')
(P8 / "scripts" / "apply_step26.py").write_text(src8, encoding="utf-8")
code9, out9 = patch(P8)
check("PATCHER ROLLS BACK: if the patched modules import but the new functions are not there (simulated), it puts the original files back byte for byte, says so, exits 1", lambda: code9 == 1 and "your original files were put back" in out9 and digest(P8) == snap8)
P9 = mini_project("p9_skip", hist=MINI_H.replace("from datetime import datetime", "from datetime import datetime\nimport a_package_that_does_not_exist_anywhere")); code10, out10 = patch(P9, "--no-import-check")
check("PATCHER --no-import-check skips the import test and says so", lambda: code10 == 0 and "import test was skipped" in out10)
P11 = mini_project("p11_noimport", hist=MINI_H.replace("from datetime import datetime", "from datetime import datetime\nopen(__file__ + '.imported', 'a').write('x')"))
code12, out12 = patch(P11, "--no-import-check")
touched_skip = list((P11 / "core").glob("*.imported"))
P12 = mini_project("p12_import", hist=MINI_H.replace("from datetime import datetime", "from datetime import datetime\nopen(__file__ + '.imported', 'a').write('x')")); patch(P12)
check("PATCHER --no-import-check really imports nothing (a module that leaves a mark when imported leaves none), while a normal run does import it (before and after the change)", lambda: code12 == 0 and touched_skip == [] and len(list((P12 / "core").glob("*.imported"))) == 1 and (P12 / "core/history.py.imported").read_text() == "xx")
P10 = mini_project("p10_semi", hist=MINI_H); patch(P10); (P10 / "core/fno.py").write_bytes(MINI_F.encode()); code11, out11 = patch(P10)
check("PATCHER finishes a half-applied state: history already patched, fno not: only fno is changed, and it says so", lambda: code11 == 0 and "Changed core/fno.py" in out11 and "Changed core/history.py" not in out11 and "_marker_supported" in (P10 / "core/fno.py").read_text())
print(f"\nAll {passed} checks passed.")
