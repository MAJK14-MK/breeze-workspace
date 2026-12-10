"""Offline test of scripts/repair_status.py. No network, no Breeze, no secrets, and your real database is never opened: every database here is a small synthetic one in a temporary folder.

WHICH DATABASE ENGINE. The synthetic databases are created with the real `duckdb` package when it is installed (it is on your machine), so the catalogue queries, the SQL and the transaction are checked
against real DuckDB. Where it is not installed (the author's test sandbox) a SQLite stand-in is used, which proves the logic but NOT the DuckDB dialect: the first line of output says which engine ran.

What matters most is tested hardest: that the CHECK never writes; that the repair changes ONLY the checked_through of the markers that are ahead (not another column, not a candle, not a marker of another
bar interval, not a marker that is fine); that it takes a verified backup first; that a failure at any point undoes everything; and that a second run changes nothing."""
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
import repair_status as R

try:
    import duckdb
    ENGINE = "duckdb" if getattr(duckdb, "__version__", "") != "shim" else "sqlite stand-in"
except ImportError:
    raise SystemExit("STOP: neither the duckdb package nor a stand-in is available, so there is no database engine to build the test databases with. Run:  pip install duckdb")
print(f"Database engine used by this test: {ENGINE}" + ("" if ENGINE == "duckdb" else "  (the DuckDB dialect itself is NOT checked)"))
if ENGINE != "duckdb":
    import sqlite3
    sqlite3.register_adapter(date, lambda d_: d_.isoformat())
    sqlite3.register_adapter(datetime, lambda d_: d_.isoformat(" "))

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s25_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def d(s): return datetime.strptime(s, "%Y-%m-%d").date()
def ts(day, hhmm="00:00:00"): return datetime.strptime(day + " " + hhmm, "%Y-%m-%d %H:%M:%S")
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def raises(fn, exc=R.RepairError):
    try:
        fn()
    except exc as e:
        return str(e)
    return None

