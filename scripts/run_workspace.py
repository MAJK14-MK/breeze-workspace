"""Step 17: start the Breeze Workspace in your browser (port 8502, this computer only).

  python scripts/run_workspace.py
  python scripts/run_workspace.py --port 8503
  python scripts/run_workspace.py --dry-run          # print the command and the checks, start nothing

It binds to localhost, so nothing outside this computer can reach it. Do not change that until the login step (Step 21): the workspace
has no password yet. It makes no Breeze calls and opens no secrets.
"""
import argparse
import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import settings, snapshot

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8502)
ap.add_argument("--dry-run", action="store_true")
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
cmd = [sys.executable, "-m", "streamlit", "run", str(ROOT / "workspace" / "main.py"), "--server.port", str(args.port), "--server.address", "localhost",
       "--server.headless", "false", "--browser.gatherUsageStats", "false"]
print("Command:", " ".join(cmd))
if args.dry_run:
    raise SystemExit(0)
print(f"\nOpening http://localhost:{args.port}  (press Ctrl+C in this window to stop)")
raise SystemExit(subprocess.call(cmd, cwd=str(ROOT)))
