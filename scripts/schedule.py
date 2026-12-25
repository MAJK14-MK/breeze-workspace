"""Step 30: WHEN to run WHAT, learned from your own data, and what is due right now. Makes no Breeze calls, writes nothing except (on request) one calendar file, and only ever opens the database read-only.

THE PROBLEM. Your pipeline now has five jobs with different clocks: the option chain must be taken on the day (Breeze gives only the current chain), the daily candle is published OVERNIGHT, the
intraday poll must be started before the open, and each job costs Breeze calls out of 5,000 a day and needs your session key. This tool keeps the timetable and tells you what is due.

  python scripts/schedule.py now                what is due, running, late or missed right now, and the one thing to do next (the default)
  python scripts/schedule.py week               the next 7 days, hour by hour: what to run, the command, how long it takes, the calls it costs, and the day's call total against 5,000
  python scripts/schedule.py learn              what your own log says: how long each job takes, what it costs, when candles arrived, and the best time for the morning run
  python scripts/schedule.py ics                write data/schedule.ics: recurring calendar events with reminders, to import into Outlook or your phone's calendar

THE JOBS (command, when, why)
  evening   python scripts/routine.py evening   every trading day from 16:30 (allowed from 16:00): the option chains for every F&O stock, then the copy of the database. Normally cannot be redone later.
  morning   python scripts/routine.py morning   the morning after every trading day, once the candle is published: history, futures, snapshot, the day's signals, backup. Before 09:10 on a trading day.
  intraday  python scripts/intraday.py run      every trading day, started by 09:10 (09:00 is the recommended time) and left open until 15:30: the NIFTY and BANKNIFTY chains every 3 minutes.
  probe     python scripts/intraday.py probe    ONCE, any time, 2 calls: shows the columns Breeze really returns for an option chain.
  ask       python scripts/download_history.py  OPTIONAL, 225 calls: an extra look for the candle at a time chosen to narrow down when Breeze publishes it (see 'learn').

WHAT IT LEARNS FROM YOUR LOG (data/bzw.duckdb, table collection_log; nothing is guessed when the log is silent - it then says it is using a default)
  how long each job really takes and how many calls it uses (the median of its successful runs)
  WHEN THE CANDLE ARRIVES. Every download run that asked Breeze and found nothing, followed by one that stored the candle, brackets the arrival: 'not there at 21:07, there at 08:34'. The morning run is
  placed at the latest 'there' time of the recent days (so it does not start before the candle exists), and the next extra look is placed at the best time of day to cut the bracket in half.
  If the morning run would not finish before 09:10 it says TIGHT.

WHAT 'DONE' MEANS (checked in your files, never assumed): evening = a chain with rows stored after 16:00 that day; morning = the snapshot reaches that candle day AND that day's signals are in the log AND the
backup holds them; intraday = the day's event log shows a finished session; probe = raw probe files exist. A day that is over and not done is MISSED, and the line says what it costs. A job that has never
been used (the intraday poll before its first day) is 'not set up yet', not 'missed'.

OPTIONS  --db FILE  --data FOLDER  --days N (week, default 7)  --holidays 2026-12-25,2027-01-26 (extra closed days; Step 42: the dates in config/nse_holidays.txt are always used)
         --awake 06:30-23:30 (the hours you will look at the laptop; extra looks are only placed inside them)  --now 'YYYY-MM-DD HH:MM' (for testing)  --out FILE (ics)
EXIT CODES  0 normal | 1 it could not run (bad option, database not readable when one was asked for) | 2 'now' found something MISSED or LATE that needs attention.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time as _time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DAILY_LIMIT = 5000
OPEN, CLOSE = (9, 15), (15, 30)
EVENING_EARLIEST, EVENING_START = (16, 0), (16, 30)
INTRADAY_START, INTRADAY_LATEST_START = (9, 0), (9, 10)
MORNING_DEADLINE = (9, 10)
DEFAULT_READY = (8, 30)
DEFAULT_AWAKE = ((6, 30), (23, 30))
DEFAULT_MIN = {"chains": 11.0, "sync": 2.0, "history": 3.0, "futures": 5.0, "snapshot": 2.0, "backup": 2.0}
DEFAULT_CALLS = {"collect_chains": 930, "collect_futures": 447, "download_history": 225}
INTRADAY_CALLS = 1008
PROBE_CALLS = 2
ASK_CALLS_MARGIN = 0
PROMPT_MINUTES = 3.0
MAX_WINDOW_HOURS = 40.0
RECENT_WINDOWS = 5
RESOLVED_HOURS = 1.5
MAX_NARROWING_DAYS = 3
RUNNING_FRESH_MIN = 10
LOOKBACK_TRADING_DAYS = 3
CMD = {"evening": "python scripts/routine.py evening", "morning": "python scripts/routine.py morning", "intraday": "python scripts/intraday.py run", "probe": "python scripts/intraday.py probe",
       "ask": "python scripts/download_history.py"}
LABEL = {"evening": "Evening routine (option chains + database copy)", "morning": "Morning routine (candles, futures, snapshot, signals, backup)", "intraday": "Intraday poll (NIFTY + BANKNIFTY chains every 3 min)",
         "probe": "One-time look at a real option chain (2 calls)", "ask": "Optional extra look for the candle (timing)"}
LOSS = {"evening": "that day's option chain was not taken, and Breeze gives only the current chain, so it normally can not be recovered", "morning": "that day's signals were not logged before the open (they can still be logged late)",
        "intraday": "no intraday data for that day", "probe": "", "ask": ""}
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


class ScheduleError(Exception):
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


def parse_hhmm(text):
    try:
        h, m = str(text).strip().split(":")
        h, m = int(h), int(m)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
        return (h, m)
    except ValueError:
        raise ScheduleError(f"'{text}' is not a time like 06:30.")


def parse_awake(text) -> tuple:
    try:
        a, b = str(text).split("-")
        a, b = parse_hhmm(a), parse_hhmm(b)
    except (ValueError, ScheduleError):
        raise ScheduleError("--awake must look like 06:30-23:30.")
    if a >= b:
        raise ScheduleError("--awake must start earlier than it ends, for example 06:30-23:30.")
    return a, b


def parse_holidays(text) -> set:
    out = set()
    for part in [p.strip() for p in str(text or "").split(",") if p.strip()]:
        d = parse_day(part)
        if d is None or len(part) != 10:
            raise ScheduleError(f"--holidays: '{part}' is not a date like 2026-12-25.")
        out.add(d)
    return out


def read_calendar(root) -> tuple:
    """({date: name}, notes) from config/nse_holidays.txt (Step 42). Empty when the calendar module or the file is missing: then only --holidays and weekends are closed, as before."""
    try:
        sys.path.insert(0, str(root))
        from core import market_calendar as MC                       # noqa: PLC0415
    except Exception:                                                # noqa: BLE001
        return {}, []
    return MC.read_holidays(root)


def at(d: date, hm: tuple) -> datetime:
    return datetime(d.year, d.month, d.day, hm[0], hm[1])


def ceil5(t: datetime) -> datetime:
    t = t.replace(second=0, microsecond=0) if (t.second == 0 and t.microsecond == 0) else t.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return t + timedelta(minutes=(-t.minute) % 5)


def hm(t) -> str:
    return "--:--" if t is None else f"{t:%H:%M}"


def nice(d) -> str:
    return "none" if d is None else f"{d:%a %d %b}"


def is_trading(d: date, holidays: set) -> bool:
    return d.weekday() < 5 and d not in holidays


def next_trading(d: date, holidays: set) -> date:
    d += timedelta(days=1)
    while not is_trading(d, holidays):
        d += timedelta(days=1)
    return d


def prev_trading(d: date, holidays: set) -> date:
    d -= timedelta(days=1)
    while not is_trading(d, holidays):
        d -= timedelta(days=1)
    return d


def minutes_text(m: float) -> str:
    return f"{int(round(m))} min"


def qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


# ================================================================ reading your data (all read-only)
def open_ro(db, retries: int = 3, wait: float = 2.0, sleep=None):
    sleep = sleep or _time.sleep
    try:
        import duckdb
    except ImportError:
        raise ScheduleError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    if db is None or not Path(db).exists():
        raise ScheduleError(f"there is no database at {db}.")
    last = None
    for i in range(max(1, retries)):
        try:
            return duckdb.connect(str(db), read_only=True)
        except Exception as e:                                       # noqa: BLE001
            last = e
            if any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used")) and i + 1 < retries:
                sleep(wait)
                continue
            break
    busy = any(w in str(last).lower() for w in ("lock", "busy", "conflicting", "being used"))
    raise ScheduleError("another program has the database open (the workspace, or a script)." if busy else f"the database could not be opened read-only ({type(last).__name__}: {str(last)[:100]}).")


def read_runs(db, limit: int = 600, **kw) -> list:
    """The runs in the database's collection_log, oldest first: {'job','started','finished','ok','rows','calls'}. Raises ScheduleError when the database can not be read."""
    con = open_ro(db, **kw)
    try:
        rows = con.execute(f"SELECT job, CAST(started_at AS VARCHAR), CAST(finished_at AS VARCHAR), status, rows_written, calls_used FROM collection_log ORDER BY finished_at DESC LIMIT {int(limit)}").fetchall()
    except Exception as e:                                           # noqa: BLE001
        raise ScheduleError(f"the collection log could not be read ({type(e).__name__}: {str(e)[:80]}).")
    finally:
        con.close()
    out = []
    for job, st, fin, status, nrows, calls in rows:
        f = parse_dt(fin)
        if f is None:
            continue
        s = parse_dt(st) or f
        out.append({"job": str(job), "started": s, "finished": f, "ok": str(status).strip().lower() == "ok", "rows": None if nrows is None else int(nrows), "calls": None if calls is None else int(calls)})
    return sorted(out, key=lambda r: r["finished"])


