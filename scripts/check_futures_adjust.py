"""Step 14: check the futures adjustment and the continuous futures series. READ-ONLY.

Makes no Breeze calls, needs no secrets, and changes nothing in the database. Do not run it at the same time as
another script (the database allows one at a time).

It shows, from YOUR data:
  1. which bonuses and splits fall inside your stored futures, what the data shows across each ex-date, and what
     would be applied (price and open interest are decided separately),
  2. whether the adjusted series is continuous across each of those dates (the raw ratio should be about the
     factor, the adjusted ratio about 1),
  3. how far back the near-month series reaches, and the cost-of-carry sanity check (futures against cash),
  4. option-chain snapshots that straddle an ex-date.

To force a decision, add a row to config/futures_overrides.csv: symbol,ex_date,action (apply or skip).

Run:  python scripts/check_futures_adjust.py
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from core import adjust, db, fno_adjust as F, settings

ap = argparse.ArgumentParser()
ap.add_argument("--show", type=int, default=40, help="rows to print per list (default 40)")
ap.add_argument("--overrides", default=str(ROOT / "config" / "futures_overrides.csv"))
args = ap.parse_args()

pd.set_option("display.width", 240)
pd.set_option("display.max_columns", 30)
pd.set_option("display.max_colwidth", 60)

con = db.connect(read_only=True)
try:
    feat, dec = F.load_futures_features(con, overrides_path=args.overrides)
    events = adjust.read_table(con)
except (adjust.AdjustError, F.FnoAdjustError) as e:
    con.close()
    raise SystemExit(f"STOP: {e}")
cur = con.execute("SELECT stock_code, expiry_date, trade_date, open, high, low, close, volume, open_interest FROM futures_daily")
fut = pd.DataFrame(cur.fetchall(), columns=["stock_code", "expiry_date", "trade_date", "open", "high", "low", "close", "volume", "open_interest"])
sym = dict(con.execute("SELECT breeze_code, nse_symbol FROM instruments").fetchall())
try:
    snaps = pd.DataFrame(con.execute("SELECT DISTINCT stock_code, snapshot_date FROM option_chain_snapshots").fetchall(), columns=["stock_code", "snapshot_date"])
except Exception:
    snaps = pd.DataFrame(columns=["stock_code", "snapshot_date"])
br = F.chain_event_breaks(snaps, events)
strike_pairs = []
for r in br[br["kind"] == "factor"].itertuples():
    try:
        got = {}
        for label, day in (("prev", r.prev_snapshot), ("cur", r.snapshot)):
            got[label] = pd.DataFrame(con.execute(
                "SELECT DISTINCT expiry_date, strike_price FROM option_chain_snapshots WHERE stock_code = ? AND CAST(snapshot_date AS VARCHAR) = ?",
                [r.stock_code, f"{day:%Y-%m-%d}"]).fetchall(), columns=["expiry_date", "strike_price"])
        common = sorted(set(got["prev"]["expiry_date"].astype(str)) & set(got["cur"]["expiry_date"].astype(str)))
        if common:
            m = F.map_strikes(got["prev"][got["prev"]["expiry_date"].astype(str) == common[0]]["strike_price"], r.factor,
                              got["cur"][got["cur"]["expiry_date"].astype(str) == common[0]]["strike_price"])
            strike_pairs.append((r.stock_code, f"{r.ex_date:%Y-%m-%d}", common[0], len(m), m.attrs["match_rate"]))
    except Exception:
        pass
con.close()
if fut.empty:
    raise SystemExit("No futures stored yet. Run scripts/collect_fno.py futures first.")
name = lambda c: sym.get(c, c)

f = F._prep_fut(fut)
newest = f["trade_date"].max()
print(f"Futures: {f.groupby(['stock_code', 'expiry_date']).ngroups} contracts | {f['stock_code'].nunique()} underlyings | "
      f"{len(f):,} candles | {f['trade_date'].min():%Y-%m-%d} to {newest:%Y-%m-%d}")
per = f.groupby("expiry_date").agg(contracts=("stock_code", "nunique"), first=("trade_date", "min"), last=("trade_date", "max"))
print("\nBy expiry:")
print(per.to_string())

# ---------------------------------------------------------------- 1. decisions
fac_events = events[events["kind"] == "factor"]
print(f"\nBonus and split events in the corporate_actions table: {len(fac_events)} | "
      f"with an ex-date inside a stored futures contract: {dec.groupby(['stock_code', 'ex_date']).ngroups if len(dec) else 0}")
upcoming = fac_events[pd.to_datetime(fac_events["ex_date"]) > newest]
if len(upcoming):
    print(f"Events with an ex-date AFTER the newest futures candle ({newest:%Y-%m-%d}): {len(upcoming)}. They are not decided yet. "
          "The exchange adjusts the contracts on that day; the next collection after it will show the break.")
    print(upcoming.assign(symbol=upcoming["nse_symbol"])[["symbol", "ex_date", "factor", "purpose"]].sort_values("ex_date").head(args.show).to_string(index=False))

print(f"\n=== Decisions: {len(dec)} (one per contract and event) ===")
if dec.empty:
    print("none: no stored contract spans a bonus or split ex-date, so nothing needs adjusting yet.")
else:
    counts = dec["status"].value_counts().to_dict()
    print("  " + " | ".join(f"{k}: {v}" for k, v in counts.items()))
    show = dec.copy()
    show.insert(0, "symbol", [name(c) for c in show["stock_code"]])
    show["expiry"] = pd.to_datetime(show["expiry_date"]).dt.strftime("%Y-%m-%d")
    show["ex_date"] = pd.to_datetime(show["ex_date"]).dt.strftime("%Y-%m-%d")
    for c in ("factor", "price_observed", "oi_ratio"):
        show[c] = show[c].astype(float).round(2)
    print(show[["symbol", "expiry", "ex_date", "factor", "price_observed", "price_status", "oi_ratio", "oi_evidence",
                "price_action", "oi_action", "status"]].head(args.show).to_string(index=False))
    notes = show[show["note"] != ""]
    if len(notes):
        print("\nNotes:")
        for r in notes.head(args.show).itertuples():
            print(f"  {r.symbol} {r.expiry} {r.ex_date}: {r.note}")
    needs = show[show["status"] == "check"]
    if len(needs):
        print(f"\n{len(needs)} decision(s) say CHECK: the evidence is in between or contradicts itself, so that part is NOT applied. "
              "Send me these rows, or force a decision in config/futures_overrides.csv.")

# ---------------------------------------------------------------- 2. continuity across each applied event
adjusted = F.adjust_futures(fut, dec)
def ratio(frame, code, exp, ex, col):
    g = frame[(frame["stock_code"] == code) & (frame["expiry_date"] == exp)].sort_values("trade_date")
    d = g["trade_date"].to_numpy("datetime64[ns]")
    i = int(np.searchsorted(d, np.datetime64(pd.Timestamp(ex), "ns"), side="left"))
    if i == 0 or i >= len(g):
        return np.nan
    a, b = float(g[col].iloc[i - 1]), float(g[col].iloc[i])
    return a / b if b else np.nan

if len(dec):
    rows = []
    for r in dec.itertuples():
        rows.append((name(r.stock_code), f"{r.expiry_date:%Y-%m-%d}", f"{r.ex_date:%Y-%m-%d}", r.factor,
                     ratio(f, r.stock_code, r.expiry_date, r.ex_date, "close"), ratio(adjusted, r.stock_code, r.expiry_date, r.ex_date, "close"),
                     ratio(f, r.stock_code, r.expiry_date, r.ex_date, "open_interest"), ratio(adjusted, r.stock_code, r.expiry_date, r.ex_date, "open_interest")))
    cont = pd.DataFrame(rows, columns=["symbol", "expiry", "ex_date", "factor", "price_raw", "price_adj", "oi_raw", "oi_adj"])
    cont["flag"] = np.where((cont["price_adj"].between(0.8, 1.25) | cont["price_adj"].isna()) & (cont["oi_adj"].between(0.7, 1.4) | cont["oi_adj"].isna()), "", "LOOK")
    print("\n=== Day-before / ex-date ratio, raw and adjusted (the adjusted columns should be about 1) ===")
    print(cont.round(2).head(args.show).to_string(index=False))
    print(f"\nAdjusted ratios outside the normal range (price 0.80 to 1.25, open interest 0.70 to 1.40): {int((cont['flag'] == 'LOOK').sum())}")

# ---------------------------------------------------------------- 3. the near-month series and the basis
ok = feat[feat["near_ok"]]
print(f"\n=== Near-month series: {len(ok):,} rows for {ok['stock_code'].nunique()} stocks "
      f"({ok['trade_date'].min():%Y-%m-%d} to {ok['trade_date'].max():%Y-%m-%d}) | rows with no near contract yet: {int((~feat['near_ok']).sum()):,} ===")
print("A stored contract counts as the near month only within 40 days of its expiry; earlier days are left blank on purpose.")
print(f"Rolls inside the stored data: {int(ok['roll'].sum())} | expiry days: {int(ok['is_expiry_day'].sum())} | blanked returns (demerger days or holes): "
      f"{int((ok['near_ret'].isna() & ~ok.groupby('stock_code').cumcount().eq(0)).sum())}")
last = ok[ok["trade_date"] == ok["trade_date"].max()]
print(f"\nOn the latest day ({last['trade_date'].max():%Y-%m-%d}): {len(last)} stocks have a near contract; "
      f"{int(last['next_expiry'].notna().sum())} also have a next contract")

clean_last = last[~last["basis_suspect"]]
if clean_last["basis_ann"].notna().any():
    q = clean_last["basis_ann"].quantile([0.05, 0.25, 0.5, 0.75, 0.95])
    print("\nCost-of-carry sanity check on the latest day (annualised basis, futures against adjusted cash; "
          f"{len(last) - len(clean_last)} suspect rows left out):")
    print("   5%: {:.1%} | 25%: {:.1%} | median: {:.1%} | 75%: {:.1%} | 95%: {:.1%}".format(*q.to_numpy()))
    print("   Dividends before expiry push a stock's basis down. Compare a few with your broker's futures page.")
sus = ok[ok["basis_suspect"]]
print(f"\nDays where futures and cash differ by more than {F.BASIS_SUSPECT:.0%}: {len(sus)} across {sus['stock_code'].nunique()} stocks")
if len(sus):
    out = sus.assign(symbol=[name(c) for c in sus["stock_code"]], date=sus["trade_date"].dt.strftime("%Y-%m-%d"))
    print(out[["symbol", "date", "near_close", "cash_close", "basis_pct"]].round(3).sort_values(["symbol", "date"]).head(args.show).to_string(index=False))
    print("A cluster of these around an ex-date means the cash side and the futures side were adjusted differently: send me the rows.")

if len(dec):
    print("\nBasis before and after each applied event (median of the 5 near-month days either side; both should be small and similar):")
    rows = []
    for (code, ex), g in dec[(dec["price_action"] == "apply") | (dec["oi_action"] == "apply")].groupby(["stock_code", "ex_date"]):
        s = ok[ok["stock_code"] == code].sort_values("trade_date")
        before, after = s[s["trade_date"] < ex].tail(5), s[s["trade_date"] >= ex].head(5)
        rows.append((name(code), f"{ex:%Y-%m-%d}", before["basis_pct"].median() if len(before) else np.nan, after["basis_pct"].median() if len(after) else np.nan,
                     "" if len(before) and len(after) else "before the near-month window"))
    print(pd.DataFrame(rows, columns=["symbol", "ex_date", "basis_before", "basis_after", "note"]).round(4).to_string(index=False))

big = ok[ok["near_ret"].abs() >= 0.10].copy()
print(f"\n=== Near-month one-day returns of 10% or more: {len(big)} ===")
if len(big):
    big["symbol"] = [name(c) for c in big["stock_code"]]
    big["date"] = big["trade_date"].dt.strftime("%Y-%m-%d")
    print(big.sort_values("near_ret", key=lambda x: -x.abs())[["symbol", "date", "near_close", "near_ret"]].round(3).head(args.show).to_string(index=False))
    print("Most are real moves. A split or bonus listed here was not adjusted.")

# ---------------------------------------------------------------- 4. option chains across an event
print(f"\n=== Option-chain snapshots that straddle a bonus, split or demerger: {len(br)} (snapshot days stored: {snaps['snapshot_date'].nunique() if len(snaps) else 0}) ===")
if len(br):
    show = br.assign(symbol=[name(c) for c in br["stock_code"]])
    for c in ("factor", "strike_scale", "oi_scale"):
        show[c] = show[c].astype(float).round(3)
    show["prev_snapshot"] = show["prev_snapshot"].dt.strftime("%Y-%m-%d")
    show["snapshot"] = show["snapshot"].dt.strftime("%Y-%m-%d")
    show["ex_date"] = show["ex_date"].dt.strftime("%Y-%m-%d")
    print(show[["symbol", "prev_snapshot", "snapshot", "ex_date", "kind", "factor", "strike_scale", "oi_scale"]].to_string(index=False))
    print("Open interest and strikes on the two days are in different units. Use strike_scale and oi_scale before comparing them.")
    if strike_pairs:
        print("\nDoes yesterday's strike list, divided by the factor, land on today's strikes? (first common expiry)")
        print(pd.DataFrame([(name(c), e, x, n, round(rate, 3)) for c, e, x, n, rate in strike_pairs],
                           columns=["symbol", "ex_date", "expiry", "strikes_before", "match_rate"]).to_string(index=False))
        print("A match rate near 1 supports the rule that strikes are divided by the factor. A low one means the exchange listed different "
              "strikes: send me this table.")
else:
    print("none: no stored snapshot pair spans an ex-date. Chains only started on 2026-12-08, so the first real test comes with the first event after that.")

export = Path(settings.DATA_DIR) / "exports"
export.mkdir(exist_ok=True)
dec.to_csv(export / "futures_decisions.csv", index=False)
feat.to_csv(export / "futures_features.csv", index=False)
br.to_csv(export / "chain_event_breaks.csv", index=False)
print("\nSaved: data/exports/futures_decisions.csv, futures_features.csv and chain_event_breaks.csv")
print("Nothing in the database was changed.")
