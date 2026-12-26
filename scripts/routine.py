"""Step 28: the daily routine in two parts, matched to how your data actually arrives, with a gate that refuses to log signals on stale data. Makes no Breeze calls itself (the scripts it
starts do) and never writes to the database (it only opens it read-only).

WHAT YOUR OWN LOG SHOWED. Option chains must be taken on the day (Breeze gives only the current chain). The day's DAILY CANDLE is published overnight: on 10 Dec four asks between 16:48 and
21:07 stored nothing, and the ask at 08:34 on 11 Dec stored the whole day (224 rows). So the routine is split:

  python scripts/routine.py evening     on a trading day, from 16:30 (not before 16:00): the option chains for every F&O stock, then the copy of the database to your private dataset.
  python scripts/routine.py morning     before 09:15, once the candle has arrived: history, a GATE, futures, a second gate, the snapshot (which logs the day's signals) and the backup.
  python scripts/routine.py when        when did the candle arrive? Reads the database's own log of download runs. Makes no calls.

THE GATES. After the history step the routine checks the database (read-only): is the expected day's candle really stored, and for nearly every instrument (a partly published day is refused)?
If not, it says NOT READY, runs nothing that depends on it (no futures calls, no snapshot, no signal log) and exits with code 3. Nothing is lost: run the morning routine again later.
The same check follows the futures step, so signals are never logged against yesterday's futures. 'Expected day' is the latest finished trading day by the 16:00 rule download_history uses;
Step 42: the exchange holidays listed in config/nse_holidays.txt are known (the evening routine refuses on them, and the morning routine waits for the last real trading day);
for a holiday that is not in the file, run it with  --expect YYYY-MM-DD  naming the last trading day.

THE CALL BUDGET. ICICI Direct documents 100 calls per minute and 5,000 calls per day for Breeze (api.icicidirect.com/breezeapi/documents and icicidirect.com/faqs/fno/what-is-the-rate-limit-for-breeze-api).
Your 10 Dec log shows over 4,000 calls in the rows alone, because the futures were re-fetched five times at 447 calls each and found nothing new four times. The routine reads today's total from
api_calls_daily before it starts, WARNS from 4,000 and REFUSES to start a profile that would pass 5,000 (--force overrides). The evening profile does not fetch futures, and the morning
profile fetches them only after the candle gate has passed.

OPTIONS  --expect YYYY-MM-DD   the candle day to wait for (morning) | --force   skip the time-of-day, weekend and budget refusals | --no-hf   backup without the Hugging Face copy
         --calls N   the call limit given to collect_fno.py | --dry-run   show what would run, run nothing | --timeout-minutes N   stop a step that takes longer (default 240)
         --db FILE / --data FOLDER   where the database and data are | --runs N   how many download runs 'when' lists (default 12)
EXIT CODES  0 everything worked | 1 a step failed, or a refusal that needs your attention | 2 every step worked but something is out of date (read the WARN lines) | 3 NOT READY (the candle or the futures
are not published yet: run again later) | 130 you pressed Ctrl+C.   Every run is logged in data/routine_logs/ (the newest 30 are kept). Close the workspace first: the database allows one program at a time.
"""
from __future__ import annotations

import argparse
import socket
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
try:
    import evening as EV
except ImportError:
    raise SystemExit("STOP: scripts/evening.py was not found next to routine.py. Extract the Step 23 zip again (it holds evening.py).")
_NEEDED = ("Step", "StepResult", "Sinks", "run_steps", "fmt_seconds", "check_state", "render_findings", "Finding", "CHECK_AFTER")
_MISSING = [n for n in _NEEDED if not hasattr(EV, n)]
if _MISSING:
    raise SystemExit(f"STOP: scripts/evening.py is not the Step 23 version (it lacks: {', '.join(_MISSING)}). Extract the Step 23 zip again.")

