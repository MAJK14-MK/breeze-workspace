"""Apply Step 38 to the files of yours it has to change. Makes no Breeze call, needs no secrets, does not touch your database, your lists or your password.

  workspace/main.py                          the two lines   auth.sign_out_button()   and   ui.render_header(ui.load_snapshot())   become ONE call,  account.top_row(ui) , that draws the 'Prices to ...'
                                             line, the Account menu (change password) and Sign out on a single line. If the account module is ever missing, the old two lines are used instead (the
                                             edit is a  try / except ImportError / else ). Nothing else in main.py changes.
  scripts/test_watchlist_kite_offline.py     (only if you have it) ONE check of the Step 37 test is updated: it asserted that the charts were direct children of the Chart tab, and they are now inside the scroll
                                             panel. If that check is not found exactly once the file is left alone and you are told.

SAFE BY DESIGN: it first checks that every new file it relies on is there and that main.py contains the two lines exactly once, next to each other; if anything does not match it changes NOTHING and tells you what.
Copies of what it changes go to data/backups/step38/ (restoring is a copy back). After writing it checks that main.py compiles and that the new modules import; if they imported before the change and not after,
your originals are put back. It works on Windows line endings and can be run twice.

Run:  python scripts/apply_step38.py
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
ap.add_argument("--no-import-check", action="store_true", help="skip importing the new modules afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["workspace/account.py", "workspace/passwords.py", "workspace/wordlist.py", "scripts/password_tool.py", "workspace/views/watchlist_kite.py", "core/watchlist_guard.py", "workspace/auth.py", "workspace/authcore.py"]
PAIR_RE = re.compile(r"(?m)^auth\.sign_out_button\(\)[ \t]*\n[ \t]*ui\.render_header\(ui\.load_snapshot\(\)\)[ \t]*$")
NEW_BLOCK = ("try:\n"
             "    from workspace import account                                  # noqa: E402\n"
             "except ImportError:                                                 # the account module is missing: the old two lines\n"
             "    auth.sign_out_button()\n"
             "    ui.render_header(ui.load_snapshot())\n"
             "else:\n"
             "    account.top_row(ui)                                             # 'Prices to ...', the Account menu and Sign out on ONE line")
MARK_MAIN = "account.top_row(ui)"
TEST_REL = "scripts/test_watchlist_kite_offline.py"
TEST_OLD = 'sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in ct) == 3 and type(ct[-1]).__name__ == "Caption")'
TEST_NEW = 'sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in walk(chart_tab)) == 3 and type(ct[-1]).__name__ == "Block")'
PAGE_MARK = "wl_scroll_"


def read(path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def patch_main(t):
    if MARK_MAIN in t:
        return t, "already applied"
    n = len(PAIR_RE.findall(t))
    if n != 1:
        raise ValueError("workspace/main.py: the two lines  auth.sign_out_button()  and  ui.render_header(ui.load_snapshot())  (one after the other) were " + ("not found" if n == 0 else f"found {n} times, not once") + ".")
    return PAIR_RE.sub(lambda m: NEW_BLOCK, t, count=1), "will change"


def patch_test(t):
    """(new text, status): 'will change', 'already applied' or 'not found'."""
    if TEST_NEW in t:
        return t, "already applied"
    if t.count(TEST_OLD) != 1:
        return t, "not found"
    return t.replace(TEST_OLD, TEST_NEW), "will change"


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems = []
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there: extract the Step 38 zip into the project folder first.")
page_p, main_p, test_p = ROOT / "workspace" / "views" / "watchlist_kite.py", ROOT / "workspace" / "main.py", ROOT / TEST_REL
if page_p.exists() and PAGE_MARK not in page_p.read_text(encoding="utf-8", errors="replace"):
    problems.append("workspace/views/watchlist_kite.py is still the Step 37 version (it has no scroll panels): extract the Step 38 zip over it first.")
main_new = main_status = main_crlf = None
if not main_p.exists():
    problems.append(f"workspace/main.py was not found in {ROOT}.")
else:
    t, main_crlf = read(main_p)
    try:
        main_new, main_status = patch_main(t)
        if main_status == "will change":
            try:
                compile(main_new, "workspace/main.py", "exec")
            except SyntaxError as e:
                problems.append(f"workspace/main.py: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
    except ValueError as e:
        problems.append(str(e))
test_new = test_status = test_crlf = None
if test_p.exists():
    tt, test_crlf = read(test_p)
    test_new, test_status = patch_test(tt)
if problems:
    print("STOP. Nothing was changed.\n")
    for x in problems:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)

changes = [name for name, st in (("main", main_status), ("test", test_status)) if st == "will change"]
if not changes:
    print("Already applied. Nothing to do." + ("" if test_status != "not found" else f"\nNOTE: the check in {TEST_REL} that asserts the old Chart-tab layout was not found, so that test was left alone (it may report one failed check about the Chart tab)."))
    raise SystemExit(0)

IMPORT_CODE = "import sys; sys.path.insert(0, %r); import workspace.account, workspace.passwords, workspace.views.watchlist_kite" % str(ROOT)
check_imports = not args.no_import_check
baseline = (True, "") if not check_imports else can_import(IMPORT_CODE)
backup = ROOT / "data" / "backups" / "step38"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
saved = {}
for name, p, new, crlf in (("main", main_p, main_new, main_crlf), ("test", test_p, test_new, test_crlf)):
    if name not in changes:
        continue
    saved[p] = p.read_bytes()
    (backup / f"{p.name}.{stamp}.bak").write_bytes(saved[p])
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    os.replace(tmp, p)
    print(f"Changed {p.relative_to(ROOT).as_posix()}  (copy kept in data/backups/step38/{p.name}.{stamp}.bak)")
if test_status == "not found":
    print(f"NOTE: the check in {TEST_REL} that asserts the old Chart-tab layout was not found, so that test was left alone (it may report one failed check about the Chart tab).")
if not check_imports:
    print("NOTE: the import check was skipped (--no-import-check).")
elif not baseline[0]:
    print(f"NOTE: the new modules could not be imported even BEFORE the change ({baseline[1]}), so the result could not be tested. If the account module does not load, main.py falls back to the old two lines by itself. "
          "Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        for p, data in saved.items():
            p.write_bytes(data)
        print(f"\nSTOP. The new modules could not be imported after the change ({msg}), so your original files were put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the account row, the password module and the new Watchlist page load.")
print("\nDone. Close the workspace if it is open, then start it again (Breeze.bat, or  python scripts/run_workspace.py ). Look for the Account menu next to Sign out.")
