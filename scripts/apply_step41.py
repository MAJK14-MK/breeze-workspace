"""Step 41 (look and feel): puts the four new files in place, after copying your current ones to data/backups/step41/<time>/.
    python scripts/apply_step41.py          install (the new files must be in the folder  step41\\  next to  scripts\\ , as the zip extracts them)
    python scripts/apply_step41.py --undo   put back the copies made by the last install
Files: workspace/theme.py, workspace/account.py, workspace/auth.py, workspace/views/watchlist_kite.py. Nothing else is touched; no data, no list, no password is changed."""
import argparse, shutil, sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ["workspace/theme.py", "workspace/account.py", "workspace/auth.py", "workspace/views/watchlist_kite.py"]
SRC = ROOT / "step41"
BK = ROOT / "data" / "backups" / "step41"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--undo", action="store_true")
    a = ap.parse_args(argv)
    if a.undo:
        runs = sorted(p for p in BK.iterdir() if p.is_dir()) if BK.is_dir() else []
        if not runs:
            print("STOP: no Step 41 backup found, nothing was changed.")
            return 1
        last = runs[-1]
        for f in FILES:
            if (last / f).exists():
                shutil.copy2(last / f, ROOT / f)
                print("restored", f)
        print(f"Done: the files from {last.name} are back.")
        return 0
    missing = [f for f in FILES if not (SRC / f).exists()]
    if missing:
        print("STOP: these new files were not found in step41\\: " + ", ".join(missing) + ". Extract the zip into the project folder. Nothing was changed.")
        return 1
    for f in FILES:
        if not (ROOT / f).exists():
            print(f"STOP: {f} is not in your project, so this is not the project these files were made for. Nothing was changed.")
            return 1
    for f in ["workspace/passwords.py", "workspace/watchlist_store.py", "workspace/authcore.py", "core/watchlist_guard.py"]:
        if not (ROOT / f).exists():
            print(f"STOP: {f} is missing; the new files need it. Nothing was changed.")
            return 1
    dest = BK / datetime.now().strftime("%Y%m%d_%H%M%S")
    for f in FILES:
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / f, dest / f)
    for f in FILES:
        compile((SRC / f).read_text(encoding="utf-8"), f, "exec")
    for f in FILES:
        shutil.copy2(SRC / f, ROOT / f)
        print("changed", f)
    print(f"Done. Your previous files are in {dest}. To go back:  python scripts/apply_step41.py --undo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
