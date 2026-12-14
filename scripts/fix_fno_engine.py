"""Fix for the morning routine's failed snapshot step (AttributeError: module 'core.fno_engine' has no attribute 'load_fno_engine').

THE CAUSE. Your own core/fno_engine.py (git commit of 9 Dec) was REPLACED by the Step 33 file of the same name. scripts/build_snapshot.py (through core/snapshot.py) and core/fno_files.py use functions of YOUR file
(load_fno_engine, load_fno_features) that the Step 33 file does not have.

THE FIX, in one go:
  1. the Step 33 engine (as it is now, with the Step 34 speed-up) is moved to a NEW name, core/fno_metrics.py, so nothing of yours can ever clash with it again;
  2. YOUR core/fno_engine.py is restored from git, byte for byte (the newest commit of that file that still has  def load_fno_engine );
  3. the Step 33-35 files that use the new engine are switched to the new name (the word fno_engine -> fno_metrics, in those files only):
       core/fno_data.py, core/fno_features.py, core/swing_log.py, scripts/fno_tools.py, scripts/fno_test_world.py, workspace/views/_fno.py, workspace/views/fno_overview.py,
       workspace/views/swing_check.py, workspace/views/signal_lab_fno.py and their tests. Your own files (core/snapshot.py, core/fno_files.py, scripts/check_fno_engine.py, ...) are NOT touched.
  4. it checks the result: your engine has load_fno_engine and load_fno_features again, the new pages' modules load, and (unless --no-test) the engine test passes on the renamed engine.
     If anything fails, EVERY file is put back exactly as it was.

It makes no Breeze call, does not touch the database, and does not disturb a running poller (a running program does not reload files). Copies of every file it changes are kept in data/backups/fix_fno_engine/.
It can be run twice (the second time says 'Already applied').

Run:  python scripts/fix_fno_engine.py      then      python scripts/build_snapshot.py
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
ap.add_argument("--no-test", action="store_true", help="skip running the engine test afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

ENGINE, METRICS = "core/fno_engine.py", "core/fno_metrics.py"
MINE = ["core/fno_data.py", "core/fno_features.py", "core/swing_log.py", "scripts/fno_tools.py", "scripts/fno_test_world.py", "workspace/views/_fno.py", "workspace/views/fno_overview.py",
        "workspace/views/swing_check.py", "workspace/views/signal_lab_fno.py", "scripts/test_fno_engine_offline.py", "scripts/test_fno_tools_offline.py", "scripts/test_fno_views_offline.py",
        "scripts/test_fno_features_offline.py", "scripts/test_signal_lab_fno_view_offline.py", "scripts/test_fno_data_offline.py"]
WORD = re.compile(r"\bfno_engine\b")
STEP33_MARK = "def build_overview("          # only the Step 33 engine has this
YOURS_MARK = "def load_fno_engine("            # only your engine has this


def read(p):
    raw = p.read_bytes()
    text = raw.decode("utf-8-sig")
    return text.replace("\r\n", "\n"), "\r\n" in text


def write(p, text, crlf):
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    os.replace(tmp, p)


def git(*a):
    r = subprocess.run(["git", *a], capture_output=True, cwd=str(ROOT))
    return r.returncode, r.stdout


def stop(lines):
    print("STOP. Nothing was changed.\n")
    for x in lines:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)


eng_p, met_p = ROOT / ENGINE, ROOT / METRICS
if not eng_p.exists():
    stop([f"{ENGINE} was not found in {ROOT}."])
eng_text, eng_crlf = read(eng_p)
if YOURS_MARK in eng_text and met_p.exists() and STEP33_MARK in read(met_p)[0]:
    print("Already applied. Nothing to do. Next:  python scripts/build_snapshot.py")
    raise SystemExit(0)
if STEP33_MARK not in eng_text:
    stop([f"{ENGINE} is not the Step 33 engine (it has no 'def build_overview('), so this fix does not apply. Paste this message into the chat."])
if met_p.exists():
    stop([f"{METRICS} already exists and is not what this fix would write. Rename or remove it first, then run this again."])

# find YOUR engine in git: the newest commit of the file whose text has def load_fno_engine
code, out = git("log", "--format=%H", "--", ENGINE)
if code != 0:
    stop(["git could not be run here (is this the project folder, with git installed?)."])
original = None
for h in out.decode().split():
    c, blob = git("show", f"{h}:{ENGINE}")
    if c == 0 and YOURS_MARK.encode() in blob and b"def load_fno_features(" in blob:
        original, orig_commit = blob, h[:7]
        break
if original is None:
    stop([f"no commit of {ENGINE} in git has 'def load_fno_engine(' and 'def load_fno_features(', so your original can not be restored from git."])

# plan the edits of the Step 33-35 files
plan = {}
for rel in MINE:
    p = ROOT / rel
    if not p.exists():
        continue
    t, crlf = read(p)
    if YOURS_MARK in t:
        stop([f"{rel} looks like YOUR code (it defines load_fno_engine); it will not be edited. Paste this message into the chat."])
    new, n = WORD.subn("fno_metrics", t)
    if n:
        try:
            compile(new, rel, "exec")
        except SyntaxError as e:
            stop([f"{rel}: the result would not be valid Python ({e.msg}, line {e.lineno})."])
        plan[rel] = (new, crlf)
met_text = WORD.sub("fno_metrics", eng_text)

# backups
bk = ROOT / "data" / "backups" / "fix_fno_engine" / datetime.now().strftime("%Y%m%d_%H%M%S")
bk.mkdir(parents=True, exist_ok=True)
saved = {ENGINE: eng_p.read_bytes()}
for rel in plan:
    saved[rel] = (ROOT / rel).read_bytes()
for rel, data in saved.items():
    (bk / rel.replace("/", "__")).write_bytes(data)


def put_back():
    for rel, data in saved.items():
        (ROOT / rel).write_bytes(data)
    if met_p.exists():
        met_p.unlink()


try:
    write(met_p, met_text, eng_crlf)
    tmp = eng_p.with_name(eng_p.name + ".tmp")
    tmp.write_bytes(original)
    os.replace(tmp, eng_p)
    for rel, (new, crlf) in plan.items():
        write(ROOT / rel, new, crlf)
except OSError as e:
    put_back()
    stop([f"a file could not be written ({type(e).__name__}); everything was put back."])

# checks
CHECK = ("import sys; sys.path.insert(0, %r); sys.path.insert(0, %r)\n"
         "import core.fno_engine as A, core.fno_metrics as B\n"
         "assert hasattr(A, 'load_fno_engine') and hasattr(A, 'load_fno_features'), 'your engine is not back'\n"
         "assert hasattr(B, 'build_overview') and hasattr(B, 'swing_verdict'), 'the moved engine is incomplete'\n"
         "import core.fno_features, core.swing_log\n") % (str(ROOT), str(ROOT / "scripts"))
r = subprocess.run([sys.executable, "-c", CHECK], capture_output=True, text=True, cwd=str(ROOT))
problem = None if r.returncode == 0 else ("the modules do not load: " + ((r.stderr.strip().splitlines() or ["?"])[-1])[:200])
if problem is None and not args.no_test and (ROOT / "scripts/test_fno_engine_offline.py").exists():
    t = subprocess.run([sys.executable, str(ROOT / "scripts/test_fno_engine_offline.py")], capture_output=True, text=True, cwd=str(ROOT))
    if t.returncode != 0:
        fails = [l for l in t.stdout.splitlines() if l.startswith("FAIL")]
        problem = "the engine test does not pass on the moved engine: " + ((fails[0] if fails else (t.stderr.strip().splitlines() or ["?"])[-1])[:200])
if problem:
    put_back()
    print(f"STOP. {problem}\nEvery file was put back exactly as it was. Paste this message into the chat.")
    raise SystemExit(1)

print(f"Restored YOUR core/fno_engine.py from git (commit {orig_commit}).")
print(f"Moved the Step 33 engine to {METRICS}.")
print(f"Switched {len(plan)} Step 33-35 file(s) to the new name: " + ", ".join(sorted(plan)))
print(f"Copies of the files as they were: {bk}")
print("Check passed: your engine has load_fno_engine and load_fno_features again, and the new pages' modules load" + ("" if args.no_test else "; the engine test passes on the moved engine") + ".")
print("\nNext:  python scripts/build_snapshot.py")
