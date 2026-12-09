"""Step 17: build the workspace snapshot from your database. READ-ONLY for the database; writes only into data/snapshot/.

Reads prices, futures and option chains, runs the Step 15 indicator engine and the Step 16 F&O engine, and writes the Parquet files
the Streamlit workspace reads (see core/snapshot.py). Makes no Breeze calls and needs no secrets. Do not run it at the same time as
another script that uses the database (the database allows one at a time): it stops with a clear message if the database is busy.

It takes about a minute. The files replace the previous snapshot only when everything has been written, so a failure leaves the old
snapshot as it was. Run it after each evening's collection:

  python scripts/build_snapshot.py
  python scripts/build_snapshot.py --out data\\snapshot_test      # build somewhere else
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import health, settings, snapshot

ap = argparse.ArgumentParser()
ap.add_argument("--out", default=str(Path(settings.DATA_DIR) / "snapshot"), help="folder for the snapshot (default data/snapshot)")
ap.add_argument("--overrides", default=str(ROOT / "config" / "futures_overrides.csv"))
args = ap.parse_args()

db_path = Path(settings.DB_PATH)
if not db_path.exists():
    raise SystemExit(f"STOP: there is no database at {db_path}.")
try:
    import duckdb
    con = duckdb.connect(str(db_path), read_only=True)
except Exception as e:                                              # noqa: BLE001
    busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting"))
    raise SystemExit("STOP: " + ("another script is using the database (a collector, probably). Wait for it to finish and run this again."
                                 if busy else f"the database could not be opened ({type(e).__name__}): {str(e)[:200]}"))

now = datetime.now()
try:
    raw = health.collect_health(con, now, db_path)
    meta = snapshot.build_from_db(con, args.out, now, db_path, args.overrides, health_raw=raw)
except PermissionError:
    con.close()
    raise SystemExit("STOP: the snapshot folder is in use (the workspace has its files open). Close the workspace window, run this again, then start the workspace.")
except Exception as e:                                              # noqa: BLE001
    con.close()
    name = type(e).__name__
    if name in ("IndicatorError", "AdjustError", "SnapshotError", "FnoAdjustError", "FnoEngineError", "OptionsError"):
        raise SystemExit(f"STOP: {e}")
    raise
con.close()

c, d = meta["counts"], meta["dates"]
print(f"\nSnapshot written to {args.out} in {meta['seconds']} seconds.")
print(f"  Instruments: {c['instruments']} ({c['indices']} indices) | with futures: {c['with_futures']} | with option chains: {c['with_options']} | "
      f"chains with a reliable volatility: {c['iv_good']}")
print(f"  Prices to {d['prices']} | futures to {d['futures']} | option chains {d['options']}")
for f, size in snapshot.read_meta(args.out)["files"].items():
    print(f"  {f}: {size / 1e6:.2f} MB")
for n in meta["notes"]:
    print("  note:", n)
if Path(args.out).resolve() == (Path(settings.DATA_DIR) / "snapshot").resolve():          # only the real snapshot is logged, never a test build
    try:
        from core import signals
        sig = signals.log_from_snapshot(args.out, Path(settings.DATA_DIR) / "signals")
        print(f"\n  Signal log {sig['signal_date']}: {sig['new']} new, {sig['kept']} already logged, {sig['skipped_lagging']} left out (candle older than that date).")
    except Exception as e:                                          # noqa: BLE001 - the snapshot is built either way
        print(f"\n  (The signal log was not updated: {type(e).__name__}: {str(e)[:160]})")
if Path(args.out).resolve() == (Path(settings.DATA_DIR) / "snapshot").resolve():          # the F&O files are built beside the real snapshot only
    try:
        from core import fno_files
        fm = fno_files.build_from_path(settings.DB_PATH, Path(settings.DATA_DIR) / "fno", Path(settings.DATA_DIR) / "fno_cache", args.overrides)
        print(f"\n  F&O files: {len(fm['days'])} chain day(s), strikes kept for {len(fm['strike_days'])}, {fm['counts']['computed_summaries']} new day(s) worked on in {fm['seconds']} s. "
              f"Change in open interest on {fm['strike_days'][-1]}: " + (", ".join(f"{k} {v:,}" for k, v in sorted(fm["newest_day_status"].items(), key=lambda kv: -kv[1])) or "none"))
        for n in fm["notes"]:
            print("  note:", n)
    except Exception as e:                                          # noqa: BLE001 - the snapshot is built either way
        print(f"\n  (The F&O files were not updated: {type(e).__name__}: {str(e)[:160]})")
if Path(args.out).resolve() == (Path(settings.DATA_DIR) / "snapshot").resolve():          # the live outcomes are built beside the real snapshot only
    try:
        from core import outcomes
        om = outcomes.build_from_folders(args.out, Path(settings.DATA_DIR) / "signals", Path(settings.DATA_DIR) / "outcomes")
        print(f"\n  Live outcomes: {sum(om['counts'].values())} signal(s) replayed on candles to {om['asof']}: " + (", ".join(f"{k} {v}" for k, v in sorted(om["counts"].items(), key=lambda kv: -kv[1])) or "none"))
    except Exception as e:                                          # noqa: BLE001 - the snapshot is built either way
        print(f"\n  (The live outcomes were not updated: {type(e).__name__}: {str(e)[:160]})")
print("\nNext: python scripts/run_workspace.py")
