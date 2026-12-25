"""Check the day in one screen: what is done, what is due, whether the data is current, whether the intraday collection had gaps, and what to run next. Makes no Breeze call, needs no session key, writes
nothing, changes nothing. It only RUNS your three existing read-only checks and summarises what they say:

  python scripts/schedule.py now        what each job's status is (DONE, DUE NOW, LATER, RUNNING, MISSED, PARTIAL ...) and the NEXT command
  python scripts/evening.py check       is the stored data current (OK / WARN lines)
  python scripts/intraday.py status     the intraday polls, failures and any GAPS

Run it by double-clicking Status.bat, or:  python scripts/check_day.py
Close the workspace first: the checks read the database, which allows one program at a time (it says so if it is busy).
Options: --timeout SECONDS (per check, default 120) | --root FOLDER.
Step 42: exchange holidays (config/nse_holidays.txt) are known: a WARN that only expects data for a holiday is shown but not counted.
Exit code: 0 everything looks fine | 1 something needs attention (it says what).
"""
from __future__ import annotations

import argparse
import os
from datetime import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = (("What is done and what is due", "schedule.py", ["now"]), ("Is the stored data current", "evening.py", ["check"]), ("Intraday collection", "intraday.py", ["status"]))
STATUS_WORDS = ("DONE", "DUE NOW", "LATER", "RUNNING", "MISSED", "PARTIAL", "SKIPPED", "NOT SET UP")
ATTENTION_STATUS = ("MISSED", "PARTIAL")
BUSY_WORDS = ("another program has the database open", "database is locked", "could not set lock", "conflicting lock", "being used by another process")
MAX_LINES = 14


def ascii_safe(text: str) -> str:
    """Plain ASCII only: a Windows console that is redirected, or set to an old code page, can not print arrows and accents."""
    return str(text).encode("ascii", "replace").decode("ascii")


def run_check(script: str, args: list, root: Path, timeout: int) -> dict:
    """{'found', 'code', 'lines', 'busy', 'timeout', 'error'}: one existing check run as its own program. Never raises."""
    path = root / "scripts" / script
    if not path.exists():
        return {"found": False, "code": None, "lines": [], "busy": False, "timeout": False, "error": ""}
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    try:
        r = subprocess.run([sys.executable, str(path), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=str(root), env=env)
    except subprocess.TimeoutExpired:
        return {"found": True, "code": None, "lines": [], "busy": False, "timeout": True, "error": ""}
    except OSError as e:
        return {"found": True, "code": None, "lines": [], "busy": False, "timeout": False, "error": type(e).__name__}
    lines = [ascii_safe(l.rstrip()) for l in (r.stdout or "").splitlines() if l.strip()]
    err = [ascii_safe(l.rstrip()) for l in (r.stderr or "").splitlines() if l.strip()]
    blob = " ".join(lines + err).lower()
    return {"found": True, "code": r.returncode, "lines": lines, "busy": any(w in blob for w in BUSY_WORDS), "timeout": False, "error": (err[-1][:160] if (r.returncode not in (0, 2) and err) else "")}


def status_of(line: str):
    """The status word at the start of a schedule line ('DONE', 'MISSED', ...), or None."""
    s = line.strip().upper()
    for w in sorted(STATUS_WORDS, key=len, reverse=True):
        if s.startswith(w + " ") or s == w:
            return w
    return None


EXPECTED_RE = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\d{1,2}) ([A-Z][a-z]{2}) (\d{4}) is expected")


def closed_expected_day(line: str, holidays) -> str | None:
    """Step 42: the closed day a WARN line wrongly expects data for ('Fri 25 Dec 2026'), or None. The data check (scripts/evening.py check) only knows weekends, so on an exchange
    holiday it expects that day's candle and chain; such a WARN is not a problem and is not counted."""
    m = EXPECTED_RE.search(line)
    if not m or not holidays:
        return None
    try:
        d = datetime.strptime(" ".join(m.group(2, 3, 4)), "%d %b %Y").date()
    except ValueError:
        return None
    return m.group(0)[:-len(" is expected")] if d in holidays else None


