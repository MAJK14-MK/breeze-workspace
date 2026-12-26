"""Step 10: download daily candles (once), then extend them each day.

Safe to stop and run again: every chunk is saved before the next is requested.
Prints no secrets. Do not run two scripts at the same time (the database
allows one at a time).

Examples:
  python scripts/download_history.py --dry-run                 # plan only, no login
  python scripts/download_history.py --symbols NIFTY,RELIANCE,TCS
  python scripts/download_history.py                           # F&O stocks + indices
  python scripts/download_history.py --years 8 --max-calls 1500
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db, history, settings
from core.breeze_client import BreezeClient, BreezeError

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", help="comma-separated NSE symbols (index codes such as NIFTY work too)")
ap.add_argument("--scope", choices=["fno", "all", "daily"], default="fno",
                help="fno = F&O stocks and indices (default); all = every cash stock; daily = F&O + indices + config/daily_symbols.txt (Step 45)")
ap.add_argument("--years", type=float, default=5, help="how much history to hold (default 5)")
ap.add_argument("--chunk-days", type=int, default=700, help="calendar days per request (default 700)")
ap.add_argument("--max-calls", type=int, default=2000, help="stop after this many calls in one run")
ap.add_argument("--limit", type=int, help="only the first N instruments")
ap.add_argument("--retry-failed", action="store_true", help="include instruments marked failed")
ap.add_argument("--dry-run", action="store_true", help="show the plan and stop (no login, no calls)")
args = ap.parse_args()

con = db.connect()
db.init_schema(con)
history.ensure_tables(con)

if con.execute("SELECT count(*) FROM instruments").fetchall()[0][0] == 0:
    raise SystemExit("The instruments table is empty. Run scripts/build_instruments.py first.")

statuses = ["unverified", "verified"] + (["failed"] if args.retry_failed else [])
where = "mapping_status IN (" + ",".join(f"'{s}'" for s in statuses) + ")"
if args.symbols:
    names = ",".join("'" + s.strip().upper().replace("'", "") + "'" for s in args.symbols.split(",") if s.strip())
    where = f"nse_symbol IN ({names})"
elif args.scope == "fno":
    where += " AND (has_fno OR is_index)"
elif args.scope == "daily":                                     # Step 45: F&O stocks + indices + config/daily_symbols.txt
    _daily_file = Path(__file__).resolve().parents[1] / "config" / "daily_symbols.txt"
    _daily = [s.strip().upper().replace("'", "") for s in (_daily_file.read_text(encoding="utf-8").splitlines() if _daily_file.exists() else [])
              if s.strip() and not s.strip().startswith("#")]
    if _daily:
        where += " AND (has_fno OR is_index OR nse_symbol IN (" + ",".join("'" + s + "'" for s in _daily) + "))"
    else:
        print("note: config/daily_symbols.txt is missing or empty, so only the F&O stocks and indices are updated (run scripts/build_daily_list.py).")
        where += " AND (has_fno OR is_index)"
rows = con.execute(
    f"SELECT nse_symbol, breeze_code, is_index, mapping_status FROM instruments WHERE {where} "
    "ORDER BY is_index DESC, nse_symbol").fetchall()
if args.limit:
    rows = rows[: args.limit]
instruments = [{"symbol": s, "code": c, "is_index": bool(i), "mapping": m} for s, c, i, m in rows]
if not instruments:
    raise SystemExit("No matching instruments. Check the symbols, or try --retry-failed.")

now = datetime.now()
exp = history.expected_complete(now)
target = history.target_start(now.date(), args.years)
plans = {i["code"]: history.plan_calls(con, i["code"], exp, target, args.chunk_days) for i in instruments}
total = sum(plans.values())
today_calls = con.execute("SELECT calls FROM api_calls_daily WHERE day = ?", [now.date()]).fetchall()
today_calls = int(today_calls[0][0]) if today_calls else 0

print(f"Instruments: {len(instruments)} | latest finished trading day: {exp} | history from: {target}")
print(f"Calls needed (upper bound): {total} | already used today: {today_calls} | run limit: {args.max_calls}")
up_to_date = sum(1 for v in plans.values() if v == 0)
print(f"Already up to date: {up_to_date} | to fetch: {len(instruments) - up_to_date}")
if total > args.max_calls:
    print(f"This will take about {-(-total // args.max_calls)} runs at the current limit.")
if args.dry_run:
    print("\nDry run only. No login, no calls.")
    con.close()
    raise SystemExit(0)
if total == 0:
    print("\nNothing to do.")
    con.close()
    raise SystemExit(0)

try:
    client = BreezeClient.from_secrets(con=con).connect()
except BreezeError as e:
    raise SystemExit(f"STOP: {e}")
print(client.summary(), "\n")

started = datetime.now()


def progress(i, n, r):
    if i % 10 == 0 or i == n:
        print(f"  {i}/{n} done | calls this run {client.calls_this_run}")


run = history.run_sync(client, con, instruments, now, args.years, args.chunk_days,
                       args.max_calls, progress)
results = run["results"]

# keep the instruments table in step with what we learned
by_code = {i["code"]: i for i in instruments}
for r in results:
    inst = by_code[r["code"]]
    if r["status"] == "failed":
        con.execute("UPDATE instruments SET mapping_status = 'failed', updated_at = ? WHERE nse_symbol = ?",
                    [datetime.now(), inst["symbol"]])
    elif r["status"] in ("ok", "up_to_date") and r.get("total", 0) > 0 and inst["mapping"] == "unverified":
        con.execute("UPDATE instruments SET mapping_status = 'verified', updated_at = ? WHERE nse_symbol = ?",
                    [datetime.now(), inst["symbol"]])

stop_text = {
    "session": "The session key expired. Generate a new one, update secrets.toml, and run again.",
    "daily_cap": "The daily call budget was reached. Run again tomorrow.",
    "run_cap": f"The run limit of {args.max_calls} calls was reached. Run again to continue.",
    "errors": "Five instruments in a row failed with errors. Check your connection and session key.",
}
if run["stopped"]:
    print("\nSTOPPED:", stop_text[run["stopped"]], "Progress is saved.")

rows_written = sum(r.get("rows", 0) for r in results)
fetched = [r for r in results if r["status"] == "ok"]
failed = [r for r in results if r["status"] == "failed"]
errors = [r for r in results if r["status"] == "error"]
print(f"\nProcessed: {len(results)} of {len(instruments)} | fetched: {len(fetched)} | "
      f"already up to date: {sum(1 for r in results if r['status'] == 'up_to_date')}")
print(f"Candles written: {rows_written:,} | bad candles dropped: {sum(r.get('bad', 0) for r in results)}")
print(f"Listed later than the requested start: {sum(1 for r in results if 'listed later than the requested start' in r['notes'])}")
capped = [r["symbol"] for r in results if "possible row cap" in r["notes"]]
if capped:
    print(f"Possible row cap (response of {history.CAP_WARN_ROWS}+ rows) for: {capped[:10]}. "
          "Re-run with a smaller --chunk-days if the data looks cut off.")
if failed:
    print("\nNo candles returned for:")
    for r in failed[:30]:
        print(f"  {r['symbol']:12s} -> {r['code']}")
if errors:
    print("\nErrors:")
    for r in errors[:10]:
        print(f"  {r['symbol']} ({r['code']}): {r['notes'][0]}")
if failed or errors:
    export = settings.DATA_DIR / "exports"
    export.mkdir(exist_ok=True)
    pd.DataFrame([{"symbol": r["symbol"], "code": r["code"], "status": r["status"],
                   "note": "; ".join(r["notes"])} for r in failed + errors]).to_csv(
        export / "history_problems.csv", index=False)
    print("Full list: data/exports/history_problems.csv")

print("\n" + client.summary())
try:
    db.log_run(con, "download_history", started, run["stopped"] or "ok",
               rows_written=rows_written, calls_used=client.calls_this_run,
               message=f"{len(results)} instruments")
except Exception as e:  # logging must never break the run
    print("(Could not write the run log:", type(e).__name__ + ")")
con.close()
print("Done. Next: python scripts/check_history.py")
