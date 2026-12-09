"""Step 16: check the F&O engine on YOUR data. READ-ONLY.

Makes no Breeze calls, needs no secrets, and changes nothing in the database. Do not run it at the same time as another
script (the database allows one at a time).

It shows
  1. futures buildup across all stocks on the latest day, the longest streaks, market breadth, basis and rollover;
  2. option-chain coverage, implied volatility, skew, put/call ratio, walls and max pain across the universe;
  3. two independent checks of the implied volatility: against each stock's realised volatility (Step 15), and strike by strike
     for one chain, to compare with the Option Chain page on nseindia.com;
  4. a spot-check table for a few stocks, and the numbers behind NIFTY.

Everything printed describes what the data shows. Nothing here is a prediction, and the thresholds are untested until Step 20.

Run:
  python scripts/check_fno_engine.py
  python scripts/check_fno_engine.py --symbols RELIANCE,TCS,NIFTY --chain NIFTY
  python scripts/check_fno_engine.py --chain RELIANCE --expiry 2026-12-29
  python scripts/check_fno_engine.py --since 2026-12-01 --no-hv
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from core import adjust, db, fno_engine as E, fno_options as O, settings

ap = argparse.ArgumentParser()
ap.add_argument("--symbols", default="RELIANCE,TCS,HDFCBANK,INFY,SBIN,NIFTY", help="NSE symbols for the spot-check table")
ap.add_argument("--chain", help="NSE symbol: print that chain strike by strike (volatility, delta) to compare with NSE's option chain")
ap.add_argument("--expiry", help="expiry date YYYY-MM-DD for --chain (default: the front expiry)")
ap.add_argument("--since", help="only use option snapshots from this date (YYYY-MM-DD)")
ap.add_argument("--no-hv", action="store_true", help="skip the comparison with realised volatility (saves about 10 seconds)")
ap.add_argument("--top", type=int, default=12, help="rows per list (default 12)")
ap.add_argument("--overrides", default=str(ROOT / "config" / "futures_overrides.csv"))
args = ap.parse_args()

pd.set_option("display.width", 240)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_rows", 200)

con = db.connect(read_only=True)
t0 = time.time()
try:
    res = E.load_fno_engine(con, overrides_path=args.overrides, since=args.since)
except Exception as e:
    con.close()
    raise SystemExit(f"STOP: {type(e).__name__}: {e}")
secs = time.time() - t0
rows = con.execute("SELECT breeze_code, nse_symbol, is_index FROM instruments").fetchall()
sym_of = {c: s for c, s, _ in rows}
code_of = {s.upper(): c for c, s, _ in rows}
is_index = {c: bool(i) for c, _, i in rows}
chain_rows = None
if args.chain:
    code = code_of.get(args.chain.upper())
    if code is None:
        print(f"--chain: {args.chain} is not in the instruments table.")
    else:
        chain_rows = (code, pd.DataFrame(con.execute(
            "SELECT " + ", ".join(O.CHAIN_COLUMNS) + " FROM option_chain_snapshots WHERE stock_code = ?", [code]).fetchall(), columns=O.CHAIN_COLUMNS))
con.close()
name = lambda c: sym_of.get(c, c)


def rounded(d, n=3):
    """Round only the number columns (rounding a frame that has a date column raises a warning)."""
    d = d.copy()
    for c in d.columns:
        if pd.api.types.is_float_dtype(d[c]):
            d[c] = d[c].round(n)
    return d


fut, opts, frame = res["futures"], res["options"], res["frame"]
print(f"Loaded in {secs:.1f} seconds.")
for n in res["notes"]:
    print("  note:", n)

# ================================================================ 1. futures
print("\n" + "=" * 100 + "\n1. FUTURES\n" + "=" * 100)
fut_ok = fut[fut["near_ok"]]
if fut_ok.empty:
    print("No near-month futures rows yet.")
else:
    last = fut_ok["trade_date"].max()
    snap = fut_ok[fut_ok["trade_date"] == last].copy()
    snap["symbol"] = snap["stock_code"].map(name)
    print(f"Near-month futures rows: {len(fut_ok):,} for {fut_ok['stock_code'].nunique()} instruments, {fut_ok['trade_date'].min():%Y-%m-%d} to {last:%Y-%m-%d}. "
          f"The near month only counts within 40 days of its expiry, so the series starts around 19 Nov.")
    print(f"\n--- Buildup on {last:%Y-%m-%d} ({len(snap)} instruments; expiry-day rows have none) ---")
    vc = snap["buildup"].value_counts()
    meaning = {"long_buildup": "price up, open interest up", "short_buildup": "price down, open interest up",
               "short_covering": "price up, open interest down", "long_unwinding": "price down, open interest down", "none": "no move above the noise thresholds, or no reading"}
    for k in E.TYPES:
        print(f"  {k:15s} {int(vc.get(k, 0)):4d}   {meaning[k]}")
    print(f"  open-interest change measured on: near contract {int((snap['oi_basis'] == 'near').sum())} | near + next {int((snap['oi_basis'] == 'total').sum())} | none {int((snap['oi_basis'] == 'none').sum())}")
    streaks = snap[snap["streak"] >= 3].sort_values(["streak", "streak_pct"], ascending=[False, False])
    print(f"\n--- Streaks of 3 or more days ending {last:%Y-%m-%d}: {len(streaks)} ---")
    if len(streaks):
        print(rounded(streaks[["symbol", "buildup", "streak", "streak_pct", "oi_chg_pct", "oi_chg_20", "rel_volume_fut"]].head(args.top)).to_string(index=False))
    else:
        print("none (the near-month series is short, so long streaks need more days)")
    mb = E.market_breadth(fut_ok[~fut_ok["stock_code"].map(lambda c: is_index.get(c, False))])
    if len(mb):
        print("\n--- Market breadth over the last days (share of stocks in a bullish type: long buildup + short covering) ---")
        print(rounded(mb.tail(8)).to_string(index=False))
        print("Breadth only says how many stocks fit each type. It is not a forecast.")
    b = snap.dropna(subset=["basis_ann"])
    if len(b):
        q = b["basis_ann"].quantile([0.05, 0.25, 0.5, 0.75, 0.95]).to_numpy()
        print(f"\n--- Basis (annualised, futures against adjusted cash) on {last:%Y-%m-%d}: 5%: {q[0]:.1%} | 25%: {q[1]:.1%} | median: {q[2]:.1%} | 75%: {q[3]:.1%} | 95%: {q[4]:.1%} ---")
        print(f"    {int(snap['basis_suspect'].sum())} instrument(s) flagged suspect (futures and cash differ by more than 12%). Cash-and-carry basis includes dividends and the borrowing rate.")
        z = snap.dropna(subset=["basis_z"]).sort_values("basis_z")
        print(f"    basis z-score is available for {len(z)} instruments (it needs 20 earlier sessions, so it is mostly blank for now).")
    r = snap.dropna(subset=["rollover_pct"])
    if len(r):
        print(f"--- Rollover on {last:%Y-%m-%d}: median next-month share of open interest {r['rollover_pct'].median():.1%}, "
              f"median calendar-spread cost {r['roll_cost_pct'].median():.2%}. The share rises toward 1 in the last days before expiry. ---")

# ================================================================ 2. options
print("\n" + "=" * 100 + "\n2. OPTION CHAINS\n" + "=" * 100)
eod = opts[opts["snapshot_label"] == "eod"] if len(opts) else opts
if eod.empty:
    print("No end-of-day option snapshots stored yet.")
else:
    days = sorted(eod["snapshot_date"].unique())
    print(f"Snapshot days stored (eod): {len(days)} ({pd.Timestamp(days[0]):%Y-%m-%d} to {pd.Timestamp(days[-1]):%Y-%m-%d}) | chains: {len(eod)} | "
          f"other labels: {sorted(set(opts['snapshot_label']) - {'eod'})}")
    day = pd.Timestamp(days[-1])
    today = eod[eod["snapshot_date"] == day].copy()
    today["symbol"] = today["stock_code"].map(name)
    print(f"\n--- Coverage on {day:%Y-%m-%d}: {len(today)} chains from {today['stock_code'].nunique()} instruments ---")
    print(f"  with a forward from put-call parity: {int((today['n_pairs'] >= O.MIN_PAIR_STRIKES).sum())} | with an at-the-money volatility: {int(today['atm_iv'].notna().sum())} | with a skew: {int(today['skew_25'].notna().sum())}")
    print(f"  median share of rows that did not trade that day (stale): {today['stale_share'].median():.0%} | chains where over 80% did not trade: {int((today['stale_share'] > 0.8).sum())}")
    notes = today["note"].str.split("; ").explode().value_counts()
    if len(notes) and notes.index[0] != "":
        print("  what the notes say:", {k: int(v) for k, v in notes.items() if k})
    fb = E.front_back(eod)
    fb = fb[fb["trade_date"] == day].copy()
    fb["symbol"] = fb["stock_code"].map(name)
    stk = fb[~fb["stock_code"].map(lambda c: is_index.get(c, False))]
    print(f"\n--- Front expiry (first with at least 3 days to run) on {day:%Y-%m-%d}: {len(fb)} instruments, {len(stk)} stocks ---")
    if len(stk):
        for col, label, pct in (("opt_atm_iv", "at-the-money implied volatility", True), ("opt_skew_25", "25-delta skew (put volatility - call volatility)", True),
                                ("opt_pcr_oi", "put/call ratio, open interest", False), ("opt_term_slope", "term slope (back - front volatility)", True),
                                ("opt_expected_move_pct", "expected move to expiry (one standard deviation)", True)):
            v = stk[col].dropna()
            if len(v):
                q = v.quantile([0.05, 0.25, 0.5, 0.75, 0.95]).to_numpy()
                f = (lambda x: f"{x:.1%}") if pct else (lambda x: f"{x:.2f}")
                print(f"  {label:52s} n={len(v):3d} | 5%: {f(q[0])} | 25%: {f(q[1])} | median: {f(q[2])} | 75%: {f(q[3])} | 95%: {f(q[4])}")
        wd = stk.dropna(subset=["opt_call_wall", "opt_put_wall"])
        print(f"  call wall at or above spot: {int((wd['opt_call_wall_dist'] >= 0).sum())} of {len(wd)} | put wall at or below spot: {int((wd['opt_put_wall_dist'] <= 0).sum())} of {len(wd)} (both must be all of them)")
        md = stk["opt_max_pain_dist"].dropna()
        if len(md):
            print(f"  max pain distance from spot: median {md.median():+.1%}, 5% to 95%: {md.quantile(0.05):+.1%} to {md.quantile(0.95):+.1%}")
        print("\n--- Highest and lowest implied volatility among stocks (front expiry) ---")
        s2 = stk.dropna(subset=["opt_atm_iv"]).sort_values("opt_atm_iv")
        cols = ["symbol", "opt_expiry", "opt_dte", "opt_atm_iv", "opt_skew_25", "opt_pcr_oi", "opt_expected_move_pct"]
        print(rounded(s2.tail(args.top // 2)[cols]).to_string(index=False))
        print(rounded(s2.head(args.top // 2)[cols]).to_string(index=False))
    # ---- independent check 1: implied against realised volatility
    if not args.no_hv and len(stk):
        try:
            from core import indicators as I
            ind, _ = I.load_indicator_frame(db.connect(read_only=True))
            hv = ind.sort_values(["stock_code", "ts"]).groupby("stock_code").tail(1)[["stock_code", "ts", "hv_20"]]
            cmp = stk.merge(hv, on="stock_code", how="inner").dropna(subset=["opt_atm_iv", "hv_20"])
            if len(cmp) >= 10:
                ratio = cmp["opt_atm_iv"] / cmp["hv_20"]
                corr = float(np.corrcoef(cmp["opt_atm_iv"], cmp["hv_20"])[0, 1])
                print(f"\n--- CHECK: implied volatility against each stock's realised 20-day volatility (Step 15), {len(cmp)} stocks ---")
                print(f"  correlation {corr:.2f} | median implied / realised {ratio.median():.2f} | 25% to 75%: {ratio.quantile(0.25):.2f} to {ratio.quantile(0.75):.2f}")
                print("  What to expect: a clearly positive correlation (about 0.5 or more) and a median ratio near 1 to 1.3, because option sellers usually")
                print("  charge a little over realised volatility. A median far from that, or a correlation near zero, means something is wrong: send me this block.")
            else:
                print("\n(Implied against realised volatility: fewer than 10 stocks have both, so the check is skipped.)")
        except Exception as e:
            print(f"\n(Implied against realised volatility skipped: {type(e).__name__}: {str(e)[:120]})")

# ================================================================ 3. one chain strike by strike
if chain_rows is not None and len(chain_rows[1]):
    code, cr = chain_rows
    cr = cr.copy()
    cr["snapshot_date"] = pd.to_datetime(cr["snapshot_date"]).dt.normalize()
    cr["expiry_date"] = pd.to_datetime(cr["expiry_date"]).dt.normalize()
    cr = cr[cr["snapshot_label"] == "eod"]
    day = cr["snapshot_date"].max()
    cr = cr[cr["snapshot_date"] == day]
    exps = sorted(cr["expiry_date"].unique())
    pick = pd.Timestamp(args.expiry) if args.expiry else next((pd.Timestamp(e) for e in exps if (pd.Timestamp(e) - day).days >= E.MIN_FRONT_DTE), pd.Timestamp(exps[0]))
    one = cr[cr["expiry_date"] == pick]
    if one.empty:
        print(f"\n--chain: no {name(code)} chain for {pick:%Y-%m-%d} on {day:%Y-%m-%d}. Expiries stored: {[f'{pd.Timestamp(e):%Y-%m-%d}' for e in exps]}")
    else:
        dte = (pick - day).days
        tab, fwd, npairs, spot = O.chain_iv(one, dte)
        print("\n" + "=" * 100 + f"\n3. {name(code)} chain, expiry {pick:%Y-%m-%d} ({dte} days), snapshot {day:%Y-%m-%d}: spot {spot:,.2f}, forward {fwd:,.2f} (from {npairs} call/put pairs)\n" + "=" * 100)
        near = tab[tab["used"]].copy()
        near["moneyness"] = near["strike"] / fwd - 1
        near = near.iloc[(near["moneyness"].abs()).argsort()[:16]].sort_values("strike")
        print(rounded(near[["strike", "opt_type", "price", "iv", "delta"]].assign(iv=lambda d: d["iv"] * 100)).to_string(index=False))
        print("\nCompare a few rows with the Option Chain page on nseindia.com for the same underlying and expiry (NSE shows an IV column per strike).")
        print("Expect a close match only if the page was read at about the closing price: NSE computes its IV at fixed time intervals from the last")
        print("traded price and the underlying value, with its own interest rate, so a difference of a point or two is normal and a difference of ten points is not.")
        print(f"This chain uses an interest rate of {O.RATE:.1%} (an assumption; it moves the result very little for short expiries).")

# ================================================================ 4. spot check
print("\n" + "=" * 100 + "\n4. SPOT CHECK\n" + "=" * 100)
want = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
pick_codes = [code_of[s] for s in want if s in code_of]
miss = [s for s in want if s not in code_of]
if miss:
    print("Not in the instruments table:", miss)
fut_cols = ["trade_date", "close", "dte", "buildup", "streak", "oi_chg_pct", "oi_chg_5", "basis_ann", "rollover_pct"]
opt_cols = ["trade_date", "opt_expiry", "opt_dte", "opt_atm_iv", "opt_back_iv", "opt_skew_25", "opt_expected_move_pct", "opt_pcr_oi", "opt_call_wall",
            "opt_put_wall", "opt_max_pain", "opt_iv_percentile", "opt_note"]
fsnap = fut[fut["stock_code"].isin(pick_codes) & fut["near_ok"]].sort_values("trade_date").groupby("stock_code").tail(1).set_index("stock_code")
osnap = E.front_back(opts)
osnap = osnap[osnap["stock_code"].isin(pick_codes)].sort_values("trade_date").groupby("stock_code").tail(1).set_index("stock_code") if len(osnap) else osnap
def fmt(v):
    if isinstance(v, (float, np.floating)):
        return "-" if not np.isfinite(v) else (f"{v:,.4f}" if abs(v) < 10 else f"{v:,.2f}")
    if isinstance(v, pd.Timestamp):
        return "-" if pd.isna(v) else f"{v:%Y-%m-%d}"
    return "-" if v is None or v is pd.NaT or (isinstance(v, float) and np.isnan(v)) else str(v)
cells = {}
for code in pick_codes:
    col = {}
    for k in fut_cols:
        col["fut_date" if k == "trade_date" else k] = fsnap.loc[code, k] if code in fsnap.index else np.nan
    for k in opt_cols:
        col["opt_date" if k == "trade_date" else k] = osnap.loc[code, k] if len(osnap) and code in osnap.index else np.nan
    cells[name(code)] = col
if cells:
    print(pd.DataFrame(cells).map(fmt).to_string())
    print("The futures half and the option half carry their own dates: the futures candle for a day may not be published yet when that day's option chain already is.")
else:
    print("None of the requested symbols has data.")

export = Path(settings.DATA_DIR) / "exports"
export.mkdir(exist_ok=True)
fut.to_csv(export / "fno_futures_features.csv", index=False)
opts.to_csv(export / "fno_options_summary.csv", index=False)
E.latest_snapshot(frame.dropna(subset=["close"])).to_csv(export / "fno_frame_latest.csv", index=False)
print("\nSaved: data/exports/fno_futures_features.csv, fno_options_summary.csv and fno_frame_latest.csv")
print("Nothing in the database was changed.")
