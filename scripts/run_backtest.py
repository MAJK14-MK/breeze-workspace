"""Step 20: replay the screener's price-based setups over the whole history and write the results the Evidence page shows. READ-ONLY for the database.

Makes no Breeze calls and needs no secrets. It reads the daily candles and indicators from the database (the same ones the screener uses), leaves the indices out, replays
every setup signal and a baseline, and writes data/backtests/. It takes a few minutes. Do not run it at the same time as another script that uses the database.

WHAT YOU SHOULD SET. The statutory charges are built in (see core/costs.py, checked 2026-12-09). Brokerage and slippage are YOURS: the defaults are assumptions (brokerage Rs 0 for
delivery and Rs 20 per futures order, slippage 0.05% each side). Put your broker's numbers in with the options below and run it again.

  python scripts/run_backtest.py
  python scripts/run_backtest.py --brokerage-delivery 0 --brokerage-futures 20 --slippage 0.0005
  python scripts/run_backtest.py --capital 500000 --risk-pct 0.5 --long-segment futures
  python scripts/run_backtest.py --since 2023-01-01          # only signals from this date (the candles before it still feed the indicators)
  python scripts/run_backtest.py --frame saved.parquet --exclude NIFTY,CNXBAN   # use a saved indicator frame instead of the database (quick re-runs; used by the tests)
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from core import backtest, costs, screener, settings

ap = argparse.ArgumentParser()
ap.add_argument("--data", default=None, help="the data folder (default: the project's data folder); the database is read from <data>/bzw.duckdb")
ap.add_argument("--capital", type=float, default=costs.CostParams().capital)
ap.add_argument("--risk-pct", type=float, default=costs.CostParams().risk_pct, help="percent of capital risked per trade (1 means 1%%)")
ap.add_argument("--brokerage-delivery", type=float, default=costs.CostParams().brokerage_flat_delivery, help="rupees per delivery order")
ap.add_argument("--brokerage-futures", type=float, default=costs.CostParams().brokerage_flat_futures, help="rupees per futures order")
ap.add_argument("--brokerage-pct", type=float, default=0.0, help="a percentage fee as a FRACTION (0.0003 means 0.03%%)")
ap.add_argument("--dp-charge", type=float, default=0.0, help="rupees per delivery sale (depository charge)")
ap.add_argument("--slippage", type=float, default=costs.CostParams().slippage_pct, help="fraction of the price on each side (0.0005 means 0.05%%)")
ap.add_argument("--long-segment", choices=list(costs.SEGMENTS), default="delivery", help="how a long is costed: delivery (cash) or futures; a short is always futures")
ap.add_argument("--since", default=None, help="keep only signals on or after this date (YYYY-MM-DD)")
ap.add_argument("--draws", type=int, default=backtest.BOOTSTRAP)
ap.add_argument("--frame", default=None, help="a saved indicator frame (Parquet) to use instead of reading the database")
ap.add_argument("--exclude", default="", help="with --frame: comma-separated instrument codes to leave out (the indices)")
args = ap.parse_args()

data_dir = Path(args.data) if args.data else Path(settings.DATA_DIR)
db = (data_dir / "bzw.duckdb") if args.data else Path(settings.DB_PATH)
try:
    params = costs.CostParams(capital=args.capital, risk_pct=args.risk_pct, brokerage_flat_delivery=args.brokerage_delivery, brokerage_flat_futures=args.brokerage_futures,
                              brokerage_pct=args.brokerage_pct, dp_charge=args.dp_charge, slippage_pct=args.slippage).checked()
except ValueError as e:
    raise SystemExit(f"STOP: {e}")
t0 = datetime.now()
if args.frame:
    try:
        ind, notes = pd.read_parquet(args.frame), []
    except Exception as e:                                          # noqa: BLE001
        raise SystemExit(f"STOP: the frame {args.frame} cannot be read ({type(e).__name__}).")
    index_codes = {x.strip() for x in args.exclude.split(",") if x.strip()}
else:
    if not db.exists():
        raise SystemExit(f"STOP: there is no database at {db}.")
    try:
        import duckdb
        con = duckdb.connect(str(db), read_only=True)
    except Exception as e:                                          # noqa: BLE001
        busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting"))
        raise SystemExit("STOP: " + ("another script is using the database. Wait for it to finish and run this again." if busy else f"the database could not be opened ({type(e).__name__})."))
    try:
        from core import indicators
        print("Loading prices and computing indicators (about a minute) ...")
        ind, notes = indicators.load_indicator_frame(con)
        index_codes = {r[0] for r in con.execute("SELECT breeze_code FROM instruments WHERE is_index").fetchall()}
    except Exception as e:                                          # noqa: BLE001
        con.close()
        raise SystemExit(f"STOP: {type(e).__name__}: {str(e)[:300]}")
    con.close()
for n in notes or []:
    print("  note:", n)
try:
    res = backtest.run(ind, index_codes, params, long_segment=args.long_segment, draws=args.draws, log=lambda m: print("  " + m))
except backtest.BacktestError as e:
    raise SystemExit(f"STOP: {e}")
if args.since:
    cut = pd.Timestamp(args.since)
    res["trades"] = res["trades"][res["trades"]["signal_date"] >= cut].reset_index(drop=True)
    res["summary"] = backtest.summarise(res["trades"], args.draws)
    res["by_year"], res["by_votes"] = backtest.by_year(res["trades"]), backtest.by_votes(res["trades"])
    res["meta"]["since"] = args.since
try:
    meta = backtest.write_results(data_dir / "backtests", res)
except PermissionError:
    raise SystemExit("STOP: the results folder is in use (the workspace has its files open). Close the workspace window, run this again, then start the workspace.")

m, s = res["meta"], res["summary"]
print(f"\nWritten to {data_dir / 'backtests'} in {m['seconds']} seconds. {m['stocks']} stocks, {m['first_day']} to {m['last_day']}, {m['setup_signals']:,} setup signals "
      f"after thinning, {m['baseline_sessions']:,} baseline sessions, {m['dropped']:,} trades dropped (demerger restart or a hole in the candles).")
print(f"Rules version {m['rules_version']}. Costs: slippage {args.slippage * 100:.2f}% each side, brokerage Rs {args.brokerage_delivery:g} (delivery) / Rs {args.brokerage_futures:g} (futures), longs as {args.long_segment}.")
hold, scheme = backtest.PRIMARY
p = s[(s["hold"] == hold) & (s["scheme"] == scheme)].copy()
from workspace import evidence_tables as ET
p["reading"] = [ET.verdict(r) if r["kind"] in ("setup", "all") else "baseline" for r in p.to_dict("records")]
cols = ["setup_label", "direction", "finished", "win_rate", "avg_r_gross", "avg_r_net", "net_lo", "net_hi", "base_net", "edge", "edge_lo", "edge_hi", "reading"]
print(f"\n=== {hold} sessions, exit at target 1 (R after costs; edge = setup minus the baseline of days in a trend) ===")
print(p[cols].round(3).to_string(index=False))
print("\n" + ET.luck_note(s))
print("\nWHAT THIS IS NOT\n  " + "\n  ".join(m["caveats"]))
print("\nNext: python scripts/run_workspace.py   (the Evidence page). To see these again: python scripts/check_evidence.py")