def read_counts(db, **kw) -> dict:
    """{'n_inst': instruments with a candle on the newest day, 'calls_today': {day: calls}} from the database, read-only. Anything unreadable is simply absent."""
    con = open_ro(db, **kw)
    out = {"n_inst": None, "calls": {}, "chain_days": None}
    try:
        try:
            r = con.execute(f"SELECT COUNT(DISTINCT stock_code) FROM candles_cash WHERE CAST({qi('interval')} AS VARCHAR) = '1day' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) = "
                            f"(SELECT MAX(SUBSTR(CAST(ts AS VARCHAR), 1, 10)) FROM candles_cash WHERE CAST({qi('interval')} AS VARCHAR) = '1day')").fetchall()
            out["n_inst"] = int(r[0][0]) if r and r[0][0] else None
        except Exception:                                            # noqa: BLE001
            pass
        try:
            out["chain_days"] = {parse_day(r[0]) for r in con.execute("SELECT DISTINCT CAST(snapshot_date AS VARCHAR) FROM option_chain_snapshots WHERE snapshot_label = 'eod'").fetchall()} - {None}
        except Exception:                                            # noqa: BLE001
            pass
        try:
            for d, c in con.execute("SELECT CAST(day AS VARCHAR), calls FROM api_calls_daily").fetchall():
                dd = parse_day(d)
                if dd:
                    out["calls"][dd] = int(c)
        except Exception:                                            # noqa: BLE001
            pass
    finally:
        con.close()
    return out


