"""Summarize the probe samples in data/samples/. Prints no secrets."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import settings

folder = settings.DATA_DIR / "samples"
files = sorted(folder.glob("*.csv"))
if not files:
    raise SystemExit("No sample files found in data/samples/")

pd.set_option("display.width", 200)
pd.set_option("display.max_columns", 50)

for f in files:
    df = pd.read_csv(f)
    print(f"\n=== {f.name} | rows: {len(df)} ===")
    print("Columns:", list(df.columns))
    print(df.head(2).to_string(index=False))
    if len(df) > 2:
        print("...")
        print(df.tail(1).to_string(index=False))
        