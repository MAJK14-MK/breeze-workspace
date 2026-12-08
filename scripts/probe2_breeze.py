"""Step 8b: three read-only probes through the safe client. Prints no secrets.

 A. Do EXPIRED futures and option contracts still return history?
 B. Does the option chain always return 60 strikes, or can we get more?
 C. Does a stock (Reliance) option chain work the same way?

Run (replace the dates with real ones from your ICICI/NSE app):
  python scripts/probe2_breeze.py --past-fut-expiry 2026-11-24 ^
     --past-opt-expiry 2026-12-01 --opt-strike 26000 ^
     --monthly-expiry 2026-12-29 --far-strike 28000
Every option is optional; a test whose date is missing is skipped.
Uses about 7 of your 5,000 daily calls.
"""
import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db, settings
from core.breeze_client import BreezeClient, BreezeError, SessionExpired

ap = argparse.ArgumentParser()
ap.add_argument("--past-fut-expiry", help="YYYY-MM-DD, a futures expiry already passed")
ap.add_argument("--past-opt-expiry", help="YYYY-MM-DD, a NIFTY option expiry already passed")
ap.add_argument("--opt-strike", default="26000", help="strike used for the expired option")
ap.add_argument("--monthly-expiry", help="YYYY-MM-DD, current monthly expiry (NIFTY and stocks)")
ap.add_argument("--far-strike", default="28000", help="a strike far from the current price")
args = ap.parse_args()

SAMPLES = settings.DATA_DIR / "samples"
SAMPLES.mkdir(parents=True, exist_ok=True)
pd.set_option("display.width", 220)
pd.set_option("display.max_columns", 40)

con = db.connect()
db.init_schema(con)
try:
    client = BreezeClient.from_secrets(con=con).connect()
except SessionExpired as e:
    raise SystemExit(f"STOP: {e}")
except BreezeError as e:
    raise SystemExit(f"STOP: {e}")
print("Connected. ", client.summary())


def run(label, fn):
    print(f"\n=== {label} ===")
    try:
        df = fn()
    except SessionExpired as e:
        con.close()
        raise SystemExit(f"STOP: {e}")
    except BreezeError as e:
        print("ERROR:", e)
        return None
    print("Rows:", len(df))
    if df.empty:
        return df
    print("Columns:", list(df.columns))
    df.to_csv(SAMPLES / f"{label}.csv", index=False)
    return df


def chain_summary(df):
    if df is None or df.empty or "strike_price" not in df:
        return
    s = pd.to_numeric(df["strike_price"], errors="coerce").dropna().sort_values().unique()
    steps = pd.Series(s).diff().dropna().unique()
    print(f"Strikes: {len(s)} | min {s.min()} | max {s.max()} | step(s) {list(steps)[:4]}")
    if "spot_price" in df:
        print("Spot price in data:", df["spot_price"].iloc[0])
    print(df.head(2).to_string(index=False))


# ---------- A. expired contracts ----------
if args.past_fut_expiry:
    exp = datetime.strptime(args.past_fut_expiry, "%Y-%m-%d")
    for code in ("NIFTY", "RELIND"):
        df = run(f"expired_fut_{code}", lambda c=code: client.historical(
            interval="1day", from_date=exp - timedelta(days=12), to_date=exp,
            stock_code=c, exchange_code="NFO", product_type="futures",
            expiry_date=exp, right="others", strike_price="0"))
        if df is not None and not df.empty:
            print(df[["datetime", "close", "open_interest", "volume"]].tail(3).to_string(index=False))
else:
    print("\n(A skipped: pass --past-fut-expiry)")

if args.past_opt_expiry:
    exp = datetime.strptime(args.past_opt_expiry, "%Y-%m-%d")
    df = run("expired_opt_NIFTY", lambda: client.historical(
        interval="1day", from_date=exp - timedelta(days=8), to_date=exp,
        stock_code="NIFTY", exchange_code="NFO", product_type="options",
        expiry_date=exp, right="call", strike_price=args.opt_strike))
    if df is not None and not df.empty:
        print(df[["datetime", "close", "open_interest", "volume"]].tail(4).to_string(index=False))
else:
    print("\n(A skipped: pass --past-opt-expiry)")

# ---------- B and C. option chain size ----------
if args.monthly_expiry:
    exp = datetime.strptime(args.monthly_expiry, "%Y-%m-%d")
    df = run("chain_NIFTY_monthly_call", lambda: client.option_chain(
        stock_code="NIFTY", expiry_date=exp, right="call"))
    chain_summary(df)
    df = run("chain_NIFTY_far_strike", lambda: client.option_chain(
        stock_code="NIFTY", expiry_date=exp, right="call", strike_price=args.far_strike))
    chain_summary(df)
    df = run("chain_RELIND_monthly_call", lambda: client.option_chain(
        stock_code="RELIND", expiry_date=exp, right="call"))
    chain_summary(df)
else:
    print("\n(B and C skipped: pass --monthly-expiry)")

print("\n" + client.summary())
con.close()
print("Probe 2 finished.")
