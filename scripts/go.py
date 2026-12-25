"""Step 36: ONE COMMAND for the whole day.   Double-click Breeze.bat   (or:  python scripts/go.py)

What it does: works out what is due right now, shows the plan, asks for today's Breeze session key ONCE (it can open the login page for you, and accepts the bare key or the whole address after login),
saves it safely into .streamlit/secrets.toml, and then runs the day's jobs in order, waiting for each one's time:

   Tuesday to Friday   morning routine (from 08:35; waits and retries if Breeze has not published the data yet)
   every trading day   intraday poller (09:00 to 15:30) -> VWAP of the index futures (after 15:40) -> evening routine (after 16:30) -> backup and upload
   weekend             the morning routine only

Start it any time before 09:10 for the full day; later, it runs what is left. A session key lasts until midnight, so you are asked once. If a job reports an expired key it asks for a new one and carries on.
A failed job does not stop the others: the summary at the end lists what worked and what did not (and the exit code is 1). Ctrl+C stops cleanly.

  python scripts/go.py                 a short menu (press Enter for the recommended plan)
  python scripts/go.py day             the whole day, from now          python scripts/go.py evening     evening jobs only
  python scripts/go.py morning         the morning routine              python scripts/go.py poller      the poller only
  python scripts/go.py workspace       open the workspace               python scripts/go.py key         only enter today's session key
Options: --plan (show the plan, run nothing) | --yes (do not ask to confirm) | --with-workspace (day: also open the workspace first) | --morning / --no-morning (day: force it in or out) | --root FOLDER.
If a routine says the database is busy, close the workspace window: the workspace and the jobs share the database.
Step 42: exchange holidays listed in config/nse_holidays.txt are closed days like a weekend: the day, poller and evening plans are refused with the holiday's name.
Nothing here places an order, and no secret is ever printed.
"""
from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import launcher as LN
from core import market_calendar as MC

MENU = [("day", "Full trading day"), ("evening", "Evening jobs (VWAP, evening routine, backup)"), ("morning", "Morning routine"), ("poller", "Intraday poller only"),
        ("workspace", "Open the workspace"), ("key", "Enter today's session key only"),
        ("check", "Check the day (what is done, what is missed, what to run)")]


def safe_print(text: str = ""):
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"), flush=True)


def real_run(step, ctx):
    """Run a step in this console, showing its output as it comes and keeping the last 200 lines for the launcher to read."""
    argv = [ctx.python, "-u", str(ctx.root / step.argv[0]), *step.argv[1:]]
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(argv, cwd=str(ctx.root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
    tail = deque(maxlen=200)
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            ctx.say(line)
            tail.append(line)
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise
    return proc.returncode, list(tail)


def real_spawn(step, ctx):
    """Start a step in its own window and do not wait for it."""
    argv = [ctx.python, str(ctx.root / step.argv[0]), *step.argv[1:]]
    if os.name == "nt":
        subprocess.Popen(argv, cwd=str(ctx.root), creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        subprocess.Popen(argv, cwd=str(ctx.root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def real_ask_yes(prompt: str, default: bool) -> bool:
    try:
        a = input(f"{prompt} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    except EOFError:
        return default
    return default if not a else a.startswith("y")


def make_context(root: Path, interactive: bool) -> LN.Context:
    import time
    log_path = root / LN.LOG_REL

    def log(text):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} | {text}\n")
    return LN.Context(root=root, python=sys.executable, now=datetime.now, sleep=time.sleep, say=safe_print, run=real_run, spawn=real_spawn, open_browser=webbrowser.open,
                      ask_secret=getpass.getpass, ask_yes=real_ask_yes, interactive=interactive, log=log)


def menu(ctx, rec: str, reason: str) -> str:
    ctx.say(f"\nBreeze Workspace - {ctx.now():%a %d %b %Y %H:%M}\n")
    ctx.say(f"Recommended: {dict(MENU)[rec]}\n  {reason}\n")
    for i, (_, label) in enumerate(MENU, 1):
        ctx.say(f"  [{i}] {label}" + ("   <- recommended" if MENU[i - 1][0] == rec else ""))
    ctx.say("  [0] Quit")
    default = [k for k, _ in MENU].index(rec) + 1
    while True:
        try:
            a = input(f"Choose [{default}]: ").strip()
        except EOFError:
            return "quit"
        if not a:
            return rec
        if a == "0":
            return "quit"
        if a.isdigit() and 1 <= int(a) <= len(MENU):
            return MENU[int(a) - 1][0]
        ctx.say("Type a number from the list.")


def run_check_day(root: Path, say=safe_print) -> int:
    """Menu entry 7 / `go.py check`: run scripts/check_day.py (read-only: it only runs your three existing checks and summarises them). Needs no session key and makes no Breeze call."""
    path = root / "scripts" / "check_day.py"
    if not path.exists():
        say("STOP: scripts/check_day.py was not found. Save it into the scripts folder.")
        return 1
    try:
        return subprocess.run([sys.executable, str(path), "--root", str(root)], cwd=str(root)).returncode
    except KeyboardInterrupt:
        say("\nStopped.")
        return 130


def main(argv=None, ctx=None) -> int:
    ap = argparse.ArgumentParser(description="One command for the whole day. See the top of this file.")
    ap.add_argument("plan", nargs="?", choices=list(LN.PLANS) + ["check"])
    ap.add_argument("--plan", dest="show_only", action="store_true", help="show the plan and run nothing")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--with-workspace", action="store_true")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--morning", dest="morning", action="store_true", default=None)
    g.add_argument("--no-morning", dest="morning", action="store_false")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root)
    ctx = ctx or make_context(root, interactive=sys.stdin.isatty())
    ctx.root = root
    now = ctx.now()
    plan = args.plan
    holidays, problems = MC.read_holidays(root)                      # Step 42: exchange holidays count as closed days
    for line in problems:
        if MC.holidays_path(root).exists():                          # a typo in the file is shown; a missing file only means 'weekends only', as before Step 42
            ctx.say(f"note: {line}")
    if plan is None:
        if not ctx.interactive:
            ctx.say("No plan was given and there is no console to ask on. Use:  python scripts/go.py day")
            return 1
        plan = menu(ctx, *LN.recommend(now, holidays))
        if plan == "quit":
            return 0
    try:
        if plan == "check":
            return run_check_day(root, ctx.say)
        if plan == "key":
            LN.preflight([], ctx, need_key_prep=True)
            LN.acquire_session_key(ctx, force=True)
            return 0
        steps = LN.build_plan(plan, now, with_workspace=args.with_workspace, morning=args.morning, holidays=holidays)
        ctx.say(f"\nPlan: {dict(MENU).get(plan, plan)}")
        for line in LN.describe(steps, now):
            ctx.say(line)
        if args.show_only:
            return 0
        if ctx.interactive and not args.yes and not ctx.ask_yes("Start?", True):
            return 0
        LN.preflight(steps, ctx)
        if any(s.needs_key for s in steps):
            LN.acquire_session_key(ctx)
    except LN.LauncherError as e:
        ctx.say(f"\nSTOP: {e}")
        return 1
    results = LN.execute(steps, ctx)
    ctx.say("\nSummary")
    for line in LN.summary(results):
        ctx.say(line)
    code = LN.exit_code(results)
    ctx.say("\n" + ("All done." if code == 0 else ("Stopped." if code == 130 else "Some jobs failed: see above. Nothing else was changed.")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
