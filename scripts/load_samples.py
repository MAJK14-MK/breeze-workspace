"""Step 7: load the probe samples into the local DuckDB database.

This proves the table design works with real Breeze data. Safe to run twice:
rows with the same key are replaced, not duplicated. Prints no secrets.
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db, settings, transform

SAMPLES = settings.DATA_DIR / "samples"


def read(name: str):
    path = SAMPLES / f"{name}.csv"
    if not path.exists():
        print(f"  skipped (file not found): {name}.csv")
        return None
    return pd.read_csv(path)


con = db.connect()
db.init_schema(con)
started = datetime.now()
total = 0

jobs = [
    ("nifty_5min", "candles_cash", lambda d: transform.cash_candles(d, "5minute")),
    ("nifty_fut_1day", "futures_daily", transform.futures_daily),
    ("reliance_fut_1day", "futures_daily", transform.futures_daily),
    ("nifty_option_1day", "options_daily", transform.options_daily),
    ("nifty_chain_call", "option_chain_snapshots",
     lambda d: transform.option_chain(d, "probe")),
    ("nifty_chain_put", "option_chain_snapshots",
     lambda d: transform.option_chain(d, "probe")),
]

for name, table, fn in jobs:
    raw = read(name)
    if raw is None:
        continue
    n = db.upsert(con, table, fn(raw))
    total += n
    print(f"  {name:20s} -> {table:24s} {n:5d} rows")

db.log_run(con, "load_samples", started, "ok", rows_written=total,
           message="Step 7 sample load")
con.close()
print(f"\nDone. {total} rows loaded into {settings.DB_PATH.name}.")
