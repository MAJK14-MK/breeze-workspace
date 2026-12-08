"""Step 10: summarise what probe2_breeze.py saved in data/samples/.
Read-only. Makes no Breeze calls. Prints no secrets, only market data.

Run:  python scripts/summarize_probe2.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import settings

SAMPLES = settings.DATA_DIR / "samples"
pd.set_option("display.width", 200)
pd.set_option("display.max_columns", 30)


def load(name):
    p = SAMPLES / f"{name}.csv"
    if not p.exists():
        print(f"\n=== {name} ===\nNO FILE. That test returned 0 rows or an error. Scroll the terminal "
              f"to the '=== {name} ===' section of the probe output and send its Status and Error lines.")
        return None
    return pd.read_csv(p)


def contract_history(name, what):
    df = load(name)
    if df is None:
        return
    df["datetime"] = pd.to_datetime(df["datetime"])
    print(f"\n=== {name} ({what}) ===")
    print(f"Rows: {len(df)} | dates: {df['datetime'].min().date()} to {df['datetime'].max().date()}")
    if "expiry_date" in df:
        print("Contract expiry in data:", sorted(df["expiry_date"].astype(str).unique())[:3])
    cols = [c for c in ("datetime", "close", "open_interest", "volume") if c in df]
    print(df[cols].tail(4).to_string(index=False))
    if "open_interest" in df:
        oi = pd.to_numeric(df["open_interest"], errors="coerce")
        print("Open interest present on", int((oi > 0).sum()), "of", len(df), "days")


def chain(name):
    df = load(name)
    if df is None:
        return None
    s = pd.to_numeric(df["strike_price"], errors="coerce").dropna()
    print(f"\n=== {name} ===")
    print(f"Rows: {len(df)} | strikes {s.min():g} to {s.max():g} | distinct strikes: {s.nunique()}")
    if "spot_price" in df:
        print("Spot price in data:", pd.to_numeric(df["spot_price"], errors="coerce").iloc[0])
    if "open_interest" in df:
        oi = pd.to_numeric(df["open_interest"], errors="coerce")
        print("Rows with open interest above 0:", int((oi > 0).sum()), "of", len(df))
    if "ltt" in df:
        t = pd.to_datetime(df["ltt"], format="%d-%b-%Y %H:%M:%S", errors="coerce")
        print("Latest trade time in data:", t.max(), "| rows traded before that day:", int((t.dt.date < t.max().date()).sum()))
    return s


print("Probe 2 summary (samples in", SAMPLES, ")")
contract_history("expired_fut_NIFTY", "expired NIFTY futures, daily")
contract_history("expired_fut_RELIND", "expired Reliance futures, daily")
contract_history("expired_opt_NIFTY", "expired NIFTY option contract, daily")
main = chain("chain_NIFTY_monthly_call")
far = chain("chain_NIFTY_far_strike")
chain("chain_RELIND_monthly_call")

print("\n=== What this tells us ===")
for name, label in (("expired_fut_NIFTY", "Expired index futures"), ("expired_fut_RELIND", "Expired stock futures"),
                    ("expired_opt_NIFTY", "Expired option contract")):
    print(f"- {label}: " + ("history returned" if (SAMPLES / f'{name}.csv').exists() else "NO history returned"))
if main is not None:
    print(f"- Default option chain returned {main.nunique()} strikes ({main.min():g} to {main.max():g}).")
if main is not None and far is not None and len(far):
    outside = float(far.iloc[0]) < main.min() or float(far.iloc[0]) > main.max()
    print("- A strike outside that range " + ("CAN be requested, so the default window is not a hard cap."
          if outside else "was inside the default range, so this test could not tell. Try a strike further out."))
elif main is not None:
    print("- The far-strike request returned nothing, so the default window may be the limit.")