def load_holidays(root) -> dict:
    """{date: name} from config/nse_holidays.txt (Step 42); empty when the calendar module or the file is missing."""
    try:
        sys.path.insert(0, str(root))
        from core import market_calendar as MC                        # noqa: PLC0415
    except Exception:                                                  # noqa: BLE001
        return {}
    return MC.load(root)


def analyse(results: dict, holidays=None) -> tuple:
    """(attention: list of sentences, next_command: str or ''). A check that could not run is itself something to look at. WARN lines that only expect data for an exchange
    holiday (Step 42) are left out."""
    att, nxt = [], ""
    for title, key in (("What is done and what is due", "schedule"), ("Is the stored data current", "evening"), ("Intraday collection", "intraday")):
        r = results[key]
        if not r["found"]:
            att.append(f"{title}: the script scripts/{dict(schedule='schedule.py', evening='evening.py', intraday='intraday.py')[key]} was not found.")
        elif r["timeout"]:
            att.append(f"{title}: it did not finish in time.")
        elif r["busy"]:
            att.append(f"{title}: the database is busy. Close the workspace and any running job, then run this again.")
        elif r["error"]:
            att.append(f"{title}: it stopped with an error ({r['error']}).")
    s = results["schedule"]
    if s["found"] and not s["busy"] and not s["timeout"]:
        for l in s["lines"]:
            st = status_of(l)
            if st in ATTENTION_STATUS:
                att.append(l.strip()[:150])
            if l.strip().upper().startswith("NEXT:"):
                nxt = l.strip()[5:].strip()
        if s["code"] == 2 and not any(status_of(l) in ATTENTION_STATUS for l in s["lines"]):
            att.append("The schedule check says something needs attention (exit code 2); read its lines above.")
    e = results["evening"]
    if e["found"] and not e["busy"] and not e["timeout"]:
        att += [l.strip()[:150] for l in e["lines"] if l.strip().upper().startswith("WARN") and not closed_expected_day(l, holidays)]
    i = results["intraday"]
    if i["found"] and not i["busy"] and not i["timeout"]:
        att += [l.strip()[:150] for l in i["lines"] if l.strip().lower().startswith("gap:") or " gap:" in l.lower()]
    return att, nxt


def show(title: str, r: dict, out) -> None:
    out(f"\n== {title}")
    if not r["found"]:
        out("   (not available: script not found)")
    elif r["timeout"]:
        out("   (did not finish in time)")
    elif r["busy"]:
        out("   (the database is busy: close the workspace or the running job and try again)")
    elif r["error"] and not r["lines"]:
        out(f"   (error: {r['error']})")
    else:
        for l in r["lines"][:MAX_LINES]:
            out("   " + l)
        if len(r["lines"]) > MAX_LINES:
            out(f"   ... {len(r['lines']) - MAX_LINES} more line(s): run the command yourself to see them")


def main(argv=None, out=print) -> int:
    ap = argparse.ArgumentParser(description="Check the day in one screen. See the top of this file.")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root)
    results = {}
    for (title, script, a), key in zip(CHECKS, ("schedule", "evening", "intraday")):
        results[key] = run_check(script, a, root, max(5, args.timeout))
    holidays = load_holidays(root)
    today = datetime.now().date()
    out("Breeze day check (read-only: no Breeze call, nothing changed)")
    if today.weekday() < 5 and today in holidays:
        out(f"Today, {today:%a %d %b %Y}, is an exchange holiday ({holidays[today]}): no intraday poll and no evening routine today.")
    for (title, _, _), key in zip(CHECKS, ("schedule", "evening", "intraday")):
        show(title, results[key], out)
        if key == "evening":
            named = sorted({x for x in (closed_expected_day(l, holidays) for l in results[key]["lines"] if l.strip().upper().startswith("WARN")) if x})
            for x in named:
                out(f"   (exchange holiday: {x} has no session, so the WARN lines expecting it are not counted below)")
    att, nxt = analyse(results, holidays)
    out("\n" + "=" * 60)
    if not att:
        out("EVERYTHING LOOKS FINE: nothing is missed, the data is current, and no gaps are reported.")
        if nxt:
            out(f"Next: {nxt}")
        return 0
    out(f"NEEDS ATTENTION ({len(att)}):")
    for a in att:
        out("  - " + a)
    if nxt:
        out(f"\nRun this next: {nxt}")
    out("If you are not sure what to do, paste this screen into the chat.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
