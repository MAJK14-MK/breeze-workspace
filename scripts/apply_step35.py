"""Apply Step 35 to the ONE file of yours it has to change. Makes no Breeze call, needs no secrets, does not touch your database, and changes nothing about the poller or the routines.

  workspace/main.py     one new page in the workspace: Stops & VWAP (before Data Health, like the earlier new pages). The Intraday OI, Strategy Desk, Signal Lab, F&O Overview, Swing F&O Check and Signal Lab F&O pages
                        are not touched.

SAFE BY DESIGN: it first checks that main.py contains exactly the text it expects, once, and that every new file it relies on is there; if anything does not match it changes NOTHING and tells you which file and
what. It keeps a copy of main.py in data/backups/step35/. After writing, it checks that main.py compiles and that the new page imports; if the page imported before the change and does not after, your original is
put back. It works on Windows line endings and can be run twice. It works whether or not the Step 34 page (Signal Lab F&O) is already in main.py.

Run:  python scripts/apply_step35.py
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
ap.add_argument("--no-import-check", action="store_true", help="skip importing the new page afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["core/stops.py", "core/vwap.py", "scripts/vwap.py", "workspace/views/stops_vwap.py", "workspace/views/_fno.py", "workspace/views/_support.py"]
PAGES = [("stops_vwap", "stops_vwap", "Stops & VWAP", ":material/straighten:", "stops-vwap")]


def read(path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def patch_main(t):
    lm = list(re.finditer(r"(?m)^(from workspace\.views import )([^#\n]+?)([ \t]*#.*)?$", t))
    if len(lm) != 1:
        raise ValueError("workspace/main.py: could not find exactly one 'from workspace.views import ...' line")
    names = [n.strip() for n in lm[0].group(2).split(",") if n.strip()]
    entries = [p for p in PAGES if f'("{p[0]}", {p[1]}.render' not in t]
    if all(p[1] in names for p in PAGES) and not entries:
        return t, "already applied"
    merged = sorted(set(names) | {p[1] for p in PAGES})
    out = t[:lm[0].start()] + lm[0].group(1) + ", ".join(merged) + (lm[0].group(3) or "") + t[lm[0].end():]
    dm = list(re.finditer(r'(?m)^([ \t]*)\("data_health", data_health\.render,', out))
    if len(dm) != 1:
        raise ValueError('workspace/main.py: could not find the ("data_health", data_health.render, ...) entry of PAGE_DEFS exactly once')
    indent = dm[0].group(1)
    add = "".join(f'{indent}("{k}", {mod}.render, "{title}", "{icon}", "{path}", False),\n' for k, mod, title, icon, path in entries)
    return out[:dm[0].start()] + add + out[dm[0].start():], "will change"


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems = []
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there: extract the Step 35 zip into the project folder first.")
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

IMPORT_CODE = "import sys; sys.path.insert(0, %r); import workspace.views.stops_vwap, core.stops, core.vwap" % str(ROOT)
check_imports = not args.no_import_check
baseline = (True, "") if not check_imports else can_import(IMPORT_CODE)
backup = ROOT / "data" / "backups" / "step35"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
original = main_p.read_bytes()
(backup / f"main.py.{stamp}.bak").write_bytes(original)
tmp = main_p.with_name("main.py.tmp")
tmp.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
os.replace(tmp, main_p)
print(f"Changed workspace/main.py  (copy kept in data/backups/step35/main.py.{stamp}.bak)")
if not check_imports:
    print("NOTE: the import check was skipped (--no-import-check).")
elif not baseline[0]:
    print(f"NOTE: the new page could not be imported even BEFORE the change ({baseline[1]}), so the patched file could not be tested. Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        main_p.write_bytes(original)
        print(f"\nSTOP. The new page could not be imported after the change ({msg}), so your original main.py was put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the new page and its modules load.")
print("\nDone. Next: python scripts/vwap.py fetch   (after 15:40 on a trading day)")