DAILY_LIMIT = 5000                    # Breeze: 5,000 calls per day (100 per minute)
WARN_FROM = 4000
EVENING_COST, MORNING_COST = 1000, 2000   # Step 45: chains about 930 | candles for the daily list (about 1,500) + futures about 447
HISTORY_CALLS = 2500                      # Step 45: the call limit given to download_history.py --scope daily in the morning
EVENING_CALLS, MORNING_CALLS = 2500, 1000
THIN_SHARE = 0.9                      # a newest day with fewer than 90% of the previous day's instruments is a partly published day
GATE_NOT_READY = 3
CLOSE, SAFE_CHAINS, OPEN = (16, 0), (16, 30), (9, 15)
GATES = ("candles_ready", "futures_ready")
KEEP_LOGS = 30
WORKSPACE_PORT = 8502


class RoutineError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


# ================================================================ small helpers
def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def parse_dt(x):
    if isinstance(x, datetime):
        return x.replace(tzinfo=None)
    s = str(x or "").strip().replace("T", " ")
    if not s:
        return None
    for cut in (None, 26, 19, 16):
        try:
            return datetime.fromisoformat(s if cut is None else s[:cut])
        except ValueError:
            continue
    return None


def prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def prev_trading(d: date, holidays=()) -> date:
    """The trading day before d: weekends and the listed exchange holidays are skipped (Step 42)."""
    d -= timedelta(days=1)
    while d.weekday() >= 5 or d in holidays:
        d -= timedelta(days=1)
    return d


def expected_day(now: datetime, holidays=()) -> date:
    """The latest trading day whose daily candle should be finished: today from 16:00 on a trading day, otherwise the last trading day before today. (The rule of core/history.py.)
    Step 42: the exchange holidays in config/nse_holidays.txt are skipped, so on the morning after a holiday (or on the holiday itself) no --expect is needed."""
    d = now.date()
    if d.weekday() >= 5 or d in holidays:
        return prev_trading(d, holidays)
    return d if (now.hour, now.minute) >= CLOSE else prev_trading(d, holidays)


def load_holidays(root) -> dict:
    """{date: name} from config/nse_holidays.txt (Step 42); empty when the calendar module or the file is missing (then only weekends are closed, as before)."""
    try:
        sys.path.insert(0, str(root))
        from core import market_calendar as MC                       # noqa: PLC0415
    except Exception:                                                # noqa: BLE001
        return {}
    return MC.load(root)


def qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def q(con, sql: str, params=()):
    return con.execute(sql, list(params)).fetchall()


def nice_day(d) -> str:
    return "none" if d is None else f"{d:%a %d %b %Y}"


def nice_time(t) -> str:
    return "unknown" if t is None else f"{t:%a %d %b %H:%M}"


def span_text(a: datetime, b: datetime) -> str:
    mins = int(round((b - a).total_seconds() / 60))
    return f"{mins} minute(s)" if mins < 120 else f"{mins / 60:.1f} hours"


# ================================================================ the database (read only)
def open_ro(db: Path):
    try:
        import duckdb
    except ImportError:
        raise RoutineError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    if not Path(db).exists():
        raise RoutineError(f"there is no database at {db}.")
    try:
        return duckdb.connect(str(db), read_only=True)
    except Exception as e:                                           # noqa: BLE001
        busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used"))
        raise RoutineError("another program has the database open (the workspace, or another script). Close it and run this again." if busy
                           else f"the database could not be opened read-only ({type(e).__name__}: {str(e)[:100]}).")


def read_db(db: Path, fn):
    """Open the database read-only, run fn(connection), and ALWAYS close it again (a connection left open would stop the next script from opening the database for writing)."""
    con = open_ro(db)
    try:
        return fn(con)
    finally:
        try:
            con.close()
        except Exception:                                            # noqa: BLE001
            pass


def cash_days(con, limit: int = 3) -> list:
    """[(day, number of instruments)] for the newest days that have DAILY candles (rows of other bar intervals never count), newest first."""
    rows = q(con, f"SELECT SUBSTR(CAST(ts AS VARCHAR), 1, 10), COUNT(DISTINCT stock_code) FROM candles_cash WHERE CAST({qi('interval')} AS VARCHAR) = '1day' GROUP BY 1 ORDER BY 1 DESC LIMIT {int(limit)}")
    return [(parse_day(a), int(b)) for a, b in rows if parse_day(a)]


