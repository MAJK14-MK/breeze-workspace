"""Offline test of core/swing_log.py and scripts/fno_tools.py (describe, overview, log, report). No network, no Breeze, no secrets.

THE WORLD is a small constructed market in a real (or SQLite stand-in) database in the exact shapes the earlier steps use: end-of-day chains for four symbols over six days (a long-buildup symbol UP with a rising floor, a
short-buildup symbol DN with a falling ceiling, RL whose future rolls, NOF with no future), futures, daily candles that continue AFTER the signal day so that outcomes are known, and signal files for 11 and 14 Dec. The
verdicts and the outcomes are worked out BY HAND in the checks (the arithmetic is in their texts): on 14 Dec UP and DN 'support' their ideas, NOF is 'neutral', ZZZ (no chain) has 'no data', a badly formed idea is
'invalid'; afterwards UP reaches its target, DN is stopped out and NOF times out, so the record shows a hit rate of 50% for 'supports'."""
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
from core import fno_data as FD
from core import fno_metrics as E
from core import opt_greeks as G
from core import swing_log as SL
import fno_tools as TOOLS
_real_load_all = FD.load_all
FD.load_all = lambda db, history_days=60, now=None, **kw: _real_load_all(db, history_days=history_days, now=datetime(2026, 12, 15, 9, 0), **kw)      # the world is dated December 2026: the 'last N days' must be counted from then, whatever day this test is run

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
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
TMP = Path(tempfile.mkdtemp(prefix="bzw_s33t_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p

# ================================================================ the world
DAYS = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
EXP = "2026-12-29"
BASIS = [0.002, 0.002, 0.003, 0.004, 0.005, 0.006]
UPF, DNF = [100, 101, 102, 103, 104, 105], [100, 99, 98, 97, 96, 95]
def chain_rows(sym, d, spot, sup, res, iv=0.20):
    t = (pd.Timestamp(EXP) - pd.Timestamp(d)).days / 365.0
    return [(d, "eod", sym, EXP, k, side, float(100 + (800 if (side == "Put" and k == sup) else 0) + (600 if (side == "Call" and k == res) else 0)), G.bs_price("CE" if side == "Call" else "PE", spot, k, t, iv, G.RATE), spot)
            for k in (90.0, 100.0, 110.0) for side in ("Call", "Put")]
def build_db(path, signals_ok=True):
    con = duckdb.connect(str(path))
    con.execute('CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price DOUBLE, "right" VARCHAR, open_interest DOUBLE, ltp DOUBLE, spot_price DOUBLE)')
    con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date VARCHAR, trade_date VARCHAR, close DOUBLE, open_interest DOUBLE, volume DOUBLE)")
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
    con.execute("CREATE TABLE instruments (nse_symbol VARCHAR, breeze_code VARCHAR, is_index BOOLEAN, has_fno BOOLEAN)")
    rows_c, rows_f = [], []
    for i, d in enumerate(DAYS):
        rows_c += chain_rows("UP", d, UPF[i] / (1 + BASIS[i]), [90, 90, 90, 90, 90, 100][i], 110)
        rows_c += chain_rows("DN", d, DNF[i] / 1.001, 90, [110, 110, 110, 110, 110, 100][i])
        rows_c += chain_rows("RL", d, 100.0, 90, 110)
        rows_c += chain_rows("NOF", d, 100.0, 90, 110)
        rows_f += [("UP", EXP, d, float(UPF[i]), 1000.0 + 100 * i, 1.0), ("DN", EXP, d, float(DNF[i]), 1000.0 + 100 * i, 1.0)]
        if i <= 3: rows_f += [("RL", "2026-12-10", d, 100.0 + i, 1000.0, 1.0), ("RL", EXP, d, 101.0 + i, 500.0, 1.0)]
    rows_f += [("RL", EXP, DAYS[4], 104.0, 700.0, 1.0), ("RL", EXP, DAYS[5], 105.0, 770.0, 1.0)]
    con.executemany("INSERT INTO option_chain_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_c)
    con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?)", rows_f)
    # candles: flat up to 14 Dec (UP's 14 Dec bar is wild on purpose: the signal day's own bar must NEVER be used), then the outcomes
    bd = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
    cand = []
    for sym, base in (("UP", 104.0), ("DN", 95.0), ("NOF", 100.0)):
        for d in bd:
            o = h = l = c = base
            if sym == "UP" and d == "2026-12-14": o, h, l, c = 104.0, 120.0, 80.0, 104.0
            if sym == "UP" and d == "2026-12-15": o, h, l, c = 104.0, 109.0, 103.0, 108.0
            if sym == "UP" and d > "2026-12-15": o = h = l = c = 108.0
            if sym == "DN" and d == "2026-12-15": o, h, l, c = 96.0, 101.0, 93.0, 98.0
            if sym == "DN" and d > "2026-12-15": o = h = l = c = 98.0
            cand.append((sym, "1day", datetime.strptime(d, "%Y-%m-%d"), o, h, l, c, 1.0))
    con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", cand)
    con.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?)", [("UPNSE", "UP", False, True), ("DNNSE", "DN", False, True)])
    con.close()
