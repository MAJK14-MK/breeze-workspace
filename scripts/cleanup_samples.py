"""Step 11 cleanup: remove the demonstration rows that the Step 7 sample load put
into the real database. Makes no Breeze calls and needs no secrets.

It removes only two things:
  1. Futures candles for contracts the collector has never synced (no row in
     futures_status). These are the 14 rows loaded from the probe samples
     (NIFTY and RELIANCE, 7 days each). Left in place, they stop the collector
     from fetching those two contracts' earlier history.
  2. Option-chain rows labelled 'probe': a mid-session sample, not an
     end-of-day snapshot.

Nothing else is touched. The default is a preview; add --yes to delete.

Run:
  python scripts/cleanup_samples.py          # preview
  python scripts/cleanup_samples.py --yes    # delete
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db

ap = argparse.ArgumentParser()
ap.add_argument("--yes", action="store_true", help="really delete (the default is a preview)")
ap.add_argument("--max-rows", type=int, default=200,
                help="refuse to delete more futures rows than this (default 200)")
args = ap.parse_args()

con = db.connect()
q = lambda sql, p=None: con.execute(sql, p or []).fetchall()

try:
    status_keys = {(c, str(e)) for c, e in q("SELECT stock_code, expiry_date FROM futures_status")}
except Exception:
    con.close()
    raise SystemExit("The futures_status table does not exist yet. Run the collector once first:\n"
                     "  python scripts/collect_fno.py futures --limit 3")
if not status_keys:
    con.close()
    raise SystemExit("futures_status is empty, so there is nothing to compare against. "
                     "Run the collector once first:\n  python scripts/collect_fno.py futures --limit 3")

fut = q("SELECT stock_code, expiry_date, count(*), min(trade_date), max(trade_date) "
        "FROM futures_daily GROUP BY 1, 2 ORDER BY 1, 2")
orphans = [row for row in fut if (row[0], str(row[1])) not in status_keys]
orphan_rows = sum(int(r[2]) for r in orphans)
n_probe = q("SELECT count(*) FROM option_chain_snapshots WHERE snapshot_label = 'probe'")[0][0]

print(f"Contracts synced by the collector (kept): {len(status_keys)}")
print(f"\n1. Futures contracts with candles but never synced by the collector: {len(orphans)} "
      f"({orphan_rows} rows)")
for c, e, n, a, b in orphans:
    print(f"     {c:10s} expiry {e}  {n} rows  {a} to {b}")
print(f"2. Option-chain rows labelled 'probe': {n_probe}")

if orphan_rows > args.max_rows:
    con.close()
    raise SystemExit(f"\nSTOP: {orphan_rows} futures rows is more than the limit of {args.max_rows}. "
                     "This script expects about 14. Nothing was deleted. "
                     "Send me this output before going further.")
if not orphans and not n_probe:
    con.close()
    raise SystemExit("\nNothing to clean up.")
if not args.yes:
    con.close()
    raise SystemExit("\nPreview only. Nothing was deleted. Run again with --yes to delete.")

for c, e, n, a, b in orphans:
    con.execute("DELETE FROM futures_daily WHERE stock_code = ? AND expiry_date = ?", [c, e])
con.execute("DELETE FROM option_chain_snapshots WHERE snapshot_label = 'probe'")

left_f = q("SELECT count(*) FROM futures_daily")[0][0]
left_p = q("SELECT count(*) FROM option_chain_snapshots WHERE snapshot_label = 'probe'")[0][0]
other = q("SELECT count(*) FROM option_chain_snapshots")[0][0]
print(f"\nDeleted. Futures rows left: {left_f} | probe chain rows left: {left_p} | "
      f"other chain rows kept: {other}")
con.close()
print("Done. Next: run the collector after 4:00 PM.")
