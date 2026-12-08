"""Step 13: list the data-quality flags in your stored daily prices. READ-ONLY.

Makes no Breeze calls, needs no secrets, and changes nothing in the database. The flags are worked
out from your adjusted prices and the corporate_actions table each time, so there is nothing to save
and nothing extra to back up. Do not run it at the same time as another script (the database allows
one at a time).

  bad_candle     a one-day spike of 1.5x or more that came back: the candle's prices are not real
  suspect_spike  the same pattern, smaller (19% to 1.5x): may be real, listed for review only
  level_break    the ex-date of a demerger or capital reduction: the return that day is not a real return
  gap            first candle after more than 7 days without candles: the return into it spans days

Run:  python scripts/build_quality_flags.py
In your own code:
  from core import db, quality
  df = quality.load_clean_daily(db.connect(read_only=True))   # adjusted prices + dq_flags, price_ok, return_ok, ret
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from core import adjust, db, quality, settings

ap = argparse.ArgumentParser()
ap.add_argument("--show", type=int, default=40, help="rows to print per list (default 40)")
ap.add_argument("--big", type=float, default=0.40, help="size of the 'big move' check (default 0.40)")
args = ap.parse_args()

pd.set_option("display.width", 230)
pd.set_option("display.max_colwidth", 70)

con = db.connect(read_only=True)
try:
    adj = adjust.load_adjusted_daily(con)
    actions = adjust.read_table(con)
except adjust.AdjustError as e:
    con.close()
    raise SystemExit(f"STOP: {e}")
sym = dict(con.execute("SELECT breeze_code, nse_symbol FROM instruments").fetchall())
con.close()
if adj.empty:
    raise SystemExit("No daily candles stored. Run scripts/download_history.py first.")
adj["ts"] = pd.to_datetime(adj["ts"])

flags = quality.build_flags(adj, actions)
out = quality.add_returns(quality.apply_flags(adj, flags))
flags["symbol"] = [sym.get(c, c) for c in flags["stock_code"]]
close_of = dict(zip(zip(out["stock_code"], out["ts"].dt.strftime("%Y-%m-%d")), out["close"]))
flags["close"] = [close_of.get((c, pd.Timestamp(d).strftime("%Y-%m-%d"))) for c, d in zip(flags["stock_code"], flags["trade_date"])]
flags["date"] = pd.to_datetime(flags["trade_date"]).dt.strftime("%Y-%m-%d")

n_codes, n = out["stock_code"].nunique(), len(out)
print(f"Instruments: {n_codes} | daily candles: {n:,} | {out['ts'].min():%Y-%m-%d} to {out['ts'].max():%Y-%m-%d}")
print(f"Split and bonus adjustments applied: {int(adj['adj_factor'].ne(1.0).sum()):,} candles carry an adjustment factor\n")

counts = flags["flag"].value_counts()
meaning = {
    "bad_candle": "prices not real: do not use these candles or the returns into and out of them",
    "suspect_spike": "reverting move smaller than 1.5x: may be real, candle stays usable",
    "level_break": "demerger or capital reduction ex-date: the return that day is not a real return",
    "gap": "first candle after more than 7 days with no candles: the return spans several days",
}
for k in ("bad_candle", "suspect_spike", "level_break", "gap"):
    print(f"  {k:14s} {int(counts.get(k, 0)):4d} candles   {meaning[k]}")

no_prev = out.groupby("stock_code").cumcount().eq(0).to_numpy()
blank = int((out["ret"].isna() & ~no_prev).sum())
print(f"\nReturns: {int(out['ret'].notna().sum()):,} valid | {blank:,} blanked by a flag (plus {int(no_prev.sum())} first candles, which have no previous close)")

raw_ret = out["close"] / out.groupby("stock_code")["close"].shift(1) - 1
for label, th in (("19% or more", quality.corp_actions.MIN_MOVE), (f"{args.big:.0%} or more", args.big)):
    print(f"One-day moves of {label}: adjusted prices, all candles {int((raw_ret.abs() >= th).sum())}  ->  valid returns only {int((out['ret'].abs() >= th).sum())}")


def show(title, d, cols, n):
    print(f"\n=== {title}: {len(d)} ===")
    if d.empty:
        print("none")
        return
    o = d[cols].copy()
    for c in ("close", "ret", "prev"):
        if c in o:
            o[c] = o[c].astype(float).round(2)
    print(o.head(n).to_string(index=False))
    if len(d) > n:
        print(f"... {len(d) - n} more (all rows are in the CSV)")


for flag, title in (("bad_candle", "Bad candles"), ("suspect_spike", "Suspect spikes (review)"),
                    ("level_break", "Demerger and capital-reduction days"), ("gap", "Gaps")):
    show(title, flags[flags["flag"] == flag].sort_values(["date", "symbol"]), ["symbol", "date", "close", "detail"], args.show)

out["symbol"] = [sym.get(c, c) for c in out["stock_code"]]
big = out[out["ret"].abs() >= args.big].copy()
big["date"] = big["ts"].dt.strftime("%Y-%m-%d")
show(f"Valid one-day moves of {args.big:.0%} or more still left (real crashes or something I did not expect)",
     big.sort_values("date"), ["symbol", "date", "close", "ret"], args.show)
print("\nWhat to expect: nothing left here if every large move was a spike, a demerger or a split. "
      "Anything listed is either a real move or a case to send me.")

export = Path(settings.DATA_DIR) / "exports"
export.mkdir(exist_ok=True)
flags[["symbol", "stock_code", "date", "flag", "close", "detail"]].to_csv(export / "quality_flags.csv", index=False)
print("\nSaved: data/exports/quality_flags.csv\nNothing in the database was changed.")
