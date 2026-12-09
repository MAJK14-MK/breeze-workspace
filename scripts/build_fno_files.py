"""Step 19: build the F&O files the F&O Move page reads. READ-ONLY for the database; writes only data/fno/ and data/fno_cache/.

build_snapshot.py runs this for you at the end (after the Step 19 patch); run it on its own only to rebuild the F&O files without a new snapshot.
Makes no Breeze calls and needs no secrets. Do not run it at the same time as another script that uses the database.

The first run works through every stored chain day (about 20 to 40 seconds a day on your machine); later runs only do days that are new, because a
stored chain never changes. If the volatility settings in core/fno_options.py change, the cache is rebuilt.

  python scripts/build_fno_files.py
  python scripts/build_fno_files.py --days 10        # keep the strikes of the last 10 days (default 6)
  python scripts/build_fno_files.py --data data2     # build from another data folder (reads data2/bzw.duckdb)
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import fno_files, settings

ap = argparse.ArgumentParser()
ap.add_argument("--days", type=int, default=fno_files.KEEP_STRIKE_DAYS, help="snapshot days of strikes to keep in the page's file (default 6)")
ap.add_argument("--overrides", default=str(ROOT / "config" / "futures_overrides.csv"))
ap.add_argument("--data", default=None, help="the data folder (default: the project's data folder); the database is read from <data>/bzw.duckdb")
args = ap.parse_args()

data_dir = Path(args.data) if args.data else Path(settings.DATA_DIR)
db = (data_dir / "bzw.duckdb") if args.data else Path(settings.DB_PATH)
if not db.exists():
    raise SystemExit(f"STOP: there is no database at {db}.")
try:
    import duckdb
    con = duckdb.connect(str(db), read_only=True)
except Exception as e:                                              # noqa: BLE001
    busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting"))
    raise SystemExit("STOP: " + ("another script is using the database. Wait for it to finish and run this again." if busy else f"the database could not be opened ({type(e).__name__})."))
try:
    meta = fno_files.build(con, data_dir / "fno", data_dir / "fno_cache", None, None, fno_files.default_futures_loader(args.overrides), args.days, db)
except fno_files.FnoFilesError as e:
    con.close()
    raise SystemExit(f"STOP: {e}")
except PermissionError:
    con.close()
    raise SystemExit("STOP: the F&O folder is in use (the workspace has its files open). Close the workspace window, run this again, then start the workspace.")
con.close()
c = meta["counts"]
print(f"\nF&O files written to {data_dir / 'fno'} in {meta['seconds']} seconds.")
print(f"  Chain days stored: {len(meta['days'])} ({meta['days'][0]} to {meta['days'][-1]}) | strikes kept for the last {len(meta['strike_days'])} day(s) | newest day: {c['chains_on_newest_day']} chains")
print(f"  Rows: {c['strike_rows']:,} strike rows, {c['history_rows']:,} chain summaries, {c['futures_rows']:,} futures rows | computed this run: {c['computed_summaries']} summary day(s), {c['computed_strikes']} strike day(s)")
print("  Change in open interest on the newest day: " + (", ".join(f"{k} {v:,}" for k, v in sorted(meta["newest_day_status"].items(), key=lambda kv: -kv[1])) or "none"))
for n in meta["notes"]:
    print("  note:", n)
print("\nNext: python scripts/run_workspace.py   (the F&O Move page)")
