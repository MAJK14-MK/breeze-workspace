"""Step 17: start the Breeze Workspace in your browser (port 8502). Step 22 added the options for reaching it from your phone, and refuses to open it to other devices without a password.

  python scripts/run_workspace.py                  this computer only (http://localhost:8502). Needs no password unless you set one.
  python scripts/run_workspace.py --tailscale      also reachable from your phone through Tailscale (a private, encrypted network), and from nothing else. Needs a password.
  python scripts/run_workspace.py --host 100.x.y.z listen on one address you name (an IP address, not a name). Needs a password.
  python scripts/run_workspace.py --port 8503      another port
  python scripts/run_workspace.py --dry-run        print the command and the checks, start nothing

HOW TO USE IT FROM YOUR PHONE (once)
  1. python scripts/set_password.py --generate      (save the password in a password manager)
  2. Install Tailscale from tailscale.com/download on this PC and on your phone, and sign in to the same account on both. Keep it running.
  3. python scripts/run_workspace.py --tailscale    (it prints the address to open)
  4. On the phone, with Tailscale connected, open that address in the browser and sign in.
  Windows may ask whether Python may accept connections: allow it. The PC must be on and awake, and this window must stay open.

WHAT IS AND IS NOT PROTECTED. The address decides who can reach the page; the password decides who gets past it. Tailscale encrypts the connection. A plain http address over Wi-Fi or the
internet does not, so a password typed there can be read by others on that network: do not use --host with an address that is not Tailscale's unless you understand that.
It makes no Breeze calls and opens no secrets.
"""
import argparse
import importlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import settings, snapshot
from workspace import authcore, launch

ap = argparse.ArgumentParser(description="Start the Breeze Workspace. See the top of this file.")
ap.add_argument("--port", type=int, default=8502)
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--tailscale", action="store_true", help="listen on this computer's Tailscale address (phone access through Tailscale; needs a password)")
ap.add_argument("--host", default=None, metavar="IP", help="listen on this IP address (needs a password)")
ap.add_argument("--allow-all-interfaces", action="store_true", help="with --host 0.0.0.0: really listen on every network (not recommended)")
args = ap.parse_args()

missing = []
for mod in ("streamlit", "altair", "pyarrow", "pandas"):
    try:
        importlib.import_module(mod)
    except Exception:                                               # noqa: BLE001
        missing.append(mod)
if missing:
    raise SystemExit(f"STOP: these packages are not installed in this environment: {missing}. Run:  pip install " + " ".join(missing))

import streamlit
from workspace import compat
ok, msg = compat.streamlit_ok(streamlit.__version__)
if not ok:
    raise SystemExit("STOP: " + msg)
print(msg)

status = snapshot.snapshot_status(Path(settings.DATA_DIR) / "snapshot", settings.DB_PATH)
print(f"Snapshot: {status['state']}" + (f" (built {status['built_at']})" if status.get("built_at") else "") + f". {status.get('message', '')}")
if status["state"] != "fresh":
    print("  The workspace will tell you what to run. To build it first:  python scripts/build_snapshot.py")

cfg = authcore.load_settings(authcore.login_path(settings.DATA_DIR))
try:
    plan = launch.plan_bind(args.tailscale, args.host, args.allow_all_interfaces, cfg, args.port)
except launch.LaunchError as e:
    raise SystemExit(f"STOP: {e}")
remote = plan.kind != "local"
cmd = [sys.executable, "-m", "streamlit", "run", str(ROOT / "workspace" / "main.py"), "--server.port", str(args.port), "--server.address", plan.address,
       "--server.headless", "true" if remote else "false", "--browser.gatherUsageStats", "false"]
env = dict(os.environ)
if remote:
    env[authcore.ENV_REQUIRE] = "1"                                 # the page itself also refuses to open without a password
print("Command:", " ".join(cmd))
print("Login: " + ("required (a password is set)" if cfg.present else "none (this computer only; set one with python scripts/set_password.py)"))
for n in plan.notes:
    print("  NOTE:", n)
if args.dry_run:
    raise SystemExit(0)
if remote:
    print("\nOpen this on a device that is connected to the same private network:  " + "   or   ".join(plan.urls))
    print("This computer's own browser needs that same address too (a server that listens on one address does not answer on 'localhost').")
    print("Press Ctrl+C in this window to stop.")
else:
    print(f"\nOpening {plan.urls[0]}  (press Ctrl+C in this window to stop)")
raise SystemExit(subprocess.call(cmd, cwd=str(ROOT), env=env))
