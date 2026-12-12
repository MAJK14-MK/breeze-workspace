"""Offline test of scripts/apply_step33.py. No network, no Breeze, no secrets; every project is a small synthetic one in a temporary folder.

Each of your three files is rebuilt as a MINI version in the shape it has AFTER Step 31 (workspace/main.py with the nine pages, backup_workspace.py with the intraday-archive hook, and the line of strategy.py the
patch changes, written exactly as this project's own file has it). The patcher is run on them as a real program and the PATCHED code is then run: the backup's new hook (with a stand-in for fno_tools that records how
it was called), the Strategy Desk's VIX box (through Streamlit's test harness: with a stored VIX, with none, with a damaged file) and main.py's page list. The refusal cases (an anchor that is not there, an anchor
twice, Step 31 not applied, a file missing, a new file missing) must change nothing at all."""
import ast
import difflib
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
SANDBOX_ROOT = HERE.parent
sys.path.insert(0, str(SANDBOX_ROOT))
PATCHER = HERE / "apply_step33.py"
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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s33p_"))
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
st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")
from workspace import nav, ui                                       # noqa: E402
from workspace.views import data_health, evidence, fno_move, intraday, screener, signal_lab, stock360, strategy, watchlist   # noqa: E402
ui.inject_css()
from workspace import auth                                         # noqa: E402
auth.gate()                                                         # nothing below runs for a visitor who is not let in
PAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),
             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),
             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),
             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),
             ("evidence", evidence.render, "Evidence", ":material/fact_check:", "evidence", False),
             ("intraday", intraday.render, "Intraday OI", ":material/timeline:", "intraday-oi", False),
             ("strategy", strategy.render, "Strategy Desk", ":material/calculate:", "strategy-desk", False),
             ("signal_lab", signal_lab.render, "Signal Lab", ":material/psychology:", "signal-lab", False),
             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]
pages = []
for key, fn, title, icon, path, default in PAGE_DEFS:
    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)
    nav.register(key, page)
    pages.append(page)
nav_bar = st.navigation(pages, position="top")
nav_bar.run()
'''
MINI_BACKUP = '''"""mini backup_workspace.py (after the Step 31 patch)"""
import argparse
import sys
from pathlib import Path

class BackupError(Exception):
    pass
CALLS = []
def run_backup(root, data, out, include_derived=False, keep=14, force=False, log=print):
    CALLS.append("run_backup")
    return {"status": "created", "path": Path(out) / "workspace_backup_x.zip"}
def find_hf_settings(secrets_path, repo_override=None, env=None):
    return {"repo": repo_override or "me/private-data", "token": "hf_SECRET_TOKEN_VALUE", "repo_key": "r", "token_key": "t"}
def upload_to_hf(zip_path, repo, token, api=None, dry_run=False, log=print):
    CALLS.append("upload_to_hf")

def _archive_intraday(args, root, data, out):
    """After a backup: archive the intraday option-chain days (one verified zip per day, uploaded once with --hf). A failure here is a WARNING; it never changes the backup's own result."""
    CALLS.append("archive_intraday")


