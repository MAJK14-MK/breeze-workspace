"""Apply Step 34 to the two files of yours it has to change. Makes no Breeze call, needs no secrets, does not touch your database.

  workspace/main.py      one new page in the workspace: Signal Lab F&O (before Data Health, like the earlier new pages).
  core/fno_engine.py     ONE line: the open-interest table is built with a groupby instead of a pivot table. It returns exactly the same numbers (the Step 34 test compares the two on 300 random chains) and makes the
                         F&O overview, scripts/fno_tools.py and the new page about twice as fast. This part is optional: if that line is not there (it is already changed, or your file differs) the engine is left alone
                         and the page still works, just more slowly.

SAFE BY DESIGN: it first checks that main.py contains exactly the text it expects, once, and that every new file it relies on is there; if anything does not match it changes NOTHING and tells you which file and what.
It keeps a copy of each changed file in data/backups/step34/. After writing it checks that the patched files compile and that the new page imports, and - because the engine is what every F&O figure rests on - it runs
YOUR OWN ENGINE TEST (scripts/test_fno_engine_offline.py) before and after the change; if that test passed before and does not pass after, your original files are put back. It works on Windows line endings and can
be run twice.

Run:  python scripts/apply_step34.py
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
ap.add_argument("--no-engine-test", action="store_true", help="skip running scripts/test_fno_engine_offline.py before and after the engine change")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["core/fno_features.py", "core/fno_engine.py", "core/fno_data.py", "core/signal_lab.py", "workspace/views/signal_lab_fno.py", "workspace/views/signal_lab.py", "workspace/views/_fno.py"]
PAGES = [("signal_lab_fno", "signal_lab_fno", "Signal Lab F&O", ":material/science:", "signal-lab-fno")]
ENGINE_OLD = '    p = c.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").reindex(columns=["CE", "PE"]).fillna(0.0)'
ENGINE_NEW = '    p = c.groupby(["strike", "side"])["oi"].sum().unstack("side").reindex(columns=["CE", "PE"]).fillna(0.0)'
ENGINE_TEST = "scripts/test_fno_engine_offline.py"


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


def patch_engine(t):
    """Never raises: the engine change is optional. Returns (text, status) with status 'will change', 'already applied' or 'left alone'."""
    if ENGINE_NEW in t:
        return t, "already applied"
    if t.count(ENGINE_OLD) != 1:
        return t, "left alone"
    return t.replace(ENGINE_OLD, ENGINE_NEW), "will change"


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


def engine_test():
    """(passed, detail) of YOUR engine test: it must exit 0 and say 'checks passed'."""
    if not (ROOT / ENGINE_TEST).exists():
        return None, "scripts/test_fno_engine_offline.py is not there"
    try:
        r = subprocess.run([sys.executable, str(ROOT / ENGINE_TEST)], capture_output=True, text=True, timeout=600, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    last = (r.stdout.strip().splitlines() or [""])[-1]
    return (r.returncode == 0 and "checks passed" in r.stdout), last[:120]


problems, plan, texts, crlf = [], {}, {}, {}
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there: extract the Step 34 zip into the project folder first.")
main_p, eng_p = ROOT / "workspace/main.py", ROOT / "core/fno_engine.py"
if not main_p.exists():
    problems.append(f"workspace/main.py was not found in {ROOT}.")
else:
    t, crlf["workspace/main.py"] = read(main_p)
    try:
        texts["workspace/main.py"], plan["workspace/main.py"] = patch_main(t)
    except ValueError as e:
        problems.append(str(e))
if eng_p.exists():
    t, crlf["core/fno_engine.py"] = read(eng_p)
    texts["core/fno_engine.py"], plan["core/fno_engine.py"] = patch_engine(t)
for rel, status in plan.items():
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
changed = [rel for rel, s in plan.items() if s == "will change"]
notes = []
if plan.get("core/fno_engine.py") == "left alone":
    notes.append("core/fno_engine.py was left alone (the line to speed up was not found exactly once). The page works; it is just not as fast.")
if not changed:
    print("Already applied. Nothing to do." + ("" if not notes else "\n" + "\n".join("NOTE: " + n for n in notes)))
    raise SystemExit(0)

IMPORT_CODE = "import sys; sys.path.insert(0, %r); import workspace.views.signal_lab_fno, core.fno_features, core.fno_engine" % str(ROOT)
check_imports = not args.no_import_check
run_engine_test = (not args.no_engine_test) and "core/fno_engine.py" in changed
baseline_imports = (True, "") if not check_imports else can_import(IMPORT_CODE)
baseline_engine = engine_test() if run_engine_test else (None, "")
backup = ROOT / "data" / "backups" / "step34"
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
    print(f"Changed {rel}  (copy kept in data/backups/step34/{Path(rel).name}.{stamp}.bak)")


def put_back(reason):
    for rel, data in saved.items():
        (ROOT / rel).write_bytes(data)
    print(f"\nSTOP. {reason}, so your original files were put back. Nothing is changed now.")
    print("Paste this message into the chat.")
    raise SystemExit(1)


if not check_imports:
    notes.append("the import check was skipped (--no-import-check).")
elif not baseline_imports[0]:
    notes.append(f"the new page could not be imported even BEFORE the change ({baseline_imports[1]}), so the patched files could not be tested. Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        put_back(f"The new page could not be imported after the change ({msg})")
    print("Import check passed: the new page and the F&O modules load.")
if run_engine_test:
    if baseline_engine[0] is None:
        notes.append(f"your engine test was not run ({baseline_engine[1]}).")
    elif baseline_engine[0] is False:
        notes.append(f"your engine test did not pass even BEFORE the change ({baseline_engine[1]}), so it could not be used to check the change. Run it yourself: python {ENGINE_TEST}")
    else:
        ok, msg = engine_test()
        if not ok:
            put_back(f"Your engine test no longer passes after the change ({msg})")
        print(f"Engine test passed before and after the change: {msg}")
for x in notes:
    print("NOTE:", x)
print("\nDone. Next: python scripts/test_fno_features_offline.py   then   python scripts/test_signal_lab_fno_view_offline.py")
