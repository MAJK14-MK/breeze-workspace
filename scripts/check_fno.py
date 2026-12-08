"""Step 11: check the stored F&O data. Read-only. Prints no secrets.

Shows what has been collected and runs sanity checks. The put/call ratio and
the biggest-OI strikes are printed only to confirm the data looks right; they
are not trading signals.

Run:  python scripts/check_fno.py
"""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db

pd.set_option("display.width", 220)
pd.set_option("display.max_columns", 30)
con = db.connect(read_only=True)


def frame(sql):
    cur = con.execute(sql)
    return pd.DataFrame(cur.fetchall(), columns=[c[0] for c in cur.description])


def d(x):
    return pd.to_datetime(x).date() if x is not None and not pd.isna(x) else None


# ---------------------------------------------------------------- futures
fut = frame("SELECT stock_code, expiry_date, trade_date, close, volume, open_interest FROM futures_daily "
            "ORDER BY stock_code, expiry_date, trade_date")
print("=== Futures ===")
if fut.empty:
    print("No futures stored yet. Run: python scripts/collect_fno.py futures")
else:
    for c in ("close", "volume", "open_interest"):
        fut[c] = pd.to_numeric(fut[c], errors="coerce")
    fut["trade_date"] = pd.to_datetime(fut["trade_date"])
    g = fut.groupby(["stock_code", "expiry_date"])
    rep = g.agg(days=("trade_date", "count"), first=("trade_date", "min"), last=("trade_date", "max"),
                last_oi=("open_interest", "last"), zero_oi_days=("open_interest", lambda s: int((s.fillna(0) == 0).sum()))
                ).reset_index()
    newest = fut["trade_date"].max()
    rep["behind"] = (newest - rep["last"]).dt.days > 5
    print(f"Contracts: {len(rep)} | underlyings: {rep['stock_code'].nunique()} | candles: {len(fut):,} | newest candle: {newest.date()}")
    print(rep.head(12).to_string(index=False))
    flag = rep[(rep.zero_oi_days > 0) | rep.behind]
    print(f"\nContracts with zero-OI days or behind the newest date: {len(flag)}")
    if len(flag):
        print(flag.head(10).to_string(index=False))
    # buildup demonstration on the busiest index contract
    pick = fut[fut["stock_code"] == "NIFTY"]
    if not pick.empty:
        near = pick.sort_values("expiry_date")["expiry_date"].iloc[0]
        t = pick[pick["expiry_date"] == near].sort_values("trade_date").tail(6).copy()
        t["price_chg"] = t["close"].diff()
        t["oi_chg"] = t["open_interest"].diff()
        def lab(r):
            if pd.isna(r.price_chg) or pd.isna(r.oi_chg) or r.price_chg == 0 or r.oi_chg == 0:
                return ""
            return ("long buildup" if r.price_chg > 0 and r.oi_chg > 0 else
                    "short buildup" if r.price_chg < 0 and r.oi_chg > 0 else
                    "short covering" if r.price_chg > 0 else "long unwinding")
        t["buildup"] = t.apply(lab, axis=1)
        print(f"\nNIFTY contract {near}, last 6 days (price change vs OI change):")
        print(t[["trade_date", "close", "open_interest", "price_chg", "oi_chg", "buildup"]].to_string(index=False))
        print("Check these against your broker's futures page for the same dates.")

# ---------------------------------------------------------------- chains
ch = frame("SELECT snapshot_date, snapshot_label, stock_code, expiry_date, opt_type, strike_price, ltp, spot_price, "
           "open_interest, oi_change, is_stale FROM option_chain_snapshots")
print("\n=== Option-chain snapshots ===")
if ch.empty:
    print("No chain snapshots stored yet. Run (after 4:00 PM): python scripts/collect_fno.py chains")
else:
    for c in ("strike_price", "ltp", "spot_price", "open_interest", "oi_change"):
        ch[c] = pd.to_numeric(ch[c], errors="coerce")
    ch["is_stale"] = ch["is_stale"].astype(bool)
    ch["chain_key"] = ch["stock_code"].astype(str) + "|" + ch["expiry_date"].astype(str)
    days = ch.groupby(["snapshot_date", "snapshot_label"]).agg(
        underlyings=("stock_code", "nunique"), chains=("chain_key", "nunique"),
        rows=("strike_price", "count")).reset_index()
    print("Snapshots collected so far (one row per day and label):")
    print(days.to_string(index=False))
    latest = ch["snapshot_date"].max()
    cur = ch[ch["snapshot_date"] == latest]
    rows = []
    for (lbl, code, exp), x in cur.groupby(["snapshot_label", "stock_code", "expiry_date"]):
        ce, pe = x[x.opt_type == "CE"], x[x.opt_type == "PE"]
        ce_oi, pe_oi = ce["open_interest"].fillna(0).sum(), pe["open_interest"].fillna(0).sum()
        rows.append({"label": lbl, "code": code, "expiry": exp, "strikes": x["strike_price"].nunique(),
                     "spot": x["spot_price"].median(), "stale_%": round(100 * x["is_stale"].mean(), 1),
                     "pcr_oi": round(pe_oi / ce_oi, 3) if ce_oi else None,
                     "max_call_oi_strike": ce.loc[ce["open_interest"].idxmax(), "strike_price"] if ce["open_interest"].fillna(0).gt(0).any() else None,
                     "max_put_oi_strike": pe.loc[pe["open_interest"].idxmax(), "strike_price"] if pe["open_interest"].fillna(0).gt(0).any() else None})
    print(f"\nLatest snapshot date: {latest}")
    print(pd.DataFrame(rows).head(24).to_string(index=False))
    print("(PCR and OI strikes shown only to confirm the data looks sane. They are not signals.)")
    oi = ch["open_interest"]
    prev = oi - ch["oi_change"]
    print("\nSanity checks on all stored chain rows:")
    print(f"  rows: {len(ch):,} | rows with zero OI: {int((oi.fillna(0) == 0).sum()):,} | "
          f"rows with negative OI: {int((oi < 0).sum())}")
    print(f"  rows where yesterday's OI (oi - oi_change) would be negative: {int((prev < 0).sum())}")
    print(f"  rows with no price (ltp 0 or missing): {int((ch['ltp'].fillna(0) <= 0).sum()):,} | "
          f"stale rows: {int(ch['is_stale'].sum()):,}")

# ---------------------------------------------------------------- runs and budget
print("\n=== Recent collection runs ===")
runs = frame("SELECT job, started_at, status, rows_written, calls_used, message FROM collection_log "
             "ORDER BY started_at DESC")
print(runs.head(8).to_string(index=False) if not runs.empty else "none yet")
calls = frame("SELECT day, calls FROM api_calls_daily ORDER BY day DESC")
print("\nBreeze calls per day (budget 5,000):")
print(calls.head(5).to_string(index=False) if not calls.empty else "none yet")
con.close()
print("\nCheck finished.")
