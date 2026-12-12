"""Offline test of scripts/apply_step34.py. No network, no Breeze, no secrets; every project is a small synthetic one in a temporary folder.

Your two files are rebuilt as MINI versions in the shape they have after Step 33: workspace/main.py with the eleven pages, and core/fno_engine.py reduced to the one function the patch touches, written exactly as your
file has it (the pivot-table line included). Your own engine test (scripts/test_fno_engine_offline.py) is stood in for by a tiny script that exercises that function, and by a variant that FAILS once the change is
made, to prove the rollback. The patcher is run as a real program and the PATCHED engine is then run on data with missing values, repeated strikes and an unknown side, and must give what the original gives."""
import difflib
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PATCHER = HERE / "apply_step34.py"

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s34p_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()

MINI_MAIN = '''"""Breeze Workspace: the Streamlit entry point."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported
import streamlit as st                                              # noqa: E402
from workspace import nav, ui                                       # noqa: E402
from workspace.views import data_health, evidence, fno_move, fno_overview, intraday, screener, signal_lab, stock360, strategy, swing_check, watchlist   # noqa: E402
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
             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]
'''
MINI_ENGINE = '''"""mini core/fno_engine.py (the function the Step 34 patch touches, as it is in the user's file)"""
import pandas as pd


def other_function():
    return 1


def oi_by_strike(c: pd.DataFrame) -> pd.DataFrame:
    """Call and put open interest per strike (rows without a figure count as zero), sorted by strike."""
    if not len(c):
        return pd.DataFrame(columns=["call_oi", "put_oi"], dtype=float)
    p = c.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").reindex(columns=["CE", "PE"]).fillna(0.0)
    p.columns = ["call_oi", "put_oi"]
    return p.sort_index()
'''
ENGINE_TEST_OK = '''import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from core import fno_engine as E
c = pd.DataFrame({"strike": [100.0, 100.0, 110.0], "side": ["CE", "PE", "CE"], "oi": [5.0, 7.0, 9.0]})
p = E.oi_by_strike(c)
assert list(p.index) == [100.0, 110.0] and p.loc[100.0, "put_oi"] == 7.0 and p.loc[110.0, "call_oi"] == 9.0 and p.loc[110.0, "put_oi"] == 0.0
print("All 3 checks passed.")
'''
ENGINE_TEST_STRICT = ENGINE_TEST_OK.replace('print("All 3 checks passed.")', 'src = (Path(__file__).resolve().parents[1] / "core" / "fno_engine.py").read_text()\nassert "pivot_table" in src, "the engine no longer uses its original definition"\nprint("All 4 checks passed.")')
ENGINE_TEST_BROKEN_BEFORE = 'import sys\nprint("something is already wrong")\nsys.exit(1)\n'
def make_project(name, crlf=False, main=MINI_MAIN, engine=MINI_ENGINE, engine_test=ENGINE_TEST_OK, new_files=True, skip=()):
    root = folder(name)
    for d in ("scripts", "core", "workspace/views", "data"): (root / d).mkdir(parents=True, exist_ok=True)
    for rel, text in (("workspace/main.py", main), ("core/fno_engine.py", engine)):
        if rel in skip: continue
        (root / rel).write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    for rel in ("workspace/__init__.py", "workspace/views/__init__.py", "core/__init__.py"): (root / rel).write_text("")
    if engine_test is not None: (root / "scripts" / "test_fno_engine_offline.py").write_text(engine_test)
    if new_files:
        for rel in ("core/fno_features.py", "core/fno_data.py", "core/signal_lab.py", "workspace/views/signal_lab_fno.py", "workspace/views/signal_lab.py", "workspace/views/_fno.py"):
            if rel not in skip: (root / rel).write_text("")
    shutil.copy(PATCHER, root / "scripts" / "apply_step34.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step34.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
TARGETS = ("workspace/main.py", "core/fno_engine.py")
def digest(root): return {rel: md5(root / rel) for rel in TARGETS if (root / rel).exists()}
def ops(old, new):
    o, n = old.splitlines(), new.splitlines()
    return [(t, o[i1:i2], n[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if t != "equal"]

# ================================================================ 1. the normal run
P1 = make_project("p1"); before = digest(P1)
code1, out1 = patch(P1)
check("THE PATCH SUCCEEDS on both files: each reported as changed with its backup; 'Import check passed'; and 'Engine test passed before and after the change' (your own engine test is run on both sides of the engine change); exit 0", lambda: code1 == 0 and out1.count("Changed ") == 2 and "Changed workspace/main.py" in out1 and "Changed core/fno_engine.py" in out1 and "Import check passed" in out1 and "Engine test passed before and after the change: All 3 checks passed." in out1 and len(list((P1 / "data/backups/step34").glob("*.bak"))) == 2)
check("THE BACKUPS ARE BYTE-IDENTICAL to the originals, so restoring is a copy", lambda: sorted(md5(p) for p in (P1 / "data/backups/step34").glob("*.bak")) == sorted(before.values()))
after = digest(P1)
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', nothing changed, no new backups", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups/step34").glob("*.bak"))) == 2)
check("the patched files are valid Python", lambda: all(compile((P1 / r).read_text(), r, "exec") for r in TARGETS))

# ================================================================ 2. main.py
pm = (P1 / "workspace/main.py").read_text()
om = ops(MINI_MAIN, pm)
check("MAIN.PY changed in exactly two places (the import line replaced, one entry inserted); the new page is listed in the import (twelve names, sorted, the trailing comment kept) and its entry sits just before Data Health, which is still last; neither is the default page",
      lambda: sorted(o[0] for o in om) == ["insert", "replace"] and "from workspace.views import data_health, evidence, fno_move, fno_overview, intraday, screener, signal_lab, signal_lab_fno, stock360, strategy, swing_check, watchlist   # noqa: E402" in pm
      and pm.index('("signal_lab_fno", signal_lab_fno.render, "Signal Lab F&O", ":material/science:", "signal-lab-fno", False)') < pm.index('("data_health"') and pm.index('("swing_check"') < pm.index('("signal_lab_fno"') and pm.count('("signal_lab_fno"') == 1 and pm.count(", True)") == 1)
check("every other entry of the page list is byte for byte unchanged", lambda: all(l in pm for l in MINI_MAIN.splitlines() if l.startswith('             ("')))

# ================================================================ 3. the engine: one line, same answers
pe = (P1 / "core/fno_engine.py").read_text()
oe = ops(MINI_ENGINE, pe)
check("THE ENGINE CHANGED IN EXACTLY ONE LINE (the pivot-table line is replaced by the groupby one); the function around it, its docstring, the other function and every other line are byte for byte the same", lambda: len(oe) == 1 and oe[0][0] == "replace" and len(oe[0][1]) == 1 and len(oe[0][2]) == 1 and "pivot_table" in oe[0][1][0] and 'groupby(["strike", "side"])' in oe[0][2][0] and pe.count("\n") == MINI_ENGINE.count("\n"))
def load_engine(root, tag):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"eng_{tag}", root / "core" / "fno_engine.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m
ORIG = folder("orig_engine"); (ORIG / "core").mkdir(); (ORIG / "core" / "fno_engine.py").write_text(MINI_ENGINE)
OLD, NEW = load_engine(ORIG, "old"), load_engine(P1, "new")
rng = np.random.default_rng(1)
diffs = 0
for _ in range(200):
    n = int(rng.integers(0, 14))
    c = pd.DataFrame({"strike": rng.choice([90.0, 95.0, 100.0, 105.0, 110.0, 120.0], size=n), "side": rng.choice(["CE", "PE", "CE", "PE", "XX"], size=n), "oi": rng.choice([0.0, 50.0, 100.0, 500.0, np.nan], size=n)})
    a, b = OLD.oi_by_strike(c), NEW.oi_by_strike(c)
    diffs += 0 if (a.shape == b.shape and list(a.columns) == list(b.columns) and (len(a) == 0 or (a.index.equals(b.index) and np.allclose(a.to_numpy(), b.to_numpy())))) else 1
check("THE PATCHED ENGINE GIVES EXACTLY WHAT THE ORIGINAL GIVES on 200 random chains (missing and empty open interest, repeated strikes, an unknown side, empty chains): the same strikes, columns and numbers every time", lambda: diffs == 0)

# ================================================================ 4. the engine line is optional
P2 = make_project("p2_noengine_line", engine=MINI_ENGINE.replace("pivot_table", "pivot_table_other"))
snapE = md5(P2 / "core/fno_engine.py")
code2b, out2b = patch(P2)
check("AN ENGINE WITHOUT THAT LINE (edited by hand, say) IS LEFT ALONE WITH A NOTE, and the page is still added: exit 0, main.py changed, the engine byte for byte unchanged, no engine test run (nothing was changed to test)", lambda: code2b == 0 and "Changed workspace/main.py" in out2b and "Changed core/fno_engine.py" not in out2b and "NOTE: core/fno_engine.py was left alone" in out2b and md5(P2 / "core/fno_engine.py") == snapE and "Engine test passed" not in out2b)
P3 = make_project("p3_noengine", skip=("core/fno_engine.py",))
code3, out3 = patch(P3)
check("A PROJECT WITH NO core/fno_engine.py AT ALL is refused (it is a needed file) and NOTHING is changed", lambda: code3 == 1 and "STOP. Nothing was changed." in out3 and "core/fno_engine.py is not there" in out3 and "pages" not in out3 and (P3 / "workspace/main.py").read_text() == MINI_MAIN)
P4 = make_project("p4_alreadyfast", engine=MINI_ENGINE.replace('p = c.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum")', 'p = c.groupby(["strike", "side"])["oi"].sum().unstack("side")'))
snap4 = md5(P4 / "core/fno_engine.py"); code4, out4 = patch(P4)
check("AN ENGINE THAT ALREADY HAS THE FASTER LINE is not touched and not reported as left alone: only main.py changes", lambda: code4 == 0 and "Changed core/fno_engine.py" not in out4 and "left alone" not in out4 and md5(P4 / "core/fno_engine.py") == snap4 and "Changed workspace/main.py" in out4)

# ================================================================ 5. the safety net
P5 = make_project("p5_rollback", engine_test=ENGINE_TEST_STRICT); snap5 = digest(P5)
code5, out5 = patch(P5)
check("ROLLBACK: if YOUR engine test passes before the change and no longer passes after it (here a test that insists on the original definition), BOTH files are put back byte for byte, it says why, and exits 1", lambda: code5 == 1 and "Your engine test no longer passes after the change" in out5 and "your original files were put back" in out5 and digest(P5) == snap5)
P6 = make_project("p6_baseline_broken", engine_test=ENGINE_TEST_BROKEN_BEFORE)
code6, out6 = patch(P6)
check("AN ENGINE TEST THAT ALREADY FAILS BEFORE THE CHANGE can not judge it: the files are patched and the output says to run it yourself", lambda: code6 == 0 and "your engine test did not pass even BEFORE the change" in out6 and "Changed core/fno_engine.py" in out6)
P7 = make_project("p7_notest", engine_test=None)
code7, out7 = patch(P7)
check("NO ENGINE TEST FILE: the files are patched and the output says the test was not run and why", lambda: code7 == 0 and "your engine test was not run (scripts/test_fno_engine_offline.py is not there)" in out7)
P8 = make_project("p8_skiptest", engine_test=ENGINE_TEST_STRICT)
code8, out8 = patch(P8, "--no-engine-test")
check("--no-engine-test skips it (the strict test would have rolled back, but is not run): patched, exit 0", lambda: code8 == 0 and "Changed core/fno_engine.py" in out8 and "Engine test passed" not in out8)
P9 = make_project("p9_import"); (P9 / "workspace/views/signal_lab_fno.py").write_text("import a_package_that_does_not_exist_anywhere\n"); snap9 = digest(P9)
code9, out9 = patch(P9)
check("IF THE NEW PAGE COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE (the wrong Python) the files are still patched and the output says which Python to use", lambda: code9 == 0 and "could not be imported even BEFORE" in out9 and "(.venv)" in out9 and digest(P9) != snap9)
P10 = make_project("p10_rollback_import"); snap10 = digest(P10)
(P10 / "scripts" / "apply_step34.py").write_text(PATCHER.read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: the page no longer imports'"), encoding="utf-8")
code10, out10 = patch(P10)
check("ROLLBACK ON AN IMPORT FAILURE: if the page imported before the change but not after, both files are put back byte for byte and it exits 1", lambda: code10 == 1 and "your original files were put back" in out10 and digest(P10) == snap10)

# ================================================================ 6. refusals change nothing
def refused(name, expect, **kw):
    root = make_project(name, **kw); snap = digest(root); code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and digest(root) == snap and not (root / "data/backups/step34").exists()
check("A MAIN.PY WITHOUT THE DATA_HEALTH ENTRY OR WITHOUT THE VIEWS IMPORT LINE is refused naming the file - and the engine is NOT changed either (nothing at all is changed on a refusal)", lambda: refused("r1", 'data_health.render, ...', main=MINI_MAIN.replace('("data_health", data_health.render', '("health", data_health.render')) and refused("r2", "from workspace.views import", main=MINI_MAIN.replace("from workspace.views import", "from workspace import views as v #")))
check("a missing main.py, or a missing NEW file (core/fno_features.py), is a plain STOP naming it", lambda: refused("r3", "workspace/main.py was not found", skip=("workspace/main.py",)) and refused("r4", "core/fno_features.py is not there", skip=("core/fno_features.py",)))
check("a main.py that would not compile after patching is refused with the file named", lambda: refused("r5", "workspace/main.py", main=MINI_MAIN + "\ndef broken(:\n"))
# ================================================================ 7. line endings, half-applied
P11 = make_project("p11_crlf", crlf=True); code11, _ = patch(P11)
P11u = make_project("p11_lf"); patch(P11u)
check("WINDOWS LINE ENDINGS: both files patched, every line ending still CR LF (none bare), and equal to the Unix result once the endings are normalised", lambda: code11 == 0 and all((P11 / r).read_bytes().count(b"\r\n") == (P11 / r).read_bytes().count(b"\n") for r in TARGETS) and all((P11 / r).read_bytes().replace(b"\r\n", b"\n") == (P11u / r).read_bytes() for r in TARGETS))
P12 = make_project("p12_bom", main="\ufeff" + MINI_MAIN); code12, _ = patch(P12)
check("a main.py saved with a byte-order mark is read and patched (the mark is dropped, the file stays valid)", lambda: code12 == 0 and compile((P12 / "workspace/main.py").read_text(encoding="utf-8"), "m", "exec") is not None)
P13 = make_project("p13_half"); patch(P13); (P13 / "workspace/main.py").write_bytes(MINI_MAIN.encode("utf-8")); code13, out13 = patch(P13)
check("A HALF-APPLIED STATE (the engine already faster, main.py not) finishes the job: only main.py is changed, and it says so", lambda: code13 == 0 and "Changed workspace/main.py" in out13 and "Changed core/fno_engine.py" not in out13 and '("signal_lab_fno", signal_lab_fno.render' in (P13 / "workspace/main.py").read_text())
src = PATCHER.read_text(encoding="utf-8")
check("THE PATCHER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets file, no database; the only programs it starts are Python itself (the import check and your own engine test)", lambda: all(w not in src for w in ("breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "place_order", "os.system")) and src.count("subprocess.run(") == 2 and src.count("sys.executable") == 2)
print(f"\nAll {passed} checks passed.")
