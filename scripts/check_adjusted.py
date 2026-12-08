"""Step 10d: check that the adjustment worked. READ-ONLY. No Breeze calls, no secrets.

For every adjusted event it shows the day-over-day ratio across the ex-date before and
after adjustment (the adjusted ratio should be close to 1), then counts the large
one-day moves in the whole history before and after.

Run:  python scripts/check_adjusted.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from core import adjust, db

BIG = 0.19
HUGE = 0.40
pd.set_option("display.width", 230)

con = db.connect(read_only=True)
try:
    table = adjust.read_table(con)
except adjust.AdjustError as e:
    raise SystemExit(f"STOP: {e}")
ap = adjust.events_to_apply(table)
raw = pd.DataFrame(con.execute('SELECT stock_code, ts, open, high, low, close, volume FROM candles_cash '
                               'WHERE "interval" = \'1day\' ORDER BY stock_code, ts').fetchall(),
                   columns=["stock_code", "ts", "open", "high", "low", "close", "volume"])
sym = dict(con.execute("SELECT breeze_code, nse_symbol FROM instruments").fetchall())
con.close()
raw["ts"] = pd.to_datetime(raw["ts"])
adj = adjust.adjust_candles(raw, ap)

print(f"Events applied: {len(ap)} across {ap['breeze_code'].nunique()} stocks "
      f"(of {int((table.kind == 'factor').sum())} bonus/split events held in the table)")
skipped = table[(table.kind == "factor") & ~table.index.isin(ap.index)]
print(f"Not applied: {len(skipped)} ({skipped['status'].value_counts().to_dict()})\n")


def across(frame, code, ex):
    g = frame[frame["stock_code"] == code]
    d = g["ts"].to_numpy("datetime64[ns]")
    i = int(np.searchsorted(d, np.datetime64(pd.Timestamp(ex), "ns"), side="left"))
    if i == 0 or i >= len(d):
        return None
    return float(g["close"].iloc[i - 1] / g["close"].iloc[i])


rows = []
for r in ap.itertuples():
    a, b = across(raw, r.breeze_code, r.ex_date), across(adj, r.breeze_code, r.ex_date)
    rows.append((r.nse_symbol, str(r.ex_date), round(r.factor, 2), None if a is None else round(a, 2),
                 None if b is None else round(b, 2),
                 "" if b is None or 0.80 <= b <= 1.25 else "LOOK"))
ev = pd.DataFrame(rows, columns=["symbol", "ex_date", "factor", "raw_ratio", "adjusted_ratio", "flag"])
print("=== Day-over-day ratio across each ex-date (the adjusted ratio should be close to 1) ===")
print(ev.sort_values("ex_date").head(60).to_string(index=False))
if len(ev) > 60:
    print(f"... {len(ev) - 60} more")
bad = ev[ev["flag"] == "LOOK"]
print(f"\nEvents whose adjusted ratio is outside 0.80 to 1.25: {len(bad)}")
if len(bad):
    print(bad.to_string(index=False))


def one_day_moves(frame):
    f = frame.sort_values(["stock_code", "ts"]).copy()
    f["prev"] = f.groupby("stock_code")["close"].shift(1)
    f["ratio"] = f["close"] / f["prev"]
    f["move"] = (f["ratio"] - 1).abs()
    return f


mr, ma = one_day_moves(raw), one_day_moves(adj)
for name, th in (("19% or more", BIG), ("40% or more", HUGE)):
    print(f"\nOne-day moves of {name}: raw {int((mr.move >= th).sum())}  ->  adjusted {int((ma.move >= th).sum())}")

left = ma[ma.move >= HUGE].copy()
left["symbol"] = left["stock_code"].map(sym).fillna(left["stock_code"])
left["ratio"] = left["ratio"].round(2)
print(f"\n=== Moves of 40% or more still in the adjusted data: {len(left)} ===")
shown = left.sort_values("ts")[["symbol", "ts", "prev", "close", "ratio"]].head(40).copy()
shown[["prev", "close"]] = shown[["prev", "close"]].round(2)
print(shown.to_string(index=False))
print("\nWhat should remain: single-candle spikes at the old price (they come in pairs, one up and one back down), "
      "demergers, and real crashes. A split or bonus that remains here was not adjusted: send me the row.")
print("\nStored candles were not changed.")
