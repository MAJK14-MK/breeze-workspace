"""Step 15: check the stock indicators on YOUR data. READ-ONLY.

Makes no Breeze calls, needs no secrets, and changes nothing in the database. Do not run it at the same time
as another script (the database allows one at a time).

It shows:
  1. how much was calculated, how long it took, bad candles dropped and series restarted at a demerger,
  2. how many instruments have each indicator on the latest day (a blank means too little history, never a guess),
  3. the descriptive states counted across the universe on the latest day,
  4. a spot-check table for a few stocks, to compare with your broker or a charting site,
  5. the strongest and weakest stocks against NIFTY over 60 sessions.

The states DESCRIBE what the indicators show. They are not predictions and their thresholds are untested.

Run:
  python scripts/check_indicators.py
  python scripts/check_indicators.py --symbols RELIANCE,TCS,SBIN --on 2026-12-04
  python scripts/check_indicators.py --history RELIANCE        # saves that stock's whole indicator history as a CSV
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from core import adjust, db, indicators as I, settings

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", default="RELIANCE,TCS,HDFCBANK,INFY,SBIN,NIFTY", help="NSE symbols for the spot-check table")
ap.add_argument("--on", help="show the latest row on or before this date (YYYY-MM-DD) instead of the newest")
ap.add_argument("--history", help="save the whole indicator history of this one NSE symbol to a CSV")
ap.add_argument("--top", type=int, default=12, help="stocks to list as strongest and weakest (default 12)")
args = ap.parse_args()

pd.set_option("display.width", 240)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 200)

con = db.connect(read_only=True)
t0 = time.time()
try:
    ind, notes = I.load_indicator_frame(con)
except (I.IndicatorError, adjust.AdjustError) as e:
    con.close()
    raise SystemExit(f"STOP: {e}")
rows = con.execute("SELECT breeze_code, nse_symbol, is_index FROM instruments").fetchall()
secs = time.time() - t0
con.close()
if ind.empty:
    raise SystemExit("No daily candles stored. Run scripts/download_history.py first.")

sym_of = {c: s for c, s, _ in rows}
code_of = {s.upper(): c for c, s, _ in rows}
is_index = {c: bool(i) for c, _, i in rows}
ind["symbol"] = ind["stock_code"].map(sym_of).fillna(ind["stock_code"])

newest = ind["ts"].max()
asof = pd.Timestamp(args.on) if args.on else newest
snap = ind[ind["ts"] <= asof].sort_values(["stock_code", "ts"]).groupby("stock_code").tail(1)
stale = snap[snap["ts"] < snap["ts"].max() - pd.Timedelta(days=5)]
snap = snap[snap["ts"] >= snap["ts"].max() - pd.Timedelta(days=5)]          # instruments with a current row
day = snap["ts"].max()

print(f"Indicators calculated for {ind['stock_code'].nunique()} instruments, {len(ind):,} daily rows, "
      f"{ind['ts'].min():%Y-%m-%d} to {newest:%Y-%m-%d}, in {secs:.1f} seconds.")
for n in notes:
    print("  note:", n)
restarted = ind[ind["seg"] > 0].groupby("stock_code")["seg"].max()
print(f"Series restarted at a demerger or capital reduction (price moved 8% or more): {len(restarted)} instrument(s)")
for code, k in restarted.items():
    first = ind[(ind["stock_code"] == code) & (ind["seg"] == k) & (ind["seg_age"] == 0)]["ts"].iloc[0]
    print(f"   {sym_of.get(code, code):12s} restarted on {first:%Y-%m-%d}  ({int((ind['stock_code'] == code).sum() - ind[(ind['stock_code'] == code) & (ind['seg'] == k)].shape[0])} earlier rows kept apart)")
if len(stale):
    print(f"  {len(stale)} instrument(s) have no row in the last 5 days and are left out below: {sorted(stale['stock_code'].map(lambda c: sym_of.get(c, c)))[:10]}")
print(f"\nShowing the row for {day:%Y-%m-%d}" + (" (as requested)" if args.on else " (the newest)") + f": {len(snap)} instruments.")

# ---------------------------------------------------------------- 2. coverage
groups = {
    "trend": ["ema_20", "ema_50", "ema_200", "adx_14", "supertrend", "wk_trend", "dist_hh_252"],
    "momentum": ["rsi_14", "macd", "macd_hist", "ret_20", "ret_60", "ret_120"],
    "volume": ["rel_volume", "turnover_20", "obv_slope_20"],
    "volatility": ["atr_14", "bb_width", "bb_width_pct120", "hv_20"],
    "strength": ["rs_20", "rs_60", "rs_120", "rs_rank_60"],
}
print("\n=== How many instruments have each indicator on that day (blank = not enough history; nothing is filled in) ===")
rows_out = []
for g, cols in groups.items():
    for c in cols:
        warm = I.WARMUP.get(c)
        rows_out.append((g, c, int(snap[c].notna().sum()), len(snap), "" if warm is None else f"needs {warm + 1} sessions"))
cov = pd.DataFrame(rows_out, columns=["group", "indicator", "have_value", "of", "note"])
print(cov.to_string(index=False))
low = cov[(cov["have_value"] < cov["of"]) & ~cov["indicator"].isin(["rel_volume", "turnover_20", "obv_slope_20", "rs_rank_60"])]
if len(low):
    short = snap[snap["ema_200"].isna()]
    print(f"\n{len(short)} instrument(s) have no EMA 200 yet. They have fewer than 200 sessions since their series started or restarted: "
          f"{sorted(short['stock_code'].map(lambda c: sym_of.get(c, c)))[:12]}")
print("Volume figures are blank for indices by design (Breeze gives no index volume). rs_rank_60 is blank for indices and NIFTY.")

# ---------------------------------------------------------------- 3. states
print("\n=== Descriptive states across the universe (stocks only) ===")
stocks = snap[~snap["stock_code"].map(lambda c: is_index.get(c, False))]
for col in I.STATE_COLUMNS:
    vc = stocks[col].value_counts()
    print(f"  {col:17s} " + " | ".join(f"{k}: {v}" for k, v in vc.items()))
print("Rules:")
for k, v in I.STATE_RULES.items():
    print(f"  {k}: {v}")

# ---------------------------------------------------------------- 4. spot check
want = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
picked, missing = [], []
for s in want:
    c = code_of.get(s)
    r = ind[(ind["stock_code"] == c) & (ind["ts"] <= asof)].tail(1) if c is not None else ind.iloc[:0]
    (picked if len(r) else missing).append(r if len(r) else s)
if missing:
    print(f"\nNot found or no candles: {missing}")
if picked:
    spot = pd.concat(picked)
    show = ["ts", "close", "ema_20", "ema_50", "ema_200", "rsi_14", "macd", "macd_signal", "macd_hist", "adx_14", "plus_di", "minus_di", "supertrend", "st_dir",
            "atr_14", "atr_pct", "bb_upper", "bb_mid", "bb_lower", "bb_pctb", "bb_width_pct120", "hv_20", "rel_volume", "obv_slope_20", "ret_20", "ret_60", "rs_60",
            "rs_rank_60", "dist_hh_252", "pos_252", "wk_trend"] + I.STATE_COLUMNS + ["seg", "seg_age"]
    t = spot.set_index("symbol")[show].T
    t.columns = [str(c) for c in t.columns]
    def fmt(v):
        if isinstance(v, (float, np.floating)):
            return "-" if not np.isfinite(v) else (f"{v:,.4f}" if abs(v) < 10 else f"{v:,.2f}")
        if isinstance(v, pd.Timestamp):
            return f"{v:%Y-%m-%d}"
        return str(v)
    print(f"\n=== Spot check (compare with your broker or a charting site; see the notes below) ===")
    print(t.map(fmt).to_string())
    print("Notes for comparing: Wilder smoothing and EMAs here are seeded with a simple average of the first n values, as charting sites do, and the "
          "numbers converge after the warm-up. Supertrend uses ATR 10 and factor 3; its first direction is a guess, so compare it only well after the start. "
          "Bollinger uses the population standard deviation. Prices are split-adjusted, so a stock with a recent bonus or split can differ from a site that does not adjust.")

# ---------------------------------------------------------------- 5. strongest and weakest
rank = stocks.dropna(subset=["rs_60"]).sort_values("rs_60", ascending=False)
cols = ["symbol", "close", "rs_60", "rs_rank_60", "ret_60", "trend_state", "momentum_state", "rel_volume"]
if len(rank):
    print(f"\n=== Strongest {args.top} against NIFTY over 60 sessions (return minus NIFTY's return) ===")
    print(rank.head(args.top)[cols].round(3).to_string(index=False))
    print(f"\n=== Weakest {args.top} ===")
    print(rank.tail(args.top).sort_values("rs_60")[cols].round(3).to_string(index=False))
    print("This lists what already happened. It is not a prediction.")

# ---------------------------------------------------------------- sanity and exports
vals = ind[I.INDICATOR_COLUMNS].to_numpy(float)
print("\n=== Sanity checks on every row ===")
print(f"  infinite values: {int(np.isinf(vals).sum())} | RSI outside 0-100: {int((~ind['rsi_14'].dropna().between(0, 100)).sum())} | "
      f"ADX outside 0-100: {int((~ind['adx_14'].dropna().between(0, 100)).sum())} | Bollinger %B beyond -0.5 to 1.5: {int((~ind['bb_pctb'].dropna().between(-0.5, 1.5)).sum())}")
export = Path(settings.DATA_DIR) / "exports"
export.mkdir(exist_ok=True)
out = snap.drop(columns=["stock_code"]).set_index("symbol").reset_index()
out.to_csv(export / "indicators_latest.csv", index=False)
print("\nSaved: data/exports/indicators_latest.csv (one row per instrument)")
if args.history:
    c = code_of.get(args.history.upper())
    h = ind[ind["stock_code"] == c] if c is not None else ind.iloc[:0]
    if h.empty:
        print(f"--history: no data for {args.history}")
    else:
        path = export / f"indicators_history_{args.history.upper()}.csv"
        h.drop(columns=["stock_code"]).to_csv(path, index=False)
        print(f"Saved: {path.relative_to(ROOT)} ({len(h):,} rows). Open it and compare any date with your charting site.")
print("Nothing in the database was changed.")