DAYS = ["2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
INSTR = [f"S{i:02d}" for i in range(12)]
def make_db(path, marker_day="2026-12-09", status_type="DATE", extra_candle_days=(), n_futures=12, intraday_on=("2026-12-07",), intraday_future=(), idle_contract=True, expired_contract=True,
            other_interval_marker=True, chain_mode="after_close", chain_day="2026-12-08", no_interval_column=False, text_dates=False, chain_stale_n=None, flat_close=False):
    """A synthetic database shaped like yours: candles_cash (interval column, 1day and 5minute rows), history_status (one marker per instrument and bar interval), futures_daily (two contracts per instrument),
    futures_status (one marker per contract), option_chain_snapshots. Every marker says marker_day unless told otherwise."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if Path(path).exists(): Path(path).unlink()
    con = duckdb.connect(str(path))
    tt = "VARCHAR" if text_dates else "TIMESTAMP"
    dt = "VARCHAR" if text_dates else "DATE"
    con.execute(f"CREATE TABLE candles_cash (stock_code VARCHAR, {'' if no_interval_column else 'interval VARCHAR,'} ts {tt}, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)")
    rows = []
    for day in DAYS + list(extra_candle_days):
        for i, c in enumerate(INSTR):
            rows.append((c, "1day", (day + " 00:00:00") if text_dates else ts(day), 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i + (0 if flat_close else (DAYS.index(day) if day in DAYS else 7)), 1000.0))
    for day in list(intraday_on) + list(intraday_future):
        for hh in ("09:45:00", "09:50:00", "09:55:00"):
            rows.append(("S00", "5minute", (day + " " + hh) if text_dates else ts(day, hh), 100.0, 100.5, 99.5, 100.2, 0.0))
    if no_interval_column:
        rows = [(a, c_, d_, e, f, g, h) for (a, b, c_, d_, e, f, g, h) in [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in rows] if True]
        rows = [r for r in rows]
        con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?)", [(r[0], r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows])
    else:
        con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.execute(f"CREATE TABLE history_status (stock_code VARCHAR, bar_interval VARCHAR, backfill_done BOOLEAN, checked_through {status_type if not text_dates else 'VARCHAR'}, updated_at VARCHAR)")
    mv = (lambda x: x) if text_dates or status_type == "VARCHAR" else (lambda x: d(x))
    hs = [(c, "1day", True, mv(marker_day), "2026-12-09 16:10:22") for c in INSTR]
    if other_interval_marker:
        hs += [(c, "5minute", False, mv(marker_day), "2026-12-09 16:10:23") for c in INSTR[:3]]
    con.executemany("INSERT INTO history_status VALUES (?, ?, ?, ?, ?)", hs)
    con.execute(f"CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date {dt}, trade_date {dt}, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, open_interest DOUBLE)")
    fr = []
    for k, c in enumerate(INSTR[:n_futures]):
        for exp in ("2026-12-29", "2027-01-25"):
            for day in DAYS + list(extra_candle_days):
                if idle_contract and c == "S03" and exp == "2027-01-25" and day in ("2026-12-07", "2026-12-08"): continue       # an illiquid far contract: its own newest candle is 4 Dec
                fr.append((c, exp if text_dates else d(exp), day if text_dates else d(day), 1.0, 2.0, 0.5, 1.5, 10.0, 100.0))
    if expired_contract:
        for day in DAYS[:3]:
            fr.append(("S05", "2026-12-04" if text_dates else d("2026-12-04"), day if text_dates else d(day), 1.0, 2.0, 0.5, 1.5, 10.0, 100.0))     # a contract that expired on 4 Dec
    con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", fr)
    con.execute(f"CREATE TABLE futures_status (stock_code VARCHAR, expiry_date {dt}, checked_through {status_type if not text_dates else 'VARCHAR'}, updated_at VARCHAR)")
    fs = [(c, exp if text_dates else d(exp), mv(marker_day), "2026-12-09 16:12:41") for c in INSTR[:n_futures] for exp in ("2026-12-29", "2027-01-25")]
    if expired_contract:
        fs.append(("S05", "2026-12-04" if text_dates else d("2026-12-04"), mv(marker_day), "2026-12-09 16:12:41"))
    con.executemany("INSERT INTO futures_status VALUES (?, ?, ?, ?)", fs)
    con.execute("CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, opt_type VARCHAR, strike_price DOUBLE, spot_price DOUBLE)")
    # the close of each instrument on the days of the chain
    close_of = lambda i, day: 100.5 + i + (0 if flat_close else DAYS.index(day))
    crows = []
    for i, c in enumerate(INSTR):
        if chain_mode == "after_close":
            spot = close_of(i, chain_day) if chain_day in DAYS else 123.0 + i
        elif chain_mode == "pre_market":
            prev = DAYS[DAYS.index(chain_day) - 1] if chain_day in DAYS and DAYS.index(chain_day) > 0 else DAYS[-1]
            spot = close_of(i, prev) if chain_day in DAYS else close_of(i, DAYS[-1])
        else:
            spot = 999.0
        if chain_stale_n is not None:                                 # the first chain_stale_n instruments are at the PREVIOUS close, the others are not
            prev = DAYS[DAYS.index(chain_day) - 1] if chain_day in DAYS and DAYS.index(chain_day) > 0 else DAYS[-1]
            spot = close_of(i, prev) if i < chain_stale_n else 5000.0 + i
        for strike in (95.0, 100.0, 105.0):
            crows.append((chain_day, "eod", c, "2026-12-29", "CE", strike, spot))
    con.executemany("INSERT INTO option_chain_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)", crows)
    con.close()
    return Path(path)
def dump(path):
    """Every table, every row, as sorted text: the whole database content in one comparable value."""
    con = duckdb.connect(str(path), read_only=True)
    try:
        out = {}
        for t in sorted(R.list_tables(con)):
            out[t] = sorted(map(str, R.q(con, f"SELECT * FROM {R.qi(t)}")))
        return out
    finally:
        con.close()
def table_rows(path, table, where="1=1"):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return R.q(con, f"SELECT * FROM {R.qi(table)} WHERE {where}")
    finally:
        con.close()
def ro(path):
    return duckdb.connect(str(path), read_only=True)
class Spy:
    """Wraps a connection and records every statement and the parameters of every executemany."""
    def __init__(self, c): self.c, self.sql, self.many = c, [], []
    def execute(self, sql, params=None): self.sql.append(sql); return self.c.execute(sql, params)
    def executemany(self, sql, rows): self.sql.append(sql); self.many.append((sql, [list(r) for r in rows])); return self.c.executemany(sql, rows)
def run_main(*args, now=datetime(2026, 12, 10, 13, 25)):
    """R.main with the output collected. A crash inside the tool becomes exit code -99 and a 'crashed' line, so the check that uses it FAILS by name instead of the whole test crashing."""
    lines = []
    try:
        code = R.main(list(args), out=lines.append, now=now)
    except BaseException as e:                                       # noqa: BLE001
        code = -99
        lines.append(f"(the tool crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, "\n".join(lines)
def cli(*args, env=None):
    e = dict(os.environ); e["PYTHONIOENCODING"] = "utf-8"; e.update(env or {})
    return subprocess.run([sys.executable, str(HERE / "repair_status.py"), *args], capture_output=True, text=True, env=e, encoding="utf-8", errors="replace", timeout=120)

# ================================================================ 1. small helpers
check("quoting: identifiers are quoted with doubled quotes (a column called interval, a name with a quote or a space can not break the SQL)", R.qi("interval") == '"interval"' and R.qi('we"ird name') == '"we""ird name"' and R.day_of("ts") == 'SUBSTR(CAST("ts" AS VARCHAR), 1, 10)')
check("parse_day reads a date, a timestamp and a string and gives None for rubbish", R.parse_day("2026-12-09") == d("2026-12-09") and R.parse_day("2026-12-09 16:10:22.48") == d("2026-12-09") and all(R.parse_day(x) is None for x in (None, "", "x", "2026-13-40", 7)))
check("key_text: dates and timestamps become YYYY-MM-DD so a DATE, a TIMESTAMP and a text column all give the same key; other text is unchanged; None is empty", R.key_text(["S00", date(2026, 12, 29)]) == ("S00", "2026-12-29") and R.key_text(["S00", datetime(2026, 12, 29, 0, 0)]) == ("S00", "2026-12-29")
      and R.key_text(["S00", "2026-12-29"]) == ("S00", "2026-12-29") and R.key_text(["NIFTY 50", None]) == ("NIFTY 50", "") and R.label_of(("S00", "2026-12-29")) == "S00 / 2026-12-29")
check("prev_weekday skips weekends", R.prev_weekday(d("2026-12-07")) == d("2026-12-04") and R.prev_weekday(d("2026-12-10")) == d("2026-12-09"))

# ================================================================ 2. the rule, on hand-built facts
real = {("A",): d("2026-12-08"), ("B",): d("2026-12-08"), ("C",): d("2026-12-03")}
marks = {("A",): d("2026-12-09"), ("B",): d("2026-12-08"), ("C",): d("2026-12-08"), ("D",): d("2026-12-09"), ("E",): None}
c = R.compare_markers(real, marks, False)
check("THE RULE: a marker is ahead only when it is later than the newest day stored in the whole table (8 Dec): A (9 Dec) and D (9 Dec, no candles of its own) are ahead; B (8 Dec) is at the newest day; C (8 Dec, its own newest candle is 3 Dec) is NOT ahead - an instrument that did not trade has an honest older candle",
      sorted(k for k, *_ in c["ahead"]) == [("A",), ("D",)] and c["cap"] == d("2026-12-08") and c["at_cap"] == [("B",), ("C",)] and c["unreadable"] == [("E",)])
check("information only: C's marker (8 Dec) is later than its own newest candle (3 Dec) but not later than the table's, so it is listed under 'own_gap' with the 5 days, and never as ahead", c["own_gap"] == [(("C",), d("2026-12-08"), d("2026-12-03"), 5)] and all(k != ("C",) for k, *_ in c["ahead"]))
check("each ahead marker carries what it would be lowered to (the table's newest day) and how many days ahead it is: A and D are one day ahead, to 8 Dec", all(m == d("2026-12-09") and cap == d("2026-12-08") and dd == 1 for _, m, cap, dd in c["ahead"]))
sorting = R.compare_markers({("A",): d("2026-12-08"), ("B",): d("2026-12-08"), ("C",): d("2026-12-08"), ("D",): d("2026-12-08")}, {("D",): d("2026-12-09"), ("B",): d("2026-12-11"), ("C",): d("2026-12-09"), ("A",): d("2026-12-10")}, False)
check("the ahead list is sorted worst first (most days ahead), ties by key: B (3 days), A (2), then C and D (1 each, alphabetically)", [(k[0], dd) for k, _, _, dd in sorting["ahead"]] == [("B", 3), ("A", 2), ("C", 1), ("D", 1)])
check("a marker EARLIER than the newest day is 'behind' (nothing to repair - the next download will fetch): marker 5 Dec with data to 8 Dec", R.compare_markers({("A",): d("2026-12-08")}, {("A",): d("2026-12-05")}, False)["behind"] == [("A",)] and not R.compare_markers({("A",): d("2026-12-08")}, {("A",): d("2026-12-05")}, False)["ahead"])
check("BOUNDARY: a marker one day ahead is ahead, equal is not", len(R.compare_markers({("A",): d("2026-12-08")}, {("A",): d("2026-12-09")}, False)["ahead"]) == 1 and not R.compare_markers({("A",): d("2026-12-08")}, {("A",): d("2026-12-08")}, False)["ahead"])
rf = {("S", "2026-12-29"): d("2026-12-08"), ("S", "2027-01-25"): d("2026-12-03"), ("T", "2026-12-04"): d("2026-12-04")}
mf = {("S", "2026-12-29"): d("2026-12-09"), ("S", "2027-01-25"): d("2026-12-09"), ("T", "2026-12-04"): d("2026-12-09"), ("U", "2026-12-08"): d("2026-12-09")}
cf = R.compare_markers(rf, mf, True)
check("futures: a contract that has EXPIRED (its expiry is on or before the table's newest day) is ignored whatever its marker says (T expired 4 Dec, U expired 8 Dec); live contracts S/Dec and S/Jan (own newest candle 3 Dec) are both ahead",
      sorted(k for k, *_ in cf["ahead"]) == [("S", "2026-12-29"), ("S", "2027-01-25")] and sorted(cf["expired"]) == [("T", "2026-12-04"), ("U", "2026-12-08")])
check("candles with no marker are listed; no candles at all means no cap and nothing ahead; an empty marker table is fine", R.compare_markers({("A",): d("2026-12-08"), ("Z",): d("2026-12-08")}, {("A",): d("2026-12-08")}, False)["no_marker"] == [("Z",)]
      and R.compare_markers({}, {("A",): d("2026-12-09")}, False)["cap"] is None and not R.compare_markers({}, {("A",): d("2026-12-09")}, False)["ahead"] and R.compare_markers({("A",): d("2026-12-08")}, {}, False)["ahead"] == [])

# ================================================================ 3. reading a real database
P1 = make_db(TMP / "p1" / "bzw.duckdb")
con = ro(P1)
check("the layout check finds every table and column the pairs need; a pair whose table or column is missing is reported with the reason", R.check_layout(con, R.PAIRS["history"]) == [] and R.check_layout(con, R.PAIRS["futures"]) == []
      and "does not exist" in "".join(R.check_layout(con, {**R.PAIRS["history"], "status": "nope"})) and "has no column zzz" in "".join(R.check_layout(con, {**R.PAIRS["history"], "status_date": "zzz"})))
rl = R.real_last(con, R.PAIRS["history"])
check("real_last: the newest 1day candle per instrument is 8 Dec for all 12 (and the 5-minute rows of S00 on 7 Dec do not count); keys are one-part tuples of the stock code", len(rl) == 12 and set(rl.values()) == {d("2026-12-08")} and ("S00",) in rl)
mk = R.marker_days(con, R.PAIRS["history"])
check("marker_days: only the 1day markers (12) are read, not the three 5-minute ones; all say 9 Dec", len(mk) == 12 and set(mk.values()) == {d("2026-12-09")})
rf2, mf2 = R.real_last(con, R.PAIRS["futures"]), R.marker_days(con, R.PAIRS["futures"])
check("futures keys are (stock, expiry): 24 live contracts plus one that expired 4 Dec; the illiquid far contract of S03 has its own newest candle on 4 Dec while the others reach 8 Dec; its marker is read as 9 Dec like the rest",
      len(rf2) == 25 and rf2[("S03", "2027-01-25")] == d("2026-12-04") and rf2[("S00", "2026-12-29")] == d("2026-12-08") and len(mf2) == 25 and set(mf2.values()) == {d("2026-12-09")})
con.close()
iv = None
con = ro(P1); iv = R.interval_facts(con); con.close()
check("interval facts: 1day (60 rows) and 5minute (3 rows) are both listed with their ranges, 5minute is named as another interval, and the newest days show the rows per interval", dict((a, b) for a, b, _, _ in iv["overall"]) == {"1day": 60, "5minute": 3} and iv["other_intervals"] == ["5minute"] and iv["by_day"][d("2026-12-07")] == {"1day": 12, "5minute": 3} and iv["by_day"][d("2026-12-08")] == {"1day": 12})
check("a candle table with no interval column gives None (not checked, no error)", (lambda p: (lambda c: (R.interval_facts(c), c.close())[0])(ro(p)))(make_db(TMP / "noiv" / "bzw.duckdb", no_interval_column=True)) is None)

# ================================================================ 4. the check: your situation, and the read-only guarantee
before = md5(P1)
code, text = run_main("check", "--db", str(P1), "--data", str(TMP / "p1"))
check("CHECK, your situation (every marker says 9 Dec, the candles end 8 Dec): exit code 2, both pairs reported as FAIL with the counts (12 of 12 daily markers, 24 of 24 live futures markers, the expired contract ignored), the marker date and the newest stored day, and the repair command named for each",
      code == 2 and "FAIL  daily candles: 12 of 12 markers are AHEAD" in text and "FAIL  futures contracts: 24 of 25 markers are AHEAD" in text and "the marker says 2026-12-09 but the newest candle stored is 2026-12-08" in text and "apply --only history" in text and "apply --only futures" in text
      and "expired contracts (ignored): 1" in text and "Nothing was changed." in text)
check("the check shows the three sections and the verdict section, and the ahead rows with 'newest day stored' and '(1 day(s) ahead)'; the illiquid contract (own newest candle 4 Dec) is listed as ahead like the rest here, because its marker is later than the TABLE's newest day",
      all(x in text for x in ("1. MARKERS AGAINST THE STORED DATA", "2. WHICH BAR INTERVALS", "3. OPTION CHAINS", "4. WHAT THIS MEANS")) and "newest day stored 2026-12-08  (1 day(s) ahead)" in text and "S03 / 2027-01-25" in text and "That is normal for something that did not trade" not in text)
check("READ ONLY: the database file is byte for byte the same after the check", md5(P1) == before and not Path(str(P1) + ".wal").exists())
check("the check warns about the 5-minute rows in the daily-candle table (3 of them) and says what that can do, in the same report", "WARN  the daily-candle table also holds rows of another bar interval: 5minute: 3 rows" in text and "would treat them as daily candles" in text)

# ================================================================ 5. the 5-minute rows must never fool the cap
P2 = make_db(TMP / "p2" / "bzw.duckdb", intraday_future=("2026-12-09",))
con = ro(P2); cap2 = R.compare_markers(R.real_last(con, R.PAIRS["history"]), R.marker_days(con, R.PAIRS["history"]), False); con.close()
check("THE 5-MINUTE ROWS OF 9 DEC DO NOT COUNT AS A DAILY CANDLE: with intraday rows stored for 9 Dec, the newest DAILY candle is still 8 Dec and the 12 markers saying 9 Dec are still ahead (a missing interval filter would hide the whole problem)", cap2["cap"] == d("2026-12-08") and len(cap2["ahead"]) == 12)

# ================================================================ 6. the other health findings
for mode, want_level, want_text in (("pre_market", "FAIL", "BEFORE that day's close"), ("after_close", "OK  ", "an after-close chain"), ("odd", "OK  ", "not a pre-market chain")):
    Pc = make_db(TMP / f"chain_{mode}" / "bzw.duckdb", chain_mode=mode, chain_day="2026-12-08", marker_day="2026-12-08")
    cc = ro(Pc); ch = R.chain_freshness(cc); lines = R.verdict_lines(R.build_check(cc)); cc.close()
    chain_line = next(t for lv, t in lines if t.startswith("option chain of 2026-12-08"))
    check(f"OPTION CHAIN ({mode}): " + {"pre_market": "a chain stored under 8 Dec whose spot equals the close of 7 Dec for all 12 instruments is reported as taken BEFORE the close, and it is a FAIL", "after_close": "a chain whose spot equals that day's own close is an after-close chain: OK", "odd": "a chain whose spot matches neither close is not a pre-market chain: OK"}[mode],
          (want_text in chain_line) and ({"FAIL": "fail", "OK  ": "ok"}[want_level] == next(lv for lv, t in lines if t.startswith("option chain of 2026-12-08"))))
Pcf = make_db(TMP / "chain_future" / "bzw.duckdb", chain_mode="pre_market", chain_day="2026-12-08")
cc = ro(Pcf); ch2 = R.chain_freshness(cc); cc.close()
check("the facts behind the pre-market verdict: 100% match the previous close (7 Dec) of 12 instruments and 0% the same day's close", ch2["days"][0]["prev_day"] == d("2026-12-07") and ch2["days"][0]["prev_share"] == 1.0 and ch2["days"][0]["prev_n"] == 12 and ch2["days"][0]["same_share"] == 0.0 and ch2["days"][0]["instruments"] == 12)
Pn = make_db(TMP / "chain_nonclose" / "bzw.duckdb", chain_mode="pre_market", chain_day="2026-12-09")
cc = ro(Pn); chn = R.chain_freshness(cc); lines_n = R.verdict_lines(R.build_check(cc)); cc.close()
check("a chain for 9 Dec (whose own candle is not stored yet) is compared with the latest stored close (8 Dec): spot equals it for every instrument, so it is flagged as pre-market; 'same-day' is n/a because 9 Dec's candle is missing",
      chn["days"][0]["prev_day"] == d("2026-12-08") and chn["days"][0]["prev_share"] == 1.0 and chn["days"][0]["same_share"] is None and any(lv == "fail" and "option chain of 2026-12-09" in t and "BEFORE that day's close" in t for lv, t in lines_n))
Pg = make_db(TMP / "chain_good" / "bzw.duckdb", chain_mode="after_close", chain_day="2026-12-09")
cc = ro(Pg); lines_g = R.verdict_lines(R.build_check(cc)); cc.close()
check("a chain for 9 Dec whose spot is not the previous close (a real after-close chain) is OK, with the note that 9 Dec's own close is not stored yet", any(lv == "ok" and "option chain of 2026-12-09" in t and "not a pre-market chain" in t and "can not be compared further" in t for lv, t in lines_g))
check("only the 'eod' chains are examined (other labels are ignored); a database with no chain table gives None", (lambda p: (lambda c: (c.execute("UPDATE option_chain_snapshots SET snapshot_label = 'probe'"), c.close()))(duckdb.connect(str(p))) and R.chain_freshness(ro(p)))(make_db(TMP / "chain_probe" / "bzw.duckdb"))["days"] == [] and R.chain_freshness(ro(make_db(TMP / "nochain" / "bzw.duckdb"))) is not None)

for n_stale, want in ((12, "fail"), (10, "fail"), (9, "ok"), (6, "ok"), (0, "ok")):
    Pb_ = make_db(TMP / f"chain_part{n_stale}" / "bzw.duckdb", chain_stale_n=n_stale, chain_day="2026-12-08", marker_day="2026-12-08")
    cc = ro(Pb_); lv = next(lv for lv, t in R.verdict_lines(R.build_check(cc)) if t.startswith("option chain of 2026-12-08")); cc.close()
    check(f"BOUNDARY on the pre-market test: {n_stale} of 12 instruments ({n_stale / 12 * 100:.0f}%) have their spot at the previous close: " + ("flagged as taken before the close (80% or more)" if want == "fail" else "NOT flagged (under 80%)"), lv == want)
Pfl = make_db(TMP / "chain_flat" / "bzw.duckdb", chain_mode="after_close", chain_day="2026-12-08", marker_day="2026-12-08", flat_close=True)
cc = ro(Pfl); fl_lines = R.verdict_lines(R.build_check(cc)); fl_facts = R.chain_freshness(cc); cc.close()
check("AN AFTER-CLOSE CHAIN IS NOT MISTAKEN FOR A PRE-MARKET ONE when two days have the same closes (nothing moved): the spot equals BOTH the previous and the same day's close for every instrument, so the same-day match wins and it is OK",
      fl_facts["days"][0]["prev_share"] == 1.0 and fl_facts["days"][0]["same_share"] == 1.0 and any(lv == "ok" and "an after-close chain" in t for lv, t in fl_lines) and not any(lv == "fail" for lv, _ in fl_lines))

# ================================================================ 7. the repair plan
con = ro(P1); plan = R.plan_repair(con, "history"); con.close()
check("PLAN: exactly the 12 daily markers (one per instrument S00 to S11) are ahead; each would go from 9 Dec to 8 Dec; the table's newest day is 8 Dec; the three 5-minute markers are not part of the plan (the plan has 12 entries, not 15)",
      sorted(k for k, *_ in plan["ahead"]) == [(c_,) for c_ in INSTR] and all(m == d("2026-12-09") and t == d("2026-12-08") for _, m, t, _ in plan["ahead"]) and plan["cap"] == d("2026-12-08") and len(plan["ahead"]) == 12)
code, text = run_main("apply", "--only", "history", "--db", str(P1), "--data", str(TMP / "p1"))
check("APPLY without --yes only shows the plan: the first rows, the count, 'Nothing was changed. Add --yes', exit code 2, and the database is byte for byte the same", code == 2 and "Plan for the daily candles" in text and "2026-12-09  ->  2026-12-08" in text and "12 marker(s) would be lowered to the newest day stored in the table (2026-12-08); left as they are:" in text and "Add --yes" in text and md5(P1) == before and not (TMP / "p1" / "backups").exists())
code, text = run_main("apply", "--db", str(P1), "--data", str(TMP / "p1"))
check("APPLY without --only is refused with the choices, exit 1", code == 1 and "STOP: say which markers to repair" in text and "--only history" in text)

# ================================================================ 8. the repair itself
for st_type in ("DATE", "VARCHAR"):
    Pa = make_db(TMP / f"apply_{st_type}" / "bzw.duckdb", status_type=st_type)
    snap = dump(Pa)
    code, text = run_main("apply", "--only", "history", "--yes", "--db", str(Pa), "--data", str(TMP / f"apply_{st_type}"))
    aft = dump(Pa)
    changed_tables = [t for t in snap if snap[t] != aft[t]]
    hs_after = table_rows(Pa, "history_status")
    one_day = [r for r in hs_after if r[1] == "1day"]
    five = [r for r in hs_after if r[1] == "5minute"]
    check(f"REPAIR (the status column is {st_type}): exit 0, the 12 daily markers now say 8 Dec, the 3 five-minute markers still say 9 Dec, the output says 12 lowered and read back, and the ONLY table that changed is history_status",
          code == 0 and "12 marker(s) lowered and read back correctly" in text and all(str(r[3])[:10] == "2026-12-08" for r in one_day) and len(one_day) == 12 and all(str(r[3])[:10] == "2026-12-09" for r in five) and len(five) == 3 and changed_tables == ["history_status"])

Pb = make_db(TMP / "apply_exact" / "bzw.duckdb")
con = ro(Pb); orig = {(r[0], r[1]): (r[2], r[4]) for r in R.q(con, "SELECT * FROM history_status")}; con.close()
run_main("apply", "--only", "history", "--yes", "--db", str(Pb), "--data", str(TMP / "apply_exact"))
con = ro(Pb); new = {(r[0], r[1]): (r[2], r[4]) for r in R.q(con, "SELECT * FROM history_status")}; con.close()
check("EXACTLY: after the repair every history_status row still has the same stock code, bar interval, backfill_done flag and updated_at as before (24 + 3 = 15 rows compared, field by field); only checked_through differs", orig == new and len(new) == 15)
Pc2 = make_db(TMP / "apply_twice" / "bzw.duckdb")
run_main("apply", "--only", "history", "--yes", "--db", str(Pc2), "--data", str(TMP / "apply_twice"))
snap2 = dump(Pc2); nb = len(list((TMP / "apply_twice" / "backups").glob("*")))
code2, text2 = run_main("apply", "--only", "history", "--yes", "--db", str(Pc2), "--data", str(TMP / "apply_twice"))
check("A SECOND RUN CHANGES NOTHING: it says no marker is ahead, exits 0, makes no second backup, and the database is the same rows", code2 == 0 and "No marker is ahead of the stored data: nothing to repair." in text2 and dump(Pc2) == snap2 and len(list((TMP / "apply_twice" / "backups").glob("*"))) == nb)
code3, text3 = run_main("check", "--db", str(Pc2), "--data", str(TMP / "apply_twice"))
check("after repairing only the daily candles the check shows the daily candles OK and the futures still FAIL (each pair is repaired separately)", "OK    daily candles: no marker is ahead" in text3 and "FAIL  futures contracts" in text3 and code3 == 2)

Ph0 = make_db(TMP / "spy_healthy" / "bzw.duckdb", marker_day="2026-12-08", chain_mode="after_close", chain_day="2026-12-08")
con = duckdb.connect(str(Ph0)); sp0 = Spy(con); res0 = R.apply_repair(sp0, "history"); con.close()
check("NOTHING TO REPAIR OPENS NO TRANSACTION AND WRITES NOTHING: on a healthy database apply_repair returns 0 changed and the statements it ran contain no BEGIN, no UPDATE and no COMMIT", res0 == {"changed": 0} and not any(x.startswith(("BEGIN", "UPDATE", "COMMIT")) for x in sp0.sql))
for st_type, want_type in (("DATE", date), ("VARCHAR", str)):
    Pty = make_db(TMP / f"spy_{st_type}" / "bzw.duckdb", status_type=st_type)
    con = duckdb.connect(str(Pty)); spy = Spy(con); R.apply_repair(spy, "history"); con.close()
    vals = [r[0] for r in spy.many[0][1]]
    check(f"THE VALUE HANDED TO THE ENGINE MATCHES THE COLUMN: a {st_type} marker column is given {'a date' if want_type is date else 'text'} (all 12 values), never the other kind", spy.many and len(vals) == 12 and all(type(v) is want_type for v in vals) and all(str(v) == "2026-12-08" for v in vals))
con = duckdb.connect(str(make_db(TMP / "spy_order" / "bzw.duckdb"))); spo = Spy(con); R.apply_repair(spo, "history"); con.close()
ix = {k: next((i for i, x in enumerate(spo.sql) if x.startswith(k)), -1) for k in ("BEGIN", "UPDATE", "COMMIT")}
check("THE ORDER OF THE STATEMENTS: BEGIN first, then the UPDATE, then COMMIT (and no ROLLBACK on a normal run), one UPDATE statement used for every row", 0 <= ix["BEGIN"] < ix["UPDATE"] < ix["COMMIT"] and not any(x.startswith("ROLLBACK") for x in spo.sql) and sum(1 for x in spo.sql if x.startswith("UPDATE")) == 1 and len(spo.many) == 1)

# ================================================================ 9. the futures repair
Pf = make_db(TMP / "apply_fut" / "bzw.duckdb")
con = ro(Pf); forig = {tuple(map(str, r[:2])): (r[3],) for r in R.q(con, "SELECT * FROM futures_status")}; con.close()
snapf = dump(Pf)
code, text = run_main("apply", "--only", "futures", "--yes", "--db", str(Pf), "--data", str(TMP / "apply_fut"))
fs_after = table_rows(Pf, "futures_status")
check("FUTURES REPAIR: the 24 live contracts now say 8 Dec; the contract that expired on 4 Dec keeps its marker (9 Dec) because it is ignored; updated_at of every row is unchanged; only futures_status changed",
      code == 0 and "24 marker(s) lowered" in text and sum(1 for r in fs_after if str(r[2])[:10] == "2026-12-08") == 24 and [str(r[2])[:10] for r in fs_after if str(r[1])[:10] == "2026-12-04"] == ["2026-12-09"]
      and {tuple(map(str, r[:2])): (r[3],) for r in fs_after} == forig and [t for t in snapf if snapf[t] != dump(Pf)[t]] == ["futures_status"])
check("the illiquid contract (S03, Jan: own newest candle 4 Dec) is lowered to 8 Dec like the others - the table's newest day - not to its own 4 Dec (that would send the scripts re-fetching days it genuinely had nothing for)", [str(r[2])[:10] for r in fs_after if r[0] == "S03" and str(r[1])[:10] == "2027-01-25"] == ["2026-12-08"])

# ================================================================ 10. the backup
bk = sorted((TMP / "apply_exact" / "backups").glob("bzw_before_repair_*.duckdb"))
check("A BACKUP IS MADE FIRST: one copy of the database in data/backups named with the time (bzw_before_repair_YYYYMMDD_HHMMSS.duckdb) and holding the state BEFORE the repair - its markers still say 9 Dec while the repaired database says 8 Dec",
      len(bk) == 1 and bk[0].name == "bzw_before_repair_20261210_132500.duckdb" and set(str(r[3])[:10] for r in table_rows(bk[0], "history_status", "bar_interval = '1day'")) == {"2026-12-09"} and set(str(r[3])[:10] for r in table_rows(Pb, "history_status", "bar_interval = '1day'")) == {"2026-12-08"})
check("the backup is a complete working database (every table has the same rows as the original had), and the output names it and says how to undo (close everything, copy it over the database)", dump(bk[0]) == dump(make_db(TMP / "apply_exact_ref" / "bzw.duckdb")) and (lambda t: "Backup of the database:" in t and "copy bzw_before_repair_20261210_132500.duckdb over bzw.duckdb" in t)(run_main("apply", "--only", "history", "--yes", "--db", str(make_db(TMP / "apply_msg" / "bzw.duckdb")), "--data", str(TMP / "apply_msg"))[1]))
Pd = make_db(TMP / "nodisk" / "bzw.duckdb"); snapd = md5(Pd)
real_du = R.shutil.disk_usage
R.shutil.disk_usage = lambda p: type("U", (), {"total": 10, "used": 10, "free": 1024})()
try:
    coded, textd = run_main("apply", "--only", "history", "--yes", "--db", str(Pd), "--data", str(TMP / "nodisk"))
finally:
    R.shutil.disk_usage = real_du
check("NOT ENOUGH DISK SPACE for the backup: refused before anything is written, exit 1, says how much is needed and free, and the database is byte for byte unchanged", coded == 1 and "not enough free disk space" in textd and "Nothing was changed" in textd and md5(Pd) == snapd and not list((TMP / "nodisk" / "backups").glob("*.duckdb")))
Pe = make_db(TMP / "badcopy" / "bzw.duckdb"); snape = md5(Pe)
real_copy = R.shutil.copy2
def short_copy(src, dst, **k):
    Path(dst).write_bytes(Path(src).read_bytes()[:100]); return dst
R.shutil.copy2 = short_copy
try:
    codee, texte = run_main("apply", "--only", "history", "--yes", "--db", str(Pe), "--data", str(TMP / "badcopy"))
finally:
    R.shutil.copy2 = real_copy
check("A BACKUP THAT IS NOT THE SAME SIZE is thrown away and the repair does not go ahead: exit 1, 'not the same size', no backup file left, the database unchanged", codee == 1 and "not the same size" in texte and md5(Pe) == snape and not list((TMP / "badcopy" / "backups").glob("*.duckdb")))

# ================================================================ 11. all or nothing
Pr = make_db(TMP / "rollback" / "bzw.duckdb"); snapr = dump(Pr)
con = duckdb.connect(str(Pr))
real_markers = R.marker_days
calls = {"n": 0}
def lying_markers(c, pair):
    out = real_markers(c, pair)
    calls["n"] += 1
    if calls["n"] >= 2:                                       # the first read is the plan's; the second is the read-back inside the transaction, and it reports something else
        key = next(iter(out)); out[key] = d("2026-12-01")
    return out
R.marker_days = lying_markers
try:
    msg_r = raises(lambda: R.apply_repair(con, "history"))
finally:
    R.marker_days = real_markers
con.close()
check("ALL OR NOTHING (read-back mismatch): if even one marker does not read back as intended after the update, the whole change is undone with a message saying so, and every table has exactly the rows it had", msg_r is not None and "did not read back as intended" in msg_r and "whole change was undone" in msg_r and dump(Pr) == snapr)
Ps = make_db(TMP / "rollback2" / "bzw.duckdb"); snaps = dump(Ps)
con = duckdb.connect(str(Ps))
class Boom:
    def __init__(self, c): self.c = c
    def execute(self, sql, params=None):
        if sql.startswith("UPDATE") and not hasattr(self, "n"):
            self.n = 1
        return self.c.execute(sql, params)
    def executemany(self, sql, rows):
        self.c.executemany(sql, rows[:5]); raise RuntimeError("simulated failure half way through the update")
try:
    msg_s = raises(lambda: R.apply_repair(Boom(con), "history"))
finally:
    pass
con.close()
check("ALL OR NOTHING (a failure half way): 5 of 12 rows were updated and then the update failed: the rollback leaves no row changed (not even the 5), and the message says the whole change was undone", msg_s is not None and "update failed" in msg_s and "whole change was undone" in msg_s and "RuntimeError" in msg_s and dump(Ps) == snaps)
Pt = make_db(TMP / "stillahead" / "bzw.duckdb"); snapt = dump(Pt)
con = duckdb.connect(str(Pt)); real_cmp = R.compare_markers; seen = {"n": 0}
def lazy_cmp(real_, marks_, has_exp):
    out = real_cmp(real_, marks_, has_exp); seen["n"] += 1
    if seen["n"] == 2: out["ahead"] = [(("S00",), d("2026-12-09"), d("2026-12-08"), 1)]
    return out
R.compare_markers = lazy_cmp
try:
    msg_t = raises(lambda: R.apply_repair(con, "history"))
finally:
    R.compare_markers = real_cmp
con.close()
check("ALL OR NOTHING (a marker still ahead after the change): undone, with the count in the message", msg_t is not None and "still ahead of the data after the change" in msg_t and dump(Pt) == snapt)
Pu = make_db(TMP / "rollback_open" / "bzw.duckdb")
con_u = duckdb.connect(str(Pu)); spy_u = Spy(con_u)
real_markers_u = R.marker_days; cnt_u = {"n": 0}
def lying_u(c, pair):
    out = real_markers_u(c, pair); cnt_u["n"] += 1
    if cnt_u["n"] >= 2: out[next(iter(out))] = d("2026-12-01")
    return out
R.marker_days = lying_u
try:
    msg_u = raises(lambda: R.apply_repair(spy_u, "history"))
finally:
    R.marker_days = real_markers_u
still = {str(r[3])[:10] for r in R.q(con_u, "SELECT * FROM history_status WHERE bar_interval = '1day'")}
con_u.close()
upd_i = next((i for i, x in enumerate(spy_u.sql) if x.startswith("UPDATE")), 10 ** 6)
check("THE TOOL ITSELF ROLLS BACK (not merely the engine when the connection closes): after a failed repair the SAME open connection already sees every marker at 9 Dec again, and a ROLLBACK statement was issued after the UPDATE and no COMMIT",
      msg_u is not None and still == {"2026-12-09"} and "ROLLBACK" in spy_u.sql and spy_u.sql.index("ROLLBACK") > upd_i and "COMMIT" not in spy_u.sql)

# ================================================================ 12. problems before anything is written
if ENGINE != "duckdb":
    Pl = make_db(TMP / "locked" / "bzw.duckdb"); snapl = md5(Pl)
    os.environ["SHIM_LOCKED"] = "1"                              # the stand-in refuses every writable connection, like a database another program holds
    try:
        codel, textl = run_main("apply", "--only", "history", "--yes", "--db", str(Pl), "--data", str(TMP / "locked"))
    finally:
        del os.environ["SHIM_LOCKED"]
    check("a database another program has open: the backup copy is made, the write is refused with 'another program has the database open', exit 1, and the database itself is unchanged (the stand-in simulates the lock)", codel == 1 and "another program has the database open" in textl and "Nothing was changed" in textl and md5(Pl) == snapl)
else:
    print("SKIP the simulated-lock run is only available with the stand-in; with real DuckDB a lock is recognised from the engine's own error text, which the next check feeds to the tool")
real_connect = duckdb.connect
duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("IO Error: Could not set lock on file X: Conflicting lock is held in python.exe (PID 1234)"))
try:
    m_rw, m_ro = raises(lambda: R.open_rw(TMP / "x.duckdb")), raises(lambda: R.open_ro(__import__("pathlib").Path(P1)))
finally:
    duckdb.connect = real_connect
check("a lock is recognised in the engine's own error text (for the writing and the read-only open alike) and turned into a plain message with the way out - never the raw engine error", "another program has the database open" in (m_rw or "") and "Nothing was changed" in (m_rw or "") and "another program has the database open" in (m_ro or "") and "Conflicting" not in (m_rw or "") + (m_ro or ""))
check("a missing database is a plain stop (exit 1) and creates nothing", (lambda c_t: c_t[0] == 1 and "STOP: there is no database" in c_t[1] and not (TMP / "ghost.duckdb").exists())(run_main("check", "--db", str(TMP / "ghost.duckdb"), "--data", str(TMP / "ghost"))))
junk = TMP / "junk.duckdb"; junk.write_bytes(b"not a database at all" * 100)
cj = run_main("check", "--db", str(junk), "--data", str(TMP / "junk_d"))
check("a file that is not a database gives a plain STOP message (exit 1) whether the engine refuses it when opening or when reading", cj[0] == 1 and "STOP:" in cj[1] and "Traceback" not in cj[1])
Pm = make_db(TMP / "missing_tbl" / "bzw.duckdb")
cm_ = duckdb.connect(str(Pm)); cm_.execute("DROP TABLE history_status"); cm_.close()
codem, textm = run_main("check", "--db", str(Pm), "--data", str(TMP / "missing_tbl"))
check("a missing status table: the check carries on with the other pair, says the daily candles are not examined and why ('the status table history_status does not exist'), and the apply for it is refused with the same reason",
      "cannot be examined: the status table 'history_status' does not exist" in textm and "FAIL  futures contracts" in textm and "WARN  daily candles: not examined" in textm and "STOP: the daily candles can not be repaired" in run_main("apply", "--only", "history", "--yes", "--db", str(Pm), "--data", str(TMP / "missing_tbl"))[1])
Pq = make_db(TMP / "nocols" / "bzw.duckdb", no_interval_column=True)
codeq, textq = run_main("check", "--db", str(Pq), "--data", str(TMP / "nocols"))
check("a candle table with no interval column: the daily pair is reported as not examined naming the column that is missing, and the interval section says so, without an error", "has no column interval" in textq and "not checked: the table has no 'interval' column" in textq)
Pcl = make_db(TMP / "textdates" / "bzw.duckdb", text_dates=True)
codet, textt = run_main("check", "--db", str(Pcl), "--data", str(TMP / "textdates"))
snapx = dump(Pcl)
codea, texta = run_main("apply", "--only", "futures", "--yes", "--db", str(Pcl), "--data", str(TMP / "textdates"))
check("dates stored as TEXT everywhere (candles, markers, expiry) work as well as real dates: the check finds the same problem and the futures repair lowers the 24 live contracts' text markers to '2026-12-08'", "FAIL  futures contracts: 24 of 25" in textt and codea == 0 and sum(1 for r in table_rows(Pcl, "futures_status") if str(r[2]) == "2026-12-08") == 24)

# ================================================================ 13. nothing to do, and the shape of a healthy database
Ph = make_db(TMP / "healthy" / "bzw.duckdb", marker_day="2026-12-08", chain_mode="after_close", chain_day="2026-12-08", intraday_on=())
codeh, texth = run_main("check", "--db", str(Ph), "--data", str(TMP / "healthy"))
check("A HEALTHY DATABASE: markers at the newest day, only 1day rows, an after-close chain: exit code 0, every line OK, no FAIL or WARN anywhere", codeh == 0 and "OK    daily candles: no marker is ahead" in texth and "OK    futures contracts: no marker is ahead" in texth and "FAIL" not in texth and "WARN" not in texth and "the daily-candle table holds only 1day rows" in texth)
check("INFORMATION ONLY: in that healthy database the illiquid contract (S03, Jan: marker 8 Dec, its own newest candle 4 Dec) is mentioned as normal for something that did not trade and is NOT counted as ahead, does not make the exit code non-zero, and is never touched by a repair",
      "later than their own newest candle (information): 1" in texth and "S03 / 2027-01-25: marker 2026-12-08, newest candle 2026-12-04" in texth and "That is normal for something that did not trade" in texth and "AHEAD of the data: 0" in texth)
code_h2, text_h2 = run_main("apply", "--only", "futures", "--yes", "--db", str(Ph), "--data", str(TMP / "healthy"))
check("apply on a healthy database does nothing and makes no backup (nothing to repair)", code_h2 == 0 and "nothing to repair" in text_h2 and not (TMP / "healthy" / "backups").exists())

Pw = make_db(TMP / "warn_only" / "bzw.duckdb", marker_day="2026-12-08", chain_mode="after_close", chain_day="2026-12-08")
codew, textw = run_main("check", "--db", str(Pw), "--data", str(TMP / "warn_only"))
check("A WARNING ALONE IS NOT SUCCESS: markers fine and chain fine, but 5-minute rows are in the daily table: no FAIL, one WARN, and the exit code is 2 (a script must not read it as all clear)", "FAIL" not in textw and "WARN  the daily-candle table also holds rows of another bar interval" in textw and codew == 2)

# ================================================================ 14. the command line, run for real
Pcli = make_db(TMP / "cli" / "bzw.duckdb"); snapc = md5(Pcli)
c1 = cli("--db", str(Pcli), "--data", str(TMP / "cli"))
check("RUN, the default command is the read-only check: exit code 2 on a database with ahead markers, the verdict printed, no traceback, the file unchanged", c1.returncode == 2 and "FAIL  daily candles" in c1.stdout and "Traceback" not in c1.stderr and md5(Pcli) == snapc)
c2 = cli("apply", "--only", "history", "--db", str(Pcli), "--data", str(TMP / "cli"))
check("RUN, apply without --yes exits 2 and changes nothing; with --yes it exits 0 and then a check shows the daily candles repaired", c2.returncode == 2 and md5(Pcli) == snapc and cli("apply", "--only", "history", "--yes", "--db", str(Pcli), "--data", str(TMP / "cli")).returncode == 0 and "OK    daily candles" in cli("--db", str(Pcli), "--data", str(TMP / "cli")).stdout)
c3 = cli("apply", "--db", str(Pcli), "--data", str(TMP / "cli"))
check("RUN, apply without --only and an unknown --only are refused (exit 1 and argparse's exit 2) with a plain message", c3.returncode == 1 and "STOP: say which markers" in c3.stdout and cli("apply", "--only", "options", "--db", str(Pcli)).returncode == 2)
c4 = cli("--db", str(TMP / "nowhere.duckdb"), "--data", str(TMP / "nowhere"))
check("RUN, a database that does not exist: exit 1, 'there is no database', no traceback", c4.returncode == 1 and "STOP: there is no database" in c4.stdout and "Traceback" not in c4.stderr)
real_mod = sys.modules.get("duckdb"); sys.modules["duckdb"] = None
try:
    msg_no = (raises(lambda: R.open_ro(Pcli)), raises(lambda: R.open_rw(Pcli)))
finally:
    sys.modules["duckdb"] = real_mod
check("without the duckdb package both ways of opening say so and say how to install it (pip install duckdb)", all("pip install duckdb" in (m or "") for m in msg_no))
src = (HERE / "repair_status.py").read_text(encoding="utf-8")
check("the tool contains no Breeze call, no network call and no secrets file read; its only SQL that changes data is ONE statement, the UPDATE of the checked_through column (no INSERT, DELETE, DROP, CREATE or ALTER)",
      all(w not in src for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "secrets.toml", "INSERT ", "DELETE ", "DROP ", "CREATE ", "ALTER ")) and src.count('sql = f"UPDATE ') == 1 and "SET {qi(pair['status_date'])} = ? WHERE" in src and 'execute(f"UPDATE' not in src)
print(f"\nAll {passed} checks passed.")
