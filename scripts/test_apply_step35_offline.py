"""Offline test of scripts/apply_step35.py. No network, no Breeze, no secrets; every project is a small synthetic one in a temporary folder.

Your main.py is rebuilt as a MINI version in the shape it has after Step 34 (twelve pages, Data Health last) and, separately, in the shape it had before Step 34 (eleven pages), because the patch must work either
way. The new page's modules are the REAL ones from this project (so the import check really imports the page and the maths), with small stand-ins for your _fno and _support helpers. The patcher is run as a real
program; the refusal cases must change nothing at all; a rollback is provoked by making the page fail to import AFTER the change."""
import ast
import difflib
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SANDBOX_ROOT = HERE.parent
PATCHER = HERE / "apply_step35.py"

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1
TMP = Path(tempfile.mkdtemp(prefix="bzw_s35a_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()

MAIN_AFTER_34 = '''"""Breeze Workspace: the Streamlit entry point."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported
import streamlit as st                                              # noqa: E402
from workspace import nav, ui                                       # noqa: E402
from workspace.views import data_health, evidence, fno_move, fno_overview, intraday, screener, signal_lab, signal_lab_fno, stock360, strategy, swing_check, watchlist   # noqa: E402
ui.inject_css()
PAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),
             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),
             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),
             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),
             ("evidence", evidence.render, "Evidence", ":material/fact_check:", "evidence", False),
             ("intraday", intraday.render, "Intraday OI", ":material/timeline:", "intraday-oi", False),
             ("strategy", strategy.render, "Strategy Desk", ":material/calculate:", "strategy-desk", False),
             ("signal_lab", signal_lab.render, "Signal Lab", ":material/psychology:", "signal-lab", False),
             ("fno_overview", fno_overview.render, "F&O Overview", ":material/dashboard:", "fno-overview", False),
             ("swing_check", swing_check.render, "Swing F&O Check", ":material/rule:", "swing-check", False),
             ("signal_lab_fno", signal_lab_fno.render, "Signal Lab F&O", ":material/science:", "signal-lab-fno", False),
             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]
'''
MAIN_BEFORE_34 = MAIN_AFTER_34.replace(", signal_lab_fno,", ",").replace('             ("signal_lab_fno", signal_lab_fno.render, "Signal Lab F&O", ":material/science:", "signal-lab-fno", False),\n', "")
def make_project(name, crlf=False, main=MAIN_AFTER_34, new_files=True, skip=()):
    root = folder(name)
    for d in ("scripts", "core", "workspace/views", "data"): (root / d).mkdir(parents=True, exist_ok=True)
    if "workspace/main.py" not in skip:
        (root / "workspace" / "main.py").write_bytes((main.replace("\n", "\r\n") if crlf else main).encode("utf-8"))
    for rel in ("workspace/__init__.py", "workspace/views/__init__.py", "core/__init__.py"): (root / rel).write_text("")
    if new_files:
        for rel in ("core/stops.py", "core/vwap.py", "scripts/vwap.py", "workspace/views/stops_vwap.py", "workspace/views/_fno.py", "workspace/views/_support.py"):
            if rel not in skip: shutil.copy(SANDBOX_ROOT / rel, root / rel)
    if new_files:
        for src_file in sorted((SANDBOX_ROOT / "core").glob("*.py")):          # whatever your real _fno.py imports (fno_data, fno_engine, opt_greeks ...) must exist in the mini project too
            dest = root / "core" / src_file.name
            if not dest.exists() and f"core/{src_file.name}" not in skip and src_file.name != "settings.py":
                shutil.copy(src_file, dest)
    shutil.copy(PATCHER, root / "scripts" / "apply_step35.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step35.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def digest(root): return md5(root / "workspace" / "main.py") if (root / "workspace" / "main.py").exists() else None
def ops(old, new):
    o, n = old.splitlines(), new.splitlines()
    return [(t, o[i1:i2], n[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if t != "equal"]

# ================================================================ 1. the normal run
P1 = make_project("p1"); before = digest(P1)
code1, out1 = patch(P1)
if code1 != 0 or "Import check passed" not in out1:
    print("--- what the patcher said in the first check:\n" + out1 + "---")
pm = (P1 / "workspace/main.py").read_text()
check("THE PATCH SUCCEEDS: main.py reported as changed with its backup, 'Import check passed: the new page and its modules load' (the REAL page and maths are imported), exit 0, one backup", lambda: code1 == 0 and "Changed workspace/main.py" in out1 and "Import check passed: the new page and its modules load." in out1 and len(list((P1 / "data/backups/step35").glob("*.bak"))) == 1)
check("THE BACKUP IS BYTE-IDENTICAL TO THE ORIGINAL, so restoring is a copy", lambda: md5(next((P1 / "data/backups/step35").glob("*.bak"))) == before)
check("MAIN.PY CHANGED IN EXACTLY TWO PLACES: the views import line (replaced; now thirteen names, sorted, the trailing comment kept, stops_vwap among them) and ONE inserted entry, 'Stops & VWAP' with icon :material/straighten: and path stops-vwap, just before Data Health, which is still last; it is not the default page; every other line is unchanged",
      lambda: sorted(o[0] for o in ops(MAIN_AFTER_34, pm)) == ["insert", "replace"] and len(next(n for n in ast.parse(pm).body if isinstance(n, ast.ImportFrom) and n.module == "workspace.views").names) == 13 and "stops_vwap" in pm.split("from workspace.views import")[1].split("\n")[0] and "# noqa: E402" in pm.split("from workspace.views import")[1].split("\n")[0]
      and pm.index('("stops_vwap", stops_vwap.render, "Stops & VWAP", ":material/straighten:", "stops-vwap", False)') < pm.index('("data_health"') and pm.index('("signal_lab_fno"') < pm.index('("stops_vwap"') and pm.count('("stops_vwap"') == 1 and pm.count(", True)") == 1 and all(l in pm for l in MAIN_AFTER_34.splitlines() if l.startswith('             ("')))
after = digest(P1)
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', main.py unchanged, no second backup", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups/step35").glob("*.bak"))) == 1)
P2 = make_project("p2_before34", main=MAIN_BEFORE_34); code2b, out2b = patch(P2)
pm2 = (P2 / "workspace/main.py").read_text()
check("IT WORKS WHETHER OR NOT THE STEP 34 PAGE IS THERE: on a main.py from before Step 34 (eleven pages, no Signal Lab F&O) the new page is added in the same way (twelve names, Data Health still last) and the file stays valid", lambda: code2b == 0 and len(next(n for n in ast.parse(pm2).body if isinstance(n, ast.ImportFrom) and n.module == "workspace.views").names) == 12 and pm2.index('("stops_vwap"') < pm2.index('("data_health"') and compile(pm2, "m", "exec") is not None)
partial = MAIN_AFTER_34.replace('             ("data_health"', '             ("stops_vwap", stops_vwap.render, "Stops & VWAP", ":material/straighten:", "stops-vwap", False),\n             ("data_health"').replace("signal_lab_fno, stock360", "signal_lab_fno, stock360, stops_vwap")
P3 = make_project("p3_already", main=partial); snap3 = digest(P3); code3, out3 = patch(P3)
check("A MAIN.PY THAT ALREADY HAS THE PAGE (added by hand) IS LEFT ALONE: 'Already applied', unchanged, no backup", lambda: code3 == 0 and "Already applied" in out3 and digest(P3) == snap3 and not (P3 / "data/backups/step35").exists())

# ================================================================ 2. refusals change nothing
def refused(name, expect, **kw):
    root = make_project(name, **kw); snap = digest(root); code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and digest(root) == snap and not (root / "data/backups/step35").exists()
check("A MAIN.PY WITHOUT THE DATA_HEALTH ENTRY, OR WITHOUT THE VIEWS IMPORT LINE, IS REFUSED NAMING THE FILE AND CHANGES NOTHING", lambda: refused("r1", 'data_health.render, ...', main=MAIN_AFTER_34.replace('("data_health", data_health.render', '("health", data_health.render')) and refused("r2", "from workspace.views import", main=MAIN_AFTER_34.replace("from workspace.views import", "from workspace import views as v #")))
check("A MISSING main.py, OR ANY MISSING NEW FILE (core/stops.py, core/vwap.py, scripts/vwap.py, the page, _fno, _support), IS A PLAIN STOP NAMING IT; nothing changed", lambda: refused("r3", "workspace/main.py was not found", skip=("workspace/main.py",)) and all(refused(f"r4_{i}", f"{rel} is not there", skip=(rel,)) for i, rel in enumerate(("core/stops.py", "core/vwap.py", "scripts/vwap.py", "workspace/views/stops_vwap.py", "workspace/views/_fno.py", "workspace/views/_support.py"))))
check("A MAIN.PY THAT WOULD NOT COMPILE AFTER PATCHING IS REFUSED WITH THE FILE NAMED (a broken main.py is not 'repaired' by it)", lambda: refused("r5", "workspace/main.py", main=MAIN_AFTER_34 + "\ndef broken(:\n"))

# ================================================================ 3. the safety net
P4 = make_project("p4_import"); (P4 / "workspace/views/stops_vwap.py").write_text("import a_package_that_does_not_exist_anywhere\n"); snap4 = digest(P4)
code4, out4 = patch(P4)
check("IF THE NEW PAGE COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE (the wrong Python) THE FILE IS STILL PATCHED AND THE OUTPUT SAYS WHICH PYTHON TO USE ('the one with (.venv) in the prompt')", lambda: code4 == 0 and "could not be imported even BEFORE" in out4 and "(.venv)" in out4 and digest(P4) != snap4)
P5 = make_project("p5_rollback"); snap5 = digest(P5)
(P5 / "scripts" / "apply_step35.py").write_text(PATCHER.read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: the page no longer imports'"), encoding="utf-8")
code5, out5 = patch(P5)
check("ROLLBACK: IF THE PAGE IMPORTED BEFORE THE CHANGE BUT NOT AFTER IT, main.py IS PUT BACK BYTE FOR BYTE, THE OUTPUT SAYS SO, AND IT EXITS 1", lambda: code5 == 1 and "your original main.py was put back" in out5 and digest(P5) == snap5)
P6 = make_project("p6_skip"); (P6 / "workspace/views/stops_vwap.py").write_text("import a_package_that_does_not_exist_anywhere\n"); code6, out6 = patch(P6, "--no-import-check")
check("--no-import-check SKIPS THE IMPORT TEST AND SAYS SO", lambda: code6 == 0 and "import check was skipped" in out6)

# ================================================================ 4. line endings and the program itself
P7 = make_project("p7_crlf", crlf=True); code7, _ = patch(P7)
P7u = make_project("p7_lf"); patch(P7u)
check("WINDOWS LINE ENDINGS: main.py is patched, every line ending is still CR LF (none bare), and the file equals the Unix result once the endings are normalised", lambda: code7 == 0 and (P7 / "workspace/main.py").read_bytes().count(b"\r\n") == (P7 / "workspace/main.py").read_bytes().count(b"\n") and (P7 / "workspace/main.py").read_bytes().replace(b"\r\n", b"\n") == (P7u / "workspace/main.py").read_bytes())
P8 = make_project("p8_bom", main="\ufeff" + MAIN_AFTER_34); code8, _ = patch(P8)
check("A MAIN.PY SAVED WITH A BYTE-ORDER MARK IS READ AND PATCHED (the mark is dropped, the file stays valid)", lambda: code8 == 0 and compile((P8 / "workspace/main.py").read_text(encoding="utf-8"), "m", "exec") is not None)
src = PATCHER.read_text(encoding="utf-8")
check("THE PATCHER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets file, no database; the only program it starts is Python itself (the import check); and it touches only main.py", lambda: all(w not in src for w in ("breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "place_order", "os.system")) and src.count("subprocess.run(") == 1 and src.count("os.replace(") == 1 and src.count("write_bytes(") == 3)
print(f"\nAll {passed} checks passed.")
