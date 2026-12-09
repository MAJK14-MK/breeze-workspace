"""Step 19: see what the F&O files hold for YOUR data. READ-ONLY.

Makes no Breeze calls, needs no secrets, and changes nothing in the database, the snapshot or the F&O files (it only reads them, and writes CSV files into
data/exports). It shows
  1. what the F&O files contain and when they were built;
  2. how many strikes could be compared with the previous snapshot, and why the others could not;
  3. when two snapshot days exist: two independent checks of the change in open interest (stale strikes, and Breeze's own change field);
  4. for each symbol you name: what the chain shows, and the strikes around the forward in a table you can put next to NSE's option chain page, and a test of whether open interest is stored in units or in lots;
  5. how the volatility, expected move and quality look across the universe;
  6. the futures coverage.

Nothing printed here is a recommendation. NSE's option chain page (nseindia.com/option-chain) shows Open Interest and Chng in OI for each strike: after
the close, compare a few strikes of NIFTY's current expiry with section 4. A match proves the numbers are the exchange's (after dividing by the lot size if the unit check says units); a mismatch is what I need to see.

Run:
  python scripts/check_fno_move.py
  python scripts/check_fno_move.py --symbols NIFTY,CNXBAN,RELIANCE
  python scripts/check_fno_move.py --symbols NIFTY --expiry 2026-12-15 --strikes 10
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from core import fno_files, fno_move as M

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", default="NIFTY,CNXBAN,RELIANCE", help="symbols to print in full, e.g. NIFTY,RELIANCE")
ap.add_argument("--expiry", default=None, help="expiry date YYYY-MM-DD for the printed chains (default: the front expiry)")
ap.add_argument("--strikes", type=int, default=8, help="strikes either side of the forward in the printed table (default 8)")
ap.add_argument("--data", default=None, help="the data folder (default: the project's data folder)")
args = ap.parse_args()
if args.data:
    data = Path(args.data)
else:
    from core import settings
    data = Path(settings.DATA_DIR)

pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 200)
folder = data / "fno"
stt = fno_files.status(folder)
if stt["state"] in ("missing", "corrupt", "incompatible"):
    raise SystemExit(f"STOP: {stt['message']} Run: python scripts/build_snapshot.py")
meta = stt["meta"]
hist = fno_files.read_history(folder)
strikes = pd.read_parquet(folder / fno_files.STRIKES_FILE)
fut = pd.read_parquet(folder / fno_files.FUTURES_FILE)
sym_of, code_of = {}, {}
up = data / "snapshot" / "universe.parquet"
if up.exists():
    u = pd.read_parquet(up, columns=["stock_code", "symbol"])
    sym_of = dict(zip(u["stock_code"].astype(str), u["symbol"]))
    code_of = {s.upper(): c for c, s in sym_of.items()}
name = lambda c: sym_of.get(str(c), str(c))
newest = pd.Timestamp(meta["strike_days"][-1])

# ================================================================ 1. the files
print("=" * 100 + "\n1. THE F&O FILES\n" + "=" * 100)
print(f"Built {meta['built_at']} in {meta['seconds']} seconds | state: {stt['state']} ({stt['message']})")
print(f"Chain days stored: {len(meta['days'])} ({meta['days'][0]} to {meta['days'][-1]}) | strikes kept for {len(meta['strike_days'])} day(s): {', '.join(meta['strike_days'])}")
c = meta["counts"]
print(f"Rows: {c['strike_rows']:,} option rows | {c['history_rows']:,} chain summaries | {c['futures_rows']:,} futures rows | chains on the newest day: {c['chains_on_newest_day']}")
for n in meta["notes"]:
    print("  note:", n)

# ================================================================ 2. what could be compared
today = strikes[strikes["snapshot_date"] == newest]
print("\n" + "=" * 100 + f"\n2. CHANGE IN OPEN INTEREST ON {newest:%Y-%m-%d} (strike by strike, against the previous snapshot of the same instrument)\n" + "=" * 100)
sc = today["d_status"].value_counts()
meaning = M.STATUS_TEXT
for k, v in sc.items():
    print(f"  {k:12s} {int(v):7,d}  {meaning.get(k, k)}")
ok = today[today["d_status"] == "ok"]
print(f"  comparable: {len(ok):,} of {len(today):,} option rows ({len(ok) / max(len(today), 1):.0%})")
if ok.empty:
    only = today["d_status"].eq("no_prev").all()
    print("  " + ("Only one snapshot day is stored, so nothing can be compared yet. The next evening's collection makes the first comparison possible." if only else
                  "No strike could be compared; see the reasons above."))

# ================================================================ 3. checks on the change
if len(ok):
    print("\n" + "=" * 100 + "\n3. TWO INDEPENDENT CHECKS OF THE CHANGE\n" + "=" * 100)
    stale_ok = ok[ok["is_stale"]]
    moved = stale_ok[stale_ok["d_oi"] != 0]
    print(f"  Strikes that did not trade today but have a change: {len(stale_ok):,}; of them the change is not zero for {len(moved):,} ({len(moved) / max(len(stale_ok), 1):.1%}).")
    print("  Open interest should barely move on strikes with no trade. A high share would mean the stored open interest of an untraded strike is not that day's.")
    b = ok[ok["oi_change"].fillna(0) != 0]
    if len(b) >= 20:
        diff = (b["d_oi"] - b["oi_change"]).abs()
        corr = float(np.corrcoef(b["d_oi"], b["oi_change"])[0, 1]) if b["d_oi"].std() > 0 and b["oi_change"].std() > 0 else float("nan")
        print(f"  Breeze's own change field is non-zero on {len(b):,} compared strikes. Against our change: correlation {corr:.3f}, identical on {int((diff < 0.5).sum()):,} ({(diff < 0.5).mean():.0%}).")
        print("  If they differ, which is right? NSE's option chain page decides: compare a few strikes in section 4.")
    else:
        print(f"  Breeze's own change field is non-zero on only {len(b)} compared strikes (it is empty after the close), so it cannot be used as a cross-check.")
    rel = (ok["d_oi"].abs() / ok["oi_prev"].where(ok["oi_prev"] > 0)).replace([np.inf], np.nan).dropna()
    if len(rel):
        print(f"  Size of the changes relative to the previous open interest: median {rel.median():.1%}, 95th percentile {rel.quantile(0.95):.1%}, largest {rel.max():.1%}. "
              "A median far above 10% would suggest the two days are not on the same basis.")

# ================================================================ 4. chains in full
print("\n" + "=" * 100 + "\n4. THE CHAINS (compare with the Option Chain page on nseindia.com)\n" + "=" * 100)
export = data / "exports"
export.mkdir(parents=True, exist_ok=True)
for s in [x.strip() for x in args.symbols.split(",") if x.strip()]:
    code = code_of.get(s.upper(), s)
    h = hist[hist["stock_code"].astype(str) == code]
    if h.empty:
        print(f"\n{s}: no chain stored.")
        continue
    st_rows = strikes[strikes["stock_code"].astype(str) == code]
    day_summary = h[pd.to_datetime(h["snapshot_date"]) == newest]
    exp = pd.Timestamp(args.expiry) if args.expiry else M.default_expiry(day_summary)
    if exp is None or day_summary[pd.to_datetime(day_summary["expiry_date"]) == exp].empty:
        print(f"\n{s}: no chain for {args.expiry or 'the front expiry'} on {newest:%Y-%m-%d}. Expiries stored: {[f'{pd.Timestamp(e):%Y-%m-%d}' for e in day_summary['expiry_date']]}")
        continue
    r = day_summary[pd.to_datetime(day_summary["expiry_date"]) == exp].iloc[0]
    rows = st_rows[(st_rows["snapshot_date"] == newest) & (pd.to_datetime(st_rows["expiry_date"]) == exp)]
    lad = M.ladder(rows)
    q = M.iv_quality(r["n_pairs"], r["atm_iv"], r["stale_share"])
    print(f"\n--- {s}: expiry {exp:%Y-%m-%d} ({int(r['dte'])} days), snapshot {newest:%Y-%m-%d} | spot {r['spot']:,.2f} | forward {r['forward']:,.2f} | ATM IV "
          f"{'–' if pd.isna(r['atm_iv']) else format(r['atm_iv'] * 100, '.2f') + '%'} (quality {q}) | expected move ±{'–' if pd.isna(r['expected_move_pct']) else format(r['expected_move_pct'] * 100, '.2f') + '%'} ---")
    for line in M.describe({"spot": r["spot"], "forward": r["forward"], "expiry": exp, "dte": r["dte"], "atm_iv": r["atm_iv"], "em_pct": r["expected_move_pct"], "call_wall": r["call_wall"],
                            "call_wall_share": r["call_wall_share"], "put_wall": r["put_wall"], "put_wall_share": r["put_wall_share"], "max_pain": r["max_pain"], "totals": M.oi_totals(lad),
                            "changes": M.top_changes(lad), "prev_date": rows["prev_date"].dropna().max() if rows["prev_date"].notna().any() else None}):
        print("  " + line)
    if not lad.empty:
        k = lad["strike"].to_numpy()
        i = int(np.argmin(np.abs(k - r["forward"])))
        w = lad.iloc[max(0, i - args.strikes):i + args.strikes + 1].copy()
        w["call_iv"], w["put_iv"] = w["call_iv"] * 100, w["put_iv"] * 100
        show = w[["call_oi", "call_d_oi", "call_ltp", "call_iv", "strike", "put_iv", "put_ltp", "put_d_oi", "put_oi"]].copy()
        show.columns = ["Call OI", "Call chg OI", "Call LTP", "Call IV", "STRIKE", "Put IV", "Put LTP", "Put chg OI", "Put OI"]
        print(show.iloc[::-1].round(2).to_string(index=False))
        print("  Chg OI is blank where the strike could not be compared with the previous snapshot. IV is blank where the strike did not trade or is in the money.")
        oi = rows["open_interest"].dropna()
        oi = oi[(oi > 0) & (oi == oi.round())].astype("int64")
        if len(oi) >= 20:
            g = int(np.gcd.reduce(oi.to_numpy()))
            print(f"  Unit check: every open-interest value in this chain is a multiple of {g}. " + (
                f"So open interest is in UNITS and the lot size is probably {g}: divide by it to compare with NSE's page, which shows lots." if g > 1 else
                "So it is not in whole multiples of any lot size above 1: it looks like it is already in lots (or the lot size is 1)."))
        lad.to_csv(export / f"fno_ladder_{s.upper()}_{exp:%Y%m%d}.csv", index=False)
    other = M.term_structure(day_summary)
    if len(other) > 1:
        t = other.assign(expiry=other["expiry"].dt.strftime("%Y-%m-%d"), atm_iv=other["atm_iv"] * 100, em_pct=other["em_pct"] * 100)[["expiry", "dte", "atm_iv", "em_pct", "low", "high", "pairs", "quality"]]
        print("  Expiries side by side:\n" + t.round(2).to_string(index=False))

# ================================================================ 5. the universe
print("\n" + "=" * 100 + f"\n5. THE UNIVERSE ON {newest:%Y-%m-%d} (front expiry with 3 or more days to run)\n" + "=" * 100)
fronts = []
for code, g in hist[pd.to_datetime(hist["snapshot_date"]) == newest].groupby("stock_code"):
    f = g[g["dte"] >= 3].sort_values("expiry_date").head(1)
    if len(f):
        fronts.append(f)
if fronts:
    f = pd.concat(fronts)
    f = f.assign(quality=[M.iv_quality(p, a, s_) for p, a, s_ in zip(f["n_pairs"], f["atm_iv"], f["stale_share"])])
    print(f"  {len(f)} instruments | quality: " + ", ".join(f"{k} {v}" for k, v in f["quality"].value_counts().items()))
    good = f[f["quality"].isin(["good", "thin"])]
    for col, label in (("atm_iv", "at-the-money volatility"), ("expected_move_pct", "expected move to expiry"), ("pcr_oi", "put/call (open interest)")):
        v = good[col].dropna()
        if len(v):
            q = v.quantile([0.05, 0.25, 0.5, 0.75, 0.95]).to_numpy()
            fm = (lambda x: f"{x * 100:.1f}%") if col != "pcr_oi" else (lambda x: f"{x:.2f}")
            print(f"  {label:32s} n={len(v):3d} | 5%: {fm(q[0])} | 25%: {fm(q[1])} | median: {fm(q[2])} | 75%: {fm(q[3])} | 95%: {fm(q[4])}")
    sp = f["spot"]
    inside = ((f["call_wall"] >= sp) & (f["put_wall"] <= sp)).sum()
    print(f"  call wall at or above spot and put wall at or below it: {int(inside)} of {int(f[['call_wall', 'put_wall']].notna().all(axis=1).sum())} instruments with both (must be all of them)")
else:
    print("  no instrument has a chain with 3 or more days to run.")

# ================================================================ 6. futures
print("\n" + "=" * 100 + "\n6. FUTURES\n" + "=" * 100)
if fut.empty:
    print("  no futures series in the file" + ("" if not meta["notes"] else " (see the notes in section 1)") + ".")
else:
    nf = fut.groupby("stock_code").size()
    print(f"  {len(nf)} instruments, {len(fut):,} rows, {pd.to_datetime(fut['trade_date']).min():%Y-%m-%d} to {pd.to_datetime(fut['trade_date']).max():%Y-%m-%d}; sessions per instrument: median {int(nf.median())}, shortest {int(nf.min())}")
print("\nSaved: data/exports/fno_ladder_<SYMBOL>_<expiry>.csv for each chain printed above.\nNothing in the database, the snapshot or the F&O files was changed.")
