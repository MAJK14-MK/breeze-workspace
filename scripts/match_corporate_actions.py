"""Step 10d: match NSE's corporate-action record to your stored prices.

Reads the NSE file you downloaded, takes each split and bonus of a stock you hold,
and decides from YOUR prices whether it is still in the data (unadjusted) or Breeze
already adjusted it. Saves the result in a table called corporate_actions.

Your stored candles are never changed. Prices are adjusted when read.
Makes no Breeze calls and needs no secrets. Do not run it at the same time as another
script (the database allows one at a time).

Run:
  python scripts/match_corporate_actions.py "C:\\path\\to\\CF-CA-equities-01-01-2022-to-08-12-2026.csv" --no-write
  python scripts/match_corporate_actions.py "C:\\path\\to\\CF-CA-equities-01-01-2022-to-08-12-2026.csv"

--no-write shows everything and saves nothing. Run it first.
To correct a decision later, set the override column on one row (see the end of the output).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import adjust, db, settings

ap = argparse.ArgumentParser()
ap.add_argument("nse_file", help="the CSV downloaded from NSE (Corporate Filings > Corporate Actions)")
ap.add_argument("--no-write", action="store_true", help="show the result but save nothing")
ap.add_argument("--show", type=int, default=70, help="rows to print per list (default 70)")
args = ap.parse_args()

pd.set_option("display.width", 230)
pd.set_option("display.max_colwidth", 60)

try:
    events, rep = adjust.load_nse_events(args.nse_file)
except adjust.AdjustError as e:
    raise SystemExit(f"STOP: {e}")
print(f"NSE file: {rep['rows']:,} rows | bonus/split/consolidation events: {rep['factor_events']} "
      f"(same-day actions multiplied) | demergers: {rep['demergers']} | capital reductions: {rep['capital_reductions']}")
print(f"Ignored (NCRPS bonus or scheme of arrangement): {rep['ignored_ncrps_or_scheme']}")
if rep["unparsed"]:
    print("\nCould not read the factor of these rows (they are NOT adjusted; tell me about them):")
    for sym, purpose in rep["unparsed"]:
        print(f"   {sym}: {purpose}")

con = db.connect(read_only=args.no_write)
cur = con.execute('SELECT stock_code, ts, close FROM candles_cash WHERE "interval" = \'1day\' ORDER BY stock_code, ts')
candles = pd.DataFrame(cur.fetchall(), columns=["code", "ts", "close"])
inst = pd.DataFrame(con.execute("SELECT nse_symbol, breeze_code FROM instruments").fetchall(),
                    columns=["nse_symbol", "breeze_code"])
sym_of = dict(zip(inst["breeze_code"], inst["nse_symbol"]))
if candles.empty:
    con.close()
    raise SystemExit("No daily candles stored. Run scripts/download_history.py first.")

table, ignored = adjust.build_table(events, candles, inst)
n_codes = candles["code"].nunique()
print(f"\nStocks with stored daily candles: {n_codes} | NSE events for other stocks (ignored): {ignored}")
print(f"Events for the stocks you hold: {len(table)}\n")

table["mismatch"] = [adjust.mismatch_flag(r) for _, r in table.iterrows()]
counts = table["status"].value_counts()
meaning = {
    "unadjusted": "the drop is in your prices: these WILL be adjusted",
    "already_adjusted": "no drop in your prices: Breeze already adjusted these; left alone",
    "check": "in between or the wrong direction: you decide (override column)",
    "info": "demerger or capital reduction: no fixed factor, never adjusted",
    "not_yet": "ex-date after your last candle",
    "no_price_data": "no candles on one side of the ex-date",
}
for k in ("unadjusted", "already_adjusted", "check", "info", "not_yet", "no_price_data"):
    print(f"  {k:18s} {int(counts.get(k, 0)):4d}   {meaning[k]}")


def show(title, d, cols, n):
    print(f"\n=== {title}: {len(d)} ===")
    if d.empty:
        print("none")
        return
    o = d[cols].copy()
    for c in ("factor", "observed", "t_ratio"):
        if c in o:
            o[c] = o[c].astype(float).round(2)
    print(o.head(n).to_string(index=False))
    if len(d) > n:
        print(f"... {len(d) - n} more (all rows are in the CSV)")


cols = ["nse_symbol", "ex_date", "factor", "observed", "t_ratio", "mismatch", "purpose"]
show("Will be adjusted (unadjusted in your prices)", table[table.status == "unadjusted"].sort_values("ex_date"), cols, args.show)
show("Drop differs from the announced factor by more than 10% (look at these first)",
     table[table.mismatch].sort_values("ex_date"), cols[:5], args.show)
show("Check: you decide", table[table.status == "check"].sort_values("ex_date"), cols, args.show)
show("Already adjusted by Breeze (left alone)", table[table.status == "already_adjusted"].sort_values("ex_date"),
     ["nse_symbol", "ex_date", "factor", "observed", "t_ratio"], args.show)
show("Demergers and capital reductions (never adjusted)", table[table.status == "info"].sort_values("ex_date"),
     ["nse_symbol", "ex_date", "kind", "purpose"], args.show)
other = table[table.status.isin(["not_yet", "no_price_data"])]
show("Not testable", other.sort_values("ex_date"), ["nse_symbol", "ex_date", "status", "factor"], args.show)

export = settings.DATA_DIR / "exports"
export.mkdir(exist_ok=True)
table.to_csv(export / "corporate_actions_table.csv", index=False)
print("\nSaved a copy: data/exports/corporate_actions_table.csv")

if args.no_write:
    con.close()
    print("\n--no-write: nothing was saved. Run again without it to save the table.")
    raise SystemExit(0)

n = adjust.store_table(con, table.drop(columns=["mismatch"]))
print(f"\nSaved {n} rows to the corporate_actions table (any override you set earlier was kept).")
print("To change one decision, for example to apply an event marked 'check' or to skip one:")
print("   python -c \"import duckdb; c=duckdb.connect('data/bzw.duckdb'); "
      "c.execute(\\\"UPDATE corporate_actions SET override='skip' WHERE nse_symbol='SYMBOL' AND ex_date='YYYY-MM-DD'\\\")\"")
print("   (use 'apply' to force an event, 'skip' to leave it out, or set it to NULL to go back to automatic)")
con.close()
print("\nNext: python scripts/check_adjusted.py")
