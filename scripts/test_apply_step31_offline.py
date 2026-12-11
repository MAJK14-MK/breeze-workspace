"""Offline test of scripts/apply_step31.py. No network, no Breeze, no secrets; every project is a small synthetic one in a temporary folder.

Each of your three files is rebuilt as a MINI version that keeps the exact text the patcher looks for: the real main() of backup_workspace.py and the real workspace/main.py are the text you attached; make_client
is the text this project's scripts/intraday.py had. The patcher is run on them as a real program, and the PATCHED code is then run: the delegated make_client, the archive step after a backup (with the real
intraday_archive.py) and the page list of main.py. The refusal cases (an anchor that is not there, an anchor twice, a file missing, a new file missing) must change nothing at all."""
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PATCHER = HERE / "apply_step31.py"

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s31c_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()

MINI_INTRADAY = '''"""mini intraday.py"""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
CLIENT_NAMES = ("connect", "login")
class ClientError(Exception):
    """The logged-in Breeze client could not be created."""

# ================================================================ the client
def make_client(spec=None):
    """The logged-in Breeze client. With --client-factory module:function that function is called with no arguments; otherwise the usual entry points of core.breeze_client are tried."""
    if spec:
        if ":" not in spec:
            raise ClientError("--client-factory must look like module:function, for example core.breeze_client:connect")
        mod, fn = spec.split(":", 1)
    else:
        fn_obj = None
        if fn_obj is None:
            raise ClientError("this tool could not find your login in core/breeze_client.py. It offers: x. Run it again with  --client-factory core.breeze_client:<the function that logs in and returns the client>")
    client = fn_obj()
    return client


# ================================================================ commands
def describe_plan(plan):
    return plan
'''
MINI_BACKUP = '''"""mini backup_workspace.py"""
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
    CALLS.append("find_hf_settings")
    return {"repo": repo_override or "me/private-data", "token": "hf_SECRET_TOKEN_VALUE", "repo_key": "r", "token_key": "t"}
def upload_to_hf(zip_path, repo, token, api=None, dry_run=False, log=print):
    CALLS.append(("upload_to_hf", dry_run))
def list_backups(out): return []
def cmd_list(out): return 0

# ================================================================ the command line
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Back up the project's irreplaceable files. See the top of this file.")
    ap.add_argument("command", nargs="?", default="backup", choices=["backup", "list", "verify", "compare", "restore"])
    ap.add_argument("zip", nargs="?", help="a backup file (verify, compare and restore; default: the newest)")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="the project folder")
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    ap.add_argument("--out", default=None, help="where backups are kept (default: <data>/backups/workspace)")
    ap.add_argument("--keep", type=int, default=14, help="how many backups to keep (default 14)")
    ap.add_argument("--include-derived", action="store_true", help="also back up outcomes and backtest results")
    ap.add_argument("--force", action="store_true", help="make a backup even if nothing changed")
    ap.add_argument("--hf", action="store_true", help="also copy the backup to the private Hugging Face dataset")
    ap.add_argument("--hf-repo", default=None, help="the dataset as user/name (default: found in .streamlit/secrets.toml)")
    ap.add_argument("--secrets", default=None, help="the secrets file (default: <root>/.streamlit/secrets.toml)")
    ap.add_argument("--dry-run", action="store_true", help="with --hf: show what would be uploaded, send nothing")
    ap.add_argument("--to", default=None, help="restore: the NEW folder to unpack into")
    args = ap.parse_args(argv)
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    out = Path(args.out) if args.out else data / "backups" / "workspace"
    try:
        if args.command == "list":
            return cmd_list(out)
        target = Path(args.zip) if args.zip else (list_backups(out)[0]["path"] if list_backups(out) else None)
        if args.command == "backup":
            res = run_backup(root, data, out, include_derived=args.include_derived, keep=args.keep, force=args.force)
            if args.hf:
                s = find_hf_settings(Path(args.secrets) if args.secrets else root / ".streamlit" / "secrets.toml", args.hf_repo)
                print(f"Hugging Face: dataset {s['repo']} (from {s['repo_key']}), token from {s['token_key']} (not shown).")
                upload_to_hf(res["path"], s["repo"], s["token"], dry_run=args.dry_run)
            elif args.dry_run:
                print("--dry-run only matters together with --hf.")
            return 0
        if target is None:
            raise BackupError(f"There is no backup in {out}. Make one with:  python scripts/backup_workspace.py")
    except BackupError as e:
        print(f"STOP: {e}")
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''
MINI_MAIN = '''"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported
import streamlit as st                                              # noqa: E402
st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")
from workspace import nav, ui                                       # noqa: E402
from workspace.views import data_health, evidence, fno_move, screener, stock360, watchlist   # noqa: E402
ui.inject_css()
from workspace import auth                                         # noqa: E402
auth.gate()                                                         # nothing below runs for a visitor who is not let in
PAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),
             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),
             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),
             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),
             ("evidence", evidence.render, "Evidence", ":material/fact_check:", "evidence", False),
             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]