def futures_newest(con):
    return parse_day(q(con, "SELECT MAX(SUBSTR(CAST(trade_date AS VARCHAR), 1, 10)) FROM futures_daily")[0][0])


def calls_today(con, day: date):
    try:
        rows = q(con, "SELECT calls FROM api_calls_daily WHERE CAST(day AS VARCHAR) = ?", [day.isoformat()])
        return int(rows[0][0]) if rows else 0
    except Exception:                                                # noqa: BLE001
        return None


def read_runs(con, job: str, limit: int = 40) -> list:
    """The newest runs of one job in the database's own log, newest first: {'id', 'when', 'ok', 'rows', 'calls'}."""
    rows = q(con, f"SELECT id, CAST(finished_at AS VARCHAR), status, rows_written, calls_used FROM collection_log WHERE job = ? ORDER BY finished_at DESC LIMIT {int(limit)}", [job])
    out = []
    for i, fin, st, nrows, calls in rows:
        w = parse_dt(fin)
        if w is None:
            continue
        out.append({"id": i, "when": w, "ok": str(st).strip().lower() == "ok", "rows": None if nrows is None else int(nrows), "calls": None if calls is None else int(calls)})
    return out


# ================================================================ the gates
def _daily_scope_sql(root=None) -> str:
    """Step 45: the SQL condition (on instruments i) for the stocks the morning routine updates every day."""
    f = Path(root or ROOT) / "config" / "daily_symbols.txt"
    names = [s.strip().upper().replace("'", "") for s in (f.read_text(encoding="utf-8").splitlines() if f.exists() else []) if s.strip() and not s.strip().startswith("#")]
    if names:
        return "(i.has_fno OR i.is_index OR i.nse_symbol IN (" + ",".join("'" + s + "'" for s in names) + "))"
    return "(i.has_fno OR i.is_index)"


def _scoped_count(con, day) -> int:
    """Step 45: how many stocks OF THE DAILY LIST have a daily candle on `day` (0 when it can not be worked out; the gate then uses the plain count)."""
    try:
        rows = q(con, "SELECT COUNT(DISTINCT c.stock_code) FROM candles_cash c JOIN instruments i ON CAST(i.breeze_code AS VARCHAR) = CAST(c.stock_code AS VARCHAR) "
                      f"WHERE CAST(c.{qi('interval')} AS VARCHAR) = '1day' AND SUBSTR(CAST(c.ts AS VARCHAR), 1, 10) = ? AND {_daily_scope_sql()}", [day.isoformat()])
        return int(rows[0][0] or 0)
    except Exception:                                                # noqa: BLE001
        return 0


def check_candles(con, expect: date) -> tuple:
    """(ok, text). Is the expected day's daily candle stored, for nearly every instrument?"""
    days = cash_days(con, 3)
    if not days:
        return False, "there are no daily candles in the database at all."
    newest, n = days[0]
    if newest < expect:
        return False, (f"NOT READY: the newest daily candle in the database is {nice_day(newest)}, but {nice_day(expect)} is expected. Breeze has not published it yet (candles have been appearing overnight; "
                       f"run  python scripts/routine.py when  to see when). Nothing is wrong and nothing was lost: futures, the snapshot and the signal log were not touched. Run the morning routine again later. "
                       f"If {nice_day(expect)} was an exchange holiday, run it with  --expect {prev_weekday(expect).isoformat()}.")
    base = _scoped_count(con, days[1][0]) if len(days) > 1 else 0          # Step 45: the daily list's stocks on the previous day
    base = base or (days[1][1] if len(days) > 1 else 0)
    if newest == expect and len(days) > 1 and base and n < THIN_SHARE * base:
        return False, (f"NOT READY: {nice_day(expect)} is only partly published: {n} instruments have its candle, against {days[1][1]} on {nice_day(days[1][0])}. Signals logged now would be missing "
                       "stocks for good, so nothing further was run. Run the morning routine again later.")
    return True, f"Candle check OK: the newest daily candle is {nice_day(newest)} ({n} instruments), as expected."


