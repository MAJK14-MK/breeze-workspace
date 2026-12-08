"""Store option chains that were fetched but not saved. Makes NO Breeze calls, needs no secrets.

Every chain run writes its raw responses to data/raw_chains/<date>_<time>_<label>/ before
processing them. If the saving step failed, run this to store them from those files.
Do not run it at the same time as another script (the database allows one at a time).

  python scripts/restore_raw_chains.py                 # list the saved runs
  python scripts/restore_raw_chains.py LATEST          # store the newest run
  python scripts/restore_raw_chains.py data\\raw_chains\\2026-12-08_164800_eod
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db, fno, rawsave

runs = rawsave.list_runs()
if len(sys.argv) < 2:
    print("Saved chain runs (oldest first):")
    for p in runs:
        print("  ", p, f"({len(list(p.glob('*.csv')))} chains)")
    if not runs:
        print("   none yet")
    print("\nTo store one:  python scripts/restore_raw_chains.py LATEST")
    raise SystemExit(0)

arg = sys.argv[1]
if arg.upper() == "LATEST":
    if not runs:
        raise SystemExit("No saved chain runs found in data/raw_chains/.")
    folder = runs[-1]
else:
    folder = Path(arg)
try:
    chains, label, saved_at = rawsave.load_raw_chains(folder)
except (FileNotFoundError, ValueError) as e:
    raise SystemExit(f"STOP: {e}")
print(f"Run {folder.name}: {len(chains)} chains, label {label}, saved {saved_at:%Y-%m-%d %H:%M:%S}")

con = db.connect()
db.init_schema(con)
res = fno.store_chains(con, chains, label, saved_at)
con.close()
if res["error"]:
    raise SystemExit(f"NOT STORED: {res['error']}")
print(f"Stored {res['rows']:,} rows from {res['chains']} chains under snapshot date {res['run_date']} (label {label}).")
print("Next: python scripts/check_fno.py")
