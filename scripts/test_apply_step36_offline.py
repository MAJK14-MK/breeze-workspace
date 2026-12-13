"""Offline test of scripts/apply_step36.py. No network, no Breeze, no secrets; every project is a small synthetic one in a temporary folder.

Your main.py is rebuilt as a MINI version in the shape it has after Step 35 (thirteen pages, the sign-in gate, the page-building loop, the top menu). The project around it is REAL ENOUGH TO RUN: thirteen stub
pages, a stub nav/ui/auth, and the real theme module, so after patching, the patched main.py is run with Streamlit's own test harness and the test checks what it built (a grouped menu; the compact style injected
once; a fallback to the plain row if Streamlit refuses groups). The refusal cases must change nothing at all; a rollback is provoked by making the module fail to import AFTER the change."""
import difflib
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SANDBOX = HERE.parent
PATCHER = HERE / "apply_step36.py"
from streamlit.testing.v1 import AppTest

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s36p_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()

PAGES = [("watchlist", "Watchlist", "monitoring", "watchlist", True), ("screener", "Screener", "filter_alt", "screener", False), ("stock360", "Stock 360", "query_stats", "stock-360", False), ("fno_move", "F&O Move", "swap_vert", "fno-move", False),
         ("evidence", "Evidence", "fact_check", "evidence", False), ("intraday", "Intraday OI", "timeline", "intraday-oi", False), ("strategy", "Strategy Desk", "calculate", "strategy-desk", False), ("signal_lab", "Signal Lab", "psychology", "signal-lab", False),
         ("fno_overview", "F&O Overview", "dashboard", "fno-overview", False), ("swing_check", "Swing F&O Check", "rule", "swing-check", False), ("signal_lab_fno", "Signal Lab F&O", "science", "signal-lab-fno", False),
         ("stops_vwap", "Stops & VWAP", "straighten", "stops-vwap", False), ("data_health", "Data Health", "health_and_safety", "data-health", False)]
