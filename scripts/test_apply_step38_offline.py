"""Offline test of scripts/apply_step38.py (the installer of the account row and the new Watchlist). No network, no Breeze, no secrets; every project is a small one in a temporary folder.

Each project is built from scripts/watchlist_stubs.py (stand-ins for the snapshot, tables, charts and list store), your REAL workspace/auth.py, authcore.py, theme.py, nav.py and the new account.py, passwords.py and
wordlist.py, thirteen stub pages, and a workspace/main.py that is YOUR main.py as it stood after Step 36 (the menu call inside try / except TypeError, the sign-in gate, the page list). The installer is run as a
real program; then the PATCHED main.py is run with Streamlit's own test runner and what it draws is checked: one line with 'Prices to ...', the Account menu and Sign out; the old two lines if the account module
is missing; and no change at all for a workspace without a password. Refusals must change nothing; a rollback is provoked by making the new modules fail to import AFTER the change."""
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import watchlist_stubs as STUBS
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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s38i_"))
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()

PAGES = [("watchlist", "Watchlist", "monitoring", "watchlist", True), ("screener", "Screener", "filter_alt", "screener", False), ("stock360", "Stock 360", "query_stats", "stock-360", False), ("fno_move", "F&O Move", "swap_vert", "fno-move", False),
         ("evidence", "Evidence", "fact_check", "evidence", False), ("intraday", "Intraday OI", "timeline", "intraday-oi", False), ("strategy", "Strategy Desk", "calculate", "strategy-desk", False), ("signal_lab", "Signal Lab", "psychology", "signal-lab", False),
         ("fno_overview", "F&O Overview", "dashboard", "fno-overview", False), ("swing_check", "Swing F&O Check", "rule", "swing-check", False), ("signal_lab_fno", "Signal Lab F&O", "science", "signal-lab-fno", False),
         ("stops_vwap", "Stops & VWAP", "straighten", "stops-vwap", False), ("data_health", "Data Health", "health_and_safety", "data-health", False)]
names = ", ".join(sorted(k for k, *_ in PAGES))
defs = ",\n             ".join(f'("{k}", {k}.render, "{t}", ":material/{i}:", "{p}", {d})' for k, t, i, p, d in PAGES)
MAIN = f'''"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported
import streamlit as st                                              # noqa: E402
st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")
from workspace import nav, theme, ui                                       # noqa: E402
from workspace.views import {names}   # noqa: E402
ui.inject_css()
theme.apply_compact()
from workspace import auth                                         # noqa: E402
auth.gate()                                                         # nothing below runs for a visitor who is not let in
PAGE_DEFS = [{defs}]
pages = []
for key, fn, title, icon, path, default in PAGE_DEFS:
    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)
    nav.register(key, page)
    pages.append(page)
try:
    nav_bar = theme.navigation(st, pages, position="top")
except TypeError:                                                   # an older Streamlit without a top navigation bar
    nav_bar = st.navigation(pages)
auth.sign_out_button()
ui.render_header(ui.load_snapshot())
nav_bar.run()
'''
OLD_TEST_LINE = 'check("ON THE CHART TAB WINDOW, PANELS AND OVERLAYS ARE ONE ROW (the first thing in the tab), the overlays opening from a small menu so they do not wrap; below it only the charts and the caption", lambda: type(ct[0]).__name__ == "Block" and {"wl_window", "wl_panels", "wl_overlays"} <= keys_in(ct[0]) and sum(type(x).__name__ == "ButtonGroup" for x in walk(chart_tab)) == 3 and sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in ct) == 3 and type(ct[-1]).__name__ == "Caption")'
SHIPPED = ["workspace/account.py", "workspace/passwords.py", "workspace/wordlist.py", "scripts/password_tool.py", "workspace/views/watchlist_kite.py", "core/watchlist_guard.py", "scripts/apply_step38.py"]
COPIED = ["workspace/auth.py", "workspace/authcore.py", "workspace/theme.py", "workspace/nav.py"]
OLD, NEW = "old-password-for-tests-12345", "tiger-vivid-copper-lemon"
def make_project(name, main=MAIN, crlf=False, skip=(), old_test=None, kite_text=None):
    root = TMP / name
    shutil.rmtree(root, ignore_errors=True)
    STUBS.write_project(root, with_original_watchlist=False)
    for k, *_ in PAGES: (root / "workspace" / "views" / f"{k}.py").write_text(f"import streamlit as st\ndef render():\n    st.write('page:{k}')\n")
    for rel in COPIED + SHIPPED:
        if rel in skip: continue
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, root / rel)
    if kite_text is not None: (root / "workspace" / "views" / "watchlist_kite.py").write_text(kite_text)
    (root / "workspace" / "main.py").write_bytes((main.replace("\n", "\r\n") if crlf else main).encode("utf-8"))
    (root / "data").mkdir(exist_ok=True)
    if old_test is not None: (root / "scripts" / "test_watchlist_kite_offline.py").write_bytes((old_test.replace("\n", "\r\n") if crlf else old_test).encode("utf-8"))
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step38.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def main_of(root): return root / "workspace" / "main.py"
def purge():
    for k in list(sys.modules):
        if k in ("core", "workspace") or k.startswith(("core.", "workspace.")): sys.modules.pop(k, None)
