"""Step 37: look after your watchlists file from the command line. Reads and copies files only: no Breeze call, no database, no network, nothing is ever deleted except the oldest safety copies beyond the
newest 40.

  python scripts/watchlist_tools.py status             where the file is, its size and date, whether it is readable, and each list with its number of symbols
  python scripts/watchlist_tools.py backup             save a safety copy now (data/workspace/watchlist_backups/)
  python scripts/watchlist_tools.py list               the safety copies, newest first
  python scripts/watchlist_tools.py restore NAME       put a safety copy back (NAME as shown by 'list'; your current file is saved first)

Options: --path FILE (the watchlists file; default: the one the workspace uses). The workspace itself also saves a safety copy before every change you make to a list.
Exit codes: 0 fine | 1 a problem the user must see (no file, a damaged file, a copy that can not be restored).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import watchlist_guard as G


def default_path() -> Path:
    """The file the workspace uses: <data folder>/workspace/watchlists.json, the data folder being BZW_WORKSPACE_DATA when set, else the project's own."""
    env = os.environ.get("BZW_WORKSPACE_DATA")
    if env:
        return Path(env) / "workspace" / "watchlists.json"
    try:
        from core import settings
        return Path(settings.DATA_DIR) / "workspace" / "watchlists.json"
    except Exception:                                                # noqa: BLE001
        return ROOT / "data" / "workspace" / "watchlists.json"


def cmd_status(path: Path, out) -> int:
    s = G.status(path)
    out(f"File: {s['path']}")
    if not s["exists"]:
        out("It does not exist yet: the workspace creates it the first time you open the Watchlist page" + (f", and {s['backups']} safety copy(ies) exist." if s["backups"] else "."))
        return 1 if s["backups"] else 0
    out(f"Size: {s['size']:,} bytes | last changed {s['modified']:%d %b %Y %H:%M:%S} | {'readable' if s['valid_json'] else 'NOT READABLE (damaged)'}")
    if s["lists"]:
        for name, n in s["lists"].items():
            out(f"  list '{name}': {n if n is not None else '?'} symbol(s)")
    elif s["valid_json"]:
        out("  (the file is readable but its layout is not the usual one, so the lists are not itemised)")
    out(f"Safety copies: {s['backups']} (newest {G.KEEP} are kept)")
    if not s["valid_json"]:
        out("Restore the newest readable copy with:  python scripts/watchlist_tools.py list   then   python scripts/watchlist_tools.py restore NAME")
        return 1
    return 0


def main(argv=None, out=print) -> int:
    ap = argparse.ArgumentParser(description="Look after the watchlists file. See the top of this file.")
    ap.add_argument("command", choices=["status", "backup", "list", "restore"])
    ap.add_argument("name", nargs="?")
    ap.add_argument("--path", default=None)
    args = ap.parse_args(argv)
    path = Path(args.path) if args.path else default_path()
    if args.command == "status":
        return cmd_status(path, out)
    if args.command == "backup":
        if not path.is_file():
            out(f"STOP: there is no watchlists file at {path} to copy.")
            return 1
        dest = G.backup(path)
        out(f"Saved a safety copy: {dest.name}" if dest else "Nothing to do: the newest safety copy is already identical to your file (or the file is empty).")
        return 0
    if args.command == "list":
        copies = G.list_backups(path)
        if not copies:
            out("No safety copies yet: one is saved before every change you make to a list.")
            return 0
        for c in copies:
            out(f"{c.name}   {G.label(c.name)}   {c.stat().st_size:,} bytes")
        return 0
    if not args.name:
        out("STOP: say which copy to restore, for example:  python scripts/watchlist_tools.py restore watchlists_20261213_101500_000000.json  (see 'list').")
        return 1
    try:
        G.restore(path, args.name)
    except G.GuardError as e:
        out(f"STOP: {e}")
        return 1
    out(f"Restored {args.name}. Your previous file was saved as a safety copy first. Reload the Watchlist page.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