names = sorted(k for k, *_ in PAGES)
defs = ",\n             ".join(f'("{k}", {k}.render, "{t}", ":material/{i}:", "{p}", {d})' for k, t, i, p, d in PAGES)
MAIN = f'''"""Breeze Workspace: the Streamlit entry point."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported
import streamlit as st                                              # noqa: E402
st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")
from workspace import nav, ui                                       # noqa: E402
from workspace.views import {", ".join(names)}   # noqa: E402
ui.inject_css()
from workspace import auth                                         # noqa: E402
auth.gate()                                                         # nothing below runs for a visitor who is not let in
PAGE_DEFS = [{defs}]
pages = []
for key, fn, title, icon, path, default in PAGE_DEFS:
    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)
    nav.register(key, page)
    pages.append(page)
nav_bar = st.navigation(pages, position="top")
nav_bar.run()
'''
NAV = "REGISTRY = {}\ndef register(key, page): REGISTRY[key] = page\n"
UI = '''import os
import streamlit as st
def inject_css():
    """Stand-in for the project's own ui.inject_css; it also spies on st.navigation so the test can see what the menu was built from."""
    if not getattr(st.navigation, "_spy", False):
        real = st.navigation
        def spy(pages, **kw):
            st.session_state["nav_arg"] = ("dict:" + ",".join(pages)) if isinstance(pages, dict) else "list"
            if os.environ.get("TEST_NO_GROUPS") == "1" and isinstance(pages, dict):
                raise TypeError("no groups in this Streamlit")
            return real(pages, **kw)
        spy._spy = True
        st.navigation = spy
'''
AUTH = "def gate(): pass\n"
def view(name): return f"import streamlit as st\ndef render():\n    st.write('page:{name}')\n"
def make_project(name, crlf=False, main=MAIN, new_files=True, skip=(), theme_text=None):
    root = folder(name)
    for d in ("scripts", "core", "workspace/views", "data"): (root / d).mkdir(parents=True, exist_ok=True)
    if "workspace/main.py" not in skip:
        (root / "workspace" / "main.py").write_bytes((main.replace("\n", "\r\n") if crlf else main).encode("utf-8"))
    for rel in ("workspace/__init__.py", "workspace/views/__init__.py", "core/__init__.py"): (root / rel).write_text("")
    (root / "workspace" / "nav.py").write_text(NAV); (root / "workspace" / "ui.py").write_text(UI); (root / "workspace" / "auth.py").write_text(AUTH)
    for k, *_ in PAGES: (root / "workspace" / "views" / f"{k}.py").write_text(view(k))
    if new_files:
        for rel in ("workspace/theme.py", "core/launcher.py", "core/secrets_file.py", "scripts/go.py"):
            if rel not in skip: shutil.copy(SANDBOX / rel, root / rel)
        if "Breeze.bat" not in skip: shutil.copy(SANDBOX / "Breeze.bat", root / "Breeze.bat")
        if theme_text is not None: (root / "workspace" / "theme.py").write_text(theme_text)
    shutil.copy(PATCHER, root / "scripts" / "apply_step36.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step36.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def digest(root): return md5(root / "workspace" / "main.py") if (root / "workspace" / "main.py").exists() else None
def ops(old, new):
    o, n = old.splitlines(), new.splitlines()
    return [(t, o[i1:i2], n[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if t != "equal"]
def purge():
    for k in list(sys.modules):
        if k in ("core", "workspace") or k.startswith(("core.", "workspace.")): sys.modules.pop(k, None)
def run_main(root, env=None):
    for k, v in (env or {}).items(): os.environ[k] = v
    purge(); sys.path.insert(0, str(root))
    try:
        at = AppTest.from_file(str(root / "workspace" / "main.py"), default_timeout=60)
        at.run()
    finally:
        sys.path.remove(str(root)); purge()
        for k in (env or {}): os.environ.pop(k, None)
    return at

# ================================================================ 1. the normal run
P1 = make_project("p1"); before = digest(P1)
code1, out1 = patch(P1)
pm = (P1 / "workspace/main.py").read_text()
check("THE PATCH SUCCEEDS: main.py reported as changed with its backup, 'Import check passed: the theme module loads', exit 0, one backup that is byte-identical to the original", lambda: code1 == 0 and "Changed workspace/main.py" in out1 and "Import check passed: the theme module loads." in out1 and [md5(p) for p in (P1 / "data/backups/step36").glob("*.bak")] == [before])
o = ops(MAIN, pm)
check("MAIN.PY CHANGED IN EXACTLY THREE LINES AND NOTHING ELSE: 'from workspace import nav, theme, ui' (the trailing comment kept), 'ui.inject_css()' followed by 'theme.apply_compact()', and the menu line now 'nav_bar = theme.navigation(st, pages, position=\"top\")'; the other import (auth), the sign-in gate, the page list, the loop are byte for byte as they were",
      lambda: len(o) == 3 and sorted(x[0] for x in o) == ["insert", "replace", "replace"] and [x[2] for x in o if x[0] == "insert"] == [["theme.apply_compact()"]] and "from workspace import nav, theme, ui                                       # noqa: E402" in pm and "ui.inject_css()\ntheme.apply_compact()\n" in pm and 'nav_bar = theme.navigation(st, pages, position="top")' in pm and "st.navigation(" not in pm.replace("theme.navigation(", "")
      and "from workspace import auth                                         # noqa: E402\nauth.gate()" in pm and all(l in pm for l in MAIN.splitlines() if l.startswith('             ("')))
after = digest(P1)
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', main.py unchanged, no second backup", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups/step36").glob("*.bak"))) == 1)

# ================================================================ 2. the patched app really runs
U = run_main(make_project("run_unpatched"))
R = run_main(P1)
check("BEFORE THE PATCH THE MENU IS THE PLAIN ROW; AFTER IT THE PATCHED main.py RUNS WITHOUT ERROR, THE MENU IS BUILT FROM THE FIVE GROUPS (Market, F&O, Intraday, Research, System), THE COMPACT STYLE IS INJECTED EXACTLY ONCE, THE SIGN-IN GATE STILL RUNS FIRST, AND THE DEFAULT PAGE (Watchlist) RENDERS",
      lambda: not U.exception and U.session_state["nav_arg"] == "list" and not R.exception and R.session_state["nav_arg"] == "dict:Market,F&O,Intraday,Research,System" and sum("<style>" in m.value for m in R.markdown) == 1 and any(m.value == "page:watchlist" for m in R.markdown))
R2 = run_main(P1, env={"BZW_COMPACT": "0"})
R3 = run_main(P1, env={"TEST_NO_GROUPS": "1"})
check("BZW_COMPACT=0 REMOVES THE STYLE BUT KEEPS THE APP RUNNING; A STREAMLIT THAT REFUSES GROUPS FALLS BACK TO THE PLAIN ROW AND THE APP STILL STARTS", lambda: not R2.exception and not any("<style>" in m.value for m in R2.markdown) and any(m.value == "page:watchlist" for m in R2.markdown) and not R3.exception and R3.session_state["nav_arg"] == "list" and any(m.value == "page:watchlist" for m in R3.markdown))

# ================================================================ 3. refusals change nothing
def refused(name, expect, **kw):
    root = make_project(name, **kw); snap = digest(root); code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and digest(root) == snap and not (root / "data/backups/step36").exists()
check("EACH LINE THE PATCH CHANGES MUST EXIST EXACTLY ONCE: a missing import line, a missing ui.inject_css() line, a missing menu line, the menu line twice are all refused naming the line; nothing changed", lambda: refused("r1", "from workspace import nav, ui", main=MAIN.replace("from workspace import nav, ui", "from workspace import nav")) and refused("r2", "ui.inject_css()", main=MAIN.replace("ui.inject_css()", "ui.inject_css(); pass"))
      and refused("r3", "st.navigation(pages", main=MAIN.replace('nav_bar = st.navigation(pages, position="top")', 'nav_bar = st.navigation(pages)')) and refused("r4", "found 2 times", main=MAIN.replace("nav_bar.run()", 'nav_bar = st.navigation(pages, position="top")\nnav_bar.run()')))
half = MAIN.replace("from workspace import nav, ui ", "from workspace import nav, theme, ui ")
check("A MAIN.PY WITH SOME BUT NOT ALL OF THE EDITS (changed by hand) IS REFUSED WITH THE WAY OUT (restore from the backup or git), not patched on top", lambda: refused("r5", "SOME of the Step 36 edits but not all", main=half))
check("A MISSING main.py, OR ANY MISSING NEW FILE (the theme, the launcher modules, go.py, Breeze.bat) IS A PLAIN STOP NAMING IT; nothing changed", lambda: refused("r6", "workspace/main.py was not found", skip=("workspace/main.py",)) and all(refused(f"r7_{i}", f"{rel} is not there", skip=(rel,)) for i, rel in enumerate(("workspace/theme.py", "core/launcher.py", "core/secrets_file.py", "scripts/go.py", "Breeze.bat"))))
check("A MAIN.PY THAT WOULD NOT COMPILE AFTER PATCHING IS REFUSED WITH THE FILE NAMED", lambda: refused("r8", "workspace/main.py", main=MAIN + "\ndef broken(:\n"))

# ================================================================ 4. the safety net
P4 = make_project("p4_import", theme_text="import a_package_that_does_not_exist_anywhere\n"); snap4 = digest(P4)
code4, out4 = patch(P4)
check("IF THE THEME MODULE COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE (the wrong Python) THE FILE IS STILL PATCHED AND THE OUTPUT SAYS WHICH PYTHON TO USE ('the one with (.venv) in the prompt')", lambda: code4 == 0 and "could not be imported even BEFORE" in out4 and "(.venv)" in out4 and digest(P4) != snap4)
P5 = make_project("p5_rollback"); snap5 = digest(P5)
(P5 / "scripts" / "apply_step36.py").write_text(PATCHER.read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: the module no longer imports'"), encoding="utf-8")
code5, out5 = patch(P5)
check("ROLLBACK: IF THE MODULE IMPORTED BEFORE THE CHANGE BUT NOT AFTER IT, main.py IS PUT BACK BYTE FOR BYTE, THE OUTPUT SAYS SO, EXIT 1", lambda: code5 == 1 and "your original main.py was put back" in out5 and digest(P5) == snap5)
P6 = make_project("p6_skip", theme_text="import a_package_that_does_not_exist_anywhere\n"); code6, out6 = patch(P6, "--no-import-check")
check("--no-import-check SKIPS THE IMPORT TEST AND SAYS SO", lambda: code6 == 0 and "import check was skipped" in out6)
P7 = make_project("p7_crlf", crlf=True); code7, _ = patch(P7)
P7u = make_project("p7_lf"); patch(P7u)
check("WINDOWS LINE ENDINGS: main.py is patched, every line ending is still CR LF (none bare), and the file equals the Unix result once the endings are normalised", lambda: code7 == 0 and (P7 / "workspace/main.py").read_bytes().count(b"\r\n") == (P7 / "workspace/main.py").read_bytes().count(b"\n") and (P7 / "workspace/main.py").read_bytes().replace(b"\r\n", b"\n") == (P7u / "workspace/main.py").read_bytes())
P8 = make_project("p8_bom", main="\ufeff" + MAIN); code8, _ = patch(P8)
check("A MAIN.PY SAVED WITH A BYTE-ORDER MARK IS READ AND PATCHED (the mark is dropped, the file stays valid)", lambda: code8 == 0 and compile((P8 / "workspace/main.py").read_text(encoding="utf-8"), "m", "exec") is not None)
src = PATCHER.read_text(encoding="utf-8")
check("THE PATCHER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets file, no database; the only program it starts is Python itself (the import check); it touches only main.py", lambda: all(w not in src for w in ("breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "place_order", "os.system")) and src.count("subprocess.run(") == 1 and src.count("os.replace(") == 1 and src.count("write_bytes(") == 3)
print(f"\nAll {passed} checks passed.")