def run_main(root, login=True, seed_session=True):
    data = root / "data"
    os.environ["BZW_WORKSPACE_DATA"] = str(data)
    from importlib import import_module
    purge(); sys.path.insert(0, str(root))
    try:
        if login:
            core = import_module("workspace.authcore"); core.write_login(core.login_path(data), core.hash_password(OLD), 45, 8)
        elif (data / "auth").exists():
            shutil.rmtree(data / "auth")
        at = AppTest.from_file(str(main_of(root)), default_timeout=90)
        if login and seed_session: at.session_state["_bzw_auth"] = {"login_at": time.time() - 10, "last_seen": time.time() - 10}
        at.run()
    finally:
        sys.path.remove(str(root)); purge()
    return at
def walk(el):
    yield el
    for k in sorted(getattr(el, "children", {})):
        yield from walk(el.children[k])
def exc(at): return [e.value[:140] for e in at.exception]
def ops(old, new):
    o, n = old.splitlines(), new.splitlines()
    return [(t, o[i1:i2], n[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if t != "equal"]
def top_rows(at): return [x for x in at.main.children.values() if type(x).__name__ == "Block"]
def row_with(at, *wanted):
    """The first top-level block in which every wanted thing is found: 'popover', 'signout', 'prices'."""
    def has(b, w): return any((w == "popover" and getattr(x, "type", "") == "popover") or (w == "signout" and getattr(x, "key", "") == "bzw_signout") or (w == "prices" and "Prices to" in getattr(x, "value", "")) for x in walk(b))
    return next((b for b in top_rows(at) if all(has(b, w) for w in wanted)), None)
def page(at): return any(m.value == "page:watchlist" for m in at.markdown)

# ================================================================ 1. the install
P1 = make_project("p1"); before = main_of(P1).read_bytes()
code1, out1 = patch(P1)
pm = main_of(P1).read_text()
check("THE INSTALL SUCCEEDS: main.py reported as changed with its backup, 'Import check passed: the account row, the password module and the new Watchlist page load', exit 0, and the backup is byte-identical to the original", lambda: code1 == 0 and "Changed workspace/main.py" in out1 and "Import check passed" in out1 and [p.read_bytes() for p in (P1 / "data/backups/step38").glob("main.py.*.bak")] == [before])
o = ops(MAIN, pm)
check("MAIN.PY CHANGED IN EXACTLY ONE PLACE: the two lines  auth.sign_out_button() / ui.render_header(ui.load_snapshot())  are replaced by a  try: from workspace import account  except ImportError: <the old two lines>  else: account.top_row(ui)  block; every other line - the imports, the sign-in gate, the page list, the menu, nav_bar.run() - is byte for byte as it was",
      lambda: len(o) == 1 and o[0][0] == "replace" and o[0][1] == ["auth.sign_out_button()", "ui.render_header(ui.load_snapshot())"] and len(o[0][2]) == 7 and o[0][2][0] == "try:" and "except ImportError:" in o[0][2][2] and o[0][2][3:5] == ["    auth.sign_out_button()", "    ui.render_header(ui.load_snapshot())"] and o[0][2][5] == "else:" and o[0][2][6].startswith("    account.top_row(ui)")
      and pm.rstrip().endswith("nav_bar.run()") and "auth.gate()" in pm and compile(pm, "m", "exec") is not None)
after = md5(main_of(P1)); code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', main.py unchanged, no second backup", lambda: code2 == 0 and "Already applied" in out2 and md5(main_of(P1)) == after and len(list((P1 / "data/backups/step38").glob("main.py.*.bak"))) == 1)

# ================================================================ 2. the patched workspace runs
A1 = run_main(P1)
row = row_with(A1, "prices", "popover", "signout")
check("THE PATCHED main.py RUNS AND, SIGNED IN, DRAWS THE 'PRICES TO ...' LINE, THE ACCOUNT MENU AND SIGN OUT IN ONE ROW (one block holds all three, with three columns), THEN THE PAGE: no error, the menu is still the grouped top menu, and the page is the Watchlist", lambda: not exc(A1) and row is not None and len([c for c in row.children.values() if type(c).__name__ == "Column"]) == 3 and page(A1) and len(A1.get("popover")) == 1 and [b.label for b in A1.button].count("Sign out") == 1)
U1 = make_project("unpatched"); A_old = run_main(U1)
check("BEFORE THE PATCH THE SAME THREE THINGS ARE NOT IN ONE ROW (the old main.py draws Sign out and the 'Prices to ...' line separately and has no Account menu), WHICH IS WHAT THE PATCH IMPROVES", lambda: not exc(A_old) and row_with(A_old, "prices", "signout") is None and not A_old.get("popover") and page(A_old))
A_open = run_main(P1, login=False)
check("A WORKSPACE WITHOUT A PASSWORD IS UNCHANGED: no Account menu, no Sign out, the 'Prices to ...' line and the page", lambda: not exc(A_open) and any("Prices to" in m.value for m in A_open.markdown) and not A_open.get("popover") and not [b for b in A_open.button if b.label == "Sign out"] and page(A_open))
A_in = run_main(P1, seed_session=False)
check("THE SIGN-IN GATE STILL COMES FIRST: with a password set and nobody signed in, the sign-in form is shown and NOTHING of the row or the page (no Account menu, no 'Prices to ...', no page)", lambda: not exc(A_in) and any(t.key == "bzw_pw" for t in A_in.text_input) and not A_in.get("popover") and not any("Prices to" in m.value for m in A_in.markdown) and not page(A_in))
(P1 / "workspace" / "account.py").unlink()
A_fb = run_main(P1)
check("IF THE ACCOUNT MODULE IS EVER MISSING, MAIN.PY FALLS BACK TO THE OLD TWO LINES BY ITSELF (the workspace still opens): no error, Sign out and the 'Prices to ...' line are there, no Account menu, and the page is shown", lambda: not exc(A_fb) and any("Prices to" in m.value for m in A_fb.markdown) and [b.label for b in A_fb.button].count("Sign out") == 1 and not A_fb.get("popover") and page(A_fb))

# ================================================================ 3. refusals change nothing
def refused(name, expect, mutate=None, **kw):
    root = make_project(name, **kw)
    if mutate: mutate(root)
    snap = {p.name: md5(p) for p in (root / "workspace").glob("*.py")}
    code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and snap == {p.name: md5(p) for p in (root / "workspace").glob("*.py")} and not (root / "data/backups/step38").exists()
check("A main.py WITHOUT THE TWO LINES, WITH THEM NOT NEXT TO EACH OTHER, OR WITH THEM TWICE IS REFUSED NAMING THE LINES, and nothing changes", lambda: refused("r1", "were not found", main=MAIN.replace("auth.sign_out_button()\n", "")) and refused("r2", "were not found", main=MAIN.replace("auth.sign_out_button()\nui.render_header(ui.load_snapshot())", "auth.sign_out_button()\nst.write('x')\nui.render_header(ui.load_snapshot())")) and refused("r3", "found 2 times", main=MAIN + "auth.sign_out_button()\nui.render_header(ui.load_snapshot())\n"))
check("ANY MISSING NEW FILE (the account row, the password module, the word list, the tool, the new page, the safety-copy module) OR A STEP 37 PAGE WITHOUT SCROLL PANELS IS A PLAIN STOP NAMING IT", lambda: all(refused(f"r4_{i}", f"{rel} is not there", skip=(rel,)) for i, rel in enumerate(("workspace/account.py", "workspace/passwords.py", "workspace/wordlist.py", "scripts/password_tool.py", "workspace/views/watchlist_kite.py", "core/watchlist_guard.py")))
      and refused("r5", "still the Step 37 version", kite_text="def render():\n    pass\n"))
check("A MAIN.PY THAT WOULD NOT COMPILE AFTER PATCHING IS REFUSED, and a missing main.py is a plain stop", lambda: refused("r6", "workspace/main.py", main=MAIN + "\ndef broken(:\n") and refused("r7", "workspace/main.py was not found", mutate=lambda r: main_of(r).unlink()))

# ================================================================ 4. the safety net
P8 = make_project("rollback"); snap8 = md5(main_of(P8))
(P8 / "scripts" / "apply_step38.py").write_text((ROOT / "scripts" / "apply_step38.py").read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: the modules no longer import'"), encoding="utf-8")
code8, out8 = patch(P8)
check("ROLLBACK: IF THE NEW MODULES IMPORTED BEFORE THE CHANGE BUT NOT AFTER IT, main.py IS PUT BACK BYTE FOR BYTE, THE OUTPUT SAYS SO, EXIT 1", lambda: code8 == 1 and "your original files were put back" in out8 and md5(main_of(P8)) == snap8)
P9 = make_project("baseline_bad"); (P9 / "workspace" / "passwords.py").write_text("import a_package_that_does_not_exist_anywhere\n")
code9, out9 = patch(P9)
check("IF THE NEW MODULES COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE, THE INSTALL STILL GOES AHEAD WITH A NOTE THAT MAIN.PY FALLS BACK BY ITSELF AND WHICH PYTHON TO USE ('the one with (.venv) in the prompt') - and that fallback is exactly what happens when the workspace is opened", lambda: code9 == 0 and "could not be imported even BEFORE" in out9 and "falls back to the old two lines by itself" in out9 and "(.venv)" in out9 and (lambda a: not exc(a) and [b.label for b in a.button].count("Sign out") == 1 and not a.get("popover") and page(a))(run_main(P9)))
P10 = make_project("skip"); code10, out10 = patch(P10, "--no-import-check")
check("--no-import-check SKIPS THE IMPORT TEST AND SAYS SO", lambda: code10 == 0 and "import check was skipped" in out10)
P11 = make_project("crlf", crlf=True); code11, _ = patch(P11)
b11 = main_of(P11).read_bytes()
P11u = make_project("lf"); patch(P11u)
check("WINDOWS LINE ENDINGS: main.py is patched, every line ending is still CR LF (none bare), and the file equals the Unix result once the endings are normalised", lambda: code11 == 0 and b11.count(b"\r\n") == b11.count(b"\n") and b11.replace(b"\r\n", b"\n") == main_of(P11u).read_bytes())

# ================================================================ 5. the one check of the Step 37 test
OLD_TEST = "import sys\nA = None\nchart_tab = A\nct = []\n" + OLD_TEST_LINE + "\nprint('done')\n"
P12 = make_project("oldtest", old_test=OLD_TEST); tsnap = (P12 / "scripts" / "test_watchlist_kite_offline.py").read_bytes()
code12, out12 = patch(P12)
t12 = (P12 / "scripts" / "test_watchlist_kite_offline.py").read_text()
check("THE ONE CHECK OF YOUR STEP 37 TEST THAT ASSERTED THE OLD CHART-TAB LAYOUT IS UPDATED (the charts are looked for anywhere in the tab, and the last thing in it is now the scroll panel, a Block, not the caption); everything else in the test file is unchanged; the original is kept in data/backups/step38/",
      lambda: code12 == 0 and 'for x in walk(chart_tab)) == 3 and type(ct[-1]).__name__ == "Block")' in t12 and 'for x in ct) == 3 and type(ct[-1]).__name__ == "Caption")' not in t12 and t12.replace('sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in walk(chart_tab)) == 3 and type(ct[-1]).__name__ == "Block")', 'sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in ct) == 3 and type(ct[-1]).__name__ == "Caption")') == tsnap.decode() and [p.read_bytes() for p in (P12 / "data/backups/step38").glob("test_watchlist_kite_offline.py.*.bak")] == [tsnap])
code12b, out12b = patch(P12)
check("RUN AGAIN: nothing more to do ('Already applied'), the test file untouched", lambda: code12b == 0 and "Already applied" in out12b and (P12 / "scripts" / "test_watchlist_kite_offline.py").read_text() == t12)
P13 = make_project("oldtest_other", old_test="print('a different test file')\n"); code13, out13 = patch(P13)
check("A STEP 37 TEST FILE WITHOUT THAT CHECK (changed by hand) IS LEFT ALONE WITH A NOTE, and main.py is still patched", lambda: code13 == 0 and "was not found, so that test was left alone" in out13 and (P13 / "scripts" / "test_watchlist_kite_offline.py").read_text() == "print('a different test file')\n" and "account.top_row(ui)" in main_of(P13).read_text())
P14 = make_project("oldtest_crlf", old_test=OLD_TEST, crlf=True); code14, _ = patch(P14)
b14 = (P14 / "scripts" / "test_watchlist_kite_offline.py").read_bytes()
check("THE TEST FILE KEEPS ITS WINDOWS LINE ENDINGS WHEN UPDATED", lambda: code14 == 0 and b14.count(b"\r\n") == b14.count(b"\n") and b"walk(chart_tab)) == 3" in b14)
src = (ROOT / "scripts" / "apply_step38.py").read_text(encoding="utf-8")
check("THE INSTALLER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets file, no database; the only program it starts is Python itself (the import check); it touches only main.py, the one old test and the backup folder - never your lists, your login file or your password", lambda: all(w not in src for w in ("breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "login.json", "watchlists.json", "place_order", "os.system")) and src.count("subprocess.run(") == 1 and src.count("os.replace(") == 1)
print(f"\nAll {passed} checks passed.")
