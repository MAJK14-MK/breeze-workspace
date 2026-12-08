"""Step 9b: check each mapped Breeze code against Breeze itself.

For every instrument it asks for ~10 days of daily candles. A code is
'verified' if candles come back with a positive close, 'failed' if not.
Progress is saved after every stock, so you can stop and run it again; it
skips the ones already verified. Prints no secrets.

Run:
  python scripts/verify_mapping.py                  # F&O stocks + indices (about 200 calls)
  python scripts/verify_mapping.py --symbols RELIANCE,TCS,HDFCBANK
  python scripts/verify_mapping.py --limit 10       # small trial first
  python scripts/verify_mapping.py --retry-failed
"""
import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db, settings
from core.breeze_client import (BreezeClient, BreezeError, DailyLimitReached,
                                SessionExpired)

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", help="comma-separated NSE symbols")
ap.add_argument("--limit", type=int, help="check only the first N")
ap.add_argument("--retry-failed", action="store_true")
ap.add_argument("--scope", choices=["fno", "all"], default="fno",
                help="fno = F&O stocks and indices (default); all = every cash stock")
args = ap.parse_args()

con = db.connect()
db.init_schema(con)
total = con.execute("SELECT count(*) FROM instruments").fetchall()[0][0]
if total == 0:
    raise SystemExit("The instruments table is empty. Run scripts/build_instruments.py first.")

statuses = ["unverified"] + (["failed"] if args.retry_failed else [])
where = "mapping_status IN (" + ",".join(f"'{s}'" for s in statuses) + ")"
if args.symbols:
    names = ",".join("'" + s.strip().upper().replace("'", "") + "'" for s in args.symbols.split(","))
    where = f"nse_symbol IN ({names})"
elif args.scope == "fno":
    where += " AND (has_fno OR is_index)"
todo = con.execute(
    f"SELECT nse_symbol, breeze_code, is_index FROM instruments WHERE {where} "
    "ORDER BY is_index DESC, nse_symbol").fetchall()
if args.limit:
    todo = todo[: args.limit]
print(f"To check: {len(todo)} instruments (each uses 1 call).")
if not todo:
    print("Nothing to do.")
    raise SystemExit(0)

try:
    client = BreezeClient.from_secrets(con=con).connect()
except BreezeError as e:
    raise SystemExit(f"STOP: {e}")
print(client.summary(), "\n")

end = datetime.now()
start = end - timedelta(days=10)
ok = failed = errors = 0
failures, error_list, consecutive_errors = [], [], 0

for i, (sym, code, is_index) in enumerate(todo, 1):
    status, note = None, ""
    try:
        df = client.historical(interval="1day", from_date=start, to_date=end,
                               stock_code=code, exchange_code="NSE", product_type="cash")
        consecutive_errors = 0
        if df.empty:
            status, note = "failed", "no candles returned"
        else:
            close = pd.to_numeric(df["close"], errors="coerce").dropna()
            if close.empty or close.iloc[-1] <= 0:
                status, note = "failed", "no valid close price"
            else:
                status = "verified"
    except (SessionExpired, DailyLimitReached) as e:
        print(f"\nSTOPPED: {e}\nProgress is saved. Fix this and run the script again.")
        break
    except BreezeError as e:
        errors += 1
        consecutive_errors += 1
        error_list.append((sym, code, str(e)[:160]))
        if consecutive_errors >= 5:
            print("\nSTOPPED: 5 errors in a row. Check your internet connection and session key.")
            break
        continue

    con.execute("UPDATE instruments SET mapping_status = ?, updated_at = ? WHERE nse_symbol = ?",
                [status, datetime.now(), sym])
    if status == "verified":
        ok += 1
    else:
        failed += 1
        failures.append((sym, code, note))
    if i % 20 == 0 or i == len(todo):
        print(f"  {i}/{len(todo)} checked | verified {ok} | failed {failed} | errors {errors}")

print(f"\nVerified: {ok} | Failed: {failed} | Errors (left unchecked): {errors}")
if failures:
    print("\nFailed mappings (NSE symbol -> Breeze code):")
    for s, c, n in failures[:40]:
        print(f"  {s:12s} -> {c:10s} {n}")
    export = settings.DATA_DIR / "exports"
    export.mkdir(exist_ok=True)
    pd.DataFrame(failures, columns=["nse_symbol", "breeze_code", "reason"]).to_csv(
        export / "mapping_failures.csv", index=False)
    print("Full list: data/exports/mapping_failures.csv")
if error_list:
    print("\nErrors:")
    for s, c, m in error_list[:10]:
        print(f"  {s} ({c}): {m}")
print("\n" + client.summary())
print("\nStatus summary:")
for st, n in con.execute("SELECT mapping_status, count(*) FROM instruments GROUP BY 1 ORDER BY 1").fetchall():
    print(f"  {st:12s} {n}")
con.close()
