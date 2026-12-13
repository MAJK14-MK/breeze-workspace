"""Offline test of scripts/check_day.py (the one-screen day check) against FAKE copies of the three checks it runs. No network, no Breeze, no database, no secrets."""
import os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
SRC = HERE / "check_day.py"
ROOT = Path(tempfile.mkdtemp(prefix="bzw_s39d_")); (ROOT / "scripts").mkdir()
shutil.copy(SRC, ROOT / "scripts" / "check_day.py")
passed = 0
def check(name, ok, why=""):
    global passed
    print(("PASS " if ok else "FAIL ") + name + (("  " + why) if not ok else "")); assert ok, name + why; passed += 1
def fake(script, body, code=0):
    (ROOT / "scripts" / script).write_text(f"import sys\n{body}\nsys.exit({code})\n", encoding="utf-8")
def run(*extra):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/check_day.py"), "--root", str(ROOT), *extra], capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    return r.returncode, r.stdout, r.stderr
GOOD_S = 'print("Now: Sun 13 Dec 2026 19:52")\nprint("DONE      Morning routine for Fri 11 Dec | Sat 12 Dec 08:35")\nprint("LATER     Intraday poll for Mon 14 Dec | Mon 14 Dec 09:00")\nprint("NEXT: at Mon 14 Dec 09:00: python scripts/intraday.py run")'
GOOD_E = 'print("Checking the files:")\nprint(" OK Candles: Newest candles are for Fri 11 Dec 2026.")\nprint(" info Futures: Futures data to Fri 11 Dec 2026.")\nprint("Everything is up to date.")'
GOOD_I = 'print("polls stored: 126, first 09:15, last 15:30")\nprint("chains stored 504, failed 0")'
fake("schedule.py", GOOD_S); fake("evening.py", GOOD_E); fake("intraday.py", GOOD_I)
c, o, e = run()
check("A GOOD DAY: exit 0, 'EVERYTHING LOOKS FINE', the NEXT command is repeated, all three sections shown", c == 0 and "EVERYTHING LOOKS FINE" in o and "Next: at Mon 14 Dec 09:00: python scripts/intraday.py run" in o and o.count("\n== ") == 3 and "NEEDS ATTENTION" not in o, o[-300:])
fake("schedule.py", 'print("MISSED    Evening routine for Fri 11 Dec - the chain is lost for good")\nprint("NEXT: python scripts/routine.py evening")', 2)
c, o, e = run()
check("A MISSED JOB IS FLAGGED WITH ITS LINE AND THE COMMAND TO RUN: exit 1, 'NEEDS ATTENTION (1)', the MISSED line, 'Run this next: python scripts/routine.py evening'", c == 1 and "NEEDS ATTENTION (1)" in o and "MISSED    Evening routine" in o and "Run this next: python scripts/routine.py evening" in o and "EVERYTHING LOOKS FINE" not in o, o[-350:])
fake("schedule.py", 'print("MISSED    Morning routine for Fri 11 Dec - the signals were not logged")\nprint("NEXT: python scripts/routine.py morning")', 0)
c, o, e = run()
check("A MISSED LINE IS FLAGGED BY ITS TEXT, NOT BY THE SCHEDULE'S EXIT CODE: with exit code 0 and a MISSED line the day still needs attention, shows the line and the command", c == 1 and "NEEDS ATTENTION (1)" in o and "MISSED    Morning routine" in o and "Run this next: python scripts/routine.py morning" in o and "exit code 2" not in o)
fake("schedule.py", 'print("PARTIAL   Intraday poll for Fri 11 Dec - stopped at 10:31 (session); 5 polls so far")\nprint("DONE      Morning routine")', 2)
c, o, e = run()
check("A PARTIAL SESSION IS FLAGGED TOO", c == 1 and "PARTIAL   Intraday poll" in o.split("NEEDS ATTENTION")[1])
fake("schedule.py", GOOD_S)
fake("evening.py", 'print(" OK Candles: current")\nprint(" WARN Backup: The newest backup holds signals only to Thu 10 Dec 2026.")\nprint("Every step worked, but 1 thing(s) are out of date.")', 2)
c, o, e = run()
check("A WARN LINE FROM THE DATA CHECK IS FLAGGED (and an OK or info line is not): exactly one item, the backup warning", c == 1 and "NEEDS ATTENTION (1)" in o and "WARN Backup" in o.split("NEEDS ATTENTION")[1] and "Candles: current" not in o.split("NEEDS ATTENTION")[1])
fake("evening.py", GOOD_E)
fake("intraday.py", 'print("polls stored: 120")\nprint("gap: 3 poll time(s) 11:03 to 11:09 were missed")', 0)
c, o, e = run()
check("AN INTRADAY GAP IS FLAGGED", c == 1 and "gap: 3 poll time(s) 11:03 to 11:09 were missed" in o.split("NEEDS ATTENTION")[1])
fake("intraday.py", GOOD_I)
(ROOT / "scripts" / "evening.py").unlink()
c, o, e = run()
check("A MISSING CHECK SCRIPT IS SAID IN WORDS AND COUNTS AS ATTENTION, the others still run", c == 1 and "scripts/evening.py was not found" in o and "(not available: script not found)" in o and "polls stored: 126" in o)
fake("evening.py", GOOD_E)
fake("schedule.py", 'print("STOP: another program has the database open (the workspace, or another script). Close it and run this again.")', 1)
c, o, e = run()
check("A BUSY DATABASE IS EXPLAINED WITH THE WAY OUT: 'the database is busy. Close the workspace ...'", c == 1 and "the database is busy. Close the workspace and any running job" in o, o[-300:])
fake("schedule.py", 'import time\ntime.sleep(30)')
t0 = time.time(); c, o, e = run("--timeout", "5"); dt = time.time() - t0
check("A CHECK THAT HANGS IS CUT OFF AT THE TIMEOUT (5 seconds here) AND SAID: 'did not finish in time', the other checks still shown, exit 1", c == 1 and "did not finish in time" in o and dt < 25 and "polls stored: 126" in o, f"{dt:.1f}s")
fake("schedule.py", GOOD_S)
fake("intraday.py", 'sys.stdout.buffer.write("polls: \\u25b2 up \\u00e9 \\u00fc \\u00f1 end\\n".encode("utf-8"))')
c, o, e = run()
check("ARROWS AND ACCENTS IN A CHECK'S OUTPUT NEVER CRASH IT (the output is made plain ASCII): no traceback, exit 0, the symbols show as '?'", c == 0 and "Traceback" not in e and "polls: ? up ? ? ? end" in o and o.isascii(), e[-200:])
fake("intraday.py", GOOD_I)
fake("schedule.py", 'print("DONE      Morning routine")\nprint("Breeze calls used today so far: 3")', 0)
c, o, e = run()
check("WITH NO 'NEXT:' LINE THE GOOD VERDICT HAS NO 'Next:' LINE (nothing invented)", c == 0 and "Next:" not in o)
fake("schedule.py", 'print("something went wrong")', 2)
c, o, e = run()
check("EXIT CODE 2 FROM THE SCHEDULE WITH NO RECOGNISED MISSED LINE STILL SAYS SO", c == 1 and "exit code 2" in o)
fake("schedule.py", 'raise RuntimeError("boom")')
c, o, e = run()
check("A CHECK THAT CRASHES SAYS SO WITH THE LAST ERROR LINE AND COUNTS AS ATTENTION", c == 1 and "stopped with an error (RuntimeError: boom)" in o and "Traceback" not in e, o[-300:])
fake("schedule.py", 'print("PARTIALLY done")\nprint("DONE      Morning routine")', 0)
c, o, e = run()
check("A LINE THAT ONLY CONTAINS A STATUS WORD IS NOT A STATUS (only a line that STARTS with one is): 'PARTIALLY done' is not PARTIAL, so the day is fine", c == 0 and "EVERYTHING LOOKS FINE" in o)
fake("schedule.py", GOOD_S); fake("intraday.py", "\n".join(f'print("line {k}")' for k in range(30)))
c, o, e = run()
check("A LONG OUTPUT IS CUT TO 14 LINES WITH A NOTE ('16 more line(s)')", c == 0 and "line 13" in o and "line 14" not in o and "... 16 more line(s)" in o)
src = SRC.read_text()
check("IT ONLY RUNS THE THREE CHECKS: no Breeze library, no network, no database, no secrets, no file written, no question asked", all(w not in src for w in ("breeze_connect", "BreezeClient", "requests", "urllib", "duckdb", "secrets.toml", "write_text", "write_bytes", "open(", "input(", "getpass")) and src.count("subprocess.run(") == 1)
print(f"All {passed} checks passed.")