def _read_json(path):
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def backup_latest_day(folder):
    best = None
    for p in Path(folder).glob("workspace_backup_*.zip") if Path(folder).is_dir() else []:
        if best is None or p.name > best.name:
            best = p
    if best is None:
        return None
    try:
        with zipfile.ZipFile(best) as z:
            return parse_day(json.loads(z.read("manifest.json").decode("utf-8")).get("latest_signal_day"))
    except Exception:                                                # noqa: BLE001
        return None


def read_events(ddir) -> list:
    p = Path(ddir) / "events.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_bytes().decode("utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


@dataclass
class Facts:
    prices_day: date | None = None
    signal_days: set = field(default_factory=set)
    backup_day: date | None = None
    runs: list = field(default_factory=list)
    calls: dict = field(default_factory=dict)
    n_inst: int | None = None
    chain_days: set | None = None
    intraday: dict = field(default_factory=dict)
    probe_done: bool = False
    notes: list = field(default_factory=list)


def gather(data, db, now: datetime) -> Facts:
    """Everything the timetable needs from your files. Anything that can not be read is left empty and listed in notes: the tool never stops for a missing file."""
    data = Path(data)
    f = Facts()
    meta = _read_json(data / "snapshot" / "meta.json")
    dates = (meta or {}).get("dates")
    f.prices_day = parse_day(dates.get("prices")) if isinstance(dates, dict) else None
    sig = data / "signals"
    f.signal_days = {d for d in (parse_day(p.stem.replace("signals_", "")) for p in sig.glob("signals_*.parquet")) if d} if sig.is_dir() else set()
    f.backup_day = backup_latest_day(data / "backups" / "workspace")
    idir = data / "intraday"
    if idir.is_dir():
        for d in sorted(p for p in idir.iterdir() if p.is_dir()):
            day = parse_day(d.name)
            if day is None or len(d.name) != 10:
                continue
            ev = read_events(d)
            polls = [e for e in ev if e.get("kind") == "poll"]
            stops = [e for e in ev if e.get("kind") == "stop"]
            starts = [e for e in ev if e.get("kind") == "start"]
            last_t = parse_dt(polls[-1].get("t")) if polls else None
            f.intraday[day] = {"polls": len(polls), "last": last_t, "stop": (stops[-1].get("reason") if stops else None), "stop_t": parse_dt(stops[-1].get("t")) if stops else None,
                               "started": bool(starts), "start_t": parse_dt(starts[0].get("t")) if starts else None, "every": int(starts[-1].get("every") or 3) if starts else 3, "calls": sum(int(e.get("calls") or 0) for e in ev if e.get("kind") in ("chain", "probe"))}
        pdir = idir / "probe"
        f.probe_done = pdir.is_dir() and any(pdir.glob("*.parquet"))
    if db is not None:
        try:
            f.runs = read_runs(db)
            c = read_counts(db)
            f.n_inst, f.calls, f.chain_days = c["n_inst"], c["calls"], c["chain_days"]
        except ScheduleError as e:
            f.notes.append(str(e))
        except Exception as e:                                       # noqa: BLE001 - a surprise in the database must never stop the timetable
            f.notes.append(f"the database could not be read ({type(e).__name__}: {str(e)[:80]}): durations, costs and candle timing are defaults")
            f.runs, f.n_inst, f.calls, f.chain_days = [], None, {}, None
    return f


# ================================================================ learning from the log
@dataclass
class Learned:
    minutes: dict = field(default_factory=dict)           # job -> median minutes
    calls: dict = field(default_factory=dict)             # job -> median calls
    windows: list = field(default_factory=list)           # candle arrival brackets
    ready: tuple = DEFAULT_READY
    ready_basis: str = "default (no candle arrival has been timed yet)"
    window_now: tuple | None = None                       # (lo_h, hi_h) offsets from 16:00 of the candle day
    unresolved: bool = False
    ask_offset_h: float | None = None
    morning_minutes: float = 0.0
    sources: dict = field(default_factory=dict)           # job -> how many runs it was learned from


def median_or(vals, default):
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else default


def candle_windows(runs: list, n_inst) -> list:
    """For every download run that stored the candle right after one that asked and found nothing: the bracket (last miss, arrival). A run that stored far more than one day's rows (a catch-up) is not used."""
    asked = sorted((r for r in runs if r["job"] == "download_history" and r["ok"] and (r["calls"] or 0) > 0), key=lambda r: r["finished"])
    out = []
    for i, r in enumerate(asked):
        if i == 0 or (r["rows"] or 0) <= 0 or (asked[i - 1]["rows"] or 0) != 0:
            continue
        if n_inst and r["rows"] > 1.2 * n_inst:
            continue
        hi = r["finished"]
        cday = hi.date() if hi.time() >= dtime(*EVENING_EARLIEST) else hi.date() - timedelta(days=1)
        while cday.weekday() >= 5:
            cday -= timedelta(days=1)
        base = at(cday, EVENING_EARLIEST)
        lo = max(asked[i - 1]["finished"], base)
        if lo >= hi or (hi - lo).total_seconds() / 3600 > MAX_WINDOW_HOURS:
            continue
        out.append({"day": cday, "lo": lo, "hi": hi, "lo_h": (lo - base).total_seconds() / 3600, "hi_h": (hi - base).total_seconds() / 3600})
    return out