def check_futures(con, expect: date) -> tuple:
    newest = futures_newest(con)
    if newest is None:
        return False, "there are no futures candles in the database at all."
    if newest < expect:
        return False, (f"NOT READY: the newest futures candle in the database is {nice_day(newest)}, but {nice_day(expect)} is expected. The snapshot was NOT built: signals logged now would use yesterday's futures "
                       "and the log never rewrites a row. Run the morning routine again later.")
    return True, f"Futures check OK: the newest futures candle is {nice_day(newest)}, as expected."


# ================================================================ when did the candle arrive?
def arrival_window(runs: list) -> dict:
    """From the log of download runs (any order): the LATEST run that stored candles (the arrival), the run just before it that asked Breeze and found nothing (the last miss), and the later runs that found
    nothing. Only runs that finished OK and made calls count: a run that made no calls asked nothing."""
    asked = sorted((r for r in runs if r["ok"] and (r["calls"] or 0) > 0), key=lambda r: r["when"])
    if not asked:
        return {"state": "no_runs"}
    stored = [r for r in asked if (r["rows"] or 0) > 0]
    if not stored:
        return {"state": "none_stored", "last": asked[-1], "misses": len(asked)}
    arrival = stored[-1]
    i = asked.index(arrival)
    before = asked[i - 1] if i > 0 else None
    after = [r for r in asked[i + 1:] if (r["rows"] or 0) == 0]
    return {"state": "arrived", "arrival": arrival, "miss": before if before is not None and (before["rows"] or 0) == 0 else None, "before_stored": before is not None and (before["rows"] or 0) > 0, "after_misses": after}


def render_when(runs: list, days: list, shown: int, out) -> None:
    n_inst = days[0][1] if days else 0
    out("Download runs in the database's log (newest first; a run that made no calls asked nothing and is not logged):\n")
    asked = [r for r in runs if r["ok"] and (r["calls"] or 0) > 0]
    if not runs:
        out("  (no download_history runs are logged)")
    for r in sorted(runs, key=lambda r: r["when"], reverse=True)[:shown]:
        if not r["ok"]:
            what = "did not finish OK (ignored)"
        elif not (r["calls"] or 0):
            what = "made no calls"
        elif (r["rows"] or 0) == 0:
            what = "asked Breeze, nothing new"
        else:
            what = f"stored {r['rows']:,} rows" + (f" = {r['rows'] / n_inst:.1f} day(s) of candles for {n_inst} instruments" if n_inst else "")
        out(f"  {nice_time(r['when'])}   {(r['calls'] if r['calls'] is not None else 0):>5,} calls   {what}")
    w = arrival_window(runs)
    out("")
    if w["state"] == "no_runs":
        out("  Nothing can be timed yet: no download run that asked Breeze is logged.")
        return
    if w["state"] == "none_stored":
        out(f"  Every logged ask ({w['misses']}) found nothing new; the latest was at {nice_time(w['last']['when'])}. The next candle has not been published as of then.")
        return
    a = w["arrival"]
    ratio = f"{a['rows']:,} rows" + (f" = {a['rows'] / n_inst:.1f} day(s) of candles for {n_inst} instruments" if n_inst else "")
    out(f"  Newest candle stored: {nice_day(days[0][0] if days else None)}. It arrived with the run at {nice_time(a['when'])} ({ratio}).")
    if w["miss"] is not None:
        out(f"  The last run before it that asked Breeze and found nothing was at {nice_time(w['miss']['when'])}. So that candle was published at some point between "
            f"{nice_time(w['miss']['when'])} and {nice_time(a['when'])}, a window of {span_text(w['miss']['when'], a['when'])}.")
    elif w["before_stored"]:
        out("  The run before it had also stored candles, so no ask found it missing: when it appeared is not known.")
    else:
        out("  No earlier ask is logged, so when it appeared is not known.")
    if w["after_misses"]:
        last = max(w["after_misses"], key=lambda r: r["when"])
        out(f"  Since then {len(w['after_misses'])} ask(s) found nothing newer; the latest was at {nice_time(last['when'])}: the next candle was not published as of then.")
    if a["rows"] and n_inst and abs(a["rows"] / n_inst - 1.0) > 0.15:
        out("  Note: that run stored a different amount than one day for your instruments, so the window applies to the newest of the days it stored.")


