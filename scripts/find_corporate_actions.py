"""Step 10b: find splits, bonuses, spikes and other big one-day moves in the stored daily history.

READ-ONLY. Makes no Breeze calls, needs no secrets, changes nothing in the
database. Do not run it at the same time as another script (the database allows
one at a time).

Breeze's daily history is adjusted for SOME splits and bonuses and NOT for
others, so each event is found in the stored prices as a one-day move of 19% or
more (19%, not 20%, so a move of exactly 20% is not lost to price rounding).
Each move is classed from the prices alone, and every class is only a
CANDIDATE until it is confirmed against an exchange record:

  split_bonus_candidate  persistent fall by a clean factor of 2 or more
  bad_print              a one-day spike that came all the way back
  rebound                the return from a bad_print (its mirror, not a new event)
  check_manually         anything else (a 1:2 bonus is 1.5, a demerger, a real
                         crash, a price-band day, a rise that stayed)
  too_recent             too close to the end of the data to judge

Run:
  python scripts/find_corporate_actions.py
  python scripts/find_corporate_actions.py --min-move 0.15
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import corp_actions, db, settings

ap = argparse.ArgumentParser()
ap.add_argument("--min-move", type=float, default=corp_actions.MIN_MOVE,
                help=f"smallest one-day move to examine, as a fraction (default {corp_actions.MIN_MOVE})")
ap.add_argument("--show", type=int, default=60, help="rows to print per class (default 60)")
args = ap.parse_args()

pd.set_option("display.width", 220)
pd.set_option("display.max_columns", 20)

con = db.connect(read_only=True)
cur = con.execute('SELECT stock_code, ts, close FROM candles_cash WHERE "interval" = \'1day\' '
                  'ORDER BY stock_code, ts')
px = pd.DataFrame(cur.fetchall(), columns=["code", "ts", "close"])
sym = dict(con.execute("SELECT breeze_code, nse_symbol FROM instruments").fetchall())
con.close()
if px.empty:
    raise SystemExit("No daily candles stored. Run scripts/download_history.py first.")

ev = corp_actions.detect(px, args.min_move)
ev["symbol"] = ev["code"].map(sym).fillna(ev["code"])
gaps = corp_actions.find_gaps(px)
gaps["symbol"] = gaps["code"].map(sym).fillna(gaps["code"])

print(f"Instruments: {px['code'].nunique()} | candles: {len(px):,} | "
      f"{pd.to_datetime(px['ts']).min().date()} to {pd.to_datetime(px['ts']).max().date()}")
print(f"One-day moves of {args.min_move:.0%} or more: {len(ev)}\n")
counts = ev["class"].value_counts()
meaning = {
    "split_bonus_candidate": "persistent fall by a clean factor of 2 or more (a candidate, not confirmed)",
    "bad_print": "a one-day spike that came all the way back (data error or real spike)",
    "rebound": "the return from a bad_print: its mirror, not a separate event",
    "check_manually": "anything else: 1:2 bonus (1.5), demerger, real crash, price-band day, a rise that stayed",
    "too_recent": "too close to the end of the data to judge",
}
for k in ("split_bonus_candidate", "bad_print", "rebound", "check_manually", "too_recent"):
    print(f"  {k:24s} {int(counts.get(k, 0)):4d}   {meaning[k]}")
cand = ev[ev["class"] == "split_bonus_candidate"]
print(f"\nInstruments with at least one split/bonus candidate: {cand['code'].nunique()} of {px['code'].nunique()}")


def show(title, d, cols, n):
    print(f"\n=== {title}: {len(d)} ===")
    if d.empty:
        print("none")
        return
    out = d[cols].copy()
    for c in ("prev_close", "close", "after_median"):
        if c in out:
            out[c] = out[c].round(2)
    if "factor" in out:
        out["factor"] = out["factor"].round(2)
    print(out.head(n).to_string(index=False))
    if len(d) > n:
        print(f"... {len(d) - n} more (all rows are in the CSV)")


cols = ["symbol", "date", "prev_close", "close", "factor", "snapped", "persistence", "hint"]
show("Split / bonus candidates (oldest first)", cand.sort_values("date"), cols, args.show)
show("One-day spikes that came back (bad_print)", ev[ev["class"] == "bad_print"].sort_values("date"), cols, args.show)
show("Check manually", ev[ev["class"] == "check_manually"].sort_values(["factor", "date"]),
     cols + ["direction"], args.show)
show("Too recent to judge", ev[ev["class"] == "too_recent"], cols, args.show)
show("Gaps of more than 7 days with no candles", gaps.sort_values("days", ascending=False),
     ["symbol", "last_candle_before", "first_candle_after", "days"], args.show)

export = settings.DATA_DIR / "exports"
export.mkdir(exist_ok=True)
ev.sort_values(["class", "symbol", "date"]).to_csv(export / "corporate_action_candidates.csv", index=False)
gaps.to_csv(export / "history_gaps.csv", index=False)
print("\nSaved: data/exports/corporate_action_candidates.csv and data/exports/history_gaps.csv")
print("Nothing in the database was changed. Every class above is a candidate until confirmed against an exchange record.")