def best_ask_offset(L: float, H: float, awake: tuple):
    """The best hour (offset from 16:00 of the candle day) for an extra look: the point of the awake hours that is closest to the middle of the bracket (L, H) and strictly inside it (a quarter-hour
    margin at both ends), on a quarter of an hour that is itself inside the awake hours. None when no awake hour can split the bracket."""
    base_h = EVENING_EARLIEST[0] + EVENING_EARLIEST[1] / 60
    lo_awake = awake[0][0] + awake[0][1] / 60
    hi_awake = awake[1][0] + awake[1][1] / 60
    intervals = [(0.5, hi_awake - base_h), (lo_awake + 24 - base_h, 8.5 + 24 - base_h)]
    mid = (L + H) / 2
    best = None
    for a, b in intervals:
        a, b = max(a, L + 0.25), min(b, H - 0.25)
        if a > b:
            continue
        t = min(max(mid, a), b)
        q = math.floor(t * 4) / 4
        if q < a:
            q = math.ceil(t * 4) / 4
        if not (a <= q <= b):
            continue
        if best is None or abs(q - mid) < abs(best - mid):
            best = q
    return best


def learn(runs: list, n_inst, awake=DEFAULT_AWAKE) -> Learned:
    L = Learned()
    for job, key in (("collect_chains", "chains"), ("collect_futures", "futures"), ("download_history", "history")):
        good = [r for r in runs if r["job"] == job and r["ok"] and (r["calls"] or 0) > 0]
        L.sources[key] = len(good)
        L.minutes[key] = median_or([(r["finished"] - r["started"]).total_seconds() / 60 for r in good], DEFAULT_MIN[key]) if good else DEFAULT_MIN[key]
        L.calls[job] = int(median_or([r["calls"] for r in good], DEFAULT_CALLS[job])) if good else DEFAULT_CALLS[job]
    for key in ("sync", "snapshot", "backup"):
        L.minutes[key] = DEFAULT_MIN[key]
    L.morning_minutes = L.minutes["history"] + L.minutes["futures"] + L.minutes["snapshot"] + L.minutes["backup"] + PROMPT_MINUTES
    L.windows = candle_windows(runs, n_inst)
    if L.windows:
        recent = sorted(L.windows, key=lambda w: w["hi"])[-RECENT_WINDOWS:]
        hi_max = max(w["hi_h"] for w in recent)
        base_h = EVENING_EARLIEST[0] + EVENING_EARLIEST[1] / 60
        if hi_max <= 24 - base_h:                                    # it was always there by midnight: any morning is fine
            L.ready, L.ready_basis = awake[0], f"the candle was already there by {hm(at(date(2000, 1, 1), (16, 0)) + timedelta(hours=hi_max))} the same evening in the last {len(recent)} timed day(s)"
        else:
            t = ceil5(at(date(2000, 1, 1), EVENING_EARLIEST) + timedelta(hours=hi_max))
            if (t.hour, t.minute) < awake[0]:
                L.ready, L.ready_basis = awake[0], f"the candle was already there by {hm(t)} (night) in the last {len(recent)} timed day(s); the morning start is your first awake hour"
            else:
                L.ready = (t.hour, t.minute)
                L.ready_basis = f"the latest time it was seen there in the last {len(recent)} timed day(s) (it may arrive earlier: only an extra look can tell)"
        Ls, Hs = max(w["lo_h"] for w in recent), min(w["hi_h"] for w in recent)
        L.window_now = (Ls, Hs) if Ls < Hs else (recent[-1]["lo_h"], recent[-1]["hi_h"])
        L.unresolved = (L.window_now[1] - L.window_now[0]) > RESOLVED_HOURS and len(L.windows) < 8
        L.ask_offset_h = best_ask_offset(L.window_now[0], L.window_now[1], awake) if L.unresolved else None
    return L


# ================================================================ the timetable
@dataclass
class Job:
    kind: str
    day: date                                  # the trading day the job belongs to (the candle day for 'morning')
    start: datetime
    deadline: datetime
    minutes: float
    calls: int
    session: bool = True
    optional: bool = False
    note: str = ""
    earliest: datetime | None = None
    tight: bool = False


def morning_job(P: date, learned: Learned, holidays: set) -> Job:
    nxt = P + timedelta(days=1)
    start = at(nxt, learned.ready)
    dead = at(nxt if is_trading(nxt, holidays) else next_trading(nxt, holidays), MORNING_DEADLINE)
    calls = learned.calls["download_history"] + learned.calls["collect_futures"]
    tight = is_trading(nxt, holidays) and start + timedelta(minutes=learned.morning_minutes) > dead
    note = "TIGHT: the candle may only be there at this time and the run needs about " + minutes_text(learned.morning_minutes) + ", so it may not finish before 09:10" if tight else ""
    return Job("morning", P, start, dead, learned.morning_minutes, calls, True, False, note, None, tight)


