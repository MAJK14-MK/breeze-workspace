"""Step 10: check the stored daily history. Read-only. Prints no secrets.

Shows coverage per instrument, gaps, and very large one-day moves. Large moves
can be real, or a split/bonus that the data does not adjust for. That matters
for any backtest, so they are listed to compare with your broker's chart.

Run:  python scripts/check_history.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db, settings

BIG_MOVE = 0.20      # one-day change of 20% or more
GAP_DAYS = 7         # more than 7 calendar days between candles
pd.set_option("display.width", 200)
pd.set_option("display.max_columns", 20)

con = db.connect(read_only=True)
cur = con.execute('SELECT stock_code, ts, open, high, low, close, volume FROM candles_cash '
                  'WHERE "interval" = \'1day\' ORDER BY stock_code, ts')
df = pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])
if df.empty:
    raise SystemExit("No daily candles stored yet. Run scripts/download_history.py first.")
df["ts"] = pd.to_datetime(df["ts"])
for c in ("open", "high", "low", "close"):
    df[c] = pd.to_numeric(df[c], errors="coerce")
df["volume"] = pd.to_numeric(df["volume"], errors="coerce")

inst = {c: (s, bool(i)) for s, c, i in con.execute(
    "SELECT nse_symbol, breeze_code, is_index FROM instruments").fetchall()}
status = {}
try:
    status = {c: (bool(d), t) for c, d, t in con.execute(
        "SELECT stock_code, backfill_done, checked_through FROM history_status").fetchall()}
except Exception:
    pass

newest = df["ts"].max()
summary, moves = [], []
for code, g in df.groupby("stock_code"):
    g = g.sort_values("ts")
    sym, is_index = inst.get(code, (code, False))
    gaps = g["ts"].diff().dt.days.dropna()
    pct = g["close"].pct_change()
    big = g[pct.abs() >= BIG_MOVE]
    for idx in big.index:
        prev = g["close"].shift(1).loc[idx]
        moves.append((sym, g.loc[idx, "ts"].date(), prev, g.loc[idx, "close"], pct.loc[idx] * 100))
    summary.append({
        "symbol": sym, "code": code, "type": "index" if is_index else "stock",
        "candles": len(g), "first": g["ts"].min().date(), "last": g["ts"].max().date(),
        "gaps_over_7d": int((gaps > GAP_DAYS).sum()),
        "biggest_gap_days": int(gaps.max()) if len(gaps) else 0,
        "moves_20pct": len(big),
        "zero_volume_days": 0 if is_index else int((g["volume"].fillna(0) == 0).sum()),
        "behind_newest": (newest - g["ts"].max()).days > 5,
        "backfill_done": status.get(code, (None, None))[0],
    })
rep = pd.DataFrame(summary).sort_values(["type", "symbol"], ascending=[False, True])

print(f"Instruments with candles: {len(rep)} | candles: {len(df):,} | newest candle: {newest.date()}")
print(f"Earliest first candle: {rep['first'].min()} | latest first candle: {rep['first'].max()}")
print(f"\n=== Coverage (first 12 rows) ===")
print(rep.head(12).to_string(index=False))

problems = rep[(rep.gaps_over_7d > 0) | rep.behind_newest | (rep.zero_volume_days > 5)]
print(f"\n=== Needs a look: {len(problems)} instruments ===")
if len(problems):
    print(problems[["symbol", "candles", "first", "last", "gaps_over_7d", "biggest_gap_days",
                    "zero_volume_days", "behind_newest"]].head(25).to_string(index=False))

print(f"\n=== One-day moves of {int(BIG_MOVE * 100)}% or more: {len(moves)} ===")
if moves:
    mv = pd.DataFrame(moves, columns=["symbol", "date", "prev_close", "close", "change_%"]).sort_values("change_%")
    mv["change_%"] = mv["change_%"].round(1)
    print(mv.head(20).to_string(index=False))
    print("\nIf a move like -50% or +100% matches a known split or bonus, the history is NOT adjusted "
          "for it, and indicators and backtests across that date would be wrong. "
          "Compare two or three with your broker's chart and tell me what you see.")

export = settings.DATA_DIR / "exports"
export.mkdir(exist_ok=True)
rep.to_csv(export / "history_report.csv", index=False)
print("\nFull per-instrument report: data/exports/history_report.csv")
con.close()
