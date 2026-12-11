"""Step 27: find out WHEN the data provider publishes a day's candle, by recording what the database holds each time you look. Makes no Breeze calls of its own; the only thing it can run is YOUR
download_history.py, and only when you add --fetch.

THE QUESTION. After the market closes, how long until Breeze has that day's daily candle? Nobody knows until it is measured, and the answer decides when the evening routine should run each of its steps.

HOW IT MEASURES. Each time you run it, it reads the database (read-only) and writes one line to data/candle_watch.csv:
  observed_at     when you ran this
  as_of           when the last download_history run FINISHED (from the database's own collection_log). This is the moment the data was last asked for, and it is what the
                  measurement is about: running this tool without --fetch does not ask Breeze anything, so it can only tell you what the last fetch found. If you use --fetch and the log
                  shows no run that finished after it began (a run that finds nothing new may not be logged), the time the fetch STARTED is used instead and the line says so.
                  A window is therefore precise to about the length of one fetch run (a few minutes).
  newest_cash     the newest daily candle stored, and how many instruments have it
  newest_futures  the newest futures candle stored
From the lines it works out, for each candle day, a WINDOW: 'not there when the data was asked for at 16:35, there when it was asked for at 21:04, so it was published in between'. The more often you
fetch, the narrower the window. It is an honest bracket, not a guess.

  python scripts/candle_watch.py --fetch        run download_history.py (it asks for your session key like it always does), then record. Costs about 224 Breeze calls.
  python scripts/candle_watch.py                record what is stored now, without fetching (free). Useful to read the table.
  python scripts/candle_watch.py report         show the recorded table and the windows, record nothing

Options: --db FILE, --data FOLDER, --csv FILE (default data/candle_watch.csv), --expect YYYY-MM-DD (the candle day you are waiting for; default: the latest day whose candle should be done by now, using the
same 16:00 rule as download_history.py).
Exit code: 0 recorded (or reported), 1 it could not run (database missing or open elsewhere), 2 the fetch step did not finish OK - it failed or you pressed Ctrl+C (the observation is still recorded).
Close the workspace first: the database allows one program at a time.
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSV_NAME = "candle_watch.csv"
FIELDS = ["observed_at", "as_of", "newest_cash", "cash_instruments", "newest_futures", "last_download_rows", "fetch", "note"]
MARKET_CLOSE = (16, 0)
DOWNLOAD_JOB = "download_history"


class WatchError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


# ================================================================ small helpers
def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def parse_dt(x):
    """A datetime from a datetime or from text like '2026-12-09 16:12:32.553616' or '2026-12-09T16:12'. None when it can not be read."""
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


def expected_day(now: datetime) -> date:
    """The latest trading day whose daily candle should be finished: today from 16:00 on a weekday, otherwise the last weekday before today. (The same rule as core/history.py; NSE holidays are not known.)"""
    d = now.date()
    if d.weekday() >= 5:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d
    return d if (now.hour, now.minute) >= MARKET_CLOSE else prev_weekday(d)


def qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def q(con, sql: str, params=()):
    return con.execute(sql, list(params)).fetchall()


def day_text(d) -> str:
    return "" if d is None else d.strftime("%Y-%m-%d")


def nice_day(d) -> str:
    return "none" if d is None else f"{d:%a %d %b %Y}"


def nice_time(t) -> str:
    return "unknown" if t is None else f"{t:%a %d %b %H:%M}"


def span_text(a: datetime, b: datetime) -> str:
    mins = int(round((b - a).total_seconds() / 60))
    return f"{mins} minute(s)" if mins < 120 else f"{mins / 60:.1f} hour(s)"


# ================================================================ reading the database
def read_state(con) -> dict:
    """What the database holds now. Every question is asked separately, so one that fails (a table this tool did not expect) is listed in 'errors' and the others still work."""
    st = {"newest_cash": None, "cash_instruments": 0, "newest_futures": None, "as_of": None, "last_rows": None, "errors": []}
    try:
        r = q(con, f"SELECT MAX(SUBSTR(CAST(ts AS VARCHAR), 1, 10)) FROM candles_cash WHERE CAST({qi('interval')} AS VARCHAR) = '1day'")[0][0]
        st["newest_cash"] = parse_day(r)
        if st["newest_cash"]:
            n = q(con, f"SELECT COUNT(DISTINCT stock_code) FROM candles_cash WHERE CAST({qi('interval')} AS VARCHAR) = '1day' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) = ?", [day_text(st["newest_cash"])])[0][0]
            st["cash_instruments"] = int(n or 0)
    except Exception as e:                                           # noqa: BLE001
        st["errors"].append(f"daily candles: {type(e).__name__}: {str(e)[:80]}")
    try:
        st["newest_futures"] = parse_day(q(con, "SELECT MAX(SUBSTR(CAST(trade_date AS VARCHAR), 1, 10)) FROM futures_daily")[0][0])
    except Exception as e:                                           # noqa: BLE001
        st["errors"].append(f"futures candles: {type(e).__name__}: {str(e)[:80]}")
    try:
        rows = q(con, f"SELECT finished_at, rows_written, status FROM collection_log WHERE job = ? ORDER BY finished_at DESC LIMIT 10", [DOWNLOAD_JOB])
        for fin, nrows, status in rows:
            when = parse_dt(fin)
            if when is not None and str(status).strip().lower() == "ok":
                st["as_of"], st["last_rows"] = when, (int(nrows) if nrows is not None else None)
                break
    except Exception as e:                                           # noqa: BLE001
        st["errors"].append(f"download log: {type(e).__name__}: {str(e)[:80]}")
    return st


def open_ro(db: Path):
    try:
        import duckdb
    except ImportError:
        raise WatchError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    if not Path(db).exists():
        raise WatchError(f"there is no database at {db}.")
    try:
        return duckdb.connect(str(db), read_only=True)
    except Exception as e:                                           # noqa: BLE001
        busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used"))
        raise WatchError("another program has the database open (the workspace, or another script). Close it and run this again." if busy
                         else f"the database could not be opened read-only ({type(e).__name__}: {str(e)[:100]}).")


# ================================================================ the recorded table
def read_rows(path: Path) -> list:
    """The recorded observations, oldest first. A missing file is an empty list; a line that can not be read is skipped, never an error."""
    p = Path(path)
    if not p.exists():
        return []
    out = []
    try:
        with open(p, newline="", encoding="utf-8-sig", errors="replace") as f:
            for r in csv.DictReader(f):
                obs = parse_dt(r.get("observed_at"))
                if obs is None:
                    continue
                out.append({"observed_at": obs, "as_of": parse_dt(r.get("as_of")), "newest_cash": parse_day(r.get("newest_cash")), "cash_instruments": _int(r.get("cash_instruments")),
                            "newest_futures": parse_day(r.get("newest_futures")), "last_download_rows": _int(r.get("last_download_rows")), "fetch": (r.get("fetch") or "").strip(), "note": (r.get("note") or "").strip()})
    except OSError:
        return []
    return sorted(out, key=lambda r: r["observed_at"])


def _int(x):
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


def append_row(path: Path, row: dict):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists() or p.stat().st_size == 0
    with open(p, "a", newline="", encoding="utf-8") as f:           # newline="" so that Windows does not turn the csv module's own line ends into CR CR LF
        w = csv.writer(f)
        if new:
            w.writerow(FIELDS)
        w.writerow([row.get(k, "") for k in FIELDS])


def make_row(state: dict, now: datetime, fetch: str, note: str = "") -> dict:
    return {"observed_at": now.strftime("%Y-%m-%d %H:%M:%S"), "as_of": state["as_of"].strftime("%Y-%m-%d %H:%M:%S") if state["as_of"] else "", "newest_cash": day_text(state["newest_cash"]),
            "cash_instruments": state["cash_instruments"], "newest_futures": day_text(state["newest_futures"]), "last_download_rows": "" if state["last_rows"] is None else state["last_rows"], "fetch": fetch, "note": note}


# ================================================================ the measurement (pure)
def windows(rows: list) -> list:
    """For every candle day that has been seen as the newest one: [{'day', 'absent_as_of', 'present_as_of'}]. present_as_of is the EARLIEST fetch time at which the day was already stored; absent_as_of is the
    LATEST fetch time, before that, at which a newer day than the previous one was not there yet (None when no earlier look shows it missing). Observations without a fetch time are ignored: they say nothing
    about when the provider was asked."""
    usable = [r for r in rows if r["as_of"] is not None and r["newest_cash"] is not None]
    out = []
    for d in sorted({r["newest_cash"] for r in usable}):
        has = [r["as_of"] for r in usable if r["newest_cash"] >= d]
        present = min(has)
        before = [r["as_of"] for r in usable if r["newest_cash"] < d and r["as_of"] < present]
        out.append({"day": d, "absent_as_of": max(before) if before else None, "present_as_of": present})
    return out


def pending_status(rows: list, day: date) -> dict:
    """Where does the wanted day stand? seen (with its window), missing (not there at the latest fetch time we have), or unknown (no usable observation)."""
    usable = [r for r in rows if r["as_of"] is not None and r["newest_cash"] is not None]
    if not usable:
        return {"state": "unknown"}
    for w in windows(rows):
        if w["day"] == day:
            return {"state": "seen", **w}
    seen_later = [r for r in usable if r["newest_cash"] > day]
    if seen_later:
        w = next((w for w in windows(rows) if w["day"] > day), None)
        return {"state": "seen_later", **(w or {})}
    latest = max(r["as_of"] for r in usable)
    return {"state": "missing", "latest_as_of": latest, "newest": max(r["newest_cash"] for r in usable)}


# ================================================================ output
def render_table(rows: list, out=print):
    if not rows:
        out("  (nothing recorded yet)")
        return
    out(f"  {'looked at':17s} {'data asked for':17s} {'newest candle':16s} {'instruments':>11s}  {'futures':16s} {'fetch'}")
    for r in rows:
        out(f"  {r['observed_at']:%a %d %b %H:%M}   {('%s' % nice_time(r['as_of'])) if r['as_of'] else 'unknown':17s} {nice_day(r['newest_cash']):16s} {('' if r['cash_instruments'] is None else r['cash_instruments']):>11}  "
            f"{nice_day(r['newest_futures']):16s} {r['fetch']}")


def render_windows(rows: list, expected, out=print):
    ws = windows(rows)
    out("")
    if not ws:
        out("  No candle day can be timed yet: every line needs a 'data asked for' time (it comes from the database's download log).")
    for w in ws:
        if w["absent_as_of"] is None:
            out(f"  {nice_day(w['day'])}: was already there when the data was asked for at {nice_time(w['present_as_of'])}; no earlier look shows it missing, so when it appeared is not known yet.")
        else:
            out(f"  {nice_day(w['day'])}: NOT there when the data was asked for at {nice_time(w['absent_as_of'])}, there at {nice_time(w['present_as_of'])}, so it was published at some point in those {span_text(w['absent_as_of'], w['present_as_of'])}.")
    if expected is not None:
        st = pending_status(rows, expected)
        out("")
        if st["state"] == "missing":
            out(f"  Waiting for {nice_day(expected)}: not there yet as of the last fetch ({nice_time(st['latest_as_of'])}; newest stored is {nice_day(st['newest'])}). Fetch again later with --fetch.")
        elif st["state"] == "seen":
            out(f"  {nice_day(expected)}: arrived (see its line above).")
        elif st["state"] == "seen_later":
            out(f"  {nice_day(expected)}: a newer day is already stored, so it has arrived too.")
        else:
            out(f"  Waiting for {nice_day(expected)}: nothing recorded to tell yet.")


# ================================================================ fetching
def run_fetch(root: Path, runner=None) -> tuple:
    """Run download_history.py with the keyboard and screen left to it (it asks for your session key). Returns (label, exit code or None). Ctrl+C stops it and is reported, not raised."""
    script = Path(root) / "scripts" / "download_history.py"
    if not script.exists():
        raise WatchError(f"scripts/download_history.py was not found in {root}, so --fetch can not run.")
    runner = runner or (lambda cmd: subprocess.call(cmd, cwd=str(root)))
    try:
        code = runner([sys.executable, "-u", str(script)])
    except KeyboardInterrupt:
        return "stopped with Ctrl+C", None
    except OSError as e:
        raise WatchError(f"download_history.py could not be started ({type(e).__name__}).")
    return ("ran ok" if code == 0 else f"failed (exit code {code})"), code


# ================================================================ the command line
def main(argv=None, out=print, now: datetime | None = None, runner=None, clock=None) -> int:
    ap = argparse.ArgumentParser(description="Record when the provider publishes the day's candle. See the top of this file.")
    ap.add_argument("command", nargs="?", default="observe", choices=["observe", "report"])
    ap.add_argument("--fetch", action="store_true", help="run download_history.py first (about 224 Breeze calls), then record")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    ap.add_argument("--db", default=None)
    ap.add_argument("--csv", default=None, help="the table of observations (default: <data>/candle_watch.csv)")
    ap.add_argument("--expect", default=None, help="the candle day you are waiting for, YYYY-MM-DD")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:                                            # noqa: BLE001
            pass
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    csv_path = Path(args.csv) if args.csv else data / CSV_NAME
    clock = clock or datetime.now
    now = now or clock()
    expected = parse_day(args.expect) if args.expect else expected_day(now)
    if args.expect and expected is None:
        out("STOP: --expect must look like 2026-12-10")
        return 1
    if args.fetch and args.command == "report":
        out("STOP: --fetch goes with recording, not with 'report'.")
        return 1
    try:
        if args.command == "report":
            rows = read_rows(csv_path)
            out(f"Recorded observations in {csv_path}:\n")
            render_table(rows, out)
            render_windows(rows, expected, out)
            return 0
        db = Path(args.db) if args.db else None
        if db is None:
            db = data / "bzw.duckdb"
            if not args.data:
                try:
                    sys.path.insert(0, str(root))
                    from core import settings                        # noqa: PLC0415
                    db = Path(settings.DB_PATH)
                except Exception:                                    # noqa: BLE001
                    pass
        label, code, fetch_started = "no", 0, None
        if args.fetch:
            out("Running scripts/download_history.py (it will ask for your session key as usual) ...\n")
            fetch_started = clock()
            label, code = run_fetch(root, runner)
            out(f"\ndownload_history.py: {label}.\n")
            now = now if runner else clock()
        con = open_ro(db)
        try:
            state = read_state(con)
        finally:
            try:
                con.close()
            except Exception:                                        # noqa: BLE001
                pass
        if len(state["errors"]) >= 3:                                # none of the three questions could be answered: a damaged file, or not this project's database
            raise WatchError("none of the facts this tool needs could be read from that database (" + state["errors"][0] + "). Nothing was recorded. The file may be damaged, or it is not the project's database.")
        notes = list(state["errors"])
        if args.fetch and code == 0 and (state["as_of"] is None or state["as_of"] < fetch_started):
            state["as_of"] = fetch_started                           # the database's log shows no run that finished after this fetch began (a run that found nothing new may not be logged)
            notes.append("download_history left no finished log entry for this run: the time this fetch started is used as the time the data was asked for")
        note = "; ".join(notes)[:300]
        row = make_row(state, now, label, note)
        append_row(csv_path, row)
        rows = read_rows(csv_path)
        out(f"Recorded at {now:%a %d %b %H:%M}: newest daily candle {nice_day(state['newest_cash'])} ({state['cash_instruments']} instruments), newest futures candle {nice_day(state['newest_futures'])}; "
            f"the data was last asked for at {nice_time(state['as_of'])}.")
        for e in state["errors"]:
            out(f"  (could not read: {e})")
        if state["as_of"] is None:
            out("  The database's download log has no finished download_history run, so this line can not be used to time a candle (it is still recorded).")
        out(f"\nAll observations ({csv_path}):\n")
        render_table(rows, out)
        render_windows(rows, expected, out)
        return 2 if (args.fetch and code != 0) else 0
    except WatchError as e:
        out(f"STOP: {e}")
        return 1
    except Exception as e:                                           # noqa: BLE001 - a file the engine opened but can not read
        out(f"STOP: the database was opened but could not be read ({type(e).__name__}: {str(e)[:100]}). Nothing was changed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