def jobs_for(P: date, learned: Learned, holidays: set, facts: Facts, today_first_probe: bool = False) -> list:
    """The jobs that belong to trading day P."""
    out = [Job("intraday", P, at(P, INTRADAY_START), at(P, CLOSE), (CLOSE[0] * 60 + CLOSE[1]) - (INTRADAY_START[0] * 60 + INTRADAY_START[1]), INTRADAY_CALLS, True, False,
               "start by 09:10; a later start leaves a recorded gap, 09:00 is recommended", None),
           Job("evening", P, at(P, EVENING_START), at(P, (23, 59)), learned.minutes["chains"] + learned.minutes["sync"] + PROMPT_MINUTES, learned.calls["collect_chains"], True, False, "", at(P, EVENING_EARLIEST)),
           morning_job(P, learned, holidays)]
    if learned.ask_offset_h is not None:
        t = at(P, EVENING_EARLIEST) + timedelta(hours=learned.ask_offset_h)
        t = ceil5(t)
        out.append(Job("ask", P, t, t + timedelta(minutes=90), learned.minutes["history"] + PROMPT_MINUTES, learned.calls["download_history"], True, True,
                       f"bracket so far: not there at {hm(at(P, EVENING_EARLIEST) + timedelta(hours=learned.window_now[0]))}, there at {hm(at(P, EVENING_EARLIEST) + timedelta(hours=learned.window_now[1]))}"))
    return out


def is_done(job: Job, facts: Facts):
    """(state, text). state: done / running / partial / open."""
    P = job.day
    if job.kind == "evening":
        if facts.chain_days is not None and P in facts.chain_days:
            return "done", f"the chain for {nice(P)} is stored"
        ok = [r for r in facts.runs if r["job"] == "collect_chains" and r["ok"] and (r["rows"] or 0) > 0 and r["finished"].date() == P and r["finished"].time() >= dtime(*EVENING_EARLIEST)]
        return ("done", f"chain stored at {hm(ok[-1]['finished'])}") if ok else ("open", "")
    if job.kind == "morning":
        have = {"prices": facts.prices_day is not None and facts.prices_day >= P, "signals": P in facts.signal_days, "backup": facts.backup_day is not None and facts.backup_day >= P}
        if all(have.values()):
            return "done", f"snapshot, signals and backup reach {nice(P)}"
        missing = [k for k, v in have.items() if not v]
        return "open", "missing: " + ", ".join(missing) if len(missing) < 3 else ""
    if job.kind == "intraday":
        i = facts.intraday.get(P)
        if not i:
            return "open", ""
        if i["stop"] in ("complete", "frozen", "budget"):
            return "done", {"complete": f"{i['polls']} polls to the close", "frozen": "stopped: the market was frozen (a holiday?)", "budget": "stopped: call budget"}[i["stop"]]
        if i["stop"] is None and i["last"] is not None:
            return "running", f"last poll {hm(i['last'])}"
        if i["stop"] in ("session", "daily_limit", "errors", "interrupted"):
            return "partial", f"stopped at {hm(i['stop_t'])} ({i['stop']}); {i['polls']} polls so far"
        return "open", ""
    if job.kind == "probe":
        return ("done", "probe files exist") if facts.probe_done else ("open", "")
    if job.kind == "ask":
        ok = [r for r in facts.runs if r["job"] == "download_history" and r["ok"] and (r["calls"] or 0) > 0 and job.start - timedelta(minutes=30) <= r["finished"] <= job.deadline]
        return ("done", f"asked at {hm(ok[-1]['finished'])}") if ok else ("open", "")
    return "open", ""


def status_of(job: Job, now: datetime, facts: Facts, first_used) -> tuple:
    """(status, text) for one job at `now`. Statuses: DONE, RUNNING, DUE NOW, LATER, PARTIAL, MISSED, NOT SET UP."""
    state, text = is_done(job, facts)
    if state == "done":
        return "DONE", text
    if state == "running":
        i = facts.intraday.get(job.day, {})
        stale = i.get("last") is not None and now - i["last"] > timedelta(minutes=max(RUNNING_FRESH_MIN, 2 * i.get("every", 3)))
        if stale and now > job.deadline:
            return "DONE", text + " (no stop line was written: the window was closed after the session)"
        if stale:
            return "PARTIAL", f"no poll since {hm(i['last'])} and no stop line: is it still running? If not, start it again (a restart does not repeat polls already collected)"
        return "RUNNING", text
    if now > job.deadline:
        if job.kind == "intraday" and (first_used is None or job.day < first_used):
            return "NOT SET UP", "the intraday poll had not been used yet on that day"
        if job.kind == "ask":
            return "SKIPPED", "the time has passed (optional)"
        if state == "partial":
            return "PARTIAL", text
        return "MISSED", (LOSS[job.kind] or "") + ((" (" + text + ")") if text else "")
    if state == "partial":
        return "PARTIAL", text + "; start it again to continue (a restart does not repeat polls already collected)"
    if now >= job.start:
        late = ""
        if job.kind == "intraday" and now > at(job.day, INTRADAY_LATEST_START):
            late = " (late start: the polls before now are recorded as a gap)"
        return "DUE NOW", (text + late).strip()
    if job.kind == "evening" and job.earliest and now >= job.earliest:
        return "LATER", f"from {hm(job.start)} (allowed from {hm(job.earliest)} with a warning that the closing figures may still be settling)"
    return "LATER", f"from {hm(job.start)}"


@dataclass
class Item:
    job: Job
    status: str
    text: str


