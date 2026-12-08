"""Step 6: read-only probe of what Breeze returns. Prints no secrets.

Run:
  python scripts/probe_breeze.py --opt-expiry 2026-12-08 --fut-expiry 2026-12-29 --strike 26000
All three options are optional; tests that need a missing one are skipped.
"""
import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import settings

ap = argparse.ArgumentParser()
ap.add_argument("--opt-expiry", help="YYYY-MM-DD, NIFTY option expiry")
ap.add_argument("--fut-expiry", help="YYYY-MM-DD, futures expiry")
ap.add_argument("--strike", help="NIFTY strike, e.g. 26000")
args = ap.parse_args()

NEEDED = ("BZW_BREEZE_API_KEY", "BZW_BREEZE_API_SECRET", "BZW_BREEZE_SESSION")
missing = [k for k in NEEDED if not settings.has_secret(k)]
if missing:
    raise SystemExit(f"Missing in secrets.toml: {missing}")

from breeze_connect import BreezeConnect

breeze = BreezeConnect(api_key=settings.get_secret("BZW_BREEZE_API_KEY"))
breeze.generate_session(
    api_secret=settings.get_secret("BZW_BREEZE_API_SECRET"),
    session_token=settings.get_secret("BZW_BREEZE_SESSION"),
)

SAMPLES = settings.DATA_DIR / "samples"
SAMPLES.mkdir(parents=True, exist_ok=True)
calls = 0


def iso(d: datetime, hour: int = 7) -> str:
    return d.strftime(f"%Y-%m-%dT{hour:02d}:00:00.000Z")


def probe(label, fn, **kw):
    """Run one API call, print a compact summary, save a sample CSV."""
    global calls
    calls += 1
    print(f"\n=== {label} ===")
    try:
        res = fn(**kw)
    except Exception as e:  # keep going so we see every result
        print("EXCEPTION:", type(e).__name__, str(e)[:300])
        return
    time.sleep(1.2)
    if not isinstance(res, dict):
        print("Unexpected response type:", type(res))
        return
    print("Status:", res.get("Status"), "| Error:", res.get("Error"))
    rows = res.get("Success") or []
    print("Rows:", len(rows))
    if rows:
        df = pd.DataFrame(rows)
        print("Columns:", list(df.columns))
        print(df.head(2).to_string(index=False))
        df.to_csv(SAMPLES / f"{label}.csv", index=False)
        print("Saved sample:", f"data/samples/{label}.csv")


now = datetime.now()

# 1. Intraday 5-minute candles for the index, last 3 days
probe("nifty_5min", breeze.get_historical_data_v2,
      interval="5minute", from_date=iso(now - timedelta(days=3)), to_date=iso(now),
      stock_code="NIFTY", exchange_code="NSE", product_type="cash")

# 2. Futures daily candles, index and stock
if args.fut_expiry:
    fexp = iso(datetime.strptime(args.fut_expiry, "%Y-%m-%d"), 6)
    for code, label in (("NIFTY", "nifty_fut_1day"), ("RELIND", "reliance_fut_1day")):
        probe(label, breeze.get_historical_data_v2,
              interval="1day", from_date=iso(now - timedelta(days=12)), to_date=iso(now),
              stock_code=code, exchange_code="NFO", product_type="futures",
              expiry_date=fexp, right="others", strike_price="0")
else:
    print("\n(Futures probe skipped: pass --fut-expiry)")

# 3. Option chain snapshot, calls and puts
if args.opt_expiry:
    oexp = iso(datetime.strptime(args.opt_expiry, "%Y-%m-%d"), 6)
    for right in ("call", "put"):
        probe(f"nifty_chain_{right}", breeze.get_option_chain_quotes,
              stock_code="NIFTY", exchange_code="NFO", product_type="options",
              expiry_date=oexp, right=right, strike_price="")
else:
    print("\n(Option chain probe skipped: pass --opt-expiry)")

# 4. Historical candles for one option contract
if args.opt_expiry and args.strike:
    probe("nifty_option_1day", breeze.get_historical_data_v2,
          interval="1day", from_date=iso(now - timedelta(days=5)), to_date=iso(now),
          stock_code="NIFTY", exchange_code="NFO", product_type="options",
          expiry_date=oexp, right="call", strike_price=str(args.strike))

# 5. Symbol mapping helper (local SDK lookup, not a data call)
print("\n=== Symbol name mapping (NSE name -> Breeze code) ===")
for name in ("RELIANCE", "TCS", "INFY", "HDFCBANK", "SBIN"):
    try:
        print(name, "->", breeze.get_names(exchange_code="NSE", stock_code=name))
    except Exception as e:
        print(name, "-> error:", type(e).__name__, str(e)[:120])

print(f"\nData calls used: {calls}. Probe finished.")