"""Offline test of scripts/apply_step37.py (the installer of the new Watchlist) and scripts/check_watchlist_live.py (the check on your real data). No network, no Breeze, no secrets; every project is a temporary one.

Each project is built from scripts/watchlist_stubs.py: stand-ins for your tables, charts, store and snapshot, plus YOUR ORIGINAL watchlist page (the 179 lines you attached) as workspace/views/watchlist.py. The installer
runs on it as a real program; then the switched page is RUN with Streamlit's test runner, and the new page is made to fail in several ways (an error while drawing, a file that will not import) to prove that your
original page is shown instead, that the retry button works, and that BZW_WATCHLIST=classic forces the original. Refusals must change nothing; a rollback is provoked by making the import check fail AFTER the change."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s37a_"))
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
SHIPPED = ["workspace/views/watchlist_kite.py", "core/watchlist_guard.py", "scripts/watchlist_tools.py", "scripts/check_watchlist_live.py", "scripts/apply_step37.py"]
ORIG = STUBS.ORIGINAL_WATCHLIST
def make_project(name, original=ORIG, crlf=False, skip=(), classic=None):
    root = TMP / name
    shutil.rmtree(root, ignore_errors=True)
    STUBS.write_project(root, with_original_watchlist=False)
    text = original.replace("\n", "\r\n") if crlf else original
    (root / "workspace" / "views" / "watchlist.py").write_bytes(text.encode("utf-8"))
    for rel in SHIPPED:
        if rel in skip: continue
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, root / rel)
    if classic is not None: (root / "workspace" / "views" / "watchlist_classic.py").write_bytes(classic if isinstance(classic, bytes) else classic.encode("utf-8"))
    (root / "data").mkdir(exist_ok=True)
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step37.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def wl(root): return root / "workspace" / "views" / "watchlist.py"
def classic(root): return root / "workspace" / "views" / "watchlist_classic.py"
def digest(root): return md5(wl(root))
def purge():
    for k in list(sys.modules):
        if k in ("core", "workspace") or k.startswith(("core.", "workspace.")): sys.modules.pop(k, None)
def run_page(root, state=None, env=None, at=None, action=None):
    for k, v in (env or {}).items(): os.environ[k] = v
    os.environ["BZW_WORKSPACE_DATA"] = str(root / "data")
    purge(); sys.path.insert(0, str(root))
    try:
        if at is None:
            at = AppTest.from_string(f'import sys\nsys.path.insert(0, r"{root}")\nfrom workspace.views import watchlist\nwatchlist.render()\n', default_timeout=90)
            for k, v in (state or {}).items(): at.session_state[k] = v
        if action: action(at)
        at.run()
    finally:
        sys.path.remove(str(root)); purge()
        for k in (env or {}): os.environ.pop(k, None)
    return at
def exc(at): return [e.value[:120] for e in at.exception]
def is_kite(at): return any("class='wl-head'" in m.value for m in at.markdown) and "wl_quick_add" in {getattr(s, "key", None) for s in at.selectbox}
def is_classic(at): return len(at.metric) == 1 and any(getattr(s, "label", "") == "Selected instrument" for s in at.selectbox)

# ================================================================ 1. the stand-ins really run YOUR original page
P0 = make_project("orig_only")
A0 = run_page(P0)
check("THE STAND-INS RUN YOUR ORIGINAL PAGE (the 179 lines you attached) WITHOUT ERROR AND REPRODUCE YOUR SCREENSHOT: the same two selectboxes (List, Selected instrument), the same 'NIFTY · Nifty 50  25,921.80  +0.79%' metric, the same three tabs - so the stand-ins are a fair model of the modules the page calls",
      lambda: not exc(A0) and is_classic(A0) and A0.metric[0].value == "25,921.80" and A0.metric[0].delta == "+0.79%" and A0.metric[0].label == "NIFTY · Nifty 50" and [t.label for t in A0.tabs] == ["Chart", "Indicators", "F&O"] and ORIG.count("\n") == 179)

# ================================================================ 2. the install
P1 = make_project("p1"); before = ORIG.encode("utf-8")
code1, out1 = patch(P1)
check("THE INSTALL SUCCEEDS: 'Kept your original page as workspace/views/watchlist_classic.py', 'Changed workspace/views/watchlist.py', 'Import check passed', exit 0", lambda: code1 == 0 and "Kept your original page as workspace/views/watchlist_classic.py" in out1 and "Changed workspace/views/watchlist.py" in out1 and "Import check passed" in out1)
check("YOUR ORIGINAL PAGE IS KEPT BYTE FOR BYTE TWICE (workspace/views/watchlist_classic.py and one copy in data/backups/step37/), and watchlist.py is now the small switch", lambda: classic(P1).read_bytes() == before and [p.read_bytes() for p in (P1 / "data/backups/step37").glob("*.bak")] == [before] and "Step 37: the Kite-style layout" in wl(P1).read_text() and wl(P1).read_text().count("\n") < 40)
after = digest(P1)
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', nothing changed, no second backup", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups/step37").glob("*.bak"))) == 1 and classic(P1).read_bytes() == before)
A1 = run_page(P1)
check("THE SWITCHED PAGE SHOWS THE NEW LAYOUT: no error, the header line and the search box are there, your original page's 'Selected instrument' box and metric are not", lambda: not exc(A1) and is_kite(A1) and not is_classic(A1) and not A1.warning)
check("THE LISTS ARE STILL THE SAME FILE: the new page writes the same data/workspace/watchlists.json, where the original page would have", lambda: (P1 / "data" / "workspace" / "watchlists.json").exists() and json.loads((P1 / "data" / "workspace" / "watchlists.json").read_text())["lists"]["Default"][:2] == ["NIFTY", "CNXBAN"])

# ================================================================ 3. when the new page fails, your original is shown
def break_kite(root, how):
    p = root / "workspace" / "views" / "watchlist_kite.py"
    t = p.read_text()
    if how == "raise": t = t.replace("def render():\n    view = ui.load_snapshot()", "def render():\n    st.write('partly drawn')\n    raise RuntimeError('boom while drawing')\n    view = ui.load_snapshot()")
    elif how == "syntax": t = t + "\ndef broken(:\n"
    elif how == "import": t = t.replace("import html\n", "import html\nimport a_module_that_does_not_exist_anywhere\n", 1)
    assert t != p.read_text()
    p.write_text(t)
good_kite = (ROOT / "workspace/views/watchlist_kite.py").read_text()
P2 = make_project("fail_raise"); patch(P2); break_kite(P2, "raise")
A2 = run_page(P2)
check("IF THE NEW PAGE RAISES AN ERROR WHILE DRAWING, YOUR ORIGINAL PAGE IS SHOWN INSTEAD: a warning says what happened ('RuntimeError: boom while drawing') and that your lists are not affected, the partly drawn text is gone, the original's metric and tabs are there, there is no error on screen, and a 'Try the new layout again' button is offered",
      lambda: not exc(A2) and is_classic(A2) and any("RuntimeError: boom while drawing" in w.value and "Your lists are not affected" in w.value for w in A2.warning) and not any("partly drawn" in m.value for m in A2.markdown) and "_wl_kite_retry" in {b.key for b in A2.button})
(P2 / "workspace/views/watchlist_kite.py").write_text(good_kite)
A2b = run_page(P2, at=A2, action=lambda a: a.button(key="_wl_kite_retry").click())
check("'TRY THE NEW LAYOUT AGAIN' WORKS: with the new page fixed, pressing it clears the warning and shows the new layout (a page that is still broken just falls back again)", lambda: not exc(A2b) and is_kite(A2b) and not is_classic(A2b) and not A2b.warning)
P3 = make_project("fail_syntax"); patch(P3); break_kite(P3, "syntax")
A3 = run_page(P3)
P4 = make_project("fail_import"); patch(P4); break_kite(P4, "import")
A4 = run_page(P4)
check("A NEW PAGE THAT WILL NOT EVEN LOAD (a syntax error in the file, or an import that fails) FALLS BACK TOO - the failure happens when the page is loaded, not when it is drawn, which is why the switch loads it only when it is needed: your original page is shown with the reason in the warning", lambda: not exc(A3) and is_classic(A3) and any("SyntaxError" in w.value for w in A3.warning) and not exc(A4) and is_classic(A4) and any("ModuleNotFoundError" in w.value and "a_module_that_does_not_exist_anywhere" in w.value for w in A4.warning))
P5 = make_project("force_classic"); patch(P5)
A5 = run_page(P5, env={"BZW_WATCHLIST": "classic"})
check("BZW_WATCHLIST=classic SHOWS YOUR ORIGINAL PAGE ALWAYS (no warning, no retry button), and the new page is not even loaded", lambda: not exc(A5) and is_classic(A5) and not A5.warning and "_wl_kite_retry" not in {b.key for b in A5.button})
P5b = make_project("fail_raise_both"); patch(P5b); break_kite(P5b, "raise")
(P5b / "workspace" / "views" / "watchlist_classic.py").write_text((P5b / "workspace" / "views" / "watchlist_classic.py").read_text().replace("def render():\n    view = ui.load_snapshot()", "def render():\n    raise ValueError('classic also broken')\n    view = ui.load_snapshot()"))
A5b = run_page(P5b)
check("IF BOTH PAGES ARE BROKEN THE ERROR IS SHOWN, NOT HIDDEN (and there is no endless reload): the original page's own error reaches the screen", lambda: any("classic also broken" in e for e in exc(A5b)))

# ================================================================ 4. what it refuses to do
def refused(name, expect, mutate=None, **kw):
    root = make_project(name, **kw)
    if mutate: mutate(root)
    snap = {p.name: md5(p) for p in (root / "workspace" / "views").glob("*.py")}
    code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and snap == {p.name: md5(p) for p in (root / "workspace" / "views").glob("*.py")} and not (root / "data/backups/step37").exists()
check("IT ONLY GOES AHEAD ON YOUR ORIGINAL PAGE: a watchlist.py whose opening line was changed, or that has no render(), is refused ('does not look like the original Watchlist page'), and nothing changes", lambda: refused("r1", "does not look like the original Watchlist page", original=ORIG.replace("The Watchlist page: a compact table on the left", "My own watchlist")) and refused("r2", "does not look like the original Watchlist page", original=ORIG.replace("def render():", "def show():")))
check("AN EXISTING watchlist_classic.py THAT IS DIFFERENT IS NEVER OVERWRITTEN: refused with the way out; an existing one that is IDENTICAL (left by an interrupted run) is fine and the install goes ahead", lambda: refused("r3", "already exists and is DIFFERENT", classic="# some other file\n") and (lambda root: patch(root)[0] == 0 and classic(root).read_bytes() == ORIG.encode("utf-8"))(make_project("r4", classic=ORIG.encode("utf-8"))))
check("ANY MISSING NEW FILE (the new page, the safety-copy module, the tools, the live check) IS A PLAIN STOP NAMING IT", lambda: all(refused(f"r5_{i}", f"{rel} is not there", skip=(rel,)) for i, rel in enumerate(["workspace/views/watchlist_kite.py", "core/watchlist_guard.py", "scripts/watchlist_tools.py", "scripts/check_watchlist_live.py"])) and refused("r6", "workspace/views/watchlist.py was not found", mutate=lambda r: wl(r).unlink()))
P7 = make_project("r7"); patch(P7); classic(P7).unlink(); snap7 = digest(P7)
code7, out7 = patch(P7)
check("THE SWITCH WITHOUT THE ORIGINAL COPY (watchlist_classic.py deleted) IS REPORTED, NOT 'FIXED': refused with the way to restore the original from data/backups/step37/", lambda: code7 == 1 and "watchlist_classic.py (your original page) is missing" in out7 and "data/backups/step37/" in out7 and digest(P7) == snap7)

# ================================================================ 5. the safety net
P8 = make_project("rollback"); snap8 = digest(P8)
(P8 / "scripts" / "apply_step37.py").write_text((ROOT / "scripts" / "apply_step37.py").read_text().replace("ok, msg = can_import(AFTER)", "ok, msg = False, 'simulated: the pages no longer import'"), encoding="utf-8")
code8, out8 = patch(P8)
check("ROLLBACK: IF THE PAGES IMPORTED BEFORE THE CHANGE BUT NOT AFTER IT, YOUR ORIGINAL watchlist.py IS PUT BACK BYTE FOR BYTE, THE COPY IT MADE IS REMOVED, THE OUTPUT SAYS SO AND IT EXITS 1", lambda: code8 == 1 and "your original watchlist.py was put back" in out8 and digest(P8) == snap8 and not classic(P8).exists())
P9 = make_project("baseline_bad"); break_kite(P9, "import")
code9, out9 = patch(P9)
A9 = run_page(P9)
check("IF THE NEW PAGE COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE, THE INSTALL STILL GOES AHEAD WITH A NOTE ('could not be imported even BEFORE the change ... the original is shown automatically') - and that is exactly what happens when the page is opened", lambda: code9 == 0 and "could not be imported even BEFORE" in out9 and "(.venv)" in out9 and not exc(A9) and is_classic(A9))
P10 = make_project("skip"); break_kite(P10, "import"); code10, out10 = patch(P10, "--no-import-check")
check("--no-import-check SKIPS THE IMPORT TEST AND SAYS SO", lambda: code10 == 0 and "import check was skipped" in out10)
P11 = make_project("crlf", crlf=True); code11, _ = patch(P11)
b11 = wl(P11).read_bytes()
check("WINDOWS LINE ENDINGS: your original is copied byte for byte (still CR LF) and the new switch is written with CR LF too (no bare LF)", lambda: code11 == 0 and classic(P11).read_bytes() == ORIG.replace("\n", "\r\n").encode("utf-8") and b11.count(b"\r\n") == b11.count(b"\n") and not exc(run_page(P11)))
src = (ROOT / "scripts" / "apply_step37.py").read_text(encoding="utf-8")
check("THE INSTALLER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets file, no database; the only program it starts is Python itself (the import check); it touches only workspace/views/watchlist.py, watchlist_classic.py and the backup folder", lambda: all(w not in src for w in ("breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "place_order", "os.system")) and src.count("subprocess.run(") == 1 and src.count("os.replace(") == 1 and "main.py" not in src.split('"""')[2])