def build_items(now: datetime, facts: Facts, learned: Learned, holidays: set, days_ahead: int = 1, lookback: int = LOOKBACK_TRADING_DAYS) -> list:
    """Every job from `lookback` trading days ago up to `days_ahead` calendar days from today, with its status, sorted by start."""
    today = now.date()
    used_days = [day for day, i in facts.intraday.items() if i["polls"] > 0]
    first_used = min(used_days) if used_days else None
    days, d = [], today + timedelta(days=days_ahead)
    while len([x for x in days if x <= today]) <= lookback and d > today - timedelta(days=21):
        if is_trading(d, holidays):
            days.append(d)
        d -= timedelta(days=1)
    items, asks = [], 0
    for P in sorted(days):
        for job in jobs_for(P, learned, holidays, facts):
            if job.kind == "ask":
                if (P < today and job.deadline < now) or asks >= MAX_NARROWING_DAYS:
                    continue                                         # a look whose window has passed is not offered again; never more than three days of them
                asks += 1
            st, tx = status_of(job, now, facts, first_used)
            items.append(Item(job, st, tx))
    if not facts.probe_done:
        pending_evening = next((it for it in items if it.job.kind == "evening" and it.job.day == today and it.status in ("LATER", "DUE NOW")), None)
        if pending_evening is not None:
            start = pending_evening.job.start + timedelta(minutes=pending_evening.job.minutes)
            j = Job("probe", today, start, at(today, (23, 59)), 1.0, PROBE_CALLS, True, False, "right after the evening routine, so you type the session key once; 2 calls; it shows the real columns")
            items.append(Item(j, "LATER", f"from {hm(start)}"))
        else:
            j = Job("probe", today, now.replace(second=0, microsecond=0), at(today, (23, 59)), 1.0, PROBE_CALLS, True, False, "run it once; it costs 2 calls and shows the real columns")
            items.append(Item(j, "DUE NOW", "not done yet"))
    items.sort(key=lambda it: (it.job.start, it.job.kind))
    return items


def overlaps(items: list) -> list:
    """Pairs of jobs on the same day whose estimated runs overlap (the morning run must end before the intraday poll starts)."""
    out = []
    by_day = {}
    for it in items:
        if it.status in ("LATER", "DUE NOW"):
            by_day.setdefault(it.job.start.date(), []).append(it)
    for day, lst in by_day.items():
        m = next((x for x in lst if x.job.kind == "morning"), None)
        i = next((x for x in lst if x.job.kind == "intraday"), None)
        if m and i and m.job.start + timedelta(minutes=m.job.minutes) > i.job.start:
            out.append((day, f"the morning routine ({hm(m.job.start)} + about {minutes_text(m.job.minutes)}) would still be running when the intraday poll should start ({hm(i.job.start)})"))
    return out


# ================================================================ output
STATUS_ORDER = {"MISSED": 0, "PARTIAL": 1, "RUNNING": 2, "DUE NOW": 3, "LATER": 4, "DONE": 5, "SKIPPED": 6, "NOT SET UP": 7}


def cmd_now(items: list, now: datetime, facts: Facts, say) -> int:
    say(f"Now: {now:%a %d %b %Y %H:%M}")
    today = now.date()

    def relevant(it):
        j = it.job
        if it.status in ("NOT SET UP", "SKIPPED"):
            return False
        if it.status == "DONE":
            return j.start.date() == today
        if it.status == "LATER":
            return j.day == today or j.start.date() == today
        return True
    shown = [it for it in items if relevant(it)]
    if not shown:
        say("  nothing is due.")
    for it in shown:
        j = it.job
        window = f"{nice(j.start)} {hm(j.start)}" + ((f" - {hm(j.deadline)}" if j.deadline.date() == j.start.date() else f" - {nice(j.deadline)} {hm(j.deadline)}") if j.kind in ("intraday", "morning") else "")
        say(f"  {it.status:9s} {LABEL[j.kind]}" + (" [optional]" if j.optional else ""))
        say(f"            for {nice(j.day)} | {window} | {CMD[j.kind]}" + (f" | {it.text}" if it.text else ""))
        if j.note and it.status in ("DUE NOW", "LATER", "PARTIAL"):
            say(f"            note: {j.note}")
    # what can still be DONE now: something due, a session of today to continue, or a morning routine (signals can still be logged late). A past intraday day or evening chain can not be redone.
    doable = [it for it in items if not it.job.optional and (it.status == "DUE NOW" or (it.status == "PARTIAL" and it.job.day >= today) or (it.status == "MISSED" and it.job.kind == "morning"))]
    later = sorted((it for it in items if it.status == "LATER" and not it.job.optional), key=lambda it: it.job.start)
    say("")
    if doable:
        first = sorted(doable, key=lambda it: (STATUS_ORDER[it.status], it.job.kind == "probe", it.job.start))[0]
        say(f"NEXT: {CMD[first.job.kind]}   ({LABEL[first.job.kind]})")
    elif later:
        say(f"NEXT: at {nice(later[0].job.start)} {hm(later[0].job.start)}: {CMD[later[0].job.kind]}   ({LABEL[later[0].job.kind]})")
    else:
        say("NEXT: nothing today.")
    used = facts.calls.get(today)
    if used is not None:
        say(f"Breeze calls used today so far: {used:,} of {DAILY_LIMIT:,}.")
    for n in facts.notes:
        say(f"note: {n}")
    for _, msg in overlaps(items):
        say(f"WARNING: {msg}.")
    return 2 if any(it.status == "MISSED" or (it.status == "PARTIAL" and it.job.day < today) for it in shown) else 0