pages = []
for key, fn, title, icon, path, default in PAGE_DEFS:
    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)
    nav.register(key, page)
    pages.append(page)
nav_bar = st.navigation(pages, position="top")
auth.sign_out_button()
ui.render_header(ui.load_snapshot())
nav_bar.run()
'''
def make_project(name, crlf=False, intraday=MINI_INTRADAY, backup=MINI_BACKUP, main=MINI_MAIN, new_files=True, skip=()):
    root = folder(name)
    for d in ("scripts", "core", "workspace/views", "data"): (root / d).mkdir(parents=True, exist_ok=True)
    for rel, text in (("scripts/intraday.py", intraday), ("scripts/backup_workspace.py", backup), ("workspace/main.py", main)):
        if rel in skip: continue
        (root / rel).write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    (root / "workspace" / "__init__.py").write_text(""); (root / "workspace" / "views" / "__init__.py").write_text(""); (root / "core" / "__init__.py").write_text("")
    if new_files:
        for rel in ("scripts/breeze_login.py", "scripts/intraday_archive.py", "scripts/intraday_calc.py"):
            if rel not in skip: shutil.copy(HERE / Path(rel).name, root / rel) if (HERE / Path(rel).name).exists() else (root / rel).write_text("")
        for rel in ("workspace/views/_support.py", "workspace/views/intraday.py", "workspace/views/strategy.py", "workspace/views/signal_lab.py", "core/opt_greeks.py", "core/opt_strategy.py", "core/signal_lab.py"):
            if rel not in skip: (root / rel).write_text("")
    shutil.copy(PATCHER, root / "scripts" / "apply_step31.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step31.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def digest(root): return {rel: md5(root / rel) for rel in ("scripts/intraday.py", "scripts/backup_workspace.py", "workspace/main.py") if (root / rel).exists()}

# ================================================================ 1. the normal run
P1 = make_project("p1"); before = digest(P1)
code1, out1 = patch(P1)
check("THE PATCH SUCCEEDS on the three files: each is reported as changed with its backup, the import check passes, exit 0", lambda: code1 == 0 and out1.count("Changed ") == 3 and "Changed scripts/intraday.py" in out1 and "Changed scripts/backup_workspace.py" in out1 and "Changed workspace/main.py" in out1 and "Import check passed" in out1 and len(list((P1 / "data/backups/step31").glob("*.bak"))) == 3)
check("THE BACKUPS ARE BYTE-IDENTICAL to the originals, so restoring is a copy", lambda: sorted(md5(p) for p in (P1 / "data/backups/step31").glob("*.bak")) == sorted(before.values()))
after = digest(P1)
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', nothing changed, no new backups", lambda: code2 == 0 and "Already applied" in out2 and digest(P1) == after and len(list((P1 / "data/backups/step31").glob("*.bak"))) == 3)
check("the patched files are valid Python", lambda: all(compile((P1 / rel).read_text(), rel, "exec") for rel in ("scripts/intraday.py", "scripts/backup_workspace.py", "workspace/main.py")))

# ================================================================ 2. intraday.py: only make_client changed
pi = (P1 / "scripts/intraday.py").read_text().splitlines(); oi = MINI_INTRADAY.splitlines()
import difflib
ops = [(t, oi[i1:i2], pi[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, oi, pi, autojunk=False).get_opcodes() if t != "equal"]
check("INTRADAY.PY: the only difference is the body of make_client (one replaced block, from its docstring to its 'return client'; the def line is kept); the header, ClientError, the heading and everything after '# ===== commands' are untouched", lambda: len(ops) == 1 and ops[0][0] == "replace" and ops[0][1][0].lstrip().startswith('"""The logged-in Breeze client. With --client-factory') and ops[0][1][-1] == "    return client" and "def make_client(spec=None):" in pi and "breeze_login.resolve_client(spec, ClientError, root=ROOT)" in "\n".join(ops[0][2]) and "describe_plan" in "\n".join(pi) and "class ClientError" in "\n".join(pi))
ns = {"__file__": str(P1 / "scripts" / "intraday.py"), "__name__": "mini_intraday"}
exec(compile((P1 / "scripts/intraday.py").read_text(), "intraday.py", "exec"), ns)
sys.path.insert(0, str(P1 / "scripts"))
import importlib
class Good:
    def option_chain(self, **k): return None
mod = types.ModuleType("fakeclientmod2"); mod.make = lambda: Good(); sys.modules["fakeclientmod2"] = mod
def err_of(spec):
    try:
        ns["make_client"](spec); return None
    except ns["ClientError"] as e:
        return str(e)
check("THE PATCHED make_client WORKS and raises the poller's OWN ClientError: a --client-factory is called and returned; a spec without a colon gives the usual message; a missing module gives 'could not be loaded'", lambda: isinstance(ns["make_client"]("fakeclientmod2:make"), Good) and err_of("nocolon") == "--client-factory must look like module:function, for example core.breeze_client:connect" and "could not be loaded" in (err_of("nosuchmod_q:f") or ""))
sys.path.remove(str(P1 / "scripts")); sys.modules.pop("breeze_login", None)
P_nolog = make_project("p_nolog"); patch(P_nolog); (P_nolog / "scripts/breeze_login.py").unlink()
ns2 = {"__file__": str(P_nolog / "scripts" / "intraday.py"), "__name__": "m2"}
exec(compile((P_nolog / "scripts/intraday.py").read_text(), "intraday.py", "exec"), ns2)
sys.modules["breeze_login"] = None                                   # the module can not be imported: as if the file were missing
try:
    try:
        ns2["make_client"](None); e_nolog = None
    except ns2["ClientError"] as e:
        e_nolog = str(e)
finally:
    sys.modules.pop("breeze_login", None)
check("if scripts/breeze_login.py is missing the patched make_client says so plainly (ClientError: extract the Step 31 zip again), not an ImportError", lambda: e_nolog is not None and "breeze_login.py was not found" in e_nolog and "Extract the Step 31 zip again" in e_nolog)

# ================================================================ 3. backup_workspace.py: the hook
pb = (P1 / "scripts/backup_workspace.py").read_text().splitlines(); ob = MINI_BACKUP.splitlines()
opsb = [(t, ob[i1:i2], pb[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ob, pb, autojunk=False).get_opcodes() if t != "equal"]
check("BACKUP_WORKSPACE.PY: exactly two insertions and nothing else changed - one line inside the backup command, placed AFTER the Hugging Face block and BEFORE 'return 0' at the same indentation, and the helper function before the command-line heading",
      lambda: len(opsb) == 2 and all(t == "insert" for t, _, _ in opsb) and "def _archive_intraday(args, root, data, out):" in opsb[0][2] and opsb[1][2] == ["            _archive_intraday(args, root, data, out)"]
      and pb[pb.index("            _archive_intraday(args, root, data, out)") + 1] == "            return 0" and pb[pb.index("            _archive_intraday(args, root, data, out)") - 1] == '                print("--dry-run only matters together with --hf.")')
def run_backup_main(root_dir, *argv, api_recorder=None):
    ns = {"__file__": str(root_dir / "scripts" / "backup_workspace.py"), "__name__": "mini_backup"}
    exec(compile((root_dir / "scripts/backup_workspace.py").read_text(), "backup_workspace.py", "exec"), ns)
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            code = ns["main"](list(argv))
        except Exception as e:                                       # noqa: BLE001 - a backup that crashes must FAIL a named check, not crash the test
            code = -99
            buf.write(f"(the backup crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, buf.getvalue(), ns
import intraday_archive as IA
real_upload = IA.upload_pending
UPS = []
IA.upload_pending = lambda out_dir, hf, api=None, dry_run=False, log=print: (UPS.append((str(out_dir), hf["repo"], dry_run)), {"uploaded": ["x"], "would": []})[1]
sys.path.insert(0, str(P1 / "scripts"))
PD = P1 / "data" / "intraday" / "2026-12-14"; PD.mkdir(parents=True); (PD / "summary.parquet").write_bytes(b"S" * 100); (PD / "events.jsonl").write_bytes(b'{"kind": "start"}\n')
try:
    cb1, ob1, ns_b1 = run_backup_main(P1, "backup", "--root", str(P1))
    cb2, ob2, ns_b2 = run_backup_main(P1, "backup", "--root", str(P1), "--hf")
    cb3, ob3, _ = run_backup_main(P1, "backup", "--root", str(P1), "--hf", "--dry-run")
finally:
    IA.upload_pending = real_upload
    sys.path.remove(str(P1 / "scripts"))
check("AFTER A BACKUP WITHOUT --hf the intraday day is archived locally (data/backups/intraday/intraday_2026-12-14.zip verifies), nothing is uploaded, the backup's result (exit 0) is unchanged and the Hugging Face settings were never even looked up",
      lambda: cb1 == 0 and (P1 / "data/backups/intraday/intraday_2026-12-14.zip").exists() and IA.verify_zip(P1 / "data/backups/intraday/intraday_2026-12-14.zip")["ok"] and "find_hf_settings" not in ns_b1["CALLS"] and "Intraday archive:" in ob1)
check("WITH --hf the same dataset the backup uses is passed to the archive (the settings are found once for the backup and once for the archive, never printed twice with the token), and a dry run is passed through as a dry run",
      lambda: cb2 == 0 and UPS[0][1:] == ("me/private-data", False) and UPS[0][0].endswith("intraday") and UPS[1][1:] == ("me/private-data", True) and "hf_SECRET_TOKEN_VALUE" not in ob2 + ob3)
check("THE BACKUP'S OWN OUTPUT IS UNCHANGED apart from the archive line: the Hugging Face line and the upload call happen exactly as before and BEFORE the archive", lambda: ns_b2["CALLS"][:3] == ["run_backup", "find_hf_settings", ("upload_to_hf", False)] and "Hugging Face: dataset me/private-data (from r), token from t (not shown)." in ob2 and ob2.index("Hugging Face: dataset") < ob2.index("Intraday archive"))
real_archive_all = IA.archive_all
IA.archive_all = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("simulated disk problem"))
sys.path.insert(0, str(P1 / "scripts"))
try:
    cb4, ob4, _ = run_backup_main(P1, "backup", "--root", str(P1))
finally:
    IA.archive_all = real_archive_all
    sys.path.remove(str(P1 / "scripts"))
check("A FAILURE IN THE ARCHIVE STEP NEVER CHANGES THE BACKUP'S RESULT: it prints a WARNING that says the workspace backup is complete and how to retry, and the exit code stays 0", lambda: cb4 == 0 and "WARNING: the intraday archive step failed (RuntimeError: simulated disk problem)" in ob4 and "The workspace backup above is complete" in ob4 and "intraday_archive.py --hf" in ob4)
P_noarch = make_project("p_noarch"); patch(P_noarch); (P_noarch / "scripts/intraday_archive.py").unlink()
cb5, ob5, _ = run_backup_main(P_noarch, "backup", "--root", str(P_noarch))
check("if scripts/intraday_archive.py is missing the backup still finishes normally and silently (exit 0)", lambda: cb5 == 0 and "WARNING" not in ob5)

# ================================================================ 4. workspace/main.py
src_main = (P1 / "workspace/main.py").read_text()
tree = ast.parse(src_main)
imp = next(n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "workspace.views")
pd = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE_DEFS")
class Stub:
    def __init__(self, n): self.render = f"render-of-{n}"
ns3 = {n.name: Stub(n.name) for n in imp.names}
defs = eval(compile(ast.Expression(pd.value), "x", "eval"), ns3)
check("MAIN.PY: the views import line now lists all nine pages (sorted, the old ones kept, the trailing comment kept), and PAGE_DEFS has nine entries in this order: the six original pages first, the three new ones BEFORE Data Health, Data Health last",
      lambda: sorted(n.name for n in imp.names) == ["data_health", "evidence", "fno_move", "intraday", "screener", "signal_lab", "stock360", "strategy", "watchlist"] and "# noqa: E402" in src_main.split("from workspace.views import")[1].split("\n")[0]
      and [d[0] for d in defs] == ["watchlist", "screener", "stock360", "fno_move", "evidence", "intraday", "strategy", "signal_lab", "data_health"])
check("the new pages' titles, icons and URL paths: Intraday OI / :material/timeline: / intraday-oi, Strategy Desk / :material/calculate: / strategy-desk, Signal Lab / :material/psychology: / signal-lab; none is the default page; the original six entries are byte for byte unchanged",
      lambda: defs[5][2:] == ("Intraday OI", ":material/timeline:", "intraday-oi", False) and defs[6][2:] == ("Strategy Desk", ":material/calculate:", "strategy-desk", False) and defs[7][2:] == ("Signal Lab", ":material/psychology:", "signal-lab", False) and defs[0][5] is True and sum(1 for d in defs if d[5]) == 1
      and all(line in src_main for line in MINI_MAIN.splitlines()[11:16]) and "from workspace import auth" in src_main and "nav_bar.run()" in src_main)
pm = src_main.splitlines(); om = MINI_MAIN.splitlines()
opsm = [t for t, *_ in difflib.SequenceMatcher(None, om, pm, autojunk=False).get_opcodes() if t != "equal"]
check("MAIN.PY changed in exactly two places: the import line (replaced) and three inserted entries; nothing else", lambda: sorted(opsm) == ["insert", "replace"])
# a main.py that already has one of the pages (the user added it by hand)
partial = MINI_MAIN.replace('("data_health", data_health.render', '("intraday", intraday.render, "Intraday OI", ":material/timeline:", "intraday-oi", False),\n             ("data_health", data_health.render').replace("stock360, watchlist", "stock360, watchlist, intraday")
P_part = make_project("p_part", main=partial); patch(P_part)
check("A MAIN.PY THAT ALREADY HAS ONE OF THE PAGES gets only the missing two (no duplicate entry, no duplicate import name)", lambda: (P_part / "workspace/main.py").read_text().count('("intraday", intraday.render') == 1 and (P_part / "workspace/main.py").read_text().count('("strategy", strategy.render') == 1 and (P_part / "workspace/main.py").read_text().count('("signal_lab", signal_lab.render') == 1
      and ast.parse((P_part / "workspace/main.py").read_text()) is not None and len([n for n in next(n for n in ast.parse((P_part / "workspace/main.py").read_text()).body if isinstance(n, ast.ImportFrom) and n.module == "workspace.views").names if n.name == "intraday"]) == 1)

# ================================================================ 5. Windows line endings
P2 = make_project("p2_crlf", crlf=True); code3, out3 = patch(P2)
P2u = make_project("p2_lf"); patch(P2u)
check("WINDOWS LINE ENDINGS: all three files are patched, every line ending is still CR LF (none bare), and the result equals the Unix result once the endings are normalised", lambda: code3 == 0 and all((P2 / r).read_bytes().count(b"\r\n") == (P2 / r).read_bytes().count(b"\n") for r in ("scripts/intraday.py", "scripts/backup_workspace.py", "workspace/main.py"))
      and all((P2 / r).read_bytes().replace(b"\r\n", b"\n") == (P2u / r).read_bytes() for r in ("scripts/intraday.py", "scripts/backup_workspace.py", "workspace/main.py")))
P2b = make_project("p2_bom", main="\ufeff" + MINI_MAIN); code3b, _ = patch(P2b)
check("a file saved with a byte-order mark is read and patched (the mark is dropped, the file stays valid)", lambda: code3b == 0 and compile((P2b / "workspace/main.py").read_text(encoding="utf-8"), "m", "exec") is not None)

# ================================================================ 6. refusals change nothing
def refused(name, expect, **kw):
    root = make_project(name, **kw); snap = digest(root); code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and digest(root) == snap and not (root / "data/backups/step31").exists()
check("A BACKUP_WORKSPACE.PY WHOSE END OF THE BACKUP COMMAND WAS EDITED is refused naming the file and the line - and NOTHING is changed, not even the other two files", lambda: refused("r1", "could not find the end of the backup command", backup=MINI_BACKUP.replace('print("--dry-run only matters together with --hf.")', 'print("--dry-run only matters with --hf.")')))
check("an INTRADAY.PY without the commands heading, or with make_client twice, is refused", lambda: refused("r2", "make_client", intraday=MINI_INTRADAY.replace("# ================================================================ commands", "# commands")) and refused("r3", "make_client", intraday=MINI_INTRADAY + "\ndef make_client(spec=None):\n    pass\n"))
check("a MAIN.PY without the data_health entry, or without the views import line, is refused", lambda: refused("r4", 'data_health.render, ...', main=MINI_MAIN.replace('("data_health", data_health.render', '("health", data_health.render')) and refused("r5", "from workspace.views import", main=MINI_MAIN.replace("from workspace.views import", "from workspace import views as v #")))
check("a missing target file (workspace/main.py) or a missing NEW file (core/opt_greeks.py) is a plain STOP naming it, nothing changed", lambda: refused("r6", "workspace/main.py was not found", skip=("workspace/main.py",)) and refused("r7", "core/opt_greeks.py is not there", skip=("core/opt_greeks.py",)))
check("a file that is already not valid Python after patching is refused with the file named: an intraday.py that is broken before the change cannot be repaired by it", lambda: refused("r8", "scripts/intraday.py", intraday=MINI_INTRADAY + "\ndef broken(:\n"))
# the import check and rollback
P3 = make_project("p3_import"); (P3 / "workspace/views/intraday.py").write_text("import a_package_that_does_not_exist_anywhere\n"); snap3 = digest(P3)
code4, out4 = patch(P3)
check("IF THE NEW PAGES COULD NOT BE IMPORTED EVEN BEFORE THE CHANGE (the wrong Python) the files are still patched and the output says which Python to use", lambda: code4 == 0 and "could not be imported even BEFORE" in out4 and "(.venv)" in out4 and digest(P3) != snap3)
P4 = make_project("p4_rollback"); snap4 = digest(P4)
rb = P4 / "scripts" / "apply_step31.py"
mod_text = PATCHER.read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: the pages no longer import'")
rb.write_text(mod_text, encoding="utf-8")
code5, out5 = patch(P4)
check("ROLLBACK: if the pages can be imported before the change but not after, the three original files are put back byte for byte, it says so, and exits 1", lambda: code5 == 1 and "your original files were put back" in out5 and digest(P4) == snap4)
P5 = make_project("p5_skip"); (P5 / "workspace/views/intraday.py").write_text("import a_package_that_does_not_exist_anywhere\n"); code6, out6 = patch(P5, "--no-import-check")
check("--no-import-check skips the import test and says so", lambda: code6 == 0 and "import check was skipped" in out6)
P6 = make_project("p6_semi"); patch(P6)
(P6 / "workspace/main.py").write_bytes(MINI_MAIN.encode("utf-8")); code7, out7 = patch(P6)
check("A HALF-APPLIED STATE (intraday.py and backup already patched, main.py not) finishes the job: only main.py is changed, and it says so", lambda: code7 == 0 and "Changed workspace/main.py" in out7 and "Changed scripts/intraday.py" not in out7 and "Changed scripts/backup_workspace.py" not in out7 and '("strategy", strategy.render' in (P6 / "workspace/main.py").read_text())
src_p = PATCHER.read_text(encoding="utf-8")
check("THE PATCHER MAKES NO BREEZE CALL, NO NETWORK CALL AND TOUCHES NO DATABASE: no Breeze library, no network library, no duckdb; the only files it reads are the three targets (the text it INSERTS into backup_workspace.py mentions the secrets file, which that tool already reads itself)",
      lambda: all(w not in src_p for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "duckdb", "place_order")) and src_p.count("read_bytes()") == 2 and "open(" not in src_p.replace("os.replace", ""))
print(f"\nAll {passed} checks passed.")