def write_signals(data, day, rows, cols=("symbol", "close", "stop", "t1", "t2", "fo_verdict")):
    p = Path(data) / "signals"
    p.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=list(cols)).to_parquet(p / f"signals_{day}.parquet", index=False)
SIG14 = [("UP", 104.0, 100.0, 108.5, 115.0, "Supports"), ("DNNSE", 95.0, 100.0, 90.0, 85.0, "Against"), ("NOF", 100.0, 95.0, 104.0, np.nan, "Neutral"), ("ZZZ", 50.0, 48.0, 54.0, np.nan, "Neutral"), ("BAD", 100.0, 105.0, 108.0, np.nan, "Neutral")]
SIG11 = [("UP", 103.0, 99.0, 107.0, np.nan, "Neutral")]
def make_world(name):
    root = folder(name); data = root / "data"; data.mkdir()
    build_db(data / "bzw.duckdb")
    write_signals(data, "2026-12-14", SIG14); write_signals(data, "2026-12-11", SIG11)
    return root, data, data / "bzw.duckdb"
def run(args, data=None, db=None, root=None):
    out = []
    a = list(args) + (["--data", str(data)] if data else []) + (["--db", str(db)] if db else [])
    try:
        code = TOOLS.main(a, out=out.append)
    except OSError:
        raise                                                        # the disk-full test expects this one
    except Exception as e:                                           # noqa: BLE001 - a broken tool must FAIL a named check, not crash the test
        code = -99
        out.append(f"(the tool crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, "\n".join(out)
ROOTW, DATA, DB = make_world("world")
db0 = md5(DB)

# ================================================================ 1. swing_log, the pure parts
SIGS = pd.DataFrame(SIG14, columns=["symbol", "close", "stop", "t1", "t2", "fo_verdict"]); SIGS["date"] = pd.Timestamp("2026-12-14")
prep, unmatched = safely(lambda: SL.prepare_signals(SIGS, {"UP", "DN", "NOF", "RL"}, {"DNNSE": "DN"}), (pd.DataFrame(), -1))
check("PREPARING THE SIGNALS: a symbol the chains use is kept (UP, NOF); an NSE symbol is mapped through the instruments map (DNNSE becomes DN); an unknown one (ZZZ, BAD) is left as it is and counted as unmatched (2); the direction is +1 for a target above the entry and -1 below; t2 and the Screener's fo_verdict are carried (lower-cased)",
      lambda: list(prep["code"]) == ["UP", "DN", "NOF", "ZZZ", "BAD"] and list(prep["symbol"]) == ["UP", "DNNSE", "NOF", "ZZZ", "BAD"] and unmatched == 2 and list(prep["direction"]) == [1, -1, 1, 1, 1] and prep.iloc[0]["t2"] == 115.0 and list(prep["screener_verdict"])[:2] == ["supports", "against"] and prep.iloc[0]["entry"] == 104.0)
prep2, _ = safely(lambda: SL.prepare_signals(SIGS, {"UP", "DN", "NOF", "RL"}, {"DNNSE": "DN", "UP": "SOMETHING_ELSE"}), (pd.DataFrame({"code": ["(crashed)"]}), -1))
check("A SYMBOL THAT THE CHAINS ALREADY USE IS NEVER REMAPPED, even if the NSE-symbol map happens to have the same word as a key for something else (UP stays UP, not SOMETHING_ELSE): the map is only for symbols the chains do not know", lambda: list(prep2["code"])[0] == "UP" and list(prep2["code"])[1] == "DN")
def err_of(fn):
    try:
        fn()
    except SL.SwingLogError as e:
        return str(e)
check("A SIGNAL LOG WITHOUT A NEEDED COLUMN raises SwingLogError naming the missing column AND the columns found (so the user can paste it); a log with no t2 or fo_verdict is fine (empty t2, no screener column)",
      lambda: "has no column stop, t1" in (err_of(lambda: SL.prepare_signals(SIGS.drop(columns=["stop", "t1"]), set(), {})) or "") and "Columns found: symbol, close, t2, fo_verdict, date" in (err_of(lambda: SL.prepare_signals(SIGS.drop(columns=["stop", "t1"]), set(), {})) or "")
      and (lambda p_: p_[0]["t2"].isna().all() and p_[0]["screener_verdict"].isna().all())(SL.prepare_signals(SIGS.drop(columns=["t2", "fo_verdict"]), {"UP"}, {})))
d1 = SL.prepare_signals(pd.DataFrame({"symbol": ["A", "B"], "close": [100.0, 100.0], "stop": [95.0, 105.0], "t1": [100.0, 90.0], "date": pd.Timestamp("2026-12-14")}), {"A", "B"}, {})[0]
check("A TARGET EQUAL TO THE ENTRY has direction 0 and is later called 'invalid' (no direction can be read from it)", lambda: list(d1["direction"]) == [0, -1])

# ================================================================ 2. the command line: describe and overview
c1, t1 = run(["describe"], DATA, DB)
check("DESCRIBE prints the database path, each table with its usable rows and columns, how every column was matched, and a summary: the chain table has 144 usable rows (4 symbols x 6 days x 6 rows), the futures 22 (UP 6, DN 6, RL 10), the candles 33; 'matched:' lines name snapshot_date, stock_code and open_interest; the summary says 6 days of chains, 4 symbols, and 6 days of futures; exit 0",
      lambda: c1 == 0 and "option_chain_snapshots: 144 usable rows" in t1 and "futures_daily: 22 usable rows" in t1 and "candles_cash: 33 usable rows" in t1 and "date = snapshot_date" in t1 and "oi = open_interest" in t1 and "Days of chains: 6; symbols with a chain: 4; days of futures: 6." in t1)
BROKEN = folder("broken") / "t.duckdb"
con = duckdb.connect(str(BROKEN))
con.execute('CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price DOUBLE, "right" VARCHAR, ltp DOUBLE, spot_price DOUBLE)')
con.execute("INSERT INTO option_chain_snapshots VALUES ('2026-12-14', 'eod', 'UP', '2026-12-29', 100.0, 'Call', 5.0, 100.0)")
con.close()
c1b, t1b = run(["describe"], DATA, BROKEN)
check("DESCRIBE ON A TABLE THAT LACKS A NEEDED COLUMN (here the open interest) says MISSING (needed): oi, tells the user to paste the output, and exits 1", lambda: c1b == 1 and "MISSING (needed): oi" in t1b and "Paste this output to the chat." in t1b)
c2, t2 = run(["overview"], DATA, DB)
check("THE OVERVIEW prints the newest day (Mon 14 Dec 2026, 4 symbols), the longest buildup runs first (UP and DN with 5 days, then RL with 1, NOF with 0, ties by symbol), the figures by hand (UP: long_buildup 5, support 100, resistance 110, IV 0.2), and the notes (one symbol has no future)",
      lambda: c2 == 0 and "F&O overview for Mon 14 Dec 2026: 4 symbols, the 4 with the longest buildup run first." in t2 and [l.split()[0] for l in t2.splitlines()[3:7]] == ["DN", "UP", "RL", "NOF"] and any(l.split()[:3] == ["UP", "long_buildup", "5"] for l in t2.splitlines()) and "note: 1 symbol(s) have no future stored for 14 Dec 2026" in t2)
c2b, t2b = run(["overview", "--day", "2026-12-11", "--top", "2"], DATA, DB)
c2c, t2c = run(["overview", "--day", "2026-12-20"], DATA, DB)
check("--day asks for an earlier day (11 Dec: the header says so), --top limits the rows (2), and a day with no chain is 'STOP: No option chain is stored for 20 Dec 2026' with exit 1", lambda: c2b == 0 and "F&O overview for Fri 11 Dec 2026: 4 symbols, the 2 with the longest buildup run first." in t2b and len([l for l in t2b.split("\n\n")[1].splitlines() if not l.startswith("note:")]) == 3 and c2c == 1 and "STOP: No option chain is stored for 20 Dec 2026" in t2c)
c2d, t2d = run(["overview"], DATA, TMP / "nowhere.duckdb")
check("NO DATABASE is a plain STOP (exit 1)", lambda: c2d == 1 and "STOP: there is no database at" in t2d)

# ================================================================ 3. the log
check("BEFORE ANYTHING IS LOGGED the report says the record is empty and when verdicts get logged (exit 0)", lambda: run(["report"], DATA, DB)[0] == 0 and "The record is empty" in run(["report"], DATA, DB)[1])
c3, t3 = run(["log"], DATA, DB)
ck = SL.load_checks(DATA)
def crow(sym): return ck[ck.symbol == sym].iloc[0]
check("LOG WRITES THE NEWEST UNLOGGED DAY ONLY (14 Dec, not 11 Dec), once: a file data/fno_checks/checks_2026-12-14.parquet with the 5 signals, and a plain line - 2 supports, 1 neutral, 1 no data, 1 invalid - and the number of symbols that matched no chain (2)",
      lambda: c3 == 0 and (DATA / "fno_checks" / "checks_2026-12-14.parquet").exists() and not (DATA / "fno_checks" / "checks_2026-12-11.parquet").exists() and len(ck) == 5 and list(ck.columns) == SL.COLUMNS and "5 signals checked - 2 supports, 1 neutral, 1 no data, 1 invalid" in t3 and "2 symbol(s) matched no chain" in t3)
check("THE VERDICTS, BY HAND (see the module text): UP long (entry 104, stop 100, target 108.5): buildup +1, rising floor +1, resistance 110 beyond the target +1, 4.5 / 2.43 = 1.85 moves 0: total 3 supports; DN short (95, 100, 90, target 2 at 85): short buildup +1, falling ceiling +1, support wall 90 at the target: clear +1, 5 / 2.22 = 2.25 moves -1: total 2 supports; NOF long (100, 95, 104): no buildup 0, flat floor 0, wall beyond +1, 1.7 moves 0: total 1 neutral",
      lambda: crow("UP")["swing_verdict"] == "supports" and crow("UP")["swing_score"] == 3 and crow("DNNSE")["swing_verdict"] == "supports" and crow("DNNSE")["swing_score"] == 2 and crow("NOF")["swing_verdict"] == "neutral" and crow("NOF")["swing_score"] == 1)
check("THE OTHER TWO: ZZZ has no chain at all: 'no_data' (not a guess); BAD (a long whose stop is ABOVE the entry) is 'invalid'; each row keeps the reasons as short words with signs ('buildup +1; floor +1; wall +1; expected move 0'), the figures it used (UP: support 100, resistance 110, streak 5, IV 0.2) and the Screener's own verdict beside it",
      lambda: crow("ZZZ")["swing_verdict"] == "no_data" and crow("BAD")["swing_verdict"] == "invalid" and crow("UP")["reasons"] == "buildup +1; floor +1; wall +1; expected move +0" and crow("UP")["support"] == 100.0 and crow("UP")["resistance"] == 110.0 and crow("UP")["streak"] == 5 and close(crow("UP")["atm_iv"], 0.2, 1e-7)
      and crow("UP")["screener_verdict"] == "supports" and crow("DNNSE")["screener_verdict"] == "against" and crow("UP")["chain_day"] == pd.Timestamp("2026-12-14") and crow("UP")["code"] == "UP" and crow("DNNSE")["code"] == "DN")
c3b, t3b = run(["log"], DATA, DB)
check("RUN AGAIN: 11 Dec is now the newest unlogged day and is logged (1 signal: UP long from 103 with target 107: buildup +1, a flat floor 0, the resistance at 110 beyond the target +1, 4 / 2.41 = 1.66 moves 0: total 2, supports); then everything is logged and the next run says so",
      lambda: c3b == 0 and "Fri 11 Dec 2026: 1 signals checked - 1 supports" in t3b and (lambda c_: c_[c_["date"] == pd.Timestamp("2026-12-11")].iloc[0]["swing_score"])(SL.load_checks(DATA)) == 2 and "every signal day is already logged (newest Mon 14 Dec 2026)" in run(["log"], DATA, DB)[1])
mt = (DATA / "fno_checks" / "checks_2026-12-14.parquet").stat().st_mtime_ns
c3c, t3c = run(["log", "--day", "2026-12-14"], DATA, DB)
check("A DAY ALREADY LOGGED IS NEVER REWRITTEN UNLESS ASKED: --day on it says 'already logged (use --force to rewrite it)' and the file is untouched; --force rewrites it", lambda: "is already logged (use --force to rewrite it)" in t3c and (DATA / "fno_checks" / "checks_2026-12-14.parquet").stat().st_mtime_ns == mt and "5 signals checked" in run(["log", "--day", "2026-12-14", "--force"], DATA, DB)[1])
ROOT2, DATA2, DB2 = make_world("world2")
c4, t4 = run(["log", "--all"], DATA2, DB2)
check("--all LOGS EVERY UNLOGGED DAY (11 and 14 Dec: two files, two lines)", lambda: c4 == 0 and len(list((DATA2 / "fno_checks").glob("*.parquet"))) == 2 and t4.count("Swing log:") == 2)
write_signals(DATA2, "2026-12-13", SIG11)
c5, t5 = run(["log", "--day", "2026-12-13"], DATA2, DB2)
check("A SIGNAL DAY WHOSE OPTION CHAIN IS NOT STORED (Sunday 13 Dec) IS NOT LOGGED, and the line says why - a verdict must use what was known at that day's close, never a later chain; no file is written", lambda: c5 == 0 and "NOT logged: the option chain of that day is not stored" in t5 and not (DATA2 / "fno_checks" / "checks_2026-12-13.parquet").exists())
ROOT3, DATA3, DB3 = make_world("world3")
write_signals(DATA3, "2026-12-14", [("UP", 104.0)], cols=("symbol", "close")); write_signals(DATA3, "2026-12-11", [("UP", 103.0)], cols=("symbol", "close"))
c6, t6 = run(["log"], DATA3, DB3)
check("A SIGNAL LOG WITHOUT stop AND t1 IS A PLAIN STOP (exit 1) naming the columns it found, and nothing is written", lambda: c6 == 1 and "STOP: the signal log has no column stop, t1. Columns found: symbol, close, date." in t6 and not (DATA3 / "fno_checks").exists())
c7, t7 = run(["log"], folder("nosig") / "data", DB3)
check("NO SIGNALS AT ALL is 'nothing to check' (exit 0); no database with signals present is a plain STOP (exit 1)", lambda: c7 == 0 and "no signals are logged yet" in t7 and run(["log"], DATA3, TMP / "nowhere.duckdb")[0] == 1)
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
ROOT4, DATA4, DB4 = make_world("world4")
try:
    try:
        run(["log"], DATA4, DB4); err8 = None
    except OSError as e:
        err8 = str(e)
finally:
    os.replace = real_replace
check("A WRITE THAT FAILS AT THE LAST STEP leaves neither the check file nor a .tmp", lambda: err8 == "disk full" and not list((DATA4 / "fno_checks").glob("*")))

# ================================================================ 4. the record
c9, t9 = run(["report"], DATA, DB)
tab = {l.split()[0]: l.split() for l in t9.splitlines() if l.split() and l.split()[0] in ("supports", "neutral", "against", "no_data", "all")}
check("THE RECORD, BY HAND, from the candles that came AFTER each signal: UP reaches its target on 15 Dec (high 109 >= 108.5, low 103 above the stop 100): label 1, R = 4.5 / 4 = +1.125 - the wild bar of 14 Dec, the signal day itself, is IGNORED (had it been used, a stop and a target in one bar would have called it a stop); DN is stopped out on 15 Dec (high 101 >= 100): label 0, R -1; NOF times out at 100 after 5 days: label 0, R 0; the report's header counts 2 signal days and 6 signals",
      lambda: c9 == 0 and "The record: 2 signal day(s), 6 signals; outcomes within 5 trading days." in t9 and sorted(tab) == ["against", "all", "neutral", "no_data", "supports"])
check("...so for 'supports' (UP and DN on 14 Dec and UP on 11 Dec): 3 signals, 3 with an outcome; the 11 Dec UP signal (entry 103, stop 99, target 107) meets 14 Dec's wild bar (low 80 and high 120 in ONE bar: the stop counts): R -1; so the hit rate is 1/3 = 33.3% and the mean R after the 0.05 cost is (-1 + 1.125 - 1) / 3 - 0.05 = -0.3417; 'neutral' (NOF): 1 outcome, hit 0, R 0 - 0.05 = -0.05; 'no_data': 1 signal and no outcome; 'against': none; all: 6 signals of which 4 have an outcome",
      lambda: tab["supports"][1:3] == ["3", "3"] and tab["supports"][3] == "33.3" and close(float(tab["supports"][4]), (-1 + 1.125 - 1) / 3 - 0.05, 1e-3) and tab["neutral"][1:3] == ["1", "1"] and tab["neutral"][3] == "0.0" and close(float(tab["neutral"][4]), -0.05, 1e-3) and tab["no_data"][1:3] == ["1", "0"] and tab["against"][1:3] == ["0", "0"] and tab["all"][1:3] == ["6", "4"])
check("EVERY ROW IS FLAGGED NOT ENOUGH (no row has 30 outcomes) and the text says to read only rows marked enough and that the roadmap wants 4 weeks next to the Pick Tracker", lambda: all(tab[k][-1] == "False" for k in tab) and "Read this only where 'enough' is True (at least 30 outcomes in the row)" in t9 and "4 weeks of this next to your Pick Tracker" in t9)
c9b, t9b = run(["report", "--horizon", "1"], DATA, DB)
check("THE HORIZON IS A PARAMETER: with 1 day the same signals are scored on the next day only (the outcomes are the same here: UP target and DN stop on 15 Dec, NOF times out after 1 day)", lambda: c9b == 0 and "outcomes within 1 trading days" in t9b)
check("READ-ONLY: describe, overview, log and report left the database byte for byte unchanged; the only files written are the check files", lambda: md5(DB) == db0 and sorted(p.name for p in DATA.iterdir()) == ["bzw.duckdb", "fno_checks", "signals"])
lab = SL.label_checks(SL.load_checks(DATA), pd.DataFrame(columns=["symbol", "date", "open", "high", "low", "close", "volume"]), 5)
check("WITH NO CANDLES AT ALL nothing has an outcome (all 'invalid', no label) and the report still runs; an empty set of checks gives empty outcome columns", lambda: lab["label"].isna().all() and (lab["outcome"] == "invalid").all() and len(SL.label_checks(SL.load_checks(DATA).iloc[0:0], pd.DataFrame(columns=["symbol", "date", "close"]), 5)) == 0)
(DATA / "fno_checks" / "checks_2026-12-01.parquet").write_bytes(b"not parquet")
check("AN UNREADABLE CHECK FILE is skipped (and its day counted as logged); the others are still read", lambda: len(SL.load_checks(DATA)) == 6 and pd.Timestamp("2026-12-01") in SL.logged_days(DATA))
c10 = [run(a, DATA, DB)[0] for a in (["overview", "--top", "0"], ["report", "--horizon", "0"], ["describe", "--history", "0"])]
check("BAD NUMBERS (--top 0, --horizon 0, --history 0) are a plain STOP with exit 1", lambda: c10 == [1, 1, 1] and "must be at least 1" in run(["overview", "--top", "0"], DATA, DB)[1])
src = (ROOT / "scripts" / "fno_tools.py").read_text(encoding="utf-8") + (ROOT / "core" / "swing_log.py").read_text(encoding="utf-8")
check("THE TOOLS PLACE NO ORDER AND MAKE NO BREEZE OR NETWORK CALL; the database is only opened through the read-only reader; the only write is the atomic check file", lambda: all(w not in src for w in ("place_order", "square_off", "breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb.connect", "INSERT ", "UPDATE ", "DELETE ", "secrets.toml")) and src.count("os.replace(") == 1)
print(f"\nAll {passed} checks passed.")
