"""Step 46b: the weekend run (Saturday and Sunday, or an exchange holiday). Started by Weekend.bat in the project folder.
46b: every line of the download is shown AS IT HAPPENS (before, Python held the output back until the end), and Ctrl+C stops cleanly.

What it does, in order (each step's output is shown and saved in data/routine_logs/):
  1. checks it is a weekend or a listed exchange holiday (config/nse_holidays.txt), and that the workspace is closed;
  2. shows the plan:              download_history.py --scope all --dry-run          (no login, no calls)
  3. downloads candles:           download_history.py --scope all --max-calls 4500   (every NSE stock: first the missing history, later just the week)
  4. rebuilds the snapshot:       build_snapshot.py                                    (no Breeze calls)
  5. shows what is left, and builds config/daily_symbols.txt with build_daily_list.py when the full history is (nearly) complete,
     or when the list is older than 28 days.
Progress is saved after every stock, so stopping (Ctrl+C) or a closed laptop loses nothing: run it again.

  python scripts/weekend.py                 normal run
  python scripts/weekend.py --force         run on a trading day too (NOT advised: it uses that day's call budget)
  python scripts/weekend.py --calls 3000    a smaller call limit
"""
from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAILY_LIST = ROOT / "config" / "daily_symbols.txt"
PORT = 8502
NEARLY_DONE = 0.02          # 'to fetch' at or below 2% of the instruments = the full history is in
LIST_MAX_AGE_DAYS = 28


def holiday_name(day):
    try:
        sys.path.insert(0, str(ROOT))
        from core import market_calendar as MC                      # noqa: PLC0415
        return MC.load(ROOT).get(day)
    except Exception:                                                # noqa: BLE001
        return None


def port_in_use(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


class Log:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(path, "a", encoding="utf-8")
        self.path = path

    def line(self, s: str = ""):
        print(s, flush=True)
        self.f.write(s + "\n")
        self.f.flush()


def run(log: Log, title: str, args: list) -> tuple:
    """Run one script, showing and logging each line of its output as it is printed. (exit code, full output)."""
    log.line(f"\n=== {title}\n    python {' '.join(args)}")
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")    # 46b: a piped Python otherwise holds its output back
    p = subprocess.Popen([sys.executable, "-u", *args], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", env=env, bufsize=1)
    out = []
    try:
        for raw in p.stdout:
            s = raw.rstrip("\n")
            out.append(s)
            log.line("    " + s)
        code = p.wait()
    except KeyboardInterrupt:
        try:
            p.wait(timeout=30)                                        # the script also got Ctrl+C: let it finish saving
        except Exception:                                            # noqa: BLE001
            p.kill()
        raise
    log.line(f"    -> exit code {code}")
    return code, "\n".join(out)


def plan_numbers(text: str) -> tuple:
    """(instruments, to fetch) from download_history's plan lines, or (None, None)."""
    a = re.search(r"Instruments:\s*([\d,]+)", text)
    b = re.search(r"to fetch:\s*([\d,]+)", text)
    num = lambda m: int(m.group(1).replace(",", "")) if m else None
    return num(a), num(b)


def main(argv=None, now: datetime | None = None, runner=run) -> int:
    ap = argparse.ArgumentParser(description="The weekend run. See the top of this file.")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--calls", type=int, default=4500)
    args = ap.parse_args(argv)
    now = now or datetime.now()
    log = Log(ROOT / "data" / "routine_logs" / f"weekend_{now:%Y%m%d_%H%M%S}.log")
    log.line(f"Weekend run, {now:%a %d %b %Y %H:%M}")
    hol = holiday_name(now.date()) if now.weekday() < 5 else None
    if now.weekday() < 5 and not hol and not args.force:
        log.line(f"\nToday is {now:%A}, a trading day: the day's call budget is needed for the morning routine, the intraday poll and the evening chains.\n"
                 "Nothing was run. Run this on Saturday or Sunday (or an exchange holiday). Add --force only if you are sure.")
        return 1
    if hol:
        log.line(f"Today is an exchange holiday ({hol}).")
    if port_in_use(PORT):
        log.line(f"\nSTOP: the workspace looks open (something is listening on port {PORT}). Close its window and run this again: the database allows one program at a time.")
        return 1
    if not 100 <= args.calls <= 5000:
        log.line("STOP: --calls must be between 100 and 5000.")
        return 1

    code, text = runner(log, "1/4 The plan (no login, no calls)", ["scripts/download_history.py", "--scope", "all", "--dry-run"])
    if code != 0:
        log.line("\nSTOP: the plan could not be made (see above). Nothing was downloaded.")
        return 1
    total, left = plan_numbers(text)
    if left == 0:
        log.line("\nEvery stock is already up to date: nothing to download.")
    else:
        log.line("\n    (Logging in, then a progress line every 10 stocks. A full run of 4,500 calls takes a long time: Breeze allows 100 calls a minute.)")
        code, _ = runner(log, f"2/4 Candles for every NSE stock (at most {args.calls:,} calls)", ["scripts/download_history.py", "--scope", "all", "--max-calls", str(args.calls)])
        if code != 0:
            log.line("\nThe download stopped early (see the STOPPED line above: usually the session key or the daily budget). Everything fetched so far is saved.")

    code_s, _ = runner(log, "3/4 Rebuild the workspace snapshot (no Breeze calls)", ["scripts/build_snapshot.py"])

    _, text = runner(log, "4/4 What is left", ["scripts/download_history.py", "--scope", "all", "--dry-run"])
    total, left = plan_numbers(text)
    done = total is not None and left is not None and left <= NEARLY_DONE * total
    age = (now.timestamp() - DAILY_LIST.stat().st_mtime) / 86400 if DAILY_LIST.exists() else None
    if done and (age is None or age > LIST_MAX_AGE_DAYS):
        why = "the full history is in" if age is None else f"the list is {age:.0f} days old"
        runner(log, f"Daily list ({why})", ["scripts/build_daily_list.py"])

    log.line("\n" + "=" * 70)
    if total is None or left is None:
        log.line("What is left could not be read from the plan (see above).")
    elif done:
        log.line(f"History complete: {total - left:,} of {total:,} stocks are up to date."
                 + (" The daily list is in config/daily_symbols.txt." if DAILY_LIST.exists() else " Run  python scripts/build_daily_list.py  next."))
    else:
        log.line(f"Still to fetch: {left:,} of {total:,} stocks. Run Weekend.bat again tomorrow or next weekend (progress is saved).")
    if code_s != 0:
        log.line("The snapshot was not rebuilt (see step 3). Run  python scripts/build_snapshot.py  once the cause is fixed.")
    log.line(f"Log: {log.path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nStopped with Ctrl+C. Everything downloaded so far is saved: run Weekend.bat again to continue.", flush=True)
        raise SystemExit(130)
