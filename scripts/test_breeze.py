"""Breeze connection test. Read-only: no orders, no account data.
Run:  python scripts/test_breeze.py
Optional option-chain test:  python scripts/test_breeze.py 2026-12-08
"""
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import settings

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
print("Session object created.")


def iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT07:00:00.000Z")


def show(title: str, res) -> None:
    print(f"\n=== {title} ===")
    if not isinstance(res, dict):
        print("Unexpected response type:", type(res))
        return
    print("Status:", res.get("Status"), "| Error:", res.get("Error"))
    rows = res.get("Success") or []
    print("Rows returned:", len(rows))
    if rows:
        df = pd.DataFrame(rows)
        print("Columns:", list(df.columns))
        print(df.head(3).to_string(index=False))


end = datetime.now()
start = end - timedelta(days=12)

res = breeze.get_historical_data_v2(
    interval="1day", from_date=iso(start), to_date=iso(end),
    stock_code="NIFTY", exchange_code="NSE", product_type="cash",
)
show("NIFTY daily candles (last 12 days)", res)
time.sleep(1)

res = breeze.get_historical_data_v2(
    interval="1day", from_date=iso(start), to_date=iso(end),
    stock_code="RELIND", exchange_code="NSE", product_type="cash",
)
show("RELIANCE (code RELIND) daily candles", res)
time.sleep(1)

if len(sys.argv) > 1:
    expiry = datetime.strptime(sys.argv[1], "%Y-%m-%d")
    res = breeze.get_option_chain_quotes(
        stock_code="NIFTY", exchange_code="NFO", product_type="options",
        expiry_date=expiry.strftime("%Y-%m-%dT06:00:00.000Z"),
        right="call", strike_price="",
    )
    show(f"NIFTY call option chain, expiry {sys.argv[1]}", res)
else:
    print("\n(Option chain test skipped. Pass an expiry date to run it.)")

print("\nBreeze test finished.")