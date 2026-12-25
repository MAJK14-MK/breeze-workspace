"""Step 23: run the whole evening routine in order, then check that it actually worked. Makes no Breeze calls itself (the scripts it starts do) and changes no file of yours except its own log.

  python scripts/evening.py                  run the routine, then check the result
  python scripts/evening.py check            only check (no steps are run): is everything up to date?
  python scripts/evening.py plan             show what would run and the pre-flight notes, run nothing

THE STEPS (in this order; each is one of your existing scripts, started exactly as you would type it)
  collect   scripts/collect_fno.py all --chain-scope all --max-calls 2500      needs your Breeze session
  history   scripts/download_history.py                                        needs your Breeze session
  sync      scripts/sync_to_hf.py                                              copies the database to your private dataset
  snapshot  scripts/build_snapshot.py                                          rebuilds the workspace data and logs today's signals; needs 'history' to have worked
  backup    scripts/backup_workspace.py --hf                                   backs up the signal log (the local backup is made first)
A failed step does not stop the others unless they depend on it (snapshot needs history): backing up is worth doing even when a collection failed. Use --stop-on-error to stop at the first failure.

OPTIONS
  --only a,b      run just these steps          --skip a,b     leave these out         --no-breeze   leave out collect and history (the steps that need a session)
  --calls N       the call limit for collect (default 2500)    --no-hf   backup without the Hugging Face copy
  --timeout-minutes N   stop a step that takes longer (default 240)       --stop-on-error     stop after the first failed step
  --force         run even on a Saturday or Sunday              --workspace-port N      the port to look at (default 8502)

THE CHECK looks at your files only (it never starts anything): are the newest candles the newest trading day; do the option chains and the F&O files reach it; was the day's signal log written;
are the outcomes up to date, and does the newest backup hold the newest signal day (and is it under 5 days old); which weekdays have no signal file (Step 42: the exchange holidays in config/nse_holidays.txt are left out, and a holiday
is never the 'expected' day). A missed evening can not be made up later, so this is worth reading.

EXIT CODE  0 everything worked and is up to date | 1 a step failed | 2 every step worked but something is out of date (read the lines marked WARN) | 130 you pressed Ctrl+C.
Every run is written to data/evening_logs/ (the newest 30 are kept). Close the workspace window before running: Windows can not replace files that are open.
"""
from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CALLS = 2500
DEFAULT_TIMEOUT_MINUTES = 240
CHECK_AFTER = (18, 0)                  # 'check' on its own expects a weekday's candles from this time (late enough not to raise a false alarm)
MARKET_DONE = (16, 30)                 # before this on a weekday the end-of-day data may be incomplete; after a RUN the check expects today's data from this time
BACKUP_MAX_AGE_DAYS = 5                # a backstop only: the real test is whether the backup holds the newest signal day (a weekend makes any 'hours old' rule a false alarm)
KEEP_LOGS = 30
WORKSPACE_PORT = 8502
FIRST_LOG_DAY_NOTE = "weekdays with no signal file"


# ================================================================ the steps
@dataclass(frozen=True)
class Step:
    name: str
    script: str
    args: tuple = ()
    breeze: bool = False                 # needs your Breeze session
    needs: tuple = ()                    # steps that must not have failed
    what: str = ""


def build_steps(calls: int = DEFAULT_CALLS, hf: bool = True) -> list:
    return [Step("collect", "collect_fno.py", ("all", "--chain-scope", "all", "--max-calls", str(int(calls))), True, (), "option chains and futures from Breeze"),
            Step("history", "download_history.py", (), True, (), "daily candles from Breeze"),
            Step("sync", "sync_to_hf.py", (), False, (), "copy the database to your private dataset"),
            Step("snapshot", "build_snapshot.py", (), False, ("history",), "rebuild the workspace data and log today's signals"),
            Step("backup", "backup_workspace.py", ("--hf",) if hf else (), False, (), "back up the signal log")]


def select_steps(steps: list, only=None, skip=None, no_breeze: bool = False) -> list:
    """The steps to run, in routine order. Names are validated: an unknown name raises ValueError naming the valid ones."""
    names = [s.name for s in steps]
    for label, lst in (("--only", only), ("--skip", skip)):
        bad = [x for x in (lst or []) if x not in names]
        if bad:
            raise ValueError(f"{label} names a step that does not exist: {', '.join(bad)}. The steps are: {', '.join(names)}.")
    out = [s for s in steps if (not only or s.name in only) and s.name not in (skip or [])]
    if no_breeze:
        out = [s for s in out if not s.breeze]
    return out


def command_for(step: Step, root: Path) -> list:
    return [sys.executable, "-u", str(Path(root) / "scripts" / step.script), *step.args]


def command_text(step: Step) -> str:
    return " ".join(["python", f"scripts/{step.script}", *step.args])


def split_names(text) -> list:
    return [x.strip().lower() for x in str(text or "").split(",") if x.strip()]


# ================================================================ dates
def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def prev_weekday(d: date) -> date:
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def load_holidays(root) -> dict:
    """{date: name} from config/nse_holidays.txt (Step 42); empty when the calendar module or the file is missing (then only weekends are closed, as before)."""
    try:
        sys.path.insert(0, str(root))
        from core import market_calendar as MC                        # noqa: PLC0415
    except Exception:                                                  # noqa: BLE001
        return {}
    return MC.load(root)


def expected_session(now: datetime, cutoff: tuple = CHECK_AFTER, holidays=None) -> date:
    """The trading day whose candles should be there by now: today from the cutoff time (hour, minute) on a trading day, otherwise the last trading day before today.
    Step 42: weekends and the exchange holidays in config/nse_holidays.txt are skipped (pass holidays; without them only weekends are skipped, as before)."""
    hol = holidays or {}
    d = now.date()
    if d.weekday() < 5 and d not in hol and (now.hour, now.minute) >= tuple(cutoff):
        return d
    d = prev_weekday(d)
    while d in hol:
        d = prev_weekday(d)
    return d


def weekday_gaps(first: date, last: date, have: set, holidays=None) -> list:
    out, d = [], first
    while d <= last:
        if d.weekday() < 5 and d not in have and d not in (holidays or {}):
            out.append(d)
        d += timedelta(days=1)
    return out


# ================================================================ before running
def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.5):
            return True
    except OSError:
        return False


def preflight(root: Path, data: Path, steps: list, now: datetime, workspace_port: int = WORKSPACE_PORT, force: bool = False) -> dict:
    """{'notes': [(level, text)], 'stop': reason or ''}. Levels: 'fail' (a step can not run), 'warn', 'info'. A weekend stops the run unless forced."""
    notes, stop = [], ""
    missing = [s for s in steps if not (Path(root) / "scripts" / s.script).exists()]
    for s in missing:
        notes.append(("fail", f"scripts/{s.script} was not found, so the '{s.name}' step can not run."))
    if not Path(data).is_dir():
        notes.append(("fail", f"There is no data folder at {data}."))
    hol = load_holidays(root).get(now.date()) if now.weekday() < 5 else None   # Step 42
    closed = f"{now:%A}" if now.weekday() >= 5 else (f"an exchange holiday ({hol})" if hol else None)
    if closed and not force:
        stop = f"Today is {closed}: NSE is closed, so there is nothing new to collect. Nothing was run (add --force to run anyway)."
    elif closed:
        notes.append(("warn", f"Today is {closed}: NSE is closed. Running anyway (--force)."))
    elif (now.hour, now.minute) < MARKET_DONE:
        notes.append(("warn", f"It is {now:%H:%M}: before {MARKET_DONE[0]}:{MARKET_DONE[1]:02d} the day's end-of-day data may be incomplete or not published yet. Candles usually appear later in the evening; "
                              "if they are missing afterwards, run history and snapshot again."))
    if port_in_use(workspace_port):
        notes.append(("warn", f"Something is listening on port {workspace_port}: the workspace may be open. Close its window first, or Windows may refuse to replace files it has open."))
    if any(s.breeze for s in steps):
        notes.append(("info", "The collect and history steps use your Breeze session: have today's session key ready."))
    return {"notes": notes, "stop": stop, "missing": [s.name for s in missing]}


# ================================================================ running
@dataclass
class StepResult:
    name: str
    status: str                          # ok | failed | skipped | timeout | interrupted
    seconds: float = 0.0
    returncode: int | None = None
    note: str = ""


class Sinks:
    """Everything printed goes to the screen and into the log file, with undecodable or unprintable characters replaced rather than crashing."""

    def __init__(self, log_path: Path | None, out=None):
        self.out = out or (lambda s: (sys.stdout.write(s), sys.stdout.flush()))
        self.log = None
        if log_path is not None:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            self.log = open(log_path, "a", encoding="utf-8", errors="replace")
        self._lock = threading.Lock()
        self.at_line_start = True

    def ensure_newline(self):
        """Start a new line if the last thing written did not end one (a script that ends without a newline, or a prompt that is still waiting)."""
        if not self.at_line_start:
            self.write("\n")

    def write(self, text: str):
        if text:
            self.at_line_start = text.endswith("\n")
        with self._lock:
            try:
                self.out(text)
            except UnicodeError:
                self.out(text.encode("ascii", "replace").decode("ascii"))
            except Exception:                                       # noqa: BLE001 - the screen failing must not stop the routine
                pass
            if self.log:
                try:
                    self.log.write(text)
                    self.log.flush()
                except Exception:                                   # noqa: BLE001
                    pass

    def line(self, text: str = ""):
        self.write(text + "\n")

    def close(self):
        if self.log:
            self.log.close()


class Newlines:
    """Turns the line endings a script produces into plain '\\n'. On Windows print() ends every line with '\\r\\n'; if that went on to a file or a console that adds its own '\\r', the log would hold '\\r\\r\\n'
    (Notepad shows extra blank lines). A lone '\\r' (a progress bar redrawing its line) is kept. A '\\r' at the very end of a piece of output is held back until the next piece, in case a '\\n' follows."""

    def __init__(self):
        self.held = ""

    def feed(self, text: str) -> str:
        text = self.held + text
        self.held = ""
        if text.endswith("\r"):
            self.held, text = "\r", text[:-1]
        return text.replace("\r\n", "\n")

    def flush(self) -> str:
        out, self.held = self.held, ""
        return out


def _pump(fd: int, sinks: Sinks):
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    nl = Newlines()
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        text = nl.feed(dec.decode(chunk))
        if text:
            sinks.write(text)
    tail = nl.feed(dec.decode(b"", final=True)) + nl.flush()
    if tail:
        sinks.write(tail)


def run_one(step: Step, root: Path, sinks: Sinks, timeout_seconds: float, env: dict | None = None) -> StepResult:
    """Start one script, show its output as it appears (a prompt that waits for you is shown at once), and give back how it ended. The script keeps your keyboard, so a prompt still works."""
    t0 = time.time()
    child_env = {**os.environ, **(env or {}), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    try:
        proc = subprocess.Popen(command_for(step, root), cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_env)
    except OSError as e:
        return StepResult(step.name, "failed", 0.0, None, f"could not be started ({type(e).__name__}: {str(e)[:80]})")
    reader = threading.Thread(target=_pump, args=(proc.stdout.fileno(), sinks), daemon=True)
    reader.start()
    try:
        try:
            rc = proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _stop(proc)
            reader.join(5)
            return StepResult(step.name, "timeout", time.time() - t0, None, f"stopped after {timeout_seconds / 60:.0f} minute(s)")
        reader.join(10)
    except KeyboardInterrupt:
        _stop(proc)
        reader.join(5)
        return StepResult(step.name, "interrupted", time.time() - t0, None, "stopped with Ctrl+C")
    secs = time.time() - t0
    if rc == 0:
        return StepResult(step.name, "ok", secs, 0, "")
    return StepResult(step.name, "failed", secs, rc, f"exit code {rc}")


def _stop(proc):
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except Exception:                                               # noqa: BLE001
        try:
            proc.kill()
        except Exception:                                           # noqa: BLE001
            pass


def run_steps(steps: list, root: Path, sinks: Sinks, timeout_seconds: float, stop_on_error: bool = False, env: dict | None = None) -> list:
    results, failed = [], set()
    for i, step in enumerate(steps, 1):
        blocked = [n for n in step.needs if n in failed]
        stopped = stop_on_error and failed
        if blocked or stopped:
            why = (f"not run: '{blocked[0]}' failed and this step needs it" if blocked else "not run: --stop-on-error and an earlier step failed")
            sinks.line(f"\n[{i}/{len(steps)}] {step.name}: {why}")
            results.append(StepResult(step.name, "skipped", 0.0, None, why))
            continue
        sinks.line(f"\n[{i}/{len(steps)}] {step.name}: {command_text(step)}   ({step.what})")
        sinks.line("-" * 78)
        r = run_one(step, root, sinks, timeout_seconds, env)
        results.append(r)
        sinks.ensure_newline()
        sinks.line("-" * 78)
        sinks.line(f"[{i}/{len(steps)}] {step.name}: {r.status.upper()}" + (f" ({r.note})" if r.note else "") + f" in {fmt_seconds(r.seconds)}")
        if r.status != "ok":
            failed.add(step.name)
        if r.status == "interrupted":
            for later in steps[i:]:
                results.append(StepResult(later.name, "skipped", 0.0, None, "not run: interrupted"))
            break
    return results


def fmt_seconds(s: float) -> str:
    s = int(round(s))
    return f"{s // 3600}h {s % 3600 // 60:02d}m {s % 60:02d}s" if s >= 3600 else (f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s")


def prune_logs(folder: Path, keep: int = KEEP_LOGS) -> int:
    logs = sorted(Path(folder).glob("evening_*.log")) if Path(folder).is_dir() else []
    gone = 0
    for p in logs[:-keep] if keep > 0 else logs:
        try:
            p.unlink()
            gone += 1
        except OSError:
            pass
    return gone


# ================================================================ the check
@dataclass
class Finding:
    level: str                           # ok | warn | info
    title: str
    detail: str = ""
    fix: str = ""


def _read_json(path: Path):
    """The JSON object in a file, or None when it is missing, unreadable, empty or not an object (a list, a number): a damaged file must never crash the check."""
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def _backup_facts(folder: Path):
    best = None
    for p in Path(folder).glob("workspace_backup_*.zip") if Path(folder).is_dir() else []:
        m = re.match(r"^workspace_backup_(\d{8})_(\d{6})\.zip$", p.name)
        if m:
            when = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
            if best is None or when > best[0]:
                best = (when, p)
    if best is None:
        return None
    latest_day = None
    try:
        with zipfile.ZipFile(best[1]) as z:
            latest_day = parse_day(json.loads(z.read("manifest.json").decode("utf-8")).get("latest_signal_day"))
    except Exception:                                               # noqa: BLE001
        pass
    return {"when": best[0], "name": best[1].name, "latest_signal_day": latest_day}


def check_state(data: Path, now: datetime, cutoff: tuple = CHECK_AFTER, holidays=None) -> list:
    """What the files say about the state of the routine. Reads files only. Step 42: exchange holidays are read from config/nse_holidays.txt in the project folder (the data folder's parent)
    unless given, so a holiday is not 'expected' and is not listed as a day with no signal file."""
    data = Path(data)
    out = []
    holidays = load_holidays(data.parent) if holidays is None else holidays
    expected = expected_session(now, cutoff, holidays)
    snap = _read_json(data / "snapshot" / "meta.json")
    dates = (snap or {}).get("dates")
    dates = dates if isinstance(dates, dict) else {}
    prices, futures, options = parse_day(dates.get("prices")), parse_day(dates.get("futures")), parse_day(dates.get("options"))
    # candles
    if not snap:
        out.append(Finding("warn", "Workspace data", "No snapshot was found.", "python scripts/build_snapshot.py"))
    elif prices is None:
        out.append(Finding("warn", "Candles", "The snapshot does not say which day its prices are for."))
    elif prices >= expected:
        out.append(Finding("ok", "Candles", f"Newest candles are for {prices:%a %d %b %Y}, the latest trading day expected."))
    else:
        out.append(Finding("warn", "Candles", f"Newest candles are for {prices:%a %d %b %Y} but {expected:%a %d %b %Y} is expected. If that day was an exchange holiday this is fine; otherwise Breeze may not have published it yet.",
                           "python scripts/download_history.py   then   python scripts/build_snapshot.py"))
    # futures and options
    if snap:
        out.append(Finding("info", "Futures", f"Futures data to {futures:%a %d %b %Y}." if futures else "Futures date not recorded."))
        if options is None:
            out.append(Finding("warn", "Option chains", "The snapshot has no option-chain date.", "python scripts/collect_fno.py all --chain-scope all --max-calls 2500"))
        elif options >= expected:
            out.append(Finding("ok", "Option chains", f"Newest option chain is for {options:%a %d %b %Y}."))
        else:
            out.append(Finding("warn", "Option chains", f"Newest option chain is for {options:%a %d %b %Y}; {expected:%a %d %b %Y} is expected. A chain that is not collected on the day can not be collected later.",
                               "python scripts/collect_fno.py all --chain-scope all --max-calls 2500   (the same evening, with a fresh session)"))
    # F&O files
    fno = _read_json(data / "fno" / "meta.json")
    if fno is None:
        out.append(Finding("warn", "F&O files", "The F&O Move page's files were not found.", "python scripts/build_snapshot.py"))
    else:
        sd = fno.get("strike_days")
        fd = parse_day(sd[-1]) if isinstance(sd, list) and sd else None
        if fd is None or (options and fd < options):
            out.append(Finding("warn", "F&O files", f"They end at {fd:%d %b %Y}, behind the snapshot's chain." if fd else "They do not say which day they end at.", "python scripts/build_snapshot.py"))
        else:
            out.append(Finding("ok", "F&O files", f"They reach {fd:%a %d %b %Y}."))
    # signal log
    files = sorted((data / "signals").glob("signals_*.parquet")) if (data / "signals").is_dir() else []
    days = sorted({d for d in (parse_day(p.stem.replace("signals_", "")) for p in files) if d})
    newest_log = days[-1] if days else None
    if not days:
        out.append(Finding("warn", "Signal log", "Nothing is logged yet.", "python scripts/build_snapshot.py"))
    else:
        if prices and newest_log < prices:
            out.append(Finding("warn", "Signal log", f"The newest logged day is {newest_log:%a %d %b %Y} but the candles are for {prices:%a %d %b %Y}: today's signals were not logged (look for 'The signal log was not updated' in the snapshot output).",
                               "python scripts/build_snapshot.py"))
        else:
            out.append(Finding("ok", "Signal log", f"{len(days)} day(s) logged, the newest {newest_log:%a %d %b %Y}."))
        gaps = weekday_gaps(days[0], max(days[-1], prices or days[-1]), set(days), holidays)
        if gaps:
            shown = ", ".join(f"{g:%d %b}" for g in gaps[:10]) + (f" and {len(gaps) - 10} more" if len(gaps) > 10 else "")
            out.append(Finding("info", "Days with no signal file", f"{len(gaps)} weekday(s) between {days[0]:%d %b} and the newest candle: {shown}. Exchange holidays in config/nse_holidays.txt are already left out. "
                                                                  "A day that was missed can not be logged afterwards (a signal is only trustworthy if it was written the evening it was shown)."))
    # outcomes
    oc = _read_json(data / "outcomes" / "meta.json")
    oasof = parse_day((oc or {}).get("asof"))
    if oc is None:
        out.append(Finding("info", "Live outcomes", "Not built yet (they need at least one finished trade to show anything).", "python scripts/build_snapshot.py"))
    elif prices and (oasof is None or oasof < prices):
        out.append(Finding("warn", "Live outcomes", f"They were worked out on candles to {oasof:%d %b %Y}" + f", behind the snapshot's {prices:%d %b %Y}." if oasof else " (the date is not recorded).", "python scripts/build_snapshot.py"))
    else:
        out.append(Finding("ok", "Live outcomes", f"Worked out on candles to {oasof:%a %d %b %Y}."))
    # backup
    bk = _backup_facts(data / "backups" / "workspace")
    if bk is None:
        out.append(Finding("warn", "Backup", "No backup was found.", "python scripts/backup_workspace.py --hf"))
    else:
        age = (now - bk["when"]).total_seconds() / 3600
        age_txt = f"{age:.0f} hour(s)" if age < 48 else f"{age / 24:.0f} day(s)"
        if newest_log and (bk["latest_signal_day"] is None or bk["latest_signal_day"] < newest_log):
            have = f"{bk['latest_signal_day']:%a %d %b %Y}" if bk["latest_signal_day"] else "none"
            out.append(Finding("warn", "Backup", f"The newest backup ({age_txt} old) holds signals only to {have}, but the log goes to {newest_log:%a %d %b %Y}.", "python scripts/backup_workspace.py --hf"))
        elif age > BACKUP_MAX_AGE_DAYS * 24:
            out.append(Finding("warn", "Backup", f"The newest backup is {age_txt} old: no backup for more than {BACKUP_MAX_AGE_DAYS} days (watchlists and config are not backed up between).", "python scripts/backup_workspace.py --hf"))
        else:
            out.append(Finding("ok", "Backup", f"The newest backup is {age_txt} old and holds the signal log to {bk['latest_signal_day']:%a %d %b %Y}." if bk["latest_signal_day"] else f"The newest backup is {age_txt} old."))
    return out


def render_findings(findings: list, sinks: Sinks):
    for f in findings:
        tag = {"ok": "OK  ", "warn": "WARN", "info": "info"}[f.level]
        sinks.line(f"  {tag}  {f.title}: {f.detail}")
        if f.fix and f.level == "warn":
            sinks.line(f"        fix: {f.fix}")


# ================================================================ the command line
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run the evening routine and check it. See the top of this file.")
    ap.add_argument("command", nargs="?", default="run", choices=["run", "check", "plan"])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None)
    ap.add_argument("--only", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--no-breeze", action="store_true")
    ap.add_argument("--no-hf", action="store_true")
    ap.add_argument("--calls", type=int, default=DEFAULT_CALLS)
    ap.add_argument("--timeout-minutes", type=float, default=DEFAULT_TIMEOUT_MINUTES)
    ap.add_argument("--stop-on-error", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--workspace-port", type=int, default=WORKSPACE_PORT)
    ap.add_argument("--after", default="%02d:%02d" % CHECK_AFTER, help="for 'check': the time from which a weekday's data is expected (default 18:00)")
    ap.add_argument("--now", default=None, help="for testing: the date and time to use, as 'YYYY-MM-DD HH:MM'")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:                                           # noqa: BLE001
            pass
    try:
        signal.signal(signal.SIGINT, signal.default_int_handler)    # Ctrl+C must always stop the routine, even when this was started from something that left it switched off
    except (ValueError, OSError):
        pass
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    try:
        now = datetime.strptime(args.now, "%Y-%m-%d %H:%M") if args.now else datetime.now()
    except ValueError:
        print("STOP: --now must look like 2026-12-10 19:30")
        return 1
    try:
        after = tuple(int(x) for x in args.after.split(":"))
        assert len(after) == 2 and 0 <= after[0] <= 23 and 0 <= after[1] <= 59
    except (ValueError, AssertionError):
        print("STOP: --after must look like 18:00")
        return 1
    if args.calls < 1 or args.timeout_minutes <= 0:
        print("STOP: --calls must be at least 1 and --timeout-minutes above 0.")
        return 1
    if args.command == "check":
        sinks = Sinks(None)
        sinks.line(f"Checking the files in {data} at {now:%a %d %b %Y %H:%M}:\n")
        findings = check_state(data, now, after)
        render_findings(findings, sinks)
        warns = sum(f.level == "warn" for f in findings)
        sinks.line("\n" + ("Everything is up to date." if not warns else f"{warns} thing(s) to look at (marked WARN)."))
        return 2 if warns else 0
    try:
        steps = select_steps(build_steps(args.calls, not args.no_hf), split_names(args.only) or None, split_names(args.skip) or None, args.no_breeze)
    except ValueError as e:
        print(f"STOP: {e}")
        return 1
    if not steps:
        print("STOP: no steps are left to run (check --only, --skip and --no-breeze).")
        return 1
    pre = preflight(root, data, steps, now, args.workspace_port, args.force)
    log_dir = data / "evening_logs"
    log_path = log_dir / f"evening_{now:%Y%m%d_%H%M%S}.log" if args.command == "run" and not pre["stop"] else None
    sinks = Sinks(log_path)
    try:
        sinks.line(f"Evening routine, {now:%a %d %b %Y %H:%M}")
        for lvl, text in pre["notes"]:
            sinks.line(f"  {lvl.upper() if lvl != 'info' else 'note'}: {text}")
        if pre["stop"]:
            sinks.line("\n" + pre["stop"])
            return 0
        if args.command == "plan":
            sinks.line("\nWould run, in this order:")
            for i, s in enumerate(steps, 1):
                sinks.line(f"  {i}. {s.name:9s} {command_text(s)}" + ("   [needs Breeze]" if s.breeze else "") + (f"   [needs: {', '.join(s.needs)}]" if s.needs else ""))
            sinks.line("\nNothing was run.")
            return 1 if any(l == "fail" for l, _ in pre["notes"]) else 0
        if pre["missing"]:
            sinks.line("\nSTOP: a script is missing (see above). Nothing was run.")
            return 1
        started = time.time()
        results = run_steps(steps, root, sinks, args.timeout_minutes * 60, args.stop_on_error)
        sinks.line("\n" + "=" * 78 + "\nSUMMARY\n" + "=" * 78)
        for r in results:
            sinks.line(f"  {r.status.upper():11s} {r.name:9s} {fmt_seconds(r.seconds):>12s}  {r.note}")
        failed = [r for r in results if r.status in ("failed", "timeout", "interrupted")]
        interrupted = any(r.status == "interrupted" for r in results)
        warns = 0
        if not interrupted:
            sinks.line("\nCHECK\n")
            findings = check_state(data, datetime.now() if not args.now else now + timedelta(seconds=time.time() - started), MARKET_DONE)
            render_findings(findings, sinks)
            warns = sum(f.level == "warn" for f in findings)
        sinks.line("\n" + ("Stopped with Ctrl+C." if interrupted else (f"{len(failed)} step(s) failed: " + ", ".join(r.name for r in failed) + ". Read the output above, fix it, and run those steps again with --only." if failed else
                                                                         ("Every step worked and everything is up to date." if not warns else f"Every step worked, but {warns} thing(s) are out of date (marked WARN)."))))
        if log_path:
            sinks.line(f"Log: {log_path}")
        prune_logs(log_dir)
        return 130 if interrupted else (1 if failed else (2 if warns else 0))
    finally:
        sinks.close()


if __name__ == "__main__":
    raise SystemExit(main())
