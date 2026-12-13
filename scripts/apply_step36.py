"""Apply Step 36 to the ONE file of yours it has to change. Makes no Breeze call, needs no secrets, does not touch your database, and changes nothing about the jobs.

  workspace/main.py     three small edits: it imports the new theme module, applies the compact look right after  ui.inject_css() , and builds the top menu through  theme.navigation(...)  so the pages
                        are grouped into drop-downs (Market, F&O, Intraday, Research, System). No page is touched. To go back to your old look without undoing anything: set BZW_COMPACT=0 before starting
                        the workspace (the old flat menu needs the backup, see below).

SAFE BY DESIGN: it first checks that main.py contains each line it changes EXACTLY ONCE and that every new file it relies on is there; if anything does not match it changes NOTHING and tells you which line.
It keeps a copy of main.py in data/backups/step36/ (restoring is a copy). After writing, it checks that main.py compiles and that the new theme module imports; if the module imported before the change and does
not after, your original is put back. It works on Windows line endings and can be run twice.

Run:  python scripts/apply_step36.py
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
ap.add_argument("--no-import-check", action="store_true", help="skip importing the new module afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["workspace/theme.py", "core/launcher.py", "core/secrets_file.py", "scripts/go.py", "Breeze.bat"]
IMPORT_RE = re.compile(r"(?m)^from workspace import nav, ui(?P<tail>[ \t]*(?:#.*)?)$")
CSS_RE = re.compile(r"(?m)^ui\.inject_css\(\)[ \t]*$")
NAV_RE = re.compile(r'(?m)^(?P<indent>[ \t]*)nav_bar = st\.navigation\(pages, position="top"\)[ \t]*$')      # at any indentation (it may sit inside a try block)


def read(path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def patch_main(t):
    done = ["from workspace import nav, theme, ui" in t, "theme.apply_compact()" in t, "theme.navigation(st, pages" in t]
    if all(done):
        return t, "already applied"
    if any(done):
        raise ValueError("workspace/main.py has SOME of the Step 36 edits but not all of them (it was edited by hand?). Restore it from data/backups/step36/ or from git, then run this again.")
    for name, rx in (("the line  from workspace import nav, ui", IMPORT_RE), ("the line  ui.inject_css()", CSS_RE), ('the line  nav_bar = st.navigation(pages, position="top")', NAV_RE)):
        n = len(rx.findall(t))
        if n != 1:
            raise ValueError(f"workspace/main.py: {name} was {'not found' if n == 0 else f'found {n} times, not once'}.")
    t = IMPORT_RE.sub(lambda m: "from workspace import nav, theme, ui" + m.group("tail"), t, count=1)
    t = CSS_RE.sub("ui.inject_css()\ntheme.apply_compact()", t, count=1)
    t = NAV_RE.sub(lambda m: m.group('indent') + 'nav_bar = theme.navigation(st, pages, position="top")', t, count=1)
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
        problems.append(f"{rel} is not there: extract the Step 36 zip into the project folder first.")
main_p = ROOT / "workspace" / "main.py"
new_text = status = crlf = None
if not main_p.exists():
    problems.append(f"workspace/main.py was not found in {ROOT}.")
else:
    t, crlf = read(main_p)
    try:
        new_text, status = patch_main(t)
        if status == "will change":
            try:
                compile(new_text, "workspace/main.py", "exec")
            except SyntaxError as e:
                problems.append(f"workspace/main.py: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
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

IMPORT_CODE = "import sys; sys.path.insert(0, %r); import workspace.theme" % str(ROOT)
check_imports = not args.no_import_check
baseline = (True, "") if not check_imports else can_import(IMPORT_CODE)
backup = ROOT / "data" / "backups" / "step36"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
original = main_p.read_bytes()
(backup / f"main.py.{stamp}.bak").write_bytes(original)
tmp = main_p.with_name("main.py.tmp")
tmp.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
os.replace(tmp, main_p)
print(f"Changed workspace/main.py  (copy kept in data/backups/step36/main.py.{stamp}.bak)")
if not check_imports:
    print("NOTE: the import check was skipped (--no-import-check).")
elif not baseline[0]:
    print(f"NOTE: the theme module could not be imported even BEFORE the change ({baseline[1]}), so the patched file could not be tested. Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        main_p.write_bytes(original)
        print(f"\nSTOP. The theme module could not be imported after the change ({msg}), so your original main.py was put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the theme module loads.")
print("\nDone. Next: close the workspace if it is open, then double-click Breeze.bat and choose 'Open the workspace' (or:  python scripts/run_workspace.py).")