def cmd_week(now: datetime, facts: Facts, learned: Learned, holidays: set, days: int, say) -> int:
    say(f"The next {days} day(s) from {now:%a %d %b %Y %H:%M}. Learned from your log: " + ("; ".join(f"{k} {minutes_text(v)}" for k, v in learned.minutes.items() if k in ("chains", "futures", "history")) or "defaults") + ".")
    items = build_items(now, facts, learned, holidays, days_ahead=days, lookback=0)
    start_day = now.date()
    total_limit = 0
    for k in range(days):
        d = start_day + timedelta(days=k)
        mine = sorted((it for it in items if it.job.start.date() == d and it.job.kind != "probe" and it.status not in ("NOT SET UP", "SKIPPED") and not (it.status == "DONE" and it.job.optional)), key=lambda it: it.job.start)
        kind = "trading day" if is_trading(d, holidays) else ("holiday" if d.weekday() < 5 else "weekend")
        say(f"\n{d:%a %d %b %Y} ({kind})")
        if not mine:
            say("  nothing to run.")
        calls = 0
        for it in mine:
            j = it.job
            end = j.start + timedelta(minutes=j.minutes)
            tag = "" if it.status == "LATER" else f" [{it.status}]"
            say(f"  {hm(j.start)}-{hm(end)}  {LABEL[j.kind]}{' [optional]' if j.optional else ''}{tag}")
            say(f"               {CMD[j.kind]}   (about {minutes_text(j.minutes)}, {j.calls:,} calls, session key)" + (f"   note: {j.note}" if j.note else ""))
            if not j.optional and it.status != "DONE":
                calls += j.calls
        extra = sum(it.job.calls for it in mine if it.job.optional and it.status != "DONE")
        if mine:
            say(f"  calls planned: {calls:,} of {DAILY_LIMIT:,}" + (f" (+{extra:,} if you do the optional look)" if extra else "") + ("   OVER THE LIMIT" if calls + extra > DAILY_LIMIT else ""))
        total_limit += calls
    for day, msg in overlaps(items):
        say(f"\nWARNING {day:%a %d %b}: {msg}.")
    if not facts.probe_done:
        say(f"\nNot yet done, once: {CMD['probe']}  (any time, {PROBE_CALLS} calls; shows the real option-chain columns).")
    say("\nExchange holidays come from config/nse_holidays.txt (add more with --holidays 2026-12-25); the plan moves with them.")
    return 0


def cmd_learn(learned: Learned, facts: Facts, say) -> int:
    say("What your own log says")
    for key, job in (("chains", "collect_chains"), ("futures", "collect_futures"), ("history", "download_history")):
        n = learned.sources.get(key, 0)
        say(f"  {key:8s} takes about {minutes_text(learned.minutes[key]):>7s} and {learned.calls[job]:,} calls  " + (f"(median of {n} successful run(s))" if n else "(default: no successful run is logged)"))
    say(f"  the morning routine (history + futures + snapshot + backup + your typing) therefore needs about {minutes_text(learned.morning_minutes)}")
    say("\nWhen the daily candle arrives (a download run that found nothing, then one that stored the candle):")
    if not learned.windows:
        say("  nothing has been timed yet. Run  python scripts/download_history.py  at two different times between 16:30 and 08:30 on a trading day: the first that stores the candle brackets it.")
    for w in sorted(learned.windows, key=lambda w: w["hi"]):
        say(f"  candle of {nice(w['day'])}: not there at {hm(w['lo'])} ({w['lo']:%a}), there at {hm(w['hi'])} ({w['hi']:%a}) - a window of {(w['hi'] - w['lo']).total_seconds() / 3600:.1f} hours")
    say(f"\nMorning start used: {hm(at(date(2000, 1, 1), learned.ready))} - {learned.ready_basis}.")
    if learned.unresolved and learned.ask_offset_h is not None:
        t = ceil5(at(date(2000, 1, 1), EVENING_EARLIEST) + timedelta(hours=learned.ask_offset_h))
        say(f"Best next extra look: {hm(t)} {'that night' if learned.ask_offset_h < 8 else 'the next morning'} (225 calls) - it splits the bracket in half. The 'week' plan shows it on the next {MAX_NARROWING_DAYS} trading days.")
    elif learned.windows:
        say("The bracket is narrow enough (under 1.5 hours or many days timed): no extra looks are scheduled.")
    for n in facts.notes:
        say(f"note: {n}")
    return 0


