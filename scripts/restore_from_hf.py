"""Step 12: rebuild a database from the backup, into a NEW file. Never touches your real database.

  python scripts/restore_from_hf.py --compare                       # restore, then compare with the real database
  python scripts/restore_from_hf.py --into data\\bzw_restored.duckdb  # choose the new file
  python scripts/restore_from_hf.py --remote-dir data\\hf_rehearsal   # restore from the rehearsal folder

It refuses to write into a file that already exists. If the restore fails, the new file is deleted, so a
half-restored database can never be mistaken for a good one.
With --compare the real database is opened read-only, so close any other script first.
To use the restored database as your real one (for example on a new laptop), put it at data\\bzw.duckdb.
"""
import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
from core import adjust, db, fno, hf_sync, history, settings

ap = argparse.ArgumentParser()
ap.add_argument("--into", default=str(Path(settings.DATA_DIR) / "bzw_restored.duckdb"), help="the NEW database file")
ap.add_argument("--remote-dir", help="restore from this folder instead of Hugging Face")
ap.add_argument("--compare", action="store_true", help="compare the restored tables with the real database")
args = ap.parse_args()

target = Path(args.into)
if target.exists():
    raise SystemExit(f"STOP: {target} already exists. Restoring never overwrites. Delete it or choose another file with --into.")
if args.remote_dir:
    remote = hf_sync.DirRemote(args.remote_dir)
else:
    missing = [n for n in ("BZW_HF_TOKEN", "BZW_HF_REPO") if not settings.has_secret(n)]
    if missing:
        raise SystemExit(f"STOP: missing in .streamlit/secrets.toml: {missing}")
    remote = hf_sync.HfRemote(settings.get_secret("BZW_HF_REPO"), settings.get_secret("BZW_HF_TOKEN"))

target.parent.mkdir(parents=True, exist_ok=True)
workdir = Path(settings.DATA_DIR) / "restore_tmp"
shutil.rmtree(workdir, ignore_errors=True)
print(f"Restoring from {remote.name} into {target}")
con = duckdb.connect(str(target))
try:
    db.init_schema(con)
    history.ensure_tables(con)
    fno.ensure_tables(con)
    adjust.ensure_table(con)
    res = hf_sync.restore(remote, con, workdir)
except Exception as e:
    try:
        con.close()
    except Exception:
        pass
    for f in (target, Path(str(target) + ".wal")):
        if f.exists():
            f.unlink()
    shutil.rmtree(workdir, ignore_errors=True)
    if isinstance(e, hf_sync.SyncError):
        raise SystemExit(f"STOP: {e}\nThe new file was deleted.")
    raise SystemExit(f"STOP: the restore failed ({type(e).__name__}): {str(e)[:300]}\nThe new file was deleted.")

restored = hf_sync.table_counts(con)
con.close()
shutil.rmtree(workdir, ignore_errors=True)
print(f"\nRestored {res['files']} files. The backup was written {res['written_at']}.")
print("\nTables in the restored database:")
for t, n in restored.items():
    print(f"  {t:24s} {n:>10,} rows")

if args.compare:
    try:
        real = db.connect(read_only=True)
    except Exception as e:
        raise SystemExit(f"\nCould not open the real database to compare ({type(e).__name__}). Close other scripts and run again.")
    local = hf_sync.table_counts(real)
    real.close()
    print("\nComparison with the real database (restored | real):")
    worse = 0
    for t in sorted(set(restored) | set(local)):
        a, b = restored.get(t), local.get(t)
        flag = "same" if a == b else ("backup is behind" if (a or 0) < (b or 0) else "backup is ahead")
        worse += a != b
        print(f"  {t:24s} {a if a is not None else '-':>10} | {b if b is not None else '-':>10}   {flag}")
    print("\nAll tables match." if not worse else
          f"\n{worse} table(s) differ. 'Behind' is normal if you collected data after the last sync: run sync_to_hf.py again.")
print(f"\nThe restored database is at {target}. Your real database was not touched.")