# ================================================================ the profiles
def evening_steps(calls: int = EVENING_CALLS) -> list:
    return [EV.Step("chains", "collect_fno.py", ("chains", "--chain-scope", "all", "--max-calls", str(int(calls))), True, (), "today's option chains for every F&O stock (they cannot be recovered later)"),
            EV.Step("sync", "sync_to_hf.py", (), False, (), "copy the database to your private dataset")]


def morning_steps(expect: date, db, calls: int = MORNING_CALLS, hf: bool = True) -> list:
    exp, dbs = expect.isoformat(), str(db)
    return [EV.Step("history", "download_history.py", ("--scope", "daily", "--max-calls", str(HISTORY_CALLS)), True, (), "daily candles: F&O stocks, indices and the liquid stocks of config/daily_symbols.txt (Step 45)"),
            EV.Step("candles_ready", "routine.py", ("gate", "candles", "--expect", exp, "--db", dbs), False, (), "is the day's candle stored, for nearly every instrument?"),
            EV.Step("futures", "collect_fno.py", ("futures", "--max-calls", str(int(calls))), True, ("candles_ready",), "futures candles"),
            EV.Step("futures_ready", "routine.py", ("gate", "futures", "--expect", exp, "--db", dbs), False, ("candles_ready",), "are the futures stored for that day?"),
            EV.Step("snapshot", "build_snapshot.py", (), False, ("candles_ready", "futures_ready"), "rebuild the workspace data and log the day's signals"),
            EV.Step("backup", "backup_workspace.py", ("--hf",) if hf else (), False, (), "back up the signal log")]


def command_line(step) -> str:
    return " ".join(["python", f"scripts/{step.script}", *step.args])


def port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def preflight(profile: str, now: datetime, force: bool = False, used=None, port=None, root=None, steps=(), holidays=None) -> dict:
    """{'notes': [(level, text)], 'stop': text or '', 'stop_code': 0 or 1}. A refusal because it is the wrong time of day or week is not an error (exit 0); one because of the call budget or a missing script is (exit 1)."""
    notes, stop, code = [], "", 0
    holidays = holidays or {}
    holiday = holidays.get(now.date()) if now.weekday() < 5 else None   # Step 42: a listed exchange holiday is a closed day like a weekend
    hm, weekend = (now.hour, now.minute), now.weekday() >= 5 or holiday is not None
    if root is not None:
        for s in steps:
            if not (Path(root) / "scripts" / s.script).exists():
                notes.append(("fail", f"scripts/{s.script} was not found, so the '{s.name}' step can not run."))
    if profile == "evening":
        if weekend and not force:
            what = f"an exchange holiday ({holiday})" if holiday else f"{now:%A}"
            stop = f"Today is {what}: the market is closed, so there is no new option chain to collect. Nothing was run (add --force to run anyway)."
        elif hm < CLOSE and not force:
            stop = (f"It is {now:%H:%M}: the market may still be open, and a chain taken now is not an end-of-day chain (collect_fno.py would refuse it too). Run the evening routine after 16:00, "
                    "or 16:30 or later to be safe. Nothing was run.")
        elif CLOSE <= hm < SAFE_CHAINS and not weekend:
            notes.append(("warn", f"It is {now:%H:%M}: the closing figures may still be settling. 16:30 or later is safer for the chain."))
    else:
        if not weekend and hm >= CLOSE and not force:
            stop = (f"It is {now:%H:%M}: today's daily candle is not published until overnight, so this would spend about 1,500 Breeze calls to find nothing. Run the morning routine tomorrow "
                    "before 09:15 (or add --force to look anyway). Nothing was run.")
        elif not weekend and hm >= OPEN and hm < CLOSE:
            notes.append(("warn", f"It is {now:%H:%M}: the market is open. Signals logged now are computed from yesterday's close, but they are no longer logged before the open."))
    cost = EVENING_COST if profile == "evening" else MORNING_COST
    if used is None:
        notes.append(("info", "today's Breeze call total could not be read, so the budget was not checked."))
    elif used + cost > DAILY_LIMIT and not force and not stop:
        stop, code = (f"{used:,} Breeze calls are already used today and this routine needs about {cost:,}: that would pass the {DAILY_LIMIT:,}-a-day limit, and the evening chain "
                      "is the one thing that can not be recovered. Nothing was run. Add --force to run it anyway, or wait until after midnight."), 1
    elif used >= WARN_FROM or used + cost > DAILY_LIMIT:
        notes.append(("warn", f"{used:,} of {DAILY_LIMIT:,} Breeze calls are already used today; this routine needs about {cost:,}."))
    if port is not None and port_in_use(port):
        notes.append(("warn", f"Something is listening on port {port}: the workspace may be open. Close its window first."))
    if any(l == "fail" for l, _ in notes) and not stop:
        code = 1
    return {"notes": notes, "stop": stop, "stop_code": code}


