"""Step 20: print what the Evidence page shows, so you can read it (or paste it to me) without opening the browser. READ-ONLY: it changes nothing.

  python scripts/check_evidence.py
  python scripts/check_evidence.py --hold 20 --scheme t2
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd
from core import backtest, outcomes, settings
from workspace import evidence_tables as ET

ap = argparse.ArgumentParser()
ap.add_argument("--data", default=None)
ap.add_argument("--hold", type=int, default=backtest.PRIMARY[0], choices=list(backtest.HOLDS))
ap.add_argument("--scheme", default=backtest.PRIMARY[1], choices=list(backtest.SCHEMES))
args = ap.parse_args()
data = Path(args.data) if args.data else Path(settings.DATA_DIR)
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 30)
pd.set_option("display.max_colwidth", 60)
print("READ THIS FIRST\n  " + "\n  ".join(ET.READ_FIRST))

print("\n" + "=" * 100 + "\n1. LIVE TRACK RECORD (every logged signal replayed on the candles that came after)\n" + "=" * 100)
so = outcomes.status(data / "outcomes")
print(f"state: {so['state']} - {so['message']}")
if so["meta"] and so["state"] in ("fresh", "behind"):
    tab = outcomes.read_outcomes(data / "outcomes")
    c = ET.live_counts(tab)
    print(f"signals {c['signals']} over {c['days']} day(s) | finished {c['finished']} | still running {c['open']} | not entered {c['not_entered']} | unusable {c['unusable']} | candles to {so['meta']['asof']}")
    print(ET.live_scorecard(outcomes.scorecard(tab)).to_string(index=False))
    fin = ET.finished_table(tab)
    if len(fin):
        print("\nFinished trades (newest first):\n" + fin.head(25).round(2).to_string(index=False))
    if c["finished"] < ET.MIN_RESULT:
        print(f"\nOnly {c['finished']} finished: fewer than {ET.MIN_RESULT} says nothing about a setup.")

print("\n" + "=" * 100 + f"\n2. HISTORY OF THE PRICE-BASED SETUPS ({args.hold} sessions, {ET.SCHEME_NAMES[args.scheme].lower()}, results in R after costs)\n" + "=" * 100)
sb = backtest.status(data / "backtests")
print(f"state: {sb['state']} - {sb['message']}")
if sb["meta"] and sb["state"] in ("ok", "stale_rules"):
    meta = sb["meta"]
    summary = backtest.read_summary(data / "backtests")
    print(f"{meta['first_day']} to {meta['last_day']}, {meta['stocks']} stocks, {meta['setup_signals']:,} setup signals, built {meta['built_at']}")
    view = ET.history_table(summary, args.hold, args.scheme)
    print(view.drop(columns=[c for c in view.columns if c.startswith("_")]).to_string(index=False))
    print("\n" + ET.luck_note(summary))
    print("\nDoes it hold across the 3 holding limits x 2 exit rules?\n" + ET.consistency(summary).to_string(index=False))
    yb = backtest.read_table(data / "backtests", backtest.YEAR_FILE)
    for dr, name in ((1, "Long"), (-1, "Short")):
        yt = ET.year_table(yb, dr)
        if not yt.empty:
            print(f"\n{name}, average net R by year (number of trades):\n" + yt.to_string(index=False))
    print("\nTechnical votes in the trade's direction:\n" + ET.votes_table(backtest.read_table(data / "backtests", backtest.VOTES_FILE)).to_string(index=False))
    print("\nAssumptions:\n  " + "\n  ".join(ET.assumption_lines(meta)))
    print("\nLimits:\n  " + "\n  ".join(meta.get("caveats", [])))
print("\nNothing was changed.")
