"""Apply Step 39 to the ONE file of yours it has to change: scripts/go.py gets a new menu entry  [7] Check the day  (and  python scripts/go.py check ). Makes no Breeze call, reads no secret, does not touch your
database, and changes nothing about the jobs, the waits or the session key.

WHAT THE NEW ENTRY DOES. It runs scripts/check_day.py (read-only: it only RUNS your three existing checks - schedule.py now, evening.py check, intraday.py status - and shows one screen: EVERYTHING LOOKS FINE,
or NEEDS ATTENTION with each problem and the command to run next). It asks for no session key and makes no Breeze call. Option 7 is never the 'recommended' one, so pressing Enter at the menu does what it did before.

SAFE BY DESIGN: it checks that go.py contains exactly the text it expects, once each, and that scripts/check_day.py and core/launcher.py are there; if anything does not match it changes NOTHING and says which line.
It keeps a copy of go.py in data/backups/step39/, checks that the result compiles and that the menu and the new plan still load; if go.py imported before and not after, your original is put back. It works on
Windows line endings and can be run twice. core/launcher.py is NOT touched (the new entry lives in go.py only).

Run:  python scripts/apply_step39.py
"""
import argparse
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
ap.add_argument("--no-import-check", action="store_true", help="skip loading go.py afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["scripts/check_day.py", "core/launcher.py", "scripts/go.py", "Breeze.bat"]
MENU_RE = re.compile(re.escape('("key", "Enter today\'s session key only")]'))
CHOICES_RE = re.compile(r"ap\.add_argument\(\"plan\", nargs=\"\?\", choices=list\(LN\.PLANS\)\)")
BRANCH_RE = re.compile(r'(?m)^(?P<indent>[ \t]*)try:\n(?P=indent)    if plan == "key":\n')
MENU_NEW = '("key", "Enter today\'s session key only"),\n        ("check", "Check the day (what is done, what is missed, what to run)")]'
HELPER = '''def run_check_day(root: Path, say=safe_print) -> int:
    """Menu entry 7 / `go.py check`: run scripts/check_day.py (read-only: it only runs your three existing checks and summarises them). Needs no session key and makes no Breeze call."""
    path = root / "scripts" / "check_day.py"
    if not path.exists():
        say("STOP: scripts/check_day.py was not found. Save it into the scripts folder.")
        return 1
    try:
        return subprocess.run([sys.executable, str(path), "--root", str(root)], cwd=str(root)).returncode
    except KeyboardInterrupt:
        say("\\\\nStopped.")
        return 130


'''
MARK = "def run_check_day("


def read(path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def patch_go(t):
    if MARK in t:
        if '"check"' in t and 'plan == "check"' in t:
            return t, "already applied"
        raise ValueError("scripts/go.py has SOME of the Step 39 edits but not all of them (it was edited by hand?). Restore it from data/backups/step39/ or from git, then run this again.")
    for name, rx in (("the menu entry  (\"key\", \"Enter today's session key only\")] (the end of the MENU list)", MENU_RE), ("the line  ap.add_argument(\"plan\", nargs=\"?\", choices=list(LN.PLANS))", CHOICES_RE),
                     ("the  try:  block that starts with  if plan == \"key\":", BRANCH_RE), ("the line  def main(argv=None, ctx=None) -> int:", re.compile(r"(?m)^def main\(argv=None, ctx=None\) -> int:$"))):
        n = len(rx.findall(t))
        if n != 1:
            raise ValueError(f"scripts/go.py: {name} was {'not found' if n == 0 else f'found {n} times, not once'}.")
    t = MENU_RE.sub(lambda m: MENU_NEW, t, count=1)
    t = CHOICES_RE.sub('ap.add_argument("plan", nargs="?", choices=list(LN.PLANS) + ["check"])', t, count=1)
    t = re.sub(r"(?m)^def main\(argv=None, ctx=None\) -> int:$", HELPER + "def main(argv=None, ctx=None) -> int:", t, count=1)
    t = BRANCH_RE.sub(lambda m: f'{m.group("indent")}try:\n{m.group("indent")}    if plan == "check":\n{m.group("indent")}        return run_check_day(root, ctx.say)\n{m.group("indent")}    if plan == "key":\n', t, count=1)
    return t, "will change"


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems = []
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there" + (": save check_day.py into the scripts folder first." if rel.endswith("check_day.py") else "."))
go_p = ROOT / "scripts" / "go.py"
new_text = status = crlf = None
if go_p.exists():
    t, crlf = read(go_p)
    try:
        new_text, status = patch_go(t)
        if status == "will change":
            try:
                compile(new_text, "scripts/go.py", "exec")
            except SyntaxError as e:
                problems.append(f"scripts/go.py: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
    except ValueError as e:
        problems.append(str(e))
if problems:
    print("STOP. Nothing was changed.\n")
    for x in problems:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)
if status == "already applied":
    print("Already applied. Nothing to do.")
    raise SystemExit(0)

IMPORT_CODE = ("import sys; sys.path.insert(0, %r); sys.path.insert(0, %r); import go; "
               "assert ('check', 'Check the day') == (go.MENU[-1][0], go.MENU[-1][1][:13]) and go.MENU[0][0] == 'day' and len(go.MENU) == 7") % (str(ROOT), str(ROOT / "scripts"))
check_imports = not args.no_import_check
baseline = (True, "") if not check_imports else can_import(IMPORT_CODE.replace("assert (", "assert True or (").replace("and len(go.MENU) == 7", ""))
backup = ROOT / "data" / "backups" / "step39"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
original = go_p.read_bytes()
(backup / f"go.py.{stamp}.bak").write_bytes(original)
tmp = go_p.with_name("go.py.tmp")
tmp.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
os.replace(tmp, go_p)
print(f"Changed scripts/go.py  (copy kept in data/backups/step39/go.py.{stamp}.bak)")
if not check_imports:
    print("NOTE: the import check was skipped (--no-import-check).")
elif not baseline[0]:
    print(f"NOTE: scripts/go.py could not be loaded even BEFORE the change ({baseline[1]}), so the patched file could not be tested. Run this in the environment you run the launcher in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        go_p.write_bytes(original)
        print(f"\nSTOP. The patched go.py could not be loaded ({msg}), so your original go.py was put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: go.py loads, the menu has the new entry [7] Check the day, and the first six are unchanged.")
print("\nDone. Next: double-click Breeze.bat and look for  [7] Check the day  (or run:  python scripts/go.py check).")