# ================================================================ commands
def _evening_findings(db: Path, now: datetime) -> list:
    def f(con):
        rows = q(con, "SELECT CAST(finished_at AS VARCHAR), status, rows_written FROM collection_log WHERE job = 'collect_chains' ORDER BY finished_at DESC LIMIT 10")
        for fin, st, nrows in rows:
            w = parse_dt(fin)
            if w and w.date() == now.date() and str(st).strip().lower() == "ok" and (nrows or 0) > 0 and (w.hour, w.minute) >= CLOSE:
                return EV.Finding("ok", "Option chain", f"Today's chain was stored at {w:%H:%M} ({int(nrows):,} rows).")
        return EV.Finding("warn", "Option chain", "No successful chain collection is logged for today after 16:00. A chain not collected on the day can not be collected later.", "python scripts/routine.py evening")
    try:
        return [read_db(db, f)]
    except Exception as e:                                           # noqa: BLE001
        return [EV.Finding("warn", "Option chain", f"could not be checked ({str(e)[:100]})")]


def morning_findings(data: Path, now: datetime, expect) -> list:
    """The closing check of the morning routine. It expects the same day the routine waited for: with --expect (a holiday) the check is run as of the evening of THAT day, so it does not raise false warnings,
    while the backup's age is still measured on the real clock."""
    default = EV.check_state(data, now, EV.CHECK_AFTER)
    if expect is None or expect == EV.expected_session(now, EV.CHECK_AFTER):
        return default
    as_of = EV.check_state(data, datetime(expect.year, expect.month, expect.day, 23, 59), EV.CHECK_AFTER)
    real = {f.title: f for f in default}
    return [real.get("Backup", f) if f.title == "Backup" else f for f in as_of]


def _summary(results: list, sinks) -> None:
    sinks.line("\n" + "=" * 78 + "\nSUMMARY\n" + "=" * 78)
    for r in results:
        note = "not published yet" if (r.name in GATES and r.returncode == GATE_NOT_READY) else r.note
        sinks.line(f"  {r.status.upper():11s} {r.name:14s} {EV.fmt_seconds(r.seconds):>12s}  {note}")


def _calls_line(db: Path, now: datetime, sinks) -> None:
    try:
        used = read_db(db, lambda con: calls_today(con, now.date()))
    except Exception:                                                # noqa: BLE001
        used = None
    if used is not None:
        sinks.line(f"\nBreeze calls used today: {used:,} of {DAILY_LIMIT:,}.")


