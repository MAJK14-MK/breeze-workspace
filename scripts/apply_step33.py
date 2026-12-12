"""Apply Step 33 to the three files of yours it has to change. Makes no Breeze call, needs no secrets, does not touch your database.

  workspace/main.py             two new pages in the workspace: F&O Overview and Swing F&O Check (before Data Health, as the Step 31 pages were).
  scripts/backup_workspace.py   after a backup, the swing F&O verdict of the newest signal day is saved (scripts/fno_tools.py log). A failure there prints a WARNING and never changes the backup's result.
                                This is what makes the 4-week comparison build up by itself after every morning routine. Needs the Step 31 patch of this file to be applied first.
  workspace/views/strategy.py   the Strategy Desk's India VIX box starts from the VIX saved by scripts/market_eod.py (0 = unknown, as before, when none is saved).

SAFE BY DESIGN: it first checks that every file it is about to change contains exactly the text it expects, once, and that every new file it relies on is there. If anything does not match it changes NOTHING and
tells you which file and what. It keeps a copy of each changed file in data/backups/step33/. After writing, it checks that the patched files compile and that the new pages import; if they do not (when they did
before) it puts your original files back. It works on Windows line endings and can be run twice.

Run:  python scripts/apply_step33.py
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
ap.add_argument("--no-import-check", action="store_true", help="skip importing the new pages afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["scripts/fno_tools.py", "scripts/market_eod.py", "core/fno_data.py", "core/fno_engine.py", "core/swing_log.py", "core/market_eod.py", "workspace/views/_fno.py", "workspace/views/fno_overview.py", "workspace/views/swing_check.py"]
PAGES = [("fno_overview", "fno_overview", "F&O Overview", ":material/dashboard:", "fno-overview"), ("swing_check", "swing_check", "Swing F&O Check", ":material/rule:", "swing-check")]
CALL_ANCHOR = "            _archive_intraday(args, root, data, out)"
HELPER_ANCHOR = "def _archive_intraday(args, root, data, out):"
SWING_CALL = "            _log_swing_checks(args, root, data)"
SWING_HELPER = '''def _log_swing_checks(args, root, data):
    """After a backup: save the swing F&O verdict of the newest signal day (scripts/fno_tools.py log). A failure here is a WARNING; it never changes the backup's own result."""
    if args.dry_run:
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import fno_tools
        fno_tools.main(["log", "--root", str(root)] + (["--data", str(data)] if getattr(args, "data", None) else []))
    except Exception as e:                                          # noqa: BLE001
        print(f"WARNING: the swing F&O log step failed ({type(e).__name__}: {str(e)[:160]}). The workspace backup above is complete; run  python scripts/fno_tools.py log  to retry.")


'''
VIX_OLD = '    vix = e[2].number_input("India VIX (0 = unknown)", 0.0, 100.0, 0.0, 0.5, key=K + "vix")'
VIX_NEW = ('    stored = _stored_vix()\n'
           '    vix = e[2].number_input("India VIX (0 = unknown)", 0.0, 100.0, float(stored[0]) if stored else 0.0, 0.5, key=K + "vix",\n'
           '                            help=(f"Stored: {stored[0]:.2f} on {stored[1]:%d %b %Y}" if stored else "Run  python scripts/market_eod.py vix  to store India VIX"))')
VIX_HELPER = '''def _stored_vix():
    """The newest India VIX saved by scripts/market_eod.py vix, as (value, date), or None."""
    try:
        from core import market_eod
        return market_eod.latest_vix(sp.data_dir())
    except Exception:                                                # noqa: BLE001
        return None


'''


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


def patch_backup(t):
    if "def _log_swing_checks(" in t:
        return t, "already applied"
    if t.count(HELPER_ANCHOR) != 1 or t.count(CALL_ANCHOR) != 1:
        raise ValueError("scripts/backup_workspace.py does not contain the Step 31 intraday-archive hook (the '_archive_intraday' function and its call) exactly once each. Apply Step 31 first (python scripts/apply_step31.py), "
                         "or paste this message into the chat.")
    t = t.replace(CALL_ANCHOR, CALL_ANCHOR + "\n" + SWING_CALL)
    return t.replace(HELPER_ANCHOR, SWING_HELPER + HELPER_ANCHOR), "will change"


def patch_strategy(t):
    if "def _stored_vix(" in t:
        return t, "already applied"
    if t.count(VIX_OLD) != 1 or t.count("\ndef render():\n") != 1:
        raise ValueError("workspace/views/strategy.py does not contain the India VIX input line exactly once and 'def render():' exactly once")
    t = t.replace(VIX_OLD, VIX_NEW)
    return t.replace("\ndef render():\n", "\n" + VIX_HELPER + "def render():\n"), "will change"


TARGETS = [("workspace/main.py", patch_main), ("scripts/backup_workspace.py", patch_backup), ("workspace/views/strategy.py", patch_strategy)]


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems, plan, texts, crlf = [], [], {}, {}
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there: extract the Step 33 zip into the project folder first.")
for rel, fn in TARGETS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} was not found in {ROOT}.")
        continue
    t, crlf[rel] = read(p)
    try:
        new, status = fn(t)
    except ValueError as e:
        problems.append(str(e))
        continue
    texts[rel] = new
    plan.append((rel, status))
for rel, status in plan:
    if status == "will change":
        try:
            compile(texts[rel], rel, "exec")
        except SyntaxError as e:
            problems.append(f"{rel}: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
if problems:
    print("STOP. Nothing was changed.\n")
    for x in problems:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)
changed = [rel for rel, s in plan if s == "will change"]
if not changed:
    print("Already applied. Nothing to do.")
    raise SystemExit(0)

IMPORT_CODE = "import sys; sys.path.insert(0, %r); import workspace.views.fno_overview, workspace.views.swing_check, core.fno_data, core.fno_engine, core.swing_log, core.market_eod" % str(ROOT)
check_imports = not args.no_import_check
baseline_ok = (True, "") if not check_imports else can_import(IMPORT_CODE)
backup = ROOT / "data" / "backups" / "step33"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
saved = {}
for rel in changed:
    saved[rel] = (ROOT / rel).read_bytes()
    (backup / f"{Path(rel).name}.{stamp}.bak").write_bytes(saved[rel])
for rel in changed:
    text = texts[rel].replace("\n", "\r\n") if crlf[rel] else texts[rel]
    tmp = (ROOT / rel).with_name(Path(rel).name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, ROOT / rel)
    print(f"Changed {rel}  (copy kept in data/backups/step33/{Path(rel).name}.{stamp}.bak)")
notes = []
if not check_imports:
    notes.append("the import check was skipped (--no-import-check).")
elif not baseline_ok[0]:
    notes.append(f"the new pages could not be imported even BEFORE the change ({baseline_ok[1]}), so the patched files could not be tested. Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        for rel, data in saved.items():
            (ROOT / rel).write_bytes(data)
        print(f"\nSTOP. The new pages could not be imported after the change ({msg}), so your original files were put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the new pages and engines load.")
for x in notes:
    print("NOTE:", x)
print("\nDone. Next: python scripts/fno_tools.py describe")
