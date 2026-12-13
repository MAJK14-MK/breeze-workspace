"""Repairs the two Windows-only problems in scripts/test_launcher_offline.py (the launcher itself is not touched).

  1. The fake job used by the 'real runner' check was saved with Path.write_text(), i.e. in the machine's default encoding (cp1252 on Windows), and its source contained accented letters, so Python could
     not even start it (SyntaxError, exit code 1 instead of 3). It is now written as pure ASCII, the accents as \\u escapes.
  2. The 'Ctrl+C stops the job' check asked whether a process id still exists using os.kill(pid, 0) and /proc, which only work on Linux (on Windows os.kill with signal 0 would TERMINATE the process). It now
     uses a heartbeat file the fake job rewrites every 0.2 s: once the job has been stopped, the file must stop changing.
It also prints what the runner returned if the first check ever fails, so a failure explains itself.

Safe by design: refuses (changing nothing) unless both anchor lines exist exactly once; keeps a copy of the test in data/backups/step36/; checks the result compiles; keeps the file's line endings; can be run twice.
Run:  python scripts/fix_launcher_test.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / "scripts" / "test_launcher_offline.py"
START = 'rootG = make_project("real")\n'
END = 'rootI = make_project("spawn")\n'

NEW = r'''rootG = make_project("real")
# the fake job is a pure-ASCII file (the accents are written as escapes): the machine's default text encoding (cp1252 on Windows) must not decide whether the job even starts
(rootG / "scripts" / "routine.py").write_bytes(b"import sys\nfor i in range(3):\n    print('line', i, flush=True)\nprint('\\u00e9 \\u00fc \\u00f1 unicode', flush=True)\nsys.exit(3)\n")
ctxG = make_ctx(rootG, "2026-12-14 08:40")[0]
seen = []; ctxG.say = seen.append
rcG, tailG = GO.real_run(LN.STEPS["morning"], ctxG)
WANT = ["line 0", "line 1", "line 2", "\u00e9 \u00fc \u00f1 unicode"]
if rcG != 3 or seen != WANT or tailG != seen:
    print("--- what the runner returned: exit code", rcG, "| lines", [s.encode("ascii", "backslashreplace").decode() for s in seen], "---")
check("THE REAL RUNNER STREAMS A JOB'S OUTPUT LINE BY LINE (including non-ASCII text), RETURNS ITS EXIT CODE (3) AND KEEPS THE LAST LINES FOR THE LAUNCHER TO READ", lambda: rcG == 3 and seen == WANT and tailG == seen)
(rootG / "scripts" / "routine.py").write_bytes(b"import pathlib, time\nbeat = pathlib.Path(__file__).resolve().parents[1] / 'data' / 'beat.txt'\nbeat.write_text('0')\nprint('sleeping', flush=True)\nwhile True:\n    time.sleep(0.2)\n    beat.write_text('1')\n")
ctxH = make_ctx(rootG, "2026-12-14 08:40")[0]
def raise_on_first(line): raise KeyboardInterrupt
ctxH.say = raise_on_first
t0 = time.time()
try:
    GO.real_run(LN.STEPS["morning"], ctxH); interrupted = False
except KeyboardInterrupt:
    interrupted = True
beat_file = rootG / "data" / "beat.txt"
def beat_time():
    try:
        return beat_file.stat().st_mtime_ns
    except OSError:
        return -1
b1 = beat_time(); time.sleep(1.2); b2 = beat_time()
check("CTRL+C DURING A JOB STOPS THE JOB (the child process is terminated, not left running) AND PASSES THE INTERRUPT ON: the job is gone within 15 seconds, and the heartbeat file it rewrote every 0.2 seconds has stopped changing", lambda: interrupted and time.time() - t0 < 15 and b1 > 0 and b1 == b2)
'''


def main() -> int:
    if not TEST.exists():
        print(f"STOP. {TEST} was not found. Run this from the project folder.")
        return 1
    raw = TEST.read_bytes().decode("utf-8-sig")
    crlf = "\r\n" in raw
    t = raw.replace("\r\n", "\n")
    if "beat.txt" in t:
        print("Already applied.")
        return 0
    if t.count(START) != 1 or t.count(END) != 1 or t.index(START) > t.index(END):
        print("STOP. Nothing was changed: the two anchor lines  rootG = make_project(\"real\")  and  rootI = make_project(\"spawn\")  were not each found exactly once, in that order, in scripts/test_launcher_offline.py. Paste this message to the chat.")
        return 1
    new = t[:t.index(START)] + NEW + t[t.index(END):]
    try:
        compile(new, str(TEST), "exec")
    except SyntaxError as e:
        print(f"STOP. Nothing was changed: the result would not be valid Python ({e.msg}, line {e.lineno}).")
        return 1
    backup = ROOT / "data" / "backups" / "step36"
    backup.mkdir(parents=True, exist_ok=True)
    (backup / "test_launcher_offline.py.before_fix.bak").write_bytes(TEST.read_bytes())
    tmp = TEST.with_name(TEST.name + ".tmp")
    tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    os.replace(tmp, TEST)
    print("Changed scripts/test_launcher_offline.py (original kept in data/backups/step36/)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