def prune_logs(folder: Path, keep: int = KEEP_LOGS) -> int:
    files = sorted(Path(folder).glob("routine_*.log"), key=lambda p: p.name) if Path(folder).is_dir() else []
    gone = 0
    for p in files[:-keep] if keep > 0 else files:
        try:
            p.unlink()
            gone += 1
        except OSError:
            pass
    return gone


def cmd_gate(args, db: Path, emit) -> int:
    what = args.what
    expect = parse_day(args.expect) if args.expect else None
    if what not in ("candles", "futures"):
        emit("STOP: say which gate: 'gate candles' or 'gate futures'.\n")
        return 1
    if expect is None:
        emit("STOP: gate needs --expect YYYY-MM-DD.\n")
        return 1
    try:
        ok, text = read_db(db, lambda con: (check_candles if what == "candles" else check_futures)(con, expect))
    except RoutineError as e:
        emit(f"STOP: {e}\n")
        return 1
    except Exception as e:                                           # noqa: BLE001
        emit(f"STOP: the database could not be read ({type(e).__name__}: {str(e)[:100]}).\n")
        return 1
    emit(text + "\n")
    return 0 if ok else GATE_NOT_READY


def cmd_when(args, db: Path, emit) -> int:
    try:
        runs, days = read_db(db, lambda con: (read_runs(con, "download_history", 60), cash_days(con, 1)))
    except RoutineError as e:
        emit(f"STOP: {e}\n")
        return 1
    except Exception as e:                                           # noqa: BLE001
        emit(f"STOP: the database could not be read ({type(e).__name__}: {str(e)[:100]}).\n")
        return 1
    render_when(runs, days, args.runs, lambda s="": emit(s + "\n"))
    return 0


def cmd_run(profile: str, args, root: Path, data: Path, db: Path, now: datetime, emit) -> int:
    say0 = lambda s="": emit(s + "\n")
    holidays = load_holidays(root)
    expect = None
    if profile == "morning":
        expect = parse_day(args.expect) if args.expect else expected_day(now, holidays)
        if expect is None:
            say0("STOP: --expect must look like 2026-12-10")
            return 1
    steps = evening_steps(args.calls or EVENING_CALLS) if profile == "evening" else morning_steps(expect, db, args.calls or MORNING_CALLS, not args.no_hf)
    try:
        used = read_db(db, lambda con: calls_today(con, now.date()))
    except Exception:                                                # noqa: BLE001
        used = None
    pre = preflight(profile, now, args.force, used, args.workspace_port, root, steps, holidays)
    head = f"{profile.capitalize()} routine, {now:%a %d %b %Y %H:%M}" + (f" (waiting for the candle of {nice_day(expect)})" if expect else "")
    if pre["stop"] or args.dry_run or any(l == "fail" for l, _ in pre["notes"]):
        say0(head)
        for lvl, text in pre["notes"]:
            say0(f"  {'note' if lvl == 'info' else lvl.upper()}: {text}")
        if pre["stop"]:
            say0("\n" + pre["stop"])
            return pre["stop_code"]
        if any(l == "fail" for l, _ in pre["notes"]):
            say0("\nSTOP: a script is missing (see above). Nothing was run.")
            return 1
        say0("\nWould run, in this order:")
        for i, s in enumerate(steps, 1):
            say0(f"  {i}. {s.name:14s} {command_line(s)}" + ("   [needs Breeze]" if s.breeze else "") + (f"   [only if {' and '.join(s.needs)} passed]" if s.needs else ""))
        say0("\nNothing was run.")
        return 0
    log_path = Path(data) / "routine_logs" / f"routine_{now:%Y%m%d_%H%M%S}_{profile}.log"
    sinks = EV.Sinks(log_path, out=emit)
    try:
        sinks.line(head)
        for lvl, text in pre["notes"]:
            sinks.line(f"  {'note' if lvl == 'info' else lvl.upper()}: {text}")
        results = EV.run_steps(steps, root, sinks, args.timeout_minutes * 60, False)
        _summary(results, sinks)
        interrupted = any(r.status == "interrupted" for r in results)
        failed = [r for r in results if r.status in ("failed", "timeout") and r.name not in GATES]
        gate_bad = [r for r in results if r.name in GATES and r.status == "failed"]
        not_ready = [r for r in gate_bad if r.returncode == GATE_NOT_READY]
        gate_err = [r for r in gate_bad if r.returncode != GATE_NOT_READY]
        _calls_line(db, now, sinks)
        if interrupted:
            sinks.line("\nStopped with Ctrl+C.")
            code = 130
        elif failed or gate_err:
            names = ", ".join(r.name for r in failed + gate_err)
            sinks.line(f"\n{len(failed) + len(gate_err)} step(s) failed: {names}. Read the output above, fix it, and run the routine again." + (" The data is also not published yet (see NOT READY above)." if not_ready else ""))
            code = 1
        elif not_ready:
            sinks.line("\nNOT READY: the data this routine waits for is not published yet. Nothing was lost and nothing was logged on stale data. Run  python scripts/routine.py morning  again later "
                       "(it only spends the calls of the steps that run). To see when candles have been arriving:  python scripts/routine.py when")
            code = GATE_NOT_READY
        else:
            sinks.line("\nCHECK\n")
            findings = morning_findings(data, now, expect) if profile == "morning" else _evening_findings(db, now)
            EV.render_findings(findings, sinks)
            warns = sum(f.level == "warn" for f in findings)
            if warns:
                sinks.line(f"\nEvery step worked, but {warns} thing(s) are out of date (marked WARN).")
                code = 2
            else:
                sinks.line("\nEvery step worked and " + ("everything is up to date." if profile == "morning" else "today's option chain is stored. Tomorrow before 09:15 run:  python scripts/routine.py morning"))
                code = 0
        sinks.line(f"Log: {log_path}")
        prune_logs(log_path.parent)
        return code
    finally:
        sinks.close()


