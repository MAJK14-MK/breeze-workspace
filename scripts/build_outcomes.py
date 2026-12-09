"""Step 20: replay the signal log on the candles that came after, and write the live outcomes the Evidence page shows. READ-ONLY for the database.

build_snapshot.py does this for you at the end (after the Step 20 patch). Run it on its own to change the cost settings or the holding limit without rebuilding the snapshot.
It needs the snapshot (for the candles) and the signal log (data/signals/); it makes no Breeze calls and needs no secrets.

  python scripts/build_outcomes.py
  python scripts/build_outcomes.py --hold 5 --slippage 0.001
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd
from core import costs, outcomes, settings

ap = argparse.ArgumentParser()
ap.add_argument("--data", default=None, help="the data folder (default: the project's data folder)")
ap.add_argument("--hold", type=int, default=outcomes.DEFAULT_HOLD, help="sessions a trade may last (default 10)")
ap.add_argument("--capital", type=float, default=costs.CostParams().capital)
ap.add_argument("--risk-pct", type=float, default=costs.CostParams().risk_pct)
ap.add_argument("--brokerage-delivery", type=float, default=costs.CostParams().brokerage_flat_delivery)
ap.add_argument("--brokerage-futures", type=float, default=costs.CostParams().brokerage_flat_futures)
ap.add_argument("--brokerage-pct", type=float, default=0.0)
ap.add_argument("--dp-charge", type=float, default=0.0)
ap.add_argument("--slippage", type=float, default=costs.CostParams().slippage_pct)
ap.add_argument("--long-segment", choices=list(costs.SEGMENTS), default="delivery")
args = ap.parse_args()
data = Path(args.data) if args.data else Path(settings.DATA_DIR)
try:
    params = costs.CostParams(capital=args.capital, risk_pct=args.risk_pct, brokerage_flat_delivery=args.brokerage_delivery, brokerage_flat_futures=args.brokerage_futures,
                              brokerage_pct=args.brokerage_pct, dp_charge=args.dp_charge, slippage_pct=args.slippage).checked()
    meta = outcomes.build_from_folders(data / "snapshot", data / "signals", data / "outcomes", params, args.hold, args.long_segment)
except ValueError as e:
    raise SystemExit(f"STOP: {e}")
tab = outcomes.read_outcomes(data / "outcomes")
print(f"Outcomes written to {data / 'outcomes'}: {len(tab)} signal(s) from {len(meta['signal_days'])} day(s), candles to {meta['asof']}. "
      + ", ".join(f"{k} {v}" for k, v in sorted(meta["counts"].items(), key=lambda kv: -kv[1])))
card = outcomes.scorecard(tab)
if len(card):
    print(card[["setup_label", "direction", "signals", "taken", "finished", "open", "win_rate", "avg_r_net", "sample"]].round(3).to_string(index=False))
else:
    print("The signal log is empty: nothing to replay yet.")
print("Fewer than 30 finished trades says nothing about a setup.")