# ================================================================ the calendar file
def ics_escape(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\n", "\\n")


def ics_fold(line: str) -> str:
    """RFC 5545 folding: lines of at most 75 octets, continuation lines start with one space; a multi-byte character is never split."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur, size = [], "", 0
    limit = 75
    for ch in line:
        b = len(ch.encode("utf-8"))
        if size + b > limit:
            parts.append(cur)
            cur, size, limit = ch, b, 74
        else:
            cur += ch
            size += b
    parts.append(cur)
    return "\r\n ".join(parts)


def build_ics(now: datetime, learned: Learned) -> bytes:
    """Recurring weekly events with a reminder before each. Times are 'floating' (they follow your device's clock). Holidays can not be expressed here: delete that day's occurrence."""
    def first(byday, hm_):
        d = now.date()
        while WEEKDAYS[d.weekday()] not in byday:
            d += timedelta(days=1)
        return at(d, hm_)
    morning_start = learned.ready
    events = [("evening", "Breeze: evening routine", ("MO", "TU", "WE", "TH", "FR"), EVENING_START, learned.minutes["chains"] + learned.minutes["sync"] + PROMPT_MINUTES, 10,
               "Run: " + CMD["evening"] + "\nOption chains for every F&O stock, then the database copy. Needs today's Breeze session key. The chain normally can not be taken later."),
              ("morning", "Breeze: morning routine", ("TU", "WE", "TH", "FR", "SA"), morning_start, learned.morning_minutes, 10,
               "Run: " + CMD["morning"] + "\nCandles, futures, snapshot, the day's signals and the backup. Needs a Breeze session key. If it says NOT READY, wait and run it again. Skip it on a day after an exchange holiday."),
              ("intraday", "Breeze: intraday poll (leave the window open)", ("MO", "TU", "WE", "TH", "FR"), INTRADAY_START, (CLOSE[0] * 60 + CLOSE[1]) - (INTRADAY_START[0] * 60 + INTRADAY_START[1]), 10,
               "Run: " + CMD["intraday"] + "\nStart before 09:10 and keep the window open until 15:30. Needs a Breeze session key.")]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//breeze-workspace//schedule//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:Breeze routine"]
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    for uid, summary, byday, start_hm, minutes, alarm, desc in events:
        s = first(byday, start_hm)
        e = s + timedelta(minutes=minutes)
        lines += ["BEGIN:VEVENT", f"UID:bzw-{uid}@breeze-workspace", f"DTSTAMP:{stamp}", f"DTSTART:{s:%Y%m%dT%H%M%S}", f"DTEND:{e:%Y%m%dT%H%M%S}", f"RRULE:FREQ=WEEKLY;BYDAY={','.join(byday)}",
                  f"SUMMARY:{ics_escape(summary)}", f"DESCRIPTION:{ics_escape(desc)}", "BEGIN:VALARM", f"TRIGGER:-PT{alarm}M", "ACTION:DISPLAY", f"DESCRIPTION:{ics_escape(summary)}", "END:VALARM", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return ("\r\n".join(ics_fold(l) for l in lines) + "\r\n").encode("utf-8")


def cmd_ics(args, data: Path, now: datetime, learned: Learned, say) -> int:
    out = Path(args.out) if args.out else data / "schedule.ics"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        tmp.write_bytes(build_ics(now, learned))
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink()
    say(f"Written: {out}")
    say(f"  3 recurring events with a 10-minute reminder: evening routine at {hm(at(now.date(), EVENING_START))} (Mon-Fri), morning routine at {hm(at(now.date(), learned.ready))} (Tue-Sat), intraday poll at {hm(at(now.date(), INTRADAY_START))} (Mon-Fri).")
    say("  Import it: Outlook (File > Open & Export > Import/Export > an iCalendar file) or double-click it; on a phone, open it from an email or the Files app.")
    say("  The times follow your device's clock. Exchange holidays are not in it: delete that day's occurrence. Re-run this command after the morning time changes (the learned time can move).")
    return 0


# ================================================================ the command line
def main(argv=None, out=None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description="When to run what, learned from your own data. See the top of this file.")
    ap.add_argument("command", nargs="?", default="now", choices=["now", "week", "learn", "ics"])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--holidays", default="")
    ap.add_argument("--awake", default="06:30-23:30")
    ap.add_argument("--now", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    say = (lambda s="": (sys.stdout.write(s + "\n"), sys.stdout.flush())) if out is None else (lambda s="": out(s + "\n"))
    if out is None:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except Exception:                                        # noqa: BLE001
                pass
    try:
        now = now or (datetime.strptime(args.now, "%Y-%m-%d %H:%M") if args.now else datetime.now())
    except ValueError:
        say("STOP: --now must look like 2026-12-11 16:10")
        return 1
    try:
        if not 1 <= args.days <= 60:
            raise ScheduleError("--days must be between 1 and 60.")
        holidays, awake = parse_holidays(args.holidays), parse_awake(args.awake)
    except ScheduleError as e:
        say(f"STOP: {e}")
        return 1
    root = Path(args.root)
    cal, cal_notes = read_calendar(root)                             # Step 42: config/nse_holidays.txt; --holidays adds to it
    holidays |= set(cal)
    data = Path(args.data) if args.data else root / "data"
    db = Path(args.db) if args.db else None
    if db is None:
        db = data / "bzw.duckdb"
        if not args.data:
            try:
                sys.path.insert(0, str(root))
                from core import settings                            # noqa: PLC0415
                db = Path(settings.DB_PATH)
            except Exception:                                        # noqa: BLE001
                pass
    facts = gather(data, db if Path(db).exists() else None, now)
    if Path(root, "config", "nse_holidays.txt").exists():
        facts.notes += cal_notes
    if now.weekday() < 5 and now.date() in cal:
        facts.notes.append(f"today is an exchange holiday ({cal[now.date()]}): no intraday poll and no evening routine today")
    if not Path(db).exists():
        facts.notes.append(f"there is no database at {db}: durations, costs and candle timing are defaults")
    learned = learn(facts.runs, facts.n_inst, awake)
    if args.command == "learn":
        return cmd_learn(learned, facts, say)
    if args.command == "ics":
        return cmd_ics(args, data, now, learned, say)
    if args.command == "week":
        return cmd_week(now, facts, learned, holidays, args.days, say)
    items = build_items(now, facts, learned, holidays, days_ahead=1)
    return cmd_now(items, now, facts, say)


if __name__ == "__main__":
    raise SystemExit(main())