def main(argv=None, out=None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description="The daily routine in two parts. See the top of this file.")
    ap.add_argument("command", choices=["evening", "morning", "when", "gate"])
    ap.add_argument("what", nargs="?", default=None, help="gate: candles or futures")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--expect", default=None)
    ap.add_argument("--calls", type=int, default=None)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-hf", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--timeout-minutes", type=float, default=240.0)
    ap.add_argument("--workspace-port", type=int, default=WORKSPACE_PORT)
    ap.add_argument("--runs", type=int, default=12)
    ap.add_argument("--now", default=None, help="for testing: 'YYYY-MM-DD HH:MM'")
    args = ap.parse_args(argv)
    if out is None:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except Exception:                                        # noqa: BLE001
                pass
        emit = lambda s: (sys.stdout.write(s), sys.stdout.flush())
    else:
        emit = out
    try:
        now = now or (datetime.strptime(args.now, "%Y-%m-%d %H:%M") if args.now else datetime.now())
    except ValueError:
        emit("STOP: --now must look like 2026-12-11 08:30\n")
        return 1
    if args.timeout_minutes <= 0 or (args.calls is not None and args.calls < 1) or args.runs < 1:
        emit("STOP: --timeout-minutes, --calls and --runs must be above zero.\n")
        return 1
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    if args.db:
        db = Path(args.db)
    else:
        db = data / "bzw.duckdb"
        if not args.data:
            try:
                sys.path.insert(0, str(root))
                from core import settings                            # noqa: PLC0415
                db = Path(settings.DB_PATH)
            except Exception:                                        # noqa: BLE001
                pass
    if args.command == "gate":
        return cmd_gate(args, db, emit)
    if args.command == "when":
        return cmd_when(args, db, emit)
    if args.what is not None:
        emit(f"STOP: '{args.command}' takes no extra word ('{args.what}').\n")
        return 1
    return cmd_run(args.command, args, root, data, db, now, emit)


if __name__ == "__main__":
    raise SystemExit(main())
