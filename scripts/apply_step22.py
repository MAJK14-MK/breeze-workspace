"""Apply Step 22 to your existing workspace files. Makes no Breeze calls and does not touch your database, your secrets or your signal log.

WHAT IT CHANGES (and only this)
  workspace/main.py             two small additions: the sign-in gate right after the page setup (nothing is drawn or read before it), and a sign-out button above the pages
  workspace/views/screener.py   four small additions: the history banner, the A-to-Z order, and the History column (no signal, plan or number changes)
  scripts/run_workspace.py      replaced by the version that can listen for your phone through Tailscale and refuses to open to other devices without a password. Used as before it
                                still opens http://localhost:8502 on this computer only, and prints the same lines the Step 17 test looks for.
  scripts/test_screener_offline.py   (optional) one check that expects the Screener list to be in 'evidence' order; it is changed to expect A to Z. If the line is not found it only tells you.

SAFE BY DESIGN: it first checks that the new files from the zip are present and that every file it is about to change contains exactly the text it expects (and that run_workspace.py is the
file Step 17 wrote). If anything does not match it changes NOTHING and tells you which file and which line. It keeps a copy of every file it changes in data/backups/, works on Windows
line endings, and can be run twice.

Run:  python scripts/apply_step22.py
"""
import argparse
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
args = ap.parse_args()
ROOT = Path(args.root)

NEW_FILES = ["workspace/authcore.py", "workspace/auth.py", "workspace/launch.py", "workspace/screen_history.py", "scripts/set_password.py"]
NEW_RUN = '"""Step 17: start the Breeze Workspace in your browser (port 8502). Step 22 added the options for reaching it from your phone, and refuses to open it to other devices without a password.\n\n  python scripts/run_workspace.py                  this computer only (http://localhost:8502). Needs no password unless you set one.\n  python scripts/run_workspace.py --tailscale      also reachable from your phone through Tailscale (a private, encrypted network), and from nothing else. Needs a password.\n  python scripts/run_workspace.py --host 100.x.y.z listen on one address you name (an IP address, not a name). Needs a password.\n  python scripts/run_workspace.py --port 8503      another port\n  python scripts/run_workspace.py --dry-run        print the command and the checks, start nothing\n\nHOW TO USE IT FROM YOUR PHONE (once)\n  1. python scripts/set_password.py --generate      (save the password in a password manager)\n  2. Install Tailscale from tailscale.com/download on this PC and on your phone, and sign in to the same account on both. Keep it running.\n  3. python scripts/run_workspace.py --tailscale    (it prints the address to open)\n  4. On the phone, with Tailscale connected, open that address in the browser and sign in.\n  Windows may ask whether Python may accept connections: allow it. The PC must be on and awake, and this window must stay open.\n\nWHAT IS AND IS NOT PROTECTED. The address decides who can reach the page; the password decides who gets past it. Tailscale encrypts the connection. A plain http address over Wi-Fi or the\ninternet does not, so a password typed there can be read by others on that network: do not use --host with an address that is not Tailscale\'s unless you understand that.\nIt makes no Breeze calls and opens no secrets.\n"""\nimport argparse\nimport importlib\nimport os\nimport subprocess\nimport sys\nfrom pathlib import Path\n\nROOT = Path(__file__).resolve().parents[1]\nsys.path.insert(0, str(ROOT))\n\nfrom core import settings, snapshot\nfrom workspace import authcore, launch\n\nap = argparse.ArgumentParser(description="Start the Breeze Workspace. See the top of this file.")\nap.add_argument("--port", type=int, default=8502)\nap.add_argument("--dry-run", action="store_true")\nap.add_argument("--tailscale", action="store_true", help="listen on this computer\'s Tailscale address (phone access through Tailscale; needs a password)")\nap.add_argument("--host", default=None, metavar="IP", help="listen on this IP address (needs a password)")\nap.add_argument("--allow-all-interfaces", action="store_true", help="with --host 0.0.0.0: really listen on every network (not recommended)")\nargs = ap.parse_args()\n\nmissing = []\nfor mod in ("streamlit", "altair", "pyarrow", "pandas"):\n    try:\n        importlib.import_module(mod)\n    except Exception:                                               # noqa: BLE001\n        missing.append(mod)\nif missing:\n    raise SystemExit(f"STOP: these packages are not installed in this environment: {missing}. Run:  pip install " + " ".join(missing))\n\nimport streamlit\nfrom workspace import compat\nok, msg = compat.streamlit_ok(streamlit.__version__)\nif not ok:\n    raise SystemExit("STOP: " + msg)\nprint(msg)\n\nstatus = snapshot.snapshot_status(Path(settings.DATA_DIR) / "snapshot", settings.DB_PATH)\nprint(f"Snapshot: {status[\'state\']}" + (f" (built {status[\'built_at\']})" if status.get("built_at") else "") + f". {status.get(\'message\', \'\')}")\nif status["state"] != "fresh":\n    print("  The workspace will tell you what to run. To build it first:  python scripts/build_snapshot.py")\n\ncfg = authcore.load_settings(authcore.login_path(settings.DATA_DIR))\ntry:\n    plan = launch.plan_bind(args.tailscale, args.host, args.allow_all_interfaces, cfg, args.port)\nexcept launch.LaunchError as e:\n    raise SystemExit(f"STOP: {e}")\nremote = plan.kind != "local"\ncmd = [sys.executable, "-m", "streamlit", "run", str(ROOT / "workspace" / "main.py"), "--server.port", str(args.port), "--server.address", plan.address,\n       "--server.headless", "true" if remote else "false", "--browser.gatherUsageStats", "false"]\nenv = dict(os.environ)\nif remote:\n    env[authcore.ENV_REQUIRE] = "1"                                 # the page itself also refuses to open without a password\nprint("Command:", " ".join(cmd))\nprint("Login: " + ("required (a password is set)" if cfg.present else "none (this computer only; set one with python scripts/set_password.py)"))\nfor n in plan.notes:\n    print("  NOTE:", n)\nif args.dry_run:\n    raise SystemExit(0)\nif remote:\n    print("\\nOpen this on a device that is connected to the same private network:  " + "   or   ".join(plan.urls))\n    print("This computer\'s own browser needs that same address too (a server that listens on one address does not answer on \'localhost\').")\n    print("Press Ctrl+C in this window to stop.")\nelse:\n    print(f"\\nOpening {plan.urls[0]}  (press Ctrl+C in this window to stop)")\nraise SystemExit(subprocess.call(cmd, cwd=str(ROOT), env=env))\n'
RUN_REL = "scripts/run_workspace.py"
RUN_NEEDS = ["Step 17: start the Breeze Workspace", '"--server.address", "localhost"', "compat.streamlit_ok"]
RUN_DONE = "from workspace import authcore, launch"

