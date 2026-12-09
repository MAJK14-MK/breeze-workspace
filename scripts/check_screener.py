"""Step 18: see what the screener finds in YOUR snapshot. READ-ONLY.

Makes no Breeze calls, needs no secrets, and changes nothing in the database, the snapshot or the signal log (it only reads them, and writes one CSV
into data/exports). It shows
  1. which data the signals use, and how many signals are held back because futures or option data is newer than the price date;
  2. the setups found, split by direction, with the F&O verdicts and the plan quality;
  3. a consistency check of the price levels against the indicator engine (they must agree);
  4. the strongest long and short rows by evidence;
  5. the full plan of any symbols you name, level by level, so you can lay it next to a chart;
  6. the state of the signal log.

Nothing printed here is a recommendation. The rules are unvalidated until Step 20.

Run:
  python scripts/check_screener.py
  python scripts/check_screener.py --symbols RELIANCE,SBIN,TCS
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from core import screener, signals

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", default="", help="NSE symbols whose full plan is printed, e.g. RELIANCE,SBIN")
ap.add_argument("--top", type=int, default=10, help="rows per list (default 10)")
ap.add_argument("--data", default=None, help="the data folder (default: the project's data folder)")
args = ap.parse_args()
if args.data:
    data = Path(args.data)
else:
    from core import settings
    data = Path(settings.DATA_DIR)

pd.set_option("display.width", 240)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_colwidth", 70)

snap = data / "snapshot"
try:
    u = pd.read_parquet(snap / "universe.parquet")
    try:
        hist = pd.read_parquet(snap / "chart_history.parquet", columns=["stock_code", "ts", "high", "low", "seg"])
    except Exception:                                                  # noqa: BLE001
        hist = pd.read_parquet(snap / "chart_history.parquet", columns=["stock_code", "ts", "high", "low"])
except Exception as e:                                                  # noqa: BLE001
    raise SystemExit(f"STOP: the snapshot in {snap} cannot be read ({type(e).__name__}). Run: python scripts/build_snapshot.py")

lv = screener.levels_from_history(hist)
sig = screener.evaluate(u, lv)
stocks = u[~u["is_index"].astype(bool)]
print(f"Snapshot: {len(u)} instruments ({len(stocks)} stocks), prices to {pd.to_datetime(u['px_date']).max():%Y-%m-%d}. Rules version {screener.RULES_VERSION}.")

# ---------------------------------------------------------------- 1. which data the signals can use
fut_new = int((stocks["fut_lag_days"] < 0).sum())
fut_old = int((stocks["fut_lag_days"] > screener.FO_MAX_LAG_DAYS).sum())
fut_ok = int(((stocks["fut_lag_days"] >= 0) & (stocks["fut_lag_days"] <= screener.FO_MAX_LAG_DAYS)).sum())
opt_new = int((stocks["opt_lag_days"] < 0).sum())
opt_ok = int((stocks["opt_lag_days"] >= 0).sum())
print("\n=== 1. Data the signals may use (the rule: nothing newer than the price date) ===")
print(f"  futures usable: {fut_ok} stocks | newer than the price date (held back): {fut_new} | more than {screener.FO_MAX_LAG_DAYS} days older (held back): {fut_old} | none: {int((~stocks['has_futures'].astype(bool)).sum())}")
print(f"  option chain usable: {opt_ok} stocks | newer than the price date (held back): {opt_new} | none: {int((~stocks['has_options'].astype(bool)).sum())}")
if opt_new:
    print("  Option chains dated after the price candles are held back until the price catches up (run download_history.py). This keeps a logged signal free of hindsight.")

# ---------------------------------------------------------------- 2. the setups
print(f"\n=== 2. Setups found: {len(sig)} rows on {sig['symbol'].nunique() if len(sig) else 0} stocks ===")
if sig.empty:
    print("  none. That is a normal outcome when the rules are strict; a blank value never passes a rule.")
else:
    t = sig.groupby(["direction", "setup_label"]).agg(rows=("symbol", "size"), supports=("fo_verdict", lambda s: int((s == "Supports").sum())), neutral=("fo_verdict", lambda s: int((s == "Neutral").sum())),
                                                          against=("fo_verdict", lambda s: int((s == "Against").sum())), no_fo=("fo_verdict", lambda s: int((s == "n/a").sum())))
    print(t.to_string())
    best = screener.best_per_stock(sig)
    print(f"  one row per stock (most important setup): {len(best)} | long {int((best['direction'] == 'long').sum())}, short {int((best['direction'] == 'short').sum())}")
    p = sig.dropna(subset=["stop"])
    print(f"  plans: {len(p)} of {len(sig)} rows | median stop distance {p['risk_pct'].median() * 100:.1f}% | median risk/reward to target 1 {p['rr_t1'].median():.2f} | "
          f"room: " + ", ".join(f"{k} {v}" for k, v in p["room"].value_counts().items()))
    src = p["t1_source"].map(lambda x: "ATR fallback" if "x ATR" in str(x) else str(x).rsplit(" ", 1)[0])
    print("  what target 1 came from: " + ", ".join(f"{k} {v}" for k, v in src.value_counts().items()))
    fl = sig["flags"].str.split("; ").explode()
    fl = fl[fl != ""].map(lambda x: x.split("(")[0].strip()).value_counts()
    if len(fl):
        print("  flags: " + ", ".join(f"{k} {v}" for k, v in fl.head(8).items()))

# ---------------------------------------------------------------- 3. consistency of the levels
m = u.merge(lv, on="stock_code", how="left")
close = pd.to_numeric(m["close"], errors="coerce")
mine = close / m["hh_20"] - 1
theirs = pd.to_numeric(m.get("dist_hh_20"), errors="coerce")
both = mine.notna() & theirs.notna()
print("\n=== 3. Consistency check: the 20-day high from the chart history against the indicator engine's own distance ===")
if both.sum():
    diff = (mine[both] - theirs[both]).abs()
    print(f"  compared {int(both.sum())} instruments: largest difference {diff.max():.2e}, instruments that differ by more than 0.0001: {int((diff > 1e-4).sum())}")
    if (diff > 1e-4).any():
        bad = m[both][diff > 1e-4][["symbol"]].assign(history=mine[both][diff > 1e-4], engine=theirs[both][diff > 1e-4])
        print(bad.head(10).round(5).to_string(index=False))
        print("  A difference means the chart history and the indicator frame disagree about the highs: send me these rows.")
    else:
        print("  They agree everywhere, so the levels the plans use are the same highs the indicators use.")
else:
    print("  nothing to compare.")
print(f"  levels known: 20-day {int(lv['hh_20'].notna().sum())} of {len(lv)} instruments, 55-day {int(lv['hh_55'].notna().sum())} (an instrument restarted at a demerger has fewer sessions)")

# ---------------------------------------------------------------- 4. strongest rows
cols = ["symbol", "setup_label", "evidence", "fo_verdict", "close", "stop", "t1", "rr_t1", "room", "flags"]
if len(sig):
    best = screener.best_per_stock(sig)
    for d in ("long", "short"):
        x = best[best["direction"] == d].head(args.top)
        print(f"\n=== 4. Highest evidence, {d}: {int((best['direction'] == d).sum())} stocks ===")
        print(x[cols].round(2).to_string(index=False) if len(x) else "  none")
    print("Evidence = the technical votes aligned with the direction plus the F&O score. It ranks rows by how many things agree, nothing more.")

# ---------------------------------------------------------------- 5. full plans
for sym in [s.strip().upper() for s in args.symbols.split(",") if s.strip()]:
    sel = u[u["symbol"] == sym]
    if sel.empty:
        print(f"\n=== 5. {sym}: not in the snapshot ===")
        continue
    r = screener.prepare(sel, lv).to_dict("records")[0]
    keys = screener.matched_setups(r)
    tech = screener.technical_votes(r)
    d, why = screener.pick_direction(keys, tech["total"])
    print(f"\n=== 5. {sym}: close {r['close']:,.2f}, ATR {r['atr_14']:,.2f}, technical score {tech['total']:+.1f} ({screener.bias_of(tech['total'])}); setups today: "
          f"{', '.join(screener.SETUPS[k].label for k in keys) or 'none'} ===")
    print("  votes: " + ", ".join(f"{k} {v:+.1f}" for k, v in tech.items() if k != "total"))
    for dd in ([d] if d else [1, -1]):
        a = screener.analyse(r, dd)
        pl = a["plan"]
        print(f"  {a['direction'].upper()} ({why if d else 'shown for both: no setup and mixed votes'}): F&O {a['verdict']['verdict']} "
              f"({'not used' if not a['verdict']['used'] else format(a['verdict']['score'], '+.1f')}), evidence {a['evidence']:+.1f}")
        for _, val, text in a["verdict"]["votes"]:
            print(f"      F&O vote {val:+.2f}: {text}")
        for n in a["verdict"]["notes"]:
            print(f"      note: {n}")
        if pl:
            print(f"      entry {pl['entry_low']:,.2f} to {pl['entry_high']:,.2f} | stop {pl['stop']:,.2f} ({pl['risk_pct'] * 100:.1f}%) | target 1 {pl['t1']:,.2f} [{pl['t1_source']}] "
                  f"| target 2 {pl['t2']:,.2f} [{pl['t2_source']}] | risk/reward {pl['rr_t1']:.2f} / {pl['rr_t2']:.2f} ({pl['room']})")
            for x in pl["levels"]:
                print(f"        level: {x['name']:34s} {x['price']:>12,.2f}  {x['atr_away']:5.1f} ATR  {x['pct_away'] * 100:+5.1f}%")
        for fl in a["flags"]:
            print(f"      flag: {fl}")

# ---------------------------------------------------------------- 6. the log
cov = signals.coverage(data / "signals")
print("\n=== 6. Signal log ===")
if cov.empty:
    print("  nothing recorded yet. build_snapshot.py writes it (after the Step 18 patch).")
else:
    print(cov.to_string(index=False))
    print("  Rows are never changed once written (first write wins).")
export = data / "exports"
export.mkdir(parents=True, exist_ok=True)
sig.to_csv(export / "screener_signals.csv", index=False)
print("\nSaved: data/exports/screener_signals.csv\nNothing in the database, the snapshot or the signal log was changed.")
