"""Apply Step 37: put the Kite-style Watchlist in place, WITHOUT losing your original page.

  workspace/views/watchlist.py           becomes a small switch: it shows the new page (watchlist_kite.py) and, if that page ever fails to load or raises an error, shows your original page instead, with a
                                         button to try the new one again. Set  BZW_WATCHLIST=classic  before starting the workspace to use the original page always.
  workspace/views/watchlist_classic.py   a byte-for-byte copy of YOUR original watchlist.py (made now). Nothing in it is changed.
  data/backups/step37/                   one more copy of your original watchlist.py (restoring is a copy back).

workspace/main.py is not touched: it still imports watchlist and calls watchlist.render(). Your saved lists (data/workspace/watchlists.json) are not touched either.

SAFE BY DESIGN: it only goes ahead if watchlist.py is YOUR original page (it checks its opening line) and render() is there; if watchlist_classic.py already exists with different content it stops rather than
overwrite it; if anything does not match it changes NOTHING and says what it found. After writing it checks that the new files import; if they imported before the change and not after, your original is put back.
It works on Windows line endings and can be run twice.

Run:  python scripts/apply_step37.py
"""
import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
ap.add_argument("--no-import-check", action="store_true", help="skip importing the pages afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["workspace/views/watchlist_kite.py", "core/watchlist_guard.py", "scripts/watchlist_tools.py", "scripts/check_watchlist_live.py"]
VIEWS = ROOT / "workspace" / "views"
WL, CLASSIC = VIEWS / "watchlist.py", VIEWS / "watchlist_classic.py"
MARK_ORIGINAL = "The Watchlist page: a compact table on the left"
MARK_SHIM = "Step 37: the Kite-style layout"
SHIM = '''"""The Watchlist page. Step 37: the Kite-style layout is in watchlist_kite.py. This file only chooses between it and your original page, which is kept untouched as watchlist_classic.py:
the original is shown if the new page fails to load or raises an error (with a button to try the new one again), or always when BZW_WATCHLIST=classic is set before the workspace is started."""
from __future__ import annotations

import os

import streamlit as st

ERROR_KEY = "_wl_kite_error"


def render():
    from workspace.views import watchlist_classic
    if os.environ.get("BZW_WATCHLIST", "").strip().lower() == "classic":
        return watchlist_classic.render()
    if st.session_state.get(ERROR_KEY):
        st.warning(f"The new Watchlist layout hit a problem ({st.session_state[ERROR_KEY]}), so your original layout is shown. Your lists are not affected.")
        if st.button("Try the new layout again", key="_wl_kite_retry"):
            st.session_state.pop(ERROR_KEY, None)
            st.rerun()
        return watchlist_classic.render()
    try:
        from workspace.views import watchlist_kite
        return watchlist_kite.render()
    except Exception as e:                                           # noqa: BLE001 - Streamlit's own stop and rerun signals are not Exceptions, so they pass through
        st.session_state[ERROR_KEY] = f"{type(e).__name__}: {str(e)[:120]}"
        st.rerun()
'''


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems = []
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there: extract the Step 37 zip into the project folder first.")
original = text = None
if not WL.exists():
    problems.append(f"workspace/views/watchlist.py was not found in {ROOT}.")
else:
    original = WL.read_bytes()
    text = original.decode("utf-8-sig", errors="replace")
    if MARK_SHIM in text:
        if not CLASSIC.exists():
            problems.append("workspace/views/watchlist.py is already the Step 37 switch, but workspace/views/watchlist_classic.py (your original page) is missing. Restore the original from data/backups/step37/ or from git, then run this again.")
        else:
            print("Already applied. Nothing to do.")
            raise SystemExit(0)
    elif MARK_ORIGINAL not in text or "def render(" not in text:
        problems.append(f"workspace/views/watchlist.py does not look like the original Watchlist page (its opening line  \"{MARK_ORIGINAL} ...\"  or its render() is not there), so it was not touched.")
    elif CLASSIC.exists() and CLASSIC.read_bytes() != original:
        problems.append("workspace/views/watchlist_classic.py already exists and is DIFFERENT from workspace/views/watchlist.py, so it was not overwritten. Move it away (or delete it if it is an old copy) and run this again.")
if problems:
    print("STOP. Nothing was changed.\n")
    for x in problems:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)

crlf = b"\r\n" in original
shim = SHIM.replace("\n", "\r\n") if crlf else SHIM
check_imports = not args.no_import_check
BEFORE = "import sys; sys.path.insert(0, %r); import workspace.views.watchlist, workspace.views.watchlist_kite, core.watchlist_guard" % str(ROOT)
AFTER = BEFORE + ", workspace.views.watchlist_classic"
baseline = (True, "") if not check_imports else can_import(BEFORE)
backup = ROOT / "data" / "backups" / "step37"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
(backup / f"watchlist.py.{stamp}.bak").write_bytes(original)
made_classic = not CLASSIC.exists()
if made_classic:
    CLASSIC.write_bytes(original)
tmp = WL.with_name("watchlist.py.tmp")
tmp.write_bytes(shim.encode("utf-8"))
os.replace(tmp, WL)
print(f"Kept your original page as workspace/views/watchlist_classic.py (identical copy; another is in data/backups/step37/watchlist.py.{stamp}.bak)")
print("Changed workspace/views/watchlist.py: it now shows the new layout and falls back to the original if the new one fails.")
if not check_imports:
    print("NOTE: the import check was skipped (--no-import-check).")
elif not baseline[0]:
    print(f"NOTE: the pages could not be imported even BEFORE the change ({baseline[1]}), so the result could not be tested. If the new layout does not load, the original is shown automatically. Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(AFTER)
    if not ok:
        WL.write_bytes(original)
        if made_classic:
            CLASSIC.unlink()
        print(f"\nSTOP. The pages could not be imported after the change ({msg}), so your original watchlist.py was put back and watchlist_classic.py removed. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the switch, the new page, the safety-copy module and your original page all load.")
print("\nDone. Next: python scripts/check_watchlist_live.py   (runs the new page on your real data with a COPY of your lists; changes nothing)")