EDITS = [
    ("workspace/main.py", "ui.inject_css()\n",
     "ui.inject_css()\nfrom workspace import auth                                         # noqa: E402\nauth.gate()                                                         # nothing below runs for a visitor who is not let in\n"),
    ("workspace/main.py", "ui.render_header(ui.load_snapshot())\n", "auth.sign_out_button()\nui.render_header(ui.load_snapshot())\n"),
    ("workspace/views/screener.py",
     "from workspace import nav, screen_data, screen_tables as T, ui, watchlist_store as store\n",
     "from workspace import nav, screen_data, screen_tables as T, ui, watchlist_store as store\nfrom workspace import screen_history as H\n"),
    ("workspace/views/screener.py",
     "    allsig = screen_data.signals(folder, built)\n",
     "    allsig = screen_data.signals(folder, built)\n    hist = H.load(ui.data_dir() / \"backtests\", engine.RULES_VERSION)\n    H.render_banner(hist)\n"),
    ("workspace/views/screener.py",
     "    shown = T.apply_filters(allsig, f)\n",
     "    shown = T.apply_filters(allsig, f)\n    shown = H.neutral_order(shown)\n"),
    ("workspace/views/screener.py",
     "    table = T.build_display(shown)\n",
     "    table = H.with_history(T.build_display(shown), shown, hist)\n"),
]
OPTIONAL = [
    ("scripts/test_screener_offline.py",
     'check("screener page: the table shows the 9 stocks (best setup each, F&O stocks only) with the documented columns, highest evidence first", len(tb) == 9 and list(tb.columns) == T.COLUMNS and tb.Evidence.is_monotonic_decreasing and "9 setup(s) on 9 stock(s) shown" in t)',
     'check("screener page: the table shows the 9 stocks (best setup each, F&O stocks only) with the documented columns, in symbol order A to Z", len(tb) == 9 and list(tb.columns) == T.COLUMNS and tb.Symbol.is_monotonic_increasing and "9 setup(s) on 9 stock(s) shown" in t)'),
]


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


problems, plan, texts, crlf, notes = [], [], {}, {}, []
for rel in NEW_FILES:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is missing. Extract the zip into the project folder first.")
rp = ROOT / RUN_REL
if not rp.exists():
    problems.append(f"{RUN_REL} not found in {ROOT}.")
else:
    texts[RUN_REL], crlf[RUN_REL] = read(rp)
    t = texts[RUN_REL]
    if RUN_DONE in t:
        plan.append((RUN_REL, "already applied"))
    elif all(x in t for x in RUN_NEEDS):
        texts[RUN_REL] = NEW_RUN
        plan.append((RUN_REL, "will change"))
    else:
        problems.append(f"{RUN_REL} is not the file Step 17 wrote, so it was not replaced.")
for rel, old, new in EDITS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} not found in {ROOT}.")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t:                                    # checked first: the old text is a part of the new text, so only this order is safe to repeat
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        first = old.strip().splitlines()[0][:100]
        problems.append(f"{rel}: the expected text {'was not found' if t.count(old) == 0 else 'appears ' + str(t.count(old)) + ' times, not once'}:\n      {first}")
for rel, old, new in OPTIONAL:
    p = ROOT / rel
    if not p.exists():
        notes.append(f"{rel} was not found, so its check was not updated (nothing else depends on it).")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t:
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        notes.append(f"{rel}: the check that expects 'highest evidence first' was not found. If that test fails on it, the Screener list is now in symbol order A to Z, which is intended.")
for rel in sorted({r for r, s in plan if s == "will change"}):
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

changed = sorted({rel for rel, s in plan if s == "will change"})
if not changed:
    print("Already applied. Nothing to do.")
    for x in notes:
        print("NOTE:", x)
    raise SystemExit(0)
backup = ROOT / "data" / "backups"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
for rel in changed:
    p = ROOT / rel
    (backup / f"{Path(rel).name}.{stamp}.bak").write_bytes(p.read_bytes())
    text = texts[rel].replace("\n", "\r\n") if crlf[rel] else texts[rel]
    p.write_bytes(text.encode("utf-8"))
    print(f"Changed {rel}  (copy kept in data/backups/{Path(rel).name}.{stamp}.bak)")
for x in notes:
    print("NOTE:", x)
print("\nDone. Next: python scripts/test_login_offline.py   (expect: All 176 checks passed.)")