# ================================================================ the command line
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Back up the project's irreplaceable files. See the top of this file.")
    ap.add_argument("command", nargs="?", default="backup", choices=["backup", "list"])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="the project folder")
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    ap.add_argument("--out", default=None, help="where backups are kept (default: <data>/backups/workspace)")
    ap.add_argument("--hf", action="store_true", help="also copy the backup to the private Hugging Face dataset")
    ap.add_argument("--dry-run", action="store_true", help="with --hf: show what would be uploaded, send nothing")
    args = ap.parse_args(argv)
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    out = Path(args.out) if args.out else data / "backups" / "workspace"
    try:
        if args.command == "backup":
            res = run_backup(root, data, out)
            if args.hf:
                s = find_hf_settings(root / ".streamlit" / "secrets.toml")
                upload_to_hf(res["path"], s["repo"], s["token"], dry_run=args.dry_run)
            elif args.dry_run:
                print("--dry-run only matters together with --hf.")
            _archive_intraday(args, root, data, out)
            return 0
    except BackupError as e:
        print(f"STOP: {e}")
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''
MINI_STRATEGY = '''"""mini workspace/views/strategy.py"""
import streamlit as st
from workspace.views import _support as sp

K = "ws_"


def money(v):
    return str(v)


def render():
    st.subheader("Strategy Desk")
    e = st.columns(4)
    use_rank = e[0].checkbox("I know the IV rank", key=K + "userank")
    rv = e[1].number_input("Realised volatility % (0 = unknown)", 0.0, 200.0, 0.0, 0.5, key=K + "rv")
    vix = e[2].number_input("India VIX (0 = unknown)", 0.0, 100.0, 0.0, 0.5, key=K + "vix")
    st.write(f"vix={vix}")


def manual():
    st.write("manual")
'''
def make_project(name, crlf=False, main=MINI_MAIN, backup=MINI_BACKUP, strategy=MINI_STRATEGY, new_files=True, skip=()):
    root = folder(name)
    for d in ("scripts", "core", "workspace/views", "data"): (root / d).mkdir(parents=True, exist_ok=True)
    for rel, text in (("workspace/main.py", main), ("scripts/backup_workspace.py", backup), ("workspace/views/strategy.py", strategy)):
        if rel in skip: continue
        (root / rel).write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    for rel in ("workspace/__init__.py", "workspace/views/__init__.py", "core/__init__.py"): (root / rel).write_text("")
    if new_files:
        for rel in ("scripts/fno_tools.py", "scripts/market_eod.py", "core/fno_data.py", "core/fno_engine.py", "core/swing_log.py", "workspace/views/_fno.py", "workspace/views/fno_overview.py", "workspace/views/swing_check.py"):
            if rel not in skip: (root / rel).write_text("")                                # stubs: they import trivially
        if "core/market_eod.py" not in skip: shutil.copy(SANDBOX_ROOT / "core" / "market_eod.py", root / "core" / "market_eod.py")
        if "core/signal_lab.py" not in skip: shutil.copy(SANDBOX_ROOT / "core" / "signal_lab.py", root / "core" / "signal_lab.py")
    shutil.copy(SANDBOX_ROOT / "workspace" / "views" / "_support.py", root / "workspace" / "views" / "_support.py")
    shutil.copy(PATCHER, root / "scripts" / "apply_step33.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step33.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
TARGETS = ("workspace/main.py", "scripts/backup_workspace.py", "workspace/views/strategy.py")
def digest(root): return {rel: md5(root / rel) for rel in TARGETS if (root / rel).exists()}
def diff_ops(old, new):
    o, n = old.splitlines(), new.splitlines()
    return [(t, o[i1:i2], n[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if t != "equal"]

# ================================================================ 1. the normal run
P1 = make_project("p1"); before = digest(P1)
code1, out1 = patch(P1)
check("THE PATCH SUCCEEDS on the three files: each reported as changed with its backup, the import check passes, exit 0", lambda: code1 == 0 and out1.count("Changed ") == 3 and all(f"Changed {r}" in out1 for r in TARGETS) and "Import check passed" in out1 and len(list((P1 / "data/backups/step33").glob("*.bak"))) == 3)
check("THE BACKUPS ARE BYTE-IDENTICAL to the originals, so restoring is a copy", lambda: sorted(md5(p) for p in (P1 / "data/backups/step33").glob("*.bak")) == sorted(before.values()))
after = digest(P1)
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', nothing changed, no new backups", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups/step33").glob("*.bak"))) == 3)
check("the patched files are valid Python", lambda: all(compile((P1 / r).read_text(), r, "exec") for r in TARGETS))

# ================================================================ 2. main.py
pm = (P1 / "workspace/main.py").read_text()
ops = diff_ops(MINI_MAIN, pm)
tree = ast.parse(pm)
imp = next(n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "workspace.views")
pd_ = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE_DEFS")
class Stub:
    def __init__(self, n): self.render = f"render-of-{n}"
defs = eval(compile(ast.Expression(pd_.value), "x", "eval"), {n.name: Stub(n.name) for n in imp.names})
check("MAIN.PY changed in exactly two places (the import line replaced, two entries inserted); the import line now lists all eleven pages sorted with the trailing comment kept; PAGE_DEFS has eleven entries: the nine before, with the two new ones just before Data Health (still last)",
      lambda: sorted(o[0] for o in ops) == ["insert", "replace"] and sorted(n.name for n in imp.names) == ["data_health", "evidence", "fno_move", "fno_overview", "intraday", "screener", "signal_lab", "stock360", "strategy", "swing_check", "watchlist"] and "# noqa: E402" in pm.split("from workspace.views import")[1].split("\n")[0]
      and [d[0] for d in defs] == ["watchlist", "screener", "stock360", "fno_move", "evidence", "intraday", "strategy", "signal_lab", "fno_overview", "swing_check", "data_health"])
check("THE NEW PAGES' TITLES, ICONS AND URL PATHS: F&O Overview / :material/dashboard: / fno-overview and Swing F&O Check / :material/rule: / swing-check; neither is the default; the other nine entries are byte for byte unchanged", lambda: defs[8][2:] == ("F&O Overview", ":material/dashboard:", "fno-overview", False) and defs[9][2:] == ("Swing F&O Check", ":material/rule:", "swing-check", False)
      and all(l in pm for l in MINI_MAIN.splitlines() if l.startswith("             (\"")) and sum(1 for d in defs if d[5]) == 1)
partial = MINI_MAIN.replace('("data_health", data_health.render', '("fno_overview", fno_overview.render, "F&O Overview", ":material/dashboard:", "fno-overview", False),\n             ("data_health", data_health.render').replace("evidence, fno_move,", "evidence, fno_move, fno_overview,")
P2 = make_project("p2", main=partial); patch(P2)
pm2 = (P2 / "workspace/main.py").read_text()
check("A MAIN.PY THAT ALREADY HAS ONE OF THE PAGES gets only the missing one (no duplicate entry, no duplicate import name)", lambda: pm2.count('("fno_overview", fno_overview.render') == 1 and pm2.count('("swing_check", swing_check.render') == 1 and len(next(n for n in ast.parse(pm2).body if isinstance(n, ast.ImportFrom) and n.module == "workspace.views").names) == 11)

# ================================================================ 3. backup_workspace.py: the hook
pb = (P1 / "scripts/backup_workspace.py").read_text()
opsb = diff_ops(MINI_BACKUP, pb)
check("BACKUP_WORKSPACE.PY: exactly two insertions and nothing else - the helper right before the intraday archive's, and ONE call line right AFTER the archive call at the same indentation, before 'return 0'",
      lambda: len(opsb) == 2 and all(o[0] == "insert" for o in opsb) and "def _log_swing_checks(args, root, data):" in opsb[0][2] and opsb[1][2] == ["            _log_swing_checks(args, root, data)"] and pb.splitlines()[pb.splitlines().index("            _log_swing_checks(args, root, data)") - 1] == "            _archive_intraday(args, root, data, out)"
      and pb.splitlines()[pb.splitlines().index("            _log_swing_checks(args, root, data)") + 1] == "            return 0")
STUB_TOOLS = 'CALLS = []\nMODE = "ok"\ndef main(argv=None, out=print):\n    CALLS.append(list(argv))\n    if MODE == "boom": raise RuntimeError("the log exploded")\n    return 0\n'
def run_backup(root, *argv, mode="ok"):
    (root / "scripts" / "fno_tools.py").write_text(STUB_TOOLS.replace('MODE = "ok"', f'MODE = "{mode}"'))
    for m in ("fno_tools", "bw_run"): sys.modules.pop(m, None)
    sys.path.insert(0, str(root / "scripts"))
    ns = {"__file__": str(root / "scripts" / "backup_workspace.py"), "__name__": "bw_run"}
    exec(compile((root / "scripts/backup_workspace.py").read_text(), "backup_workspace.py", "exec"), ns)
    import io, contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            try:
                code = ns["main"](list(argv))
            except Exception as e:                                   # noqa: BLE001 - a backup that crashes must FAIL a named check, not crash the test
                code = -99
                buf.write(f"(crashed: {type(e).__name__}: {e})")
    finally:
        sys.path.remove(str(root / "scripts"))
    ft = sys.modules.get("fno_tools")
    return code, buf.getvalue(), ns["CALLS"], (ft.CALLS if ft else [])
cb1, ob1, calls1, ft1 = run_backup(P1, "backup", "--root", str(P1))
check("AFTER A BACKUP the swing log runs, AFTER the intraday archive: the backup, then the archive (order of the calls), then fno_tools.main(['log', '--root', <project>]) - without --data when none was given, so the tool finds the database through your settings",
      lambda: cb1 == 0 and calls1 == ["run_backup", "archive_intraday"] and ft1 == [["log", "--root", str(P1)]])
cb2, _, _, ft2 = run_backup(P1, "backup", "--root", str(P1), "--data", str(P1 / "elsewhere"))
check("WHEN A DATA FOLDER WAS GIVEN to the backup it is passed on (--data), so both look at the same folder", lambda: cb2 == 0 and ft2 == [["log", "--root", str(P1), "--data", str(P1 / "elsewhere")]])
cb3, _, _, ft3 = run_backup(P1, "backup", "--root", str(P1), "--hf", "--dry-run")
check("A DRY RUN LOGS NOTHING (a dry run must not write): the hook returns before calling the tool, and the backup's own result is unchanged", lambda: cb3 == 0 and ft3 == [])
cb4, ob4, _, ft4 = run_backup(P1, "backup", "--root", str(P1), mode="boom")
check("A FAILURE IN THE LOG STEP NEVER CHANGES THE BACKUP'S RESULT: a WARNING says what failed, that the workspace backup above is complete and how to retry; the exit code stays 0", lambda: cb4 == 0 and "WARNING: the swing F&O log step failed (RuntimeError: the log exploded)" in ob4 and "The workspace backup above is complete" in ob4 and "python scripts/fno_tools.py log" in ob4)
P_nolog = make_project("p_nolog"); patch(P_nolog)
def run_backup_nostub(root):
    for m in ("fno_tools", "bw_run"): sys.modules.pop(m, None)
    sys.modules["fno_tools"] = None                                  # the module can not be imported: as if the file were missing (this test's own folder is on the path and holds the real one)
    sys.path.insert(0, str(root / "scripts"))
    ns = {"__file__": str(root / "scripts" / "backup_workspace.py"), "__name__": "bw_run"}
    exec(compile((root / "scripts/backup_workspace.py").read_text(), "backup_workspace.py", "exec"), ns)
    import io, contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = ns["main"](["backup", "--root", str(root)])
    finally:
        sys.path.remove(str(root / "scripts"))
        sys.modules.pop("fno_tools", None)
    return code, buf.getvalue()
(P_nolog / "scripts" / "fno_tools.py").unlink()
cb6, ob6 = run_backup_nostub(P_nolog)
check("IF scripts/fno_tools.py IS MISSING at backup time the backup still finishes (exit 0) with a warning that names the problem, never a crash", lambda: cb6 == 0 and "WARNING: the swing F&O log step failed (ModuleNotFoundError" in ob6)

# ================================================================ 4. strategy.py: the VIX box
ps = (P1 / "workspace/views/strategy.py").read_text()
opss = diff_ops(MINI_STRATEGY, ps)
check("STRATEGY.PY changed in exactly two places: the VIX line is replaced by the stored-VIX version (two lines more) and the helper is inserted before 'def render():'; every other line is byte for byte the same", lambda: len(opss) == 2 and sorted(o[0] for o in opss) == ["insert", "replace"] and "stored = _stored_vix()" in ps and "def _stored_vix():" in ps and ps.index("def _stored_vix():") < ps.index("def render():")
      and all(l in ps for l in MINI_STRATEGY.splitlines() if "India VIX" not in l))
def purge():
    for k in list(sys.modules):
        if k in ("core", "workspace") or k.startswith(("core.", "workspace.")): sys.modules.pop(k, None)
def vix_page(root, data):
    os.environ["BZW_DATA"] = str(data)
    purge()
    sys.path.insert(0, str(root))
    try:
        at = AppTest.from_string(f'import sys\nsys.path.insert(0, r"{root}")\nfrom workspace.views import strategy\nstrategy.render()\n', default_timeout=60)
        at.run()
    finally:
        sys.path.remove(str(root)); purge()
    return at
DV = folder("vix_data"); (DV / "market").mkdir()
pd.DataFrame({"date": pd.to_datetime(["2026-12-10", "2026-12-11"]), "close": [14.25, 14.6]}).to_parquet(DV / "market" / "indiavix.parquet", index=False)
A_with = vix_page(P1, DV)
A_none = vix_page(P1, folder("vix_none"))
DD = folder("vix_bad"); (DD / "market").mkdir(); (DD / "market" / "indiavix.parquet").write_bytes(b"not parquet")
A_bad = vix_page(P1, DD)
vix_box = lambda at: next(n for n in at.number_input if n.label == "India VIX (0 = unknown)")
check("THE VIX BOX STARTS FROM THE STORED VIX: with 14.25 and 14.60 saved the box opens at 14.6 (the newest) and its help says 'Stored: 14.60 on 11 Dec 2026'; with none saved it opens at 0 (as before) and the help says how to store it; with a damaged file it is 0 and the page does not break",
      lambda: not A_with.exception and vix_box(A_with).value == 14.6 and vix_box(A_with).help == "Stored: 14.60 on 11 Dec 2026" and not A_none.exception and vix_box(A_none).value == 0.0 and "market_eod.py vix" in vix_box(A_none).help and not A_bad.exception and vix_box(A_bad).value == 0.0)
P_nomod = make_project("p_nomod"); patch(P_nomod); (P_nomod / "core" / "market_eod.py").write_text("raise RuntimeError('the market module is broken')\n")
A_nomod = vix_page(P_nomod, DV)
check("EVEN IF THE MARKET MODULE CAN NOT BE IMPORTED (deleted or broken) THE STRATEGY DESK STILL OPENS, with the VIX box at 0 and its help telling how to store it - the helper's own safety net, not the file reader's", lambda: not A_nomod.exception and vix_box(A_nomod).value == 0.0 and "market_eod.py vix" in vix_box(A_nomod).help)
check("THE OTHER BOXES ARE UNTOUCHED (the realised-volatility box still starts at 0 with the same label), and the VIX can still be typed over", lambda: next(n for n in A_with.number_input if n.label.startswith("Realised volatility")).value == 0.0 and (lambda: (vix_box(A_with).set_value(20.0).run(), vix_box(A_with).value == 20.0 and not A_with.exception)[1])())

# ================================================================ 5. Windows line endings
P3 = make_project("p3_crlf", crlf=True); code3, _ = patch(P3)
P3u = make_project("p3_lf"); patch(P3u)
check("WINDOWS LINE ENDINGS: all three files patched, every line ending still CR LF (none bare), and the result equals the Unix result once the endings are normalised", lambda: code3 == 0 and all((P3 / r).read_bytes().count(b"\r\n") == (P3 / r).read_bytes().count(b"\n") for r in TARGETS) and all((P3 / r).read_bytes().replace(b"\r\n", b"\n") == (P3u / r).read_bytes() for r in TARGETS))
P3b = make_project("p3_bom", main="\ufeff" + MINI_MAIN); code3b, _ = patch(P3b)
check("a file saved with a byte-order mark is read and patched (the mark is dropped, the file stays valid)", lambda: code3b == 0 and compile((P3b / "workspace/main.py").read_text(encoding="utf-8"), "m", "exec") is not None)

# ================================================================ 6. refusals change nothing
def refused(name, expect, **kw):
    root = make_project(name, **kw); snap = digest(root); code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and digest(root) == snap and not (root / "data/backups/step33").exists()
check("A BACKUP_WORKSPACE.PY WITHOUT THE STEP 31 HOOK is refused with the way out ('Apply Step 31 first') - and NOTHING is changed, not even main.py and strategy.py", lambda: refused("r1", "Apply Step 31 first", backup=MINI_BACKUP.replace("_archive_intraday", "_something_else")))
check("an ambiguous hook (the archive call twice) is refused; a MAIN.PY without the data_health entry or without the views import line is refused", lambda: refused("r2", "exactly once each", backup=MINI_BACKUP.replace("            _archive_intraday(args, root, data, out)\n", "            _archive_intraday(args, root, data, out)\n            _archive_intraday(args, root, data, out)\n")) and refused("r3", "data_health.render, ...", main=MINI_MAIN.replace('("data_health", data_health.render', '("health", data_health.render'))
      and refused("r4", "from workspace.views import", main=MINI_MAIN.replace("from workspace.views import", "from workspace import views as v #")))
check("A STRATEGY.PY WHOSE VIX LINE WAS EDITED is refused naming the file; so is one without 'def render():'", lambda: refused("r5", "workspace/views/strategy.py does not contain the India VIX input line", strategy=MINI_STRATEGY.replace("0.0, 100.0, 0.0, 0.5", "0.0, 90.0, 0.0, 0.5")) and refused("r6", "workspace/views/strategy.py does not contain", strategy=MINI_STRATEGY.replace("def render():", "def show():")))
check("a missing target file (strategy.py) or a missing NEW file (core/fno_engine.py) is a plain STOP naming it, nothing changed", lambda: refused("r7", "workspace/views/strategy.py was not found", skip=("workspace/views/strategy.py",)) and refused("r8", "core/fno_engine.py is not there", skip=("core/fno_engine.py",)))
check("a file that would not compile after patching is refused with the file named (a broken backup_workspace.py is not 'repaired' by it)", lambda: refused("r9", "scripts/backup_workspace.py", backup=MINI_BACKUP + "\ndef broken(:\n"))
P4 = make_project("p4_import"); (P4 / "workspace/views/fno_overview.py").write_text("import a_package_that_does_not_exist_anywhere\n"); snap4 = digest(P4)
code4, out4 = patch(P4)
check("IF THE NEW PAGES COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE (the wrong Python) the files are still patched and the output says which Python to use", lambda: code4 == 0 and "could not be imported even BEFORE" in out4 and "(.venv)" in out4 and digest(P4) != snap4)
P5 = make_project("p5_rollback"); snap5 = digest(P5)
(P5 / "scripts" / "apply_step33.py").write_text(PATCHER.read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: the pages no longer import'"), encoding="utf-8")
code5, out5 = patch(P5)
check("ROLLBACK: if the pages import before the change but not after, the three original files are put back byte for byte, it says so, and exits 1", lambda: code5 == 1 and "your original files were put back" in out5 and digest(P5) == snap5)
P6 = make_project("p6_skip"); (P6 / "workspace/views/fno_overview.py").write_text("import a_package_that_does_not_exist_anywhere\n"); code6, out6 = patch(P6, "--no-import-check")
check("--no-import-check skips the import test and says so", lambda: code6 == 0 and "import check was skipped" in out6)
P7 = make_project("p7_half"); patch(P7)
(P7 / "workspace/main.py").write_bytes(MINI_MAIN.encode("utf-8")); code7, out7 = patch(P7)
check("A HALF-APPLIED STATE (backup and strategy already patched, main.py not) finishes the job: only main.py is changed, and it says so", lambda: code7 == 0 and "Changed workspace/main.py" in out7 and "Changed scripts/backup_workspace.py" not in out7 and "Changed workspace/views/strategy.py" not in out7 and '("swing_check", swing_check.render' in (P7 / "workspace/main.py").read_text())
src_p = PATCHER.read_text(encoding="utf-8")
check("THE PATCHER MAKES NO BREEZE CALL, NO NETWORK CALL AND TOUCHES NO DATABASE: no Breeze library, no network library, no duckdb; the only files it reads are the three targets", lambda: all(w not in src_p for w in ("breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "place_order")) and src_p.count("read_bytes()") == 2 and "open(" not in src_p.replace("os.replace", ""))
print(f"\nAll {passed} checks passed.")
