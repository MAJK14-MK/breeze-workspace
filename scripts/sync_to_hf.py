"""Step 12: back up the local database to your private Hugging Face dataset.

Run it after each collection. Only the files whose content changed are uploaded, all in one commit.
It reads the database read-only, never changes it, and makes no Breeze calls.
Do not run it at the same time as another script (the database allows one at a time).

  python scripts/sync_to_hf.py --remote-dir data\\hf_rehearsal   # rehearsal into a folder: no network, no token
  python scripts/sync_to_hf.py --dry-run                          # real dataset, but upload nothing
  python scripts/sync_to_hf.py                                    # the real backup
  python scripts/sync_to_hf.py --allow-shrink                     # only if a table really should be smaller

Needs BZW_HF_TOKEN and BZW_HF_REPO in .streamlit/secrets.toml (already there from Step 3).
The dataset must be private; a public one is refused.
"""
import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db, hf_sync, settings

ap = argparse.ArgumentParser()
ap.add_argument("--remote-dir", help="rehearse into this folder instead of Hugging Face (no network, no token)")
ap.add_argument("--dry-run", action="store_true", help="show what would be uploaded, upload nothing")
ap.add_argument("--allow-shrink", action="store_true", help="allow a table to hold far fewer rows than the backup")
ap.add_argument("--keep-files", action="store_true", help="keep the temporary Parquet files in data/sync_tmp")
args = ap.parse_args()

if not Path(settings.DB_PATH).exists():
    raise SystemExit(f"STOP: there is no database at {settings.DB_PATH}.")

if args.remote_dir:
    remote = hf_sync.DirRemote(args.remote_dir)
else:
    missing = [n for n in ("BZW_HF_TOKEN", "BZW_HF_REPO") if not settings.has_secret(n)]
    if missing:
        raise SystemExit(f"STOP: missing in .streamlit/secrets.toml: {missing}")
    remote = hf_sync.HfRemote(settings.get_secret("BZW_HF_REPO"), settings.get_secret("BZW_HF_TOKEN"))

workdir = Path(settings.DATA_DIR) / "sync_tmp"
shutil.rmtree(workdir, ignore_errors=True)
try:
    con = db.connect(read_only=True)
except Exception as e:
    raise SystemExit(f"STOP: could not open the database ({type(e).__name__}). Is another script using it?\n{str(e)[:200]}")

now = datetime.now()
print(f"Backup target: {remote.name}" + ("   (dry run: nothing will be uploaded)" if args.dry_run else ""))
try:
    res = hf_sync.sync(con, remote, workdir, now, dry_run=args.dry_run, allow_shrink=args.allow_shrink)
except hf_sync.SyncError as e:
    con.close()
    shutil.rmtree(workdir, ignore_errors=True)
    raise SystemExit(str(e))
except Exception as e:
    con.close()
    shutil.rmtree(workdir, ignore_errors=True)
    raise SystemExit(f"STOP: the sync failed ({type(e).__name__}): {str(e)[:300]}\nNothing is half-uploaded: a commit is all or nothing.")
con.close()

print("\nTables in this database:")
for t, n in res["tables"].items():
    print(f"  {t:24s} {n:>10,} rows")
if res["skipped"]:
    print("  not present in this database (skipped):", ", ".join(res["skipped"]))
print(f"\nFiles: {res['files']} | changed: {len(res['changed'])} | unchanged: {res['unchanged']}")
for p in res["changed"][:25]:
    m = res["meta"][p]
    print(f"   {p:62s} {m['rows']:>9,} rows  {m['bytes'] / 1024:>8,.0f} KB")
if len(res["changed"]) > 25:
    print(f"   ... {len(res['changed']) - 25} more")
size = res["uploaded_bytes"]
size_text = f"{size / 1e6:.2f} MB" if size >= 1e6 else f"{size / 1024:.0f} KB"
if not args.keep_files:
    shutil.rmtree(workdir, ignore_errors=True)
if res["committed"]:
    print(f"\nUploaded {size_text} in one commit.")
    print("Done. To test the backup: python scripts/restore_from_hf.py --compare")
elif args.dry_run:
    print(f"\nDry run: {len(res['changed'])} file(s) ({size_text}) would be uploaded. Nothing was uploaded.")
else:
    print("\nNothing to upload: the backup is already up to date.")
    print("Done. To test the backup: python scripts/restore_from_hf.py --compare")