# ================================================================ 6. the check on your real data
def live(root, env=None, page=None):
    (root / "tmp").mkdir(exist_ok=True)
    e = dict(os.environ, **{"BZW_WORKSPACE_DATA": str(root / "data"), "TMPDIR": str(root / "tmp"), "TEMP": str(root / "tmp"), "TMP": str(root / "tmp")}, **(env or {}))
    r = subprocess.run([sys.executable, str(root / "scripts" / "check_watchlist_live.py")] + (["--page", page] if page else []), capture_output=True, text=True, cwd=str(root), env=e)
    return r.returncode, r.stdout + r.stderr
PL = make_project("live"); patch(PL)
real = PL / "data" / "workspace" / "watchlists.json"; real.parent.mkdir(parents=True, exist_ok=True)
real.write_text(json.dumps({"lists": {"Default": ["NIFTY", "TCS", "INFY"], "Banks": ["SBIN"]}, "active": "Default"}, indent=4) + "\n", encoding="utf-8")      # a layout the store would REWRITE (other indent, key order, a final newline): any save to this file would change its bytes
snap_real = md5(real)
cl, ol = live(PL)
check("THE LIVE CHECK RUNS THE NEW PAGE ON A COPY AND REPORTS: exit 0, 'RESULT: OK', the active list and its table rows, the three tabs, the header line (the arrow spelled 'up', and the whole output plain ASCII so a Windows console that is redirected can print it), every view (Overview, Swing, Positional, F&O), every layout (Split, Wide, Table) and each symbol of the list ('all ok')", lambda: cl == 0 and "RESULT: OK" in ol and "Active list: Default | table rows: 3 | tabs: Chart, Indicators, F&O | header: NIFTY Nifty 50 25,921.80 up +0.79% Close of 2026-12-11" in ol and ol.isascii() and "\u25b2" not in ol and all(f"  view {v}: ok" in ol for v in ("Overview", "Swing", "Positional", "F&O")) and all(f"  layout {l}: ok" in ol for l in ("Split", "Wide", "Table")) and "symbols tried: NIFTY, TCS, INFY | all ok" in ol)
check("YOUR REAL LISTS FILE IS NEVER TOUCHED BY IT: the checksum is the same before and after (and the output says so), no safety-copy folder appeared next to it, the page worked on a copy elsewhere, and that temporary copy was deleted afterwards (nothing is left in the temporary folder)", lambda: md5(real) == snap_real and "Your real lists file was NOT touched" in ol and not (real.parent / "watchlist_backups").exists() and "bzw_live_" in ol and not list((PL / "tmp").glob("bzw_live_*")))
cc, oc = live(PL, page="classic")
check("--page classic CHECKS YOUR ORIGINAL PAGE THE SAME WAY (for comparison), with its header read from its metric elsewhere ('(not shown by this page)'), no layout lines, and the real file untouched", lambda: cc == 0 and "RESULT: OK" in oc and "header: (not shown by this page)" in oc and "  layout " not in oc and "every view and symbol tried" in oc and md5(real) == snap_real)
PB = make_project("live_bad"); patch(PB)
tp = PB / "workspace" / "tables.py"; tp.write_text(tp.read_text().replace("def indicator_rows(r):\n    return [", "def indicator_rows(r):\n    if r['symbol'] == 'TCS':\n        raise ValueError('bad indicator for TCS')\n    return ["))
rb = PB / "data" / "workspace" / "watchlists.json"; rb.parent.mkdir(parents=True); rb.write_text(real.read_text(), encoding="utf-8"); snapb = md5(rb)
cb, ob = live(PB)
check("A SYMBOL THAT BREAKS SOMETHING IS NAMED: with an error planted for TCS only, the check exits 1, says 'RESULT: PROBLEMS', names the symbol and the error ('symbol TCS: ERROR ... bad indicator for TCS'), still reports the others as fine, and still leaves the real file untouched", lambda: cb == 1 and "RESULT: PROBLEMS" in ob and "symbol TCS: ERROR" in ob and "bad indicator for TCS" in ob and "PROBLEM with: TCS" in ob and "Paste this output into the chat." in ob and md5(rb) == snapb)
PN = make_project("live_nodata"); patch(PN)
cn, on = live(PN, env={"STUB_SNAPSHOT": "missing"})
check("WITH NO SNAPSHOT THE CHECK SAYS SO IN THE WORKSPACE'S OWN WORDS AND EXITS 1 instead of reporting a false 'ok'; and with no lists file yet it creates none (it works on a copy)", lambda: cn == 1 and "The workspace has no data yet." in on and "RESULT: PROBLEMS" in on and not (PN / "data" / "workspace" / "watchlists.json").exists())
import check_watchlist_live as CL
fin = TMP / "fin"; fin.mkdir()
realf = fin / "w.json"; realf.write_text('{"a": 1}', encoding="utf-8")
lines_changed, lines_same, lines_prob = [], [], []
code_changed = CL._finish(lines_changed.append, [], "a-checksum-from-before-that-no-longer-matches", realf, fin / "tmp1")
code_same = CL._finish(lines_same.append, [], md5(realf), realf, fin / "tmp2")
code_prob = CL._finish(lines_prob.append, ["something broke"], md5(realf), realf, fin / "tmp3")
check("THE REPORT TELLS THE TRUTH ABOUT YOUR REAL FILE (tested directly, because no normal run ever changes it): if its checksum differs from before the report says 'CHANGED - this should never happen', adds the problem 'the real lists file changed', prints RESULT: PROBLEMS and exits 1; if it is the same it says 'NOT touched' and RESULT: OK (exit 0); any problem found earlier gives RESULT: PROBLEMS and exit 1 even when the file is the same",
      lambda: code_changed == 1 and "CHANGED - this should never happen" in " ".join(lines_changed) and "the real lists file changed" in " ".join(lines_changed) and "RESULT: PROBLEMS" in " ".join(lines_changed) and code_same == 0 and "NOT touched" in " ".join(lines_same) and "RESULT: OK" in " ".join(lines_same) and code_prob == 1 and "RESULT: PROBLEMS" in " ".join(lines_prob) and "something broke" in " ".join(lines_prob) and "NOT touched" in " ".join(lines_prob))
lsrc = (ROOT / "scripts" / "check_watchlist_live.py").read_text(encoding="utf-8")
check("THE LIVE CHECK ONLY READS: no Breeze library, no network, no database call, no order; the only files it writes are in its own temporary folder (one copy of your lists), which it deletes afterwards", lambda: all(w not in lsrc for w in ("breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "place_order", "secrets.toml")) and lsrc.count("shutil.copy2(") == 1 and lsrc.count("rmtree(") == 1 and "ui.watchlist_path = lambda: copy" in lsrc)
print(f"\nAll {passed} checks passed.")
