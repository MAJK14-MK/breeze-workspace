"""Offline test of the Step 19 F&O Move code: core/fno_move.py (change in open interest, ladder, window, strikes that trade, expiries, wording),
core/fno_files.py (the cache and the files), workspace/move_charts.py, workspace/move_tables.py and the F&O Move page.

No network, no secrets, no Breeze: everything uses synthetic option chains in temporary folders, so your real database, snapshot, F&O files and
cache are never touched. The option prices are generated from KNOWN volatilities with Black's formula and the open interest from a known formula,
so every number the code reports can be compared with a value I calculated independently.

The pages are run headlessly with Streamlit's own test runner. The option maths comes from your real core/fno_options.py."""
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("error", module=r"core\.")
warnings.filterwarnings("error", module=r"workspace\.")
warnings.filterwarnings("error", module=r"__main__")
logging.disable(logging.WARNING)

import duckdb
import numpy as np
import pandas as pd
from core import fno_files as FF
from core import fno_move as M
from core import fno_options as O
from workspace import move_charts as C
from workspace import move_tables as T

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
TS = pd.Timestamp
TMP = Path(tempfile.mkdtemp(prefix="bzw_s19_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p

# ================================================================ 0. the option module this step relies on
check("CONTRACT: the Step 16 option module has the names this step calls (chain_iv, summarise_snapshots, CHAIN_COLUMNS, SUMMARY_COLUMNS, and the settings that go into the cache version)",
      all(hasattr(O, n) for n in ("chain_iv", "summarise_snapshots", "CHAIN_COLUMNS", "SUMMARY_COLUMNS", "RATE", "MIN_PRICE")) and "strike_price" in O.CHAIN_COLUMNS and "is_stale" in O.CHAIN_COLUMNS
      and {"atm_iv", "forward", "expected_move_pct", "n_pairs", "call_wall", "put_wall", "max_pain", "stale_share", "pcr_oi", "dte", "spot"} <= set(O.SUMMARY_COLUMNS))
_probe = pd.DataFrame({"snapshot_date": "2026-12-08", "snapshot_label": "eod", "stock_code": "P", "expiry_date": "2026-12-29", "opt_type": ["CE", "PE"] * 3, "strike_price": [100.0, 100.0, 110.0, 110.0, 90.0, 90.0],
                       "ltp": [5.0, 5.0, 1.0, 11.0, 11.0, 1.0], "spot_price": 100.0, "open_interest": 10.0, "oi_change": 0.0, "total_qty_traded": 5.0, "is_stale": False})
_tab = O.chain_iv(_probe, 21)
check("CONTRACT: chain_iv returns (table with strike, opt_type, price, iv, delta, used; forward; pair count; spot)", len(_tab) == 4 and {"strike", "opt_type", "price", "iv", "delta", "used"} <= set(_tab[0].columns) and math.isfinite(_tab[1]))
check("CONTRACT: summarise_snapshots returns one row per chain with the documented columns", list(O.summarise_snapshots(_probe).columns) == list(O.SUMMARY_COLUMNS) and len(O.summarise_snapshots(_probe)) == 1)

# ================================================================ synthetic chains (known volatility, known open interest)
RF = O.RATE
DAYS = ["2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
INSTR = {"NIFTY": (25900.0, 50.0), "RELIND": (1340.0, 10.0), "BONUS": (800.0, 10.0), "WIDE": (500.0, 5.0)}
EXPIRIES = {"NIFTY": ["2026-12-10", "2026-12-15", "2026-12-22"], "RELIND": ["2026-12-29", "2027-01-25"], "BONUS": ["2026-12-29"], "WIDE": ["2026-12-29"]}
SMILE_BASE = {"NIFTY": 0.135, "RELIND": 0.24, "BONUS": 0.30, "WIDE": 0.28}
def spot_on(code, di): return INSTR[code][0] * (1 + 0.004 * di * (3 if code == "WIDE" else 1))
def smile(code): return lambda m: SMILE_BASE[code] + 0.4 * (m - 1.0) ** 2
def oi_of(code, expiry, di, typ, k, F):
    peak = 1.05 if typ == "CE" else 0.95
    base = 4000 * math.exp(-(((k / F) - peak) / 0.03) ** 2) + 40
    return float(round(base * (1 + 0.02 * di) + (7 * di + 3) * (1 + int(k) % 4) * (1 if typ == "CE" else 2)))
def vol_of(code, typ, k, F): return float(round(500 * math.exp(-(((k / F) - 1.0) / 0.03) ** 2)))
def stale_of(code, typ, k, F): return abs(k / F - 1) > 0.12
def forward_of(code, day, expiry):
    di = DAYS.index(day)
    t = max((TS(expiry) - TS(day)).days, O.MIN_DAYS) / 365.0
    return spot_on(code, di) * math.exp(RF * t)
def make_chain(code, day, expiry, n_each=30, oi_fn=oi_of, stale_fn=stale_of):
    di = DAYS.index(day)
    step = INSTR[code][1]
    sp = spot_on(code, di)
    t = max((TS(expiry) - TS(day)).days, O.MIN_DAYS) / 365.0
    F = sp * math.exp(RF * t)
    ks = np.array([k for k in round(F / step) * step + step * np.arange(-n_each, n_each + 1) if k > 0])
    sg = np.array([smile(code)(k / F) for k in ks])
    rows = []
    for typ in ("CE", "PE"):
        px = O.black_price(F, ks, t, sg, typ == "CE", RF)
        for k, p in zip(ks, px):
            rows.append(dict(snapshot_date=day, snapshot_label="eod", stock_code=code, expiry_date=expiry, opt_type=typ, strike_price=float(k), ltp=float(round(p, 2)), spot_price=float(sp),
                             open_interest=oi_fn(code, expiry, di, typ, float(k), F), oi_change=0.0, total_qty_traded=vol_of(code, typ, float(k), F), is_stale=bool(stale_fn(code, typ, float(k), F))))
    return pd.DataFrame(rows)
DDL = ["CREATE TABLE option_chain_snapshots (snapshot_date TEXT, snapshot_label TEXT, stock_code TEXT, expiry_date TEXT, opt_type TEXT, strike_price REAL, ltp REAL, spot_price REAL, open_interest REAL, oi_change REAL, total_qty_traded REAL, is_stale INTEGER)",
       "CREATE TABLE corporate_actions (nse_symbol TEXT, ex_date TEXT, kind TEXT, breeze_code TEXT, factor REAL, status TEXT, updated_at TEXT)"]
def build_db(path, days=DAYS, codes=tuple(INSTR), events=(), skip_events_table=False, extra_rows=None, stale_fns=None, oi_scale=None):
    path = Path(path)
    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    for d in DDL[:1] if skip_events_table else DDL:
        con.execute(d)
    cols = O.CHAIN_COLUMNS
    for day in days:
        for code in codes:
            for exp in EXPIRIES[code]:
                if TS(exp) < TS(day):
                    continue
                kw = {}
                if stale_fns and code in stale_fns: kw["stale_fn"] = stale_fns[code]
                if oi_scale and code in oi_scale: kw["oi_fn"] = (lambda *a, _k=oi_scale[code]: oi_of(*a) * _k)
                df = make_chain(code, day, exp, **kw) if day in DAYS else make_chain(code, "2026-12-04", exp, **kw).assign(snapshot_date=day)
                con.executemany("INSERT INTO option_chain_snapshots VALUES (" + ",".join("?" for _ in cols) + ")", [tuple(int(v) if c == "is_stale" else v for c, v in zip(cols, r)) for r in df[cols].itertuples(index=False)])
    for e in events:
        con.execute("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?)", list(e))
    con.close()
    return path
def fut_frame(codes=("NIFTY",), n=4, near_ok=None):
    rows = []
    for c in codes:
        for i, d in enumerate(pd.bdate_range("2026-12-04", periods=n)):
            rows.append(dict(stock_code=c, trade_date=d, near_ok=True if near_ok is None else near_ok[i], close=25900.0 + 50 * i, price_chg_pct=0.004, buildup=["long_buildup", "none", "short_covering", "long_unwinding"][i % 4], streak=1.0, oi=1e6 + 1e4 * i,
                             oi_chg_pct=0.01, basis_ann=0.06, rollover_pct=0.3, dte=20.0 - i, roll=False, near_expiry=TS("2026-12-29"), extra_col="ignored"))
    return pd.DataFrame(rows)

# ================================================================ 1. the change in open interest, by hand
def srow(code, exp, typ, k, day, oi, **kw):
    return dict(stock_code=code, expiry_date=exp, opt_type=typ, strike_price=float(k), snapshot_date=day, open_interest=oi, **kw)
D1, D2, D3 = "2026-12-04", "2026-12-07", "2026-12-08"
A = pd.DataFrame([srow("S", "2026-12-29", "CE", 100, D1, 10), srow("S", "2026-12-29", "CE", 110, D1, 20), srow("S", "2026-12-29", "CE", 120, D1, 30),
                  srow("S", "2026-12-29", "CE", 100, D2, 15), srow("S", "2026-12-29", "CE", 110, D2, 20), srow("S", "2026-12-29", "CE", 120, D2, 25), srow("S", "2026-12-29", "CE", 130, D2, 5),
                  srow("S", "2026-12-29", "CE", 100, D3, 15), srow("S", "2026-12-29", "CE", 110, D3, 30), srow("S", "2026-12-29", "CE", 130, D3, 9)])
R = M.add_oi_change(A)
def pick(df, k, day): return df[(df.strike_price == k) & (df.snapshot_date == TS(day))].iloc[0]
def on(df, day, **kw):
    m = df.snapshot_date == TS(day)
    for k, v in kw.items():
        m &= df[k] == v
    out = df[m]
    assert len(out) > 0, f'no rows on {day} {kw}: a check over nothing would pass for the wrong reason'
    return out
check("OI change by hand: the first day has no previous snapshot (every strike 'no_prev', blank change)", (R[R.snapshot_date == TS(D1)].d_status == "no_prev").all() and R[R.snapshot_date == TS(D1)].d_oi.isna().all())
check("OI change by hand: day 2 against day 1 - strike 100 +5, strike 110 unchanged (0, not blank), strike 120 -5, all 'ok' with the previous value kept",
      [pick(R, k, D2).d_oi for k in (100, 110, 120)] == [5.0, 0.0, -5.0] and all(pick(R, k, D2).d_status == "ok" for k in (100, 110, 120)) and [pick(R, k, D2).oi_prev for k in (100, 110, 120)] == [10.0, 20.0, 30.0])
check("OI change by hand: a strike that was not in the previous snapshot (130 on day 2) is 'not_in_prev' with a BLANK change - never zero, never its whole open interest", pick(R, 130, D2).d_status == "not_in_prev" and math.isnan(pick(R, 130, D2).d_oi) and math.isnan(pick(R, 130, D2).oi_prev))
check("OI change by hand: day 3 against day 2 - 100: 0, 110: +10, 130: +4 (9 against 5); 120 has no day-3 row at all (no row, no change)", [pick(R, k, D3).d_oi for k in (100, 110, 130)] == [0.0, 10.0, 4.0] and len(R[(R.strike_price == 120) & (R.snapshot_date == TS(D3))]) == 0)
check("OI change by hand: the previous date used is the stock's previous snapshot day (day 1 for day 2, day 2 for day 3)", pick(R, 100, D2).prev_date == TS(D1) and pick(R, 100, D3).prev_date == TS(D2) and pd.isna(pick(R, 100, D1).prev_date))
check("OI change: the input is not changed, the row order is kept, and the new columns are exactly prev_date, oi_prev, d_oi, d_status", "d_oi" not in A and list(R.strike_price) == list(A.strike_price) and [c for c in R.columns if c not in A.columns] == ["prev_date", "oi_prev", "d_oi", "d_status"])
GAP = pd.DataFrame([srow("G", "2026-12-29", "CE", 100, d, 10 + i) for i, d in enumerate(("2026-12-01", "2026-12-06", "2026-12-12", "2026-12-18"))])
RG = M.add_oi_change(GAP)
check("OI change: a previous snapshot exactly 5 days back still counts, 6 days back is a 'gap' (a missed collection), and a gap blanks the change", list(RG.d_status) == ["no_prev", "ok", "gap", "gap"] and RG.d_oi.isna().tolist() == [True, False, True, True])
EV = pd.DataFrame({"breeze_code": ["S", "S", "S", "OTHER", "S"], "ex_date": ["2026-12-08", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-08"], "kind": ["factor", "dividend", "buyback", "factor", "demerger"], "factor": [2.0, np.nan, np.nan, 2.0, np.nan]})
RE = M.add_oi_change(A, EV)
check("OI change with a bonus on 8 Dec: the 7 to 8 Dec comparison is 'event' and blank for every strike (3 rows), while the 4 to 7 Dec comparison is untouched", len(on(RE, D3)) == 3 and (on(RE, D3).d_status == "event").all() and on(RE, D3).d_oi.isna().all()
      and pick(RE, 100, D2).d_status == "ok" and pick(RE, 100, D2).d_oi == 5.0)
check("OI change: an event whose ex-date IS the previous snapshot's day does not block (that day is already in the new units); dividends and buybacks never block; another stock's event does not",
      (on(M.add_oi_change(A, pd.DataFrame({"breeze_code": ["S"], "ex_date": ["2026-12-07"], "kind": ["factor"], "factor": [2.0]})), D3).d_status != "event").all()
      and (on(M.add_oi_change(A, EV.iloc[[1, 2, 3]]), D3).d_status != "event").all() and (on(M.add_oi_change(A, EV.iloc[[1, 2, 3]]), D3).d_status == "ok").sum() == 3)
check("OI change: demergers and capital reductions block too", all((on(M.add_oi_change(A, pd.DataFrame({"breeze_code": ["S"], "ex_date": ["2026-12-08"], "kind": [k], "factor": [np.nan]})), D3).d_status == "event").all() for k in ("demerger", "capital_reduction")))
Asat = A.copy(); Asat["snapshot_date"] = Asat["snapshot_date"].replace({D1: "2026-12-04", D2: "2026-12-07", D3: "2026-12-08"})
check("OI change: a bonus ex-date on a Saturday (5 Dec) between a Friday (4 Dec) and a Monday (7 Dec) snapshot blocks that pair and only that pair", (on(M.add_oi_change(Asat, pd.DataFrame({"breeze_code": ["S"], "ex_date": ["2026-12-05"], "kind": ["factor"], "factor": [2.0]})), D2).d_status == "event").all()
      and (on(M.add_oi_change(Asat, pd.DataFrame({"breeze_code": ["S"], "ex_date": ["2026-12-05"], "kind": ["factor"], "factor": [2.0]})), D3).d_status != "event").all())
B = pd.concat([A, pd.DataFrame([srow("S", "2026-12-29", "PE", 100, D1, 7), srow("S", "2026-12-29", "PE", 100, D2, 9), srow("S", "2027-01-26", "CE", 100, D2, 50), srow("S", "2027-01-26", "CE", 100, D3, 55)])], ignore_index=True)
RB = M.add_oi_change(B)
check("OI change: calls and puts are kept apart (the 100 put goes 7 to 9 = +2, not mixed with the 100 call)", pick(RB[RB.opt_type == "PE"], 100, D2).d_oi == 2.0 and pick(RB[RB.opt_type == "CE"], 100, D2).d_oi == 5.0)
check("OI change: an expiry that appears for the first time (January, day 2) has no earlier row of its own: 'not_in_prev'; the next day it compares with itself (+5)", RB[(RB.expiry_date == "2027-01-26") & (RB.snapshot_date == TS(D2))].d_status.iloc[0] == "not_in_prev" and RB[(RB.expiry_date == "2027-01-26") & (RB.snapshot_date == TS(D3))].d_oi.iloc[0] == 5.0)
C2 = pd.concat([A, pd.DataFrame([srow("T", "2026-12-29", "CE", 100, D1, 10), srow("T", "2026-12-29", "CE", 100, D3, 14)])], ignore_index=True)
check("OI change: each stock has its own previous day - a stock that has no snapshot on day 2 compares day 3 with day 1 (4 days back, within the limit): +4", on(M.add_oi_change(C2), D3, stock_code="T").d_oi.iloc[0] == 4.0 and on(M.add_oi_change(C2), D3, stock_code="T").prev_date.iloc[0] == TS(D1))
NOOI = A.copy(); NOOI.loc[(NOOI.strike_price == 110) & (NOOI.snapshot_date == D3), "open_interest"] = np.nan
NOPREV = A.copy(); NOPREV.loc[(NOPREV.strike_price == 110) & (NOPREV.snapshot_date == D2), "open_interest"] = np.nan
check("OI change: a missing open interest today is 'no_oi'; a missing one yesterday makes the strike 'not_in_prev'; neither gives a number", pick(M.add_oi_change(NOOI), 110, D3).d_status == "no_oi" and math.isnan(pick(M.add_oi_change(NOOI), 110, D3).d_oi)
      and pick(M.add_oi_change(NOPREV), 110, D3).d_status == "not_in_prev" and math.isnan(pick(M.add_oi_change(NOPREV), 110, D3).d_oi))
DUP = pd.concat([A, A.iloc[[3]].assign(open_interest=99)], ignore_index=True)
check("OI change: a strike listed twice on the previous day uses the last value; text dates, date objects and timestamps all work and give the same result", pick(M.add_oi_change(DUP), 100, D3).oi_prev == 99.0
      and M.add_oi_change(A.assign(snapshot_date=pd.to_datetime(A.snapshot_date).dt.date, expiry_date=pd.to_datetime(A.expiry_date).dt.date)).d_oi.fillna(-1).tolist() == R.d_oi.fillna(-1).tolist()
      and M.add_oi_change(A.assign(snapshot_date=pd.to_datetime(A.snapshot_date))).d_oi.fillna(-1).tolist() == R.d_oi.fillna(-1).tolist())
MIX = A.copy(); MIX.loc[MIX.snapshot_date != D1, "opt_type"] = "ce"
check("OI change: an option type written in capitals on one day and in lower case on the next is still the same contract (the changes equal the all-capitals result)", M.add_oi_change(MIX).d_oi.fillna(-1).tolist() == R.d_oi.fillna(-1).tolist() and (M.add_oi_change(MIX).d_status == R.d_status).all())
check("OI change: lower-case option types are read as calls and puts; an empty table gives an empty table with the new columns; running it twice gives the same", M.add_oi_change(A.assign(opt_type="ce")).d_oi.fillna(-1).tolist() == R.d_oi.fillna(-1).tolist()
      and list(M.add_oi_change(A.iloc[:0]).columns)[-4:] == ["prev_date", "oi_prev", "d_oi", "d_status"] and M.add_oi_change(R).d_oi.fillna(-1).tolist() == R.d_oi.fillna(-1).tolist())

# ---- against an independent plain-loop implementation on random data
def ref_doi(rows, events, gap=5):
    by_stock_days = {}
    for r in rows:
        by_stock_days.setdefault(r["stock_code"], set()).add(TS(r["snapshot_date"]))
    lookup = {(r["stock_code"], TS(r["expiry_date"]), r["opt_type"], r["strike_price"], TS(r["snapshot_date"])): r["open_interest"] for r in rows}
    out = []
    for r in rows:
        days = sorted(by_stock_days[r["stock_code"]]); d = TS(r["snapshot_date"]); i = days.index(d)
        if i == 0: out.append(("no_prev", None)); continue
        pd_ = days[i - 1]
        if (d - pd_).days > gap: out.append(("gap", None)); continue
        if any(e["breeze_code"] == r["stock_code"] and e["kind"] in ("factor", "demerger", "capital_reduction") and pd_ < TS(e["ex_date"]) <= d for e in events): out.append(("event", None)); continue
        cur = r["open_interest"]
        if cur != cur: out.append(("no_oi", None)); continue
        prev = lookup.get((r["stock_code"], TS(r["expiry_date"]), r["opt_type"], r["strike_price"], pd_))
        if prev is None or prev != prev: out.append(("not_in_prev", None)); continue
        out.append(("ok", cur - prev))
    return out
rng = np.random.default_rng(19)
rows = []
for code in ("A", "B", "C", "D"):
    days = sorted(rng.choice(pd.bdate_range("2026-11-16", "2026-12-18").strftime("%Y-%m-%d"), size=int(rng.integers(3, 9)), replace=False))
    for day in days:
        for exp in ("2026-12-29", "2027-01-26"):
            for typ in ("CE", "PE"):
                for k in rng.choice(np.arange(80, 140, 5.0), size=int(rng.integers(5, 12)), replace=False):
                    rows.append(dict(stock_code=code, expiry_date=exp, opt_type=typ, strike_price=float(k), snapshot_date=day, open_interest=float(rng.integers(0, 5000)) if rng.random() > 0.05 else NAN))
EVR = [dict(breeze_code="B", ex_date="2026-12-02", kind="factor"), dict(breeze_code="C", ex_date="2026-12-10", kind="demerger"), dict(breeze_code="A", ex_date="2026-12-04", kind="dividend"), dict(breeze_code="D", ex_date="2026-11-30", kind="capital_reduction")]
rd = M.add_oi_change(pd.DataFrame(rows), pd.DataFrame(EVR))
exp = ref_doi(rows, EVR)
got = list(zip(rd.d_status, rd.d_oi))
bad = sum(1 for (s1, v1), (s2, v2) in zip(got, exp) if s1 != s2 or (v2 is None) != (isinstance(v1, float) and math.isnan(v1)) or (v2 is not None and abs(v1 - v2) > 1e-9))
check(f"REFERENCE: on {len(rows):,} random rows (several stocks, expiries and days, missing values, gaps, events) the status and the change equal an independent plain-loop implementation exactly",
      bad == 0 and len(got) == len(exp) and {"ok", "no_prev", "gap", "event", "not_in_prev", "no_oi"} <= {s for s, _ in got})

# ================================================================ 2. the ladder and its helpers
def lrow(typ, k, oi, d=NAN, ltp=1.0, iv=NAN, delta=NAN, vol=0.0, stale=False, status="ok"):
    return dict(opt_type=typ, strike_price=float(k), open_interest=oi, d_oi=d, ltp=ltp, iv=iv, delta=delta, volume=vol, is_stale=stale, d_status=status)
LR = pd.DataFrame([lrow("CE", 100, 50, 5, 3.0, 0.2, 0.5, 40), lrow("PE", 100, 70, -10, 2.0, 0.21, -0.5, 30), lrow("CE", 110, 80, 20, 1.0, 0.22, 0.3, 90), lrow("PE", 90, 60, 0, 1.2, 0.23, -0.3, 10, True),
                   lrow("CE", 120, 30, NAN, 0.5, NAN, NAN, 0, True, "not_in_prev")])
L = M.ladder(LR)
check("ladder: one row per strike, sorted, with the documented columns; a side with no row for a strike is blank, 'no_row' and counted as stale", list(L.columns) == M.LADDER_COLUMNS and L.strike.tolist() == [90.0, 100.0, 110.0, 120.0]
      and L.set_index("strike").loc[90.0, "call_status"] == "no_row" and math.isnan(L.set_index("strike").loc[90.0, "call_oi"]) and bool(L.set_index("strike").loc[90.0, "call_stale"]))
li = L.set_index("strike")
check("ladder: the values land on the right side and strike (100: call 50 / +5, put 70 / -10; 110: call 80 / +20; 90: put 60 stale; 120: call 30 'not_in_prev' with no change)",
      li.loc[100.0, "call_oi"] == 50 and li.loc[100.0, "call_d_oi"] == 5 and li.loc[100.0, "put_oi"] == 70 and li.loc[100.0, "put_d_oi"] == -10 and li.loc[110.0, "call_d_oi"] == 20 and bool(li.loc[90.0, "put_stale"])
      and not bool(li.loc[100.0, "call_stale"]) and li.loc[120.0, "call_status"] == "not_in_prev" and math.isnan(li.loc[120.0, "call_d_oi"]) and li.loc[100.0, "call_iv"] == 0.2 and li.loc[100.0, "put_delta"] == -0.5)
check("ladder: a strike listed twice keeps the last row; an empty input gives an empty table with every column; rows without the optional columns still work",
      M.ladder(pd.concat([LR, LR.iloc[[0]].assign(open_interest=99)], ignore_index=True)).set_index("strike").loc[100.0, "call_oi"] == 99 and list(M.ladder(LR.iloc[:0]).columns) == M.LADDER_COLUMNS and len(M.ladder(None)) == 0
      and len(M.ladder(LR[["opt_type", "strike_price", "open_interest"]])) == 4 and M.ladder(LR[["opt_type", "strike_price", "open_interest"]]).call_status.eq("no_oi").sum() == 3)
STR = np.arange(100.0, 201.0, 1.0)
check("window: forward 150.4, expected move 2% -> a band of 3% holds only 5 strikes below and 4 above, so the minimum of 8 on each side applies: strikes 143 to 158", M.choose_window(STR, 150.4, 0.02) == (143.0, 158.0))
check("window: a large expected move (20%) is capped at 30 strikes on each side: 121 to 180", M.choose_window(STR, 150.4, 0.20) == (121.0, 180.0))
check("window: without an expected move the band is 8% (about 12 strikes each side here: 139 to 162)", M.choose_window(STR, 150.4, NAN) == (139.0, 162.0) and M.choose_window(STR, 150.4, 0.0) == (139.0, 162.0))
check("window: a forward sitting exactly on a strike puts that strike on the lower side; a forward beyond the strikes or an empty list gives all of them or nothing",
      M.choose_window(STR, 150.0, 0.02)[0] == 143.0 and M.choose_window(STR, 150.0, 0.02)[1] == 158.0 and M.choose_window(np.arange(100.0, 106.0), 300.0, 0.02) == (100.0, 105.0) and math.isnan(M.choose_window([], 150.0, 0.02)[0]) and math.isnan(M.choose_window(STR, NAN, 0.02)[0]))
big = pd.DataFrame({"strike": STR})
for c in M.LADDER_COLUMNS[1:]:
    big[c] = 0.0 if not c.endswith(("stale", "status")) else (False if c.endswith("stale") else "ok")
check("window: in_window keeps exactly the strikes between the bounds, in order, and returns everything when the bounds are unknown", len(M.in_window(big, 150.4, 0.02)) == 16 and M.in_window(big, 150.4, 0.02).strike.iloc[0] == 143.0 and len(M.in_window(big, NAN, 0.02)) == 101 and len(M.in_window(big.iloc[:0], 150.0, 0.02)) == 0)
T1 = M.oi_totals(L)
check("totals: call open interest 160, put 130, put/call 0.8125; the change is summed over comparable strikes only (calls +5 +20 = +25, puts -10 + 0 = -10)", T1["call_oi"] == 160 and T1["put_oi"] == 130 and abs(T1["pcr"] - 130 / 160) < 1e-12 and T1["d_call"] == 25 and T1["d_put"] == -10)
check("totals: the percent change is against the previous total of the SAME strikes (calls 25 / (130 - 25 = 105)... here 5 + 20 on 45 + 60 = 105 before), and coverage is the share of today's open interest at comparable strikes",
      abs(T1["d_call_pct"] - 25 / (50 - 5 + 80 - 20)) < 1e-12 and abs(T1["d_put_pct"] - (-10) / (70 + 10 + 60 - 0)) < 1e-12 and abs(T1["coverage"] - (50 + 80 + 70 + 60) / 290) < 1e-12)
INCONS = M.ladder(pd.DataFrame([lrow("CE", 100, 50, 5), lrow("CE", 110, 80, 7, status="event"), lrow("CE", 120, 30, 9, status="not_in_prev"), lrow("PE", 100, 70, -2), lrow("PE", 90, 60, 4, status="gap")]))
check("totals: only strikes whose status is 'ok' count towards the change, even if a number is present on another strike (call +5 counts, +7 'event' and +9 'not_in_prev' do not; put -2 counts, +4 'gap' does not)",
      M.oi_totals(INCONS)["d_call"] == 5 and M.oi_totals(INCONS)["d_put"] == -2 and abs(M.oi_totals(INCONS)["coverage"] - (50 + 70) / 290) < 1e-12)
check("totals: with nothing comparable the changes and coverage are blank, not zero; an empty ladder gives blanks all round", math.isnan(M.oi_totals(M.ladder(LR.assign(d_status="no_prev")))["d_call"]) and M.oi_totals(M.ladder(LR.assign(d_status="no_prev")))["coverage"] == 0.0 and math.isnan(M.oi_totals(L.iloc[:0])["pcr"]))
TC = M.top_changes(M.ladder(pd.DataFrame([lrow("CE", k, 100 + 10 * i, d) for i, (k, d) in enumerate(zip(range(100, 160, 10), (5, 40, -30, 12, -2, 0))) ] + [lrow("PE", 100, 80, -50), lrow("PE", 110, 90, 7)])), n=2)
check("top changes: the 2 largest additions and the 2 largest reductions per side, among comparable strikes, biggest first; a zero change is not listed",
      TC[(TC.side == "Call") & (TC.kind == "added")].strike.tolist() == [110.0, 130.0] and TC[(TC.side == "Call") & (TC.kind == "removed")].strike.tolist() == [120.0, 140.0] and TC[(TC.side == "Put") & (TC.kind == "removed")].strike.tolist() == [100.0]
      and TC[(TC.side == "Put") & (TC.kind == "added")].strike.tolist() == [110.0] and 150.0 not in TC.strike.tolist())
check("top changes: the percent is the change over the previous open interest (strike 110: +40 on 110 - 40 = 70 before... 40 / 70), blank when the previous value was zero", abs(TC[(TC.side == "Call") & (TC.strike == 110.0)].pct.iloc[0] - 40 / (110 - 40)) < 1e-12
      and math.isnan(M.top_changes(M.ladder(pd.DataFrame([lrow("CE", 100, 30, 30)]))).pct.iloc[0]) and M.top_changes(M.ladder(pd.DataFrame([lrow("CE", 100, 30, 5, status="not_in_prev")]))).empty)
SS = M.status_summary(L)
check("status summary: counts of each reason over both sides (no 'no_row'): 4 comparable and 1 not in the previous snapshot, 5 in all, and no dominant reason because some strikes compare", SS["counts"] == {"ok": 4, "not_in_prev": 1} and SS["comparable"] == 4 and SS["total"] == 5 and SS["reason"] is None)
check("status summary: when nothing compares the most common reason is named", M.status_summary(M.ladder(LR.assign(d_status="event")))["reason"] == "event" and M.status_summary(M.ladder(LR.assign(d_status="no_prev")))["comparable"] == 0 and M.status_summary(L.iloc[:0])["total"] == 0)
TL = M.ladder(pd.DataFrame([lrow("CE", 100, 50, 5, 12.0, 0.2, 0.5, 400), lrow("CE", 105, 40, 4, 6.0, 0.21, 0.35, 900), lrow("CE", 110, 30, 3, 2.0, 0.22, 0.2, 100), lrow("CE", 120, 20, 2, 0.5, 0.25, 0.05, 700),
                            lrow("CE", 98, 90, 1, 15.0, 0.19, 0.6, 5000), lrow("CE", 106, 25, 1, 5.0, 0.2, 0.3, 300, True), lrow("CE", 108, 25, 1, 0.1, 0.2, 0.1, 800), lrow("CE", 112, 25, 1, 1.5, 0.2, 0.1, 0),
                            lrow("PE", 100, 60, -6, 12.0, 0.2, -0.5, 100), lrow("PE", 95, 50, 5, 6.0, 0.21, -0.35, 200), lrow("PE", 90, 40, 3, 2.0, 0.22, -0.2, 50), lrow("PE", 102, 70, 1, 14.0, 0.2, -0.6, 3000)]))
TL = M.ladder(pd.concat([LR.iloc[:0], pd.DataFrame([lrow("CE", 100, 50, 5, 12.0, 0.2, 0.5, 400), lrow("CE", 105, 40, 4, 6.0, 0.21, 0.35, 900), lrow("CE", 110, 30, 3, 2.0, 0.22, 0.2, 100), lrow("CE", 120, 20, 2, 0.5, 0.25, 0.05, 700),
                            lrow("CE", 98, 90, 1, 15.0, 0.19, 0.6, 5000), lrow("CE", 106, 25, 1, 5.0, 0.2, 0.3, 300, True), lrow("CE", 108, 25, 1, 0.1, 0.2, 0.1, 800), lrow("CE", 112, 25, 1, 1.5, 0.2, 0.1, 0), lrow("CE", 103, 25, 1, 3.0, 0.2, 0.3, 0),
                            lrow("PE", 100, 60, -6, 12.0, 0.2, -0.5, 100), lrow("PE", 95, 50, 5, 6.0, 0.21, -0.35, 200), lrow("PE", 90, 40, 3, 2.0, 0.22, -0.2, 50), lrow("PE", 102, 70, 1, 14.0, 0.2, -0.6, 3000)])], ignore_index=True))
TS5 = M.trading_strikes(TL, forward=100.0, spot=100.0, em_pct=0.1, n=2)
check("strikes that trade: calls - 98 (in the money), 106 (stale), 108 (price 0.10 under the floor), 103 (inside the band and priced, but NO volume), 112 (no volume) and 120 (outside the 10% band) are excluded; puts - 102 (in the money) is excluded; the put at 95 (200) ranks above 100 (100)",
      TS5[TS5.Type == "Call"].Strike.tolist() == [105.0, 100.0] and TS5[TS5.Type == "Put"].Strike.tolist() == [95.0, 100.0] and set(M.trading_strikes(TL, 100.0, 100.0, 0.1, n=9).Strike) == {100.0, 105.0, 110.0, 95.0, 90.0})
check("strikes that trade: the columns are exact (IV in percent, change blank when not comparable, distance from spot in percent), the band is at least 2% when the expected move is tiny or unknown, and an empty ladder gives an empty table",
      list(TS5.columns) == ["Type", "Strike", "LTP", "IV %", "Delta", "OI", "Change in OI", "Volume", "From spot %"] and abs(TS5[(TS5.Type == "Call") & (TS5.Strike == 105.0)]["IV %"].iloc[0] - 21.0) < 1e-9
      and abs(TS5[(TS5.Type == "Call") & (TS5.Strike == 105.0)]["From spot %"].iloc[0] - 5.0) < 1e-9 and M.trading_strikes(TL, 100.0, 100.0, NAN, n=9).Strike.tolist().count(100.0) == 2 and 105.0 not in M.trading_strikes(TL, 100.0, 100.0, NAN, n=9).Strike.tolist()
      and 105.0 not in M.trading_strikes(TL, 100.0, 100.0, 0.0, n=9).Strike.tolist() and 105.0 in M.trading_strikes(TL, 100.0, 100.0, 0.05, n=9).Strike.tolist() and M.trading_strikes(TL.iloc[:0], 100.0, 100.0, 0.1).empty)
TL2 = M.ladder(pd.DataFrame([lrow("CE", 100, 5, 1, 4.0, 0.2, 0.5, 10), lrow("CE", 101.5, 5, 1, 3.0, 0.2, 0.4, 10), lrow("CE", 103, 5, 1, 2.0, 0.2, 0.3, 10), lrow("PE", 100, 5, 1, 4.0, 0.2, -0.5, 10), lrow("PE", 98.5, 5, 1, 3.0, 0.2, -0.4, 10), lrow("PE", 97, 5, 1, 2.0, 0.2, -0.3, 10)]))
check("strikes that trade: the band is at least 2% when the expected move is unknown or tiny - calls at 100 and 101.5 and puts at 100 and 98.5 qualify, the 103 call and the 97 put (3% away) do not - and a wider expected move widens it (5%: all six)",
      sorted(M.trading_strikes(TL2, 100.0, 100.0, NAN, n=9).Strike.tolist()) == [98.5, 100.0, 100.0, 101.5] and sorted(M.trading_strikes(TL2, 100.0, 100.0, 0.005, n=9).Strike.tolist()) == [98.5, 100.0, 100.0, 101.5] and len(M.trading_strikes(TL2, 100.0, 100.0, 0.05, n=9)) == 6)
check("strikes that trade: a strike whose change could not be compared shows a blank change, not zero", math.isnan(M.trading_strikes(M.ladder(pd.DataFrame([lrow("CE", 105, 40, NAN, 6.0, 0.2, 0.3, 900, status="not_in_prev")])), 100.0, 100.0, 0.1)["Change in OI"].iloc[0]))
check("volatility quality: none without a volatility, stale above 90% untraded, good from 5 call/put pairs, thin at 3 or 4, approx below (boundaries inclusive)", [M.iv_quality(p, a, s) for p, a, s in ((12, NAN, 0.1), (12, 0.2, 0.91), (5, 0.2, 0.9), (4, 0.2, 0.1), (3, 0.2, 0.1), (2, 0.2, 0.1), (NAN, 0.2, 0.1), (12, 0.2, NAN))] == ["none", "stale", "good", "thin", "thin", "approx", "approx", "good"])
HS = pd.DataFrame({"stock_code": ["X"] * 5 + ["Y"], "snapshot_date": ["2026-12-08"] * 3 + ["2026-12-09"] * 2 + ["2026-12-09"], "expiry_date": ["2026-12-10", "2026-12-15", "2026-12-22", "2026-12-15", "2026-12-22", "2026-12-15"],
                   "dte": [2.0, 7.0, 14.0, 6.0, 13.0, 6.0], "spot": 100.0, "forward": [100.1, 100.3, 100.5, 100.2, 100.4, 50.0], "atm_iv": [0.3, 0.2, 0.21, 0.19, 0.2, 0.5], "expected_move_pct": [0.02, 0.04, 0.05, 0.035, 0.05, 0.1],
                   "n_pairs": [12, 12, 4, 12, 1, 12], "stale_share": 0.4, "pcr_oi": [1.0, 0.9, 0.8, 0.95, 0.85, 1.1], "call_wall": 105.0, "put_wall": 95.0, "max_pain": 100.0, "note": ["", "", None, "", "", ""]})
TT = M.term_structure(HS[(HS.stock_code == "X") & (HS.snapshot_date == "2026-12-08")])
check("expiries side by side: soonest first, the range is the forward times (1 minus and plus the expected move), the quality follows the pair count, missing notes become empty text", TT.expiry.is_monotonic_increasing and abs(TT.low.iloc[1] - 100.3 * 0.96) < 1e-9 and abs(TT.high.iloc[1] - 100.3 * 1.04) < 1e-9
      and TT.quality.tolist() == ["good", "good", "thin"] and TT.note.tolist() == ["", "", ""] and list(M.term_structure(HS.iloc[:0]).columns) == list(TT.columns))
FB = M.front_by_day(HS, "X")
check("front expiry by day: the first expiry with 3 or more days to run each day (8 Dec: 15 Dec, since 10 Dec has only 2 days; 9 Dec: 15 Dec), one row per day, oldest first; another instrument is not mixed in",
      FB.expiry_date.tolist() == [TS("2026-12-15"), TS("2026-12-15")] and FB.snapshot_date.tolist() == [TS("2026-12-08"), TS("2026-12-09")] and (FB.stock_code == "X").all() and M.front_by_day(HS, "NOPE").empty and len(M.front_by_day(HS, "X", min_dte=10)) == 2)
check("default expiry: the first with 3 or more days to run, otherwise the first there is, otherwise nothing", M.default_expiry(HS[(HS.stock_code == "X") & (HS.snapshot_date == "2026-12-08")]) == TS("2026-12-15") and M.default_expiry(HS[(HS.stock_code == "X") & (HS.snapshot_date == "2026-12-08")].iloc[:1]) == TS("2026-12-10")
      and M.default_expiry(HS.iloc[:0]) is None and M.default_expiry(None) is None)
check("number formatting: levels of 1,000 and over without decimals, below with two, blanks as a dash", [M.fmt_level(x) for x in (26211.4, 1340.0, 999.5, 12.345, NAN, None, "x")] == ["26,211", "1,340", "999.50", "12.35", "–", "–", "–"])
CTXD = {"spot": 26211.0, "forward": 26239.0, "expiry": TS("2026-12-15"), "dte": 6, "atm_iv": 0.135, "em_pct": 0.0173, "call_wall": 27000.0, "call_wall_share": 0.12, "put_wall": 25500.0, "put_wall_share": 0.09, "max_pain": 26350.0,
        "totals": {"pcr": 0.95, "put_oi": 950.0, "call_oi": 1000.0, "d_call": 120.0, "d_put": -80.0, "d_call_pct": 0.012, "d_put_pct": -0.008, "coverage": 0.93}, "changes": M.top_changes(L), "prev_date": TS("2026-12-08")}
DL = M.describe(CTXD)
check("describe: the lines state the spot and forward with the days to expiry, the one-standard-deviation range with the warning that it is a spread and not a direction, the walls, max pain, the ratio, the change since the previous day with its coverage, the biggest additions and the caution about who is behind open interest",
      len(DL) == 9 and "forward for the 15 Dec expiry (6 day(s) away) is 26,239 (+0.11% from spot)" in DL[0] and "about ±1.7%" in DL[1] and "25,785 to 26,693" in DL[1] and "not a direction: if the options are priced fairly" in DL[1] and "27,000 (+3.0% from spot, 12% of all call open interest)" in DL[2]
      and "25,500 (-2.7% from spot, 9% of all put open interest)" in DL[3] and "26,350, +0.5% from spot" in DL[4] and "ratio 0.95" in DL[5] and "Since 08 Dec: call open interest +120 (+1.2%), put open interest -80 (-0.8%)" in DL[6] and "93%" in DL[6]
      and any("biggest call addition was at 110.00: +20 (+33.3%)." in x for x in DL) and DL[-1].startswith("Open interest rises when contracts are opened by buyers or by writers"))
check("describe: without a change (no previous day) there is no 'Since' line and no caution line; without a volatility there is no expected-move line; an empty context gives no lines at all",
      not any("Since" in x for x in M.describe({**CTXD, "prev_date": None})) and not any("Open interest rises" in x for x in M.describe({**CTXD, "prev_date": None})) and not any("one-standard-deviation" in x for x in M.describe({**CTXD, "atm_iv": NAN})) and M.describe({}) == [])

# ================================================================ 3. the F&O files built from a database
BON_EV = [("BONUS", "2026-12-08", "factor", "BONUS", 2.0, "unadjusted", "x")]
DBP = build_db(TMP / "a.duckdb", events=BON_EV)
tools0 = FF.default_tools()
calls = {"iv": 0, "sum": 0}
def civ(*a, **k): calls["iv"] += 1; return O.chain_iv(*a, **k)
def csum(*a, **k): calls["sum"] += 1; return O.summarise_snapshots(*a, **k)
tools_c = FF.Tools(civ, csum, tools0.chain_columns, tools0.summary_columns, tools0.version)
FUT = fut_frame(("NIFTY", "RELIND"), n=4, near_ok=[True, True, False, True])
fut_loader = lambda con: FUT
con = duckdb.connect(str(DBP))
check("days: the stored end-of-day snapshot days are listed oldest first, as text", FF.list_days(con) == DAYS)
OUT = TMP / "o1"
logs = []
meta = FF.build(con, OUT / "fno", OUT / "cache", datetime(2026, 12, 9, 18, 0, 0), tools_c, fut_loader, 3, DBP, log=logs.append)
check("build: every one of the 28 chains (12 + 8 + 4 + 4 over four days) had its volatility worked out once, and the four days were summarised once each", calls == {"iv": 28, "sum": 4} and meta["counts"]["computed_summaries"] == 4 and meta["counts"]["computed_strikes"] == 4)
check("build: the folder holds exactly the three data files and meta.json, no temporary folder is left, and meta lists the days, the strike days (last 3) and the file sizes",
      sorted(p.name for p in (OUT / "fno").iterdir()) == ["fno_futures.parquet", "fno_history.parquet", "fno_strikes.parquet", "meta.json"] and not (OUT / "fno.tmp").exists() and not (OUT / "fno.old").exists()
      and meta["days"] == DAYS and meta["strike_days"] == DAYS[1:] and set(meta["files"]) == {FF.STRIKES_FILE, FF.HISTORY_FILE, FF.FUTURES_FILE} and meta["built_at"] == "2026-12-09 18:00:00" and meta["version"] == FF.FORMAT_VERSION)
ST = pd.read_parquet(OUT / "fno" / FF.STRIKES_FILE)
check("strikes file: the documented columns in order; only the last 3 days (the earliest day was read only to work out the change for the 7 Dec rows)", list(ST.columns) == FF.OUT_STRIKE_COLUMNS and sorted(ST.snapshot_date.dt.strftime("%Y-%m-%d").unique()) == DAYS[1:])
check("strikes file: one row per option (the 28 chains of 4 days less the first day, with about 61 strikes of each type)", len(ST) == len(pd.concat([make_chain(c, d, e) for d in DAYS[1:] for c in INSTR for e in EXPIRIES[c] if TS(e) >= TS(d)])) and ST.duplicated(["snapshot_date", "stock_code", "expiry_date", "opt_type", "strike_price"]).sum() == 0)
# the volatility of every strike against the smile it was generated from
ok = ST[ST.iv.notna()].copy()
ok["F"] = [forward_of(c, d.strftime("%Y-%m-%d"), e.strftime("%Y-%m-%d")) for c, d, e in zip(ok.stock_code, ok.snapshot_date, ok.expiry_date)]
ok["true_iv"] = [smile(c)(k / F) for c, k, F in zip(ok.stock_code, ok.strike_price, ok.F)]
liquid = ok[ok.ltp >= 1.0]
check(f"IMPLIED VOLATILITY: on {len(liquid):,} strikes priced at 1 rupee or more the volatility read from the stored prices equals the smile they were generated from (largest error {float((liquid.iv - liquid.true_iv).abs().max()):.1e}, under 0.3 points)", len(liquid) > 400 and float((liquid.iv - liquid.true_iv).abs().max()) < 3e-3)
check("implied volatility: only out-of-the-money strikes carry one (calls at or above the forward, puts at or below it); stale strikes and strikes priced under the floor carry none; delta has the right sign",
      (ok[ok.opt_type == "CE"].strike_price >= ok[ok.opt_type == "CE"].F * (1 - 2e-3)).all() and (ok[ok.opt_type == "PE"].strike_price <= ok[ok.opt_type == "PE"].F * (1 + 2e-3)).all() and not ST[ST.is_stale & ST.iv.notna()].shape[0]
      and ST[ST.ltp < 0.15].iv.isna().all() and (ok[ok.opt_type == "CE"].delta > 0).all() and (ok[ok.opt_type == "PE"].delta < 0).all() and ST[ST.iv.isna()].delta.isna().all())
# the change in open interest against the generator's own formula
okc = ST[ST.d_status == "ok"].copy()
def expected_d(r):
    cur, prv = r.snapshot_date.strftime("%Y-%m-%d"), r.prev_date.strftime("%Y-%m-%d")
    e = r.expiry_date.strftime("%Y-%m-%d")
    return oi_of(r.stock_code, e, DAYS.index(cur), r.opt_type, r.strike_price, forward_of(r.stock_code, cur, e)) - oi_of(r.stock_code, e, DAYS.index(prv), r.opt_type, r.strike_price, forward_of(r.stock_code, prv, e))
exp_d = np.array([expected_d(r) for r in okc.itertuples()])
check(f"CHANGE IN OPEN INTEREST: on {len(okc):,} comparable strikes the change in the file equals today's open interest minus yesterday's computed straight from the generator's formula, exactly", len(okc) > 1500 and np.array_equal(okc.d_oi.to_numpy(), exp_d))
check("change in open interest: the previous value in the file is yesterday's open interest and the previous date is the stock's previous snapshot day", (okc.oi_prev + okc.d_oi == okc.open_interest).all() and (okc.prev_date == okc.snapshot_date.map({TS(DAYS[i]): TS(DAYS[i - 1]) for i in range(1, 4)})).all())
def strikes_of(code, day, exp):
    d = make_chain(code, day, exp)
    return set(zip(d.opt_type, d.strike_price))
day9 = ST[ST.snapshot_date == TS("2026-12-09")]
nip = day9[day9.d_status == "not_in_prev"]
exp_nip = sum(len(strikes_of(c, "2026-12-09", e) - strikes_of(c, "2026-12-08", e)) for c in ("NIFTY", "RELIND", "WIDE") for e in EXPIRIES[c] if TS(e) >= TS("2026-12-09"))
check(f"strikes that enter the window: the {len(nip)} strikes that were not in yesterday's chain (the window of strikes moves with the price) are 'not_in_prev' with a blank change - exactly the number the generator says ({exp_nip})", len(nip) == exp_nip > 0 and nip.d_oi.isna().all() and nip.oi_prev.isna().all())
bon8 = ST[(ST.stock_code == "BONUS") & (ST.snapshot_date == TS("2026-12-08"))]
bon9 = ST[(ST.stock_code == "BONUS") & (ST.snapshot_date == TS("2026-12-09"))]
check("EVENT: BONUS had a bonus on 8 Dec, so its 8 Dec rows are all 'event' with a blank change (strikes and open interest changed units) and its 9 Dec rows compare with 8 Dec again", len(bon8) > 100 and (bon8.d_status == "event").all() and bon8.d_oi.isna().all() and (bon9.d_status == "ok").sum() > 100)
check("first day of the file: the 7 Dec rows are compared with the 4 Dec snapshot that was read only for that purpose (statuses ok and not_in_prev, none 'no_prev')", set(ST[ST.snapshot_date == TS("2026-12-07")].d_status) <= {"ok", "not_in_prev", "event"} and (ST[ST.snapshot_date == TS("2026-12-07")].d_status == "ok").sum() > 400)
HI = pd.read_parquet(OUT / "fno" / FF.HISTORY_FILE)
check("history file: one summary row per chain per day (28), the documented columns, each day's volatility at the money equals the generator's (NIFTY 13.5%, RELIND 24%, BONUS 30%, WIDE 28% to 0.3 points)",
      len(HI) == 28 and list(HI.columns) == list(O.SUMMARY_COLUMNS) and all(abs(r.atm_iv - SMILE_BASE[r.stock_code]) < 3e-3 for r in HI.itertuples() if r.dte >= 1))
nif = HI[(HI.stock_code == "NIFTY") & (HI.snapshot_date == TS("2026-12-09")) & (HI.expiry_date == TS("2026-12-15"))].iloc[0]
check("history file: a chain's expected move is forward x volatility x sqrt(days / 365) and its put/call ratio is the plain sum of the stored open interest", abs(nif.expected_move - nif.forward * nif.atm_iv * math.sqrt(6 / 365)) < 1e-6
      and abs(nif.pcr_oi - ST[(ST.stock_code == "NIFTY") & (ST.snapshot_date == TS("2026-12-09")) & (ST.expiry_date == TS("2026-12-15")) & (ST.opt_type == "PE")].open_interest.sum() / ST[(ST.stock_code == "NIFTY") & (ST.snapshot_date == TS("2026-12-09")) & (ST.expiry_date == TS("2026-12-15")) & (ST.opt_type == "CE")].open_interest.sum()) < 1e-9)
FU = pd.read_parquet(OUT / "fno" / FF.FUTURES_FILE)
check("futures file: only the near-month rows that were valid (3 of 4 per instrument), the documented columns, extra columns dropped, sorted by instrument and date", len(FU) == 6 and list(FU.columns) == FF.FUTURES_COLUMNS and "extra_col" not in FU
      and FU.groupby("stock_code").trade_date.apply(lambda s: s.is_monotonic_increasing).all() and sorted(FU.stock_code.unique()) == ["NIFTY", "RELIND"])
LONG_FUT = fut_frame(("NIFTY",), n=200)
m2 = FF.build(con, TMP / "o_long" / "fno", TMP / "o_long" / "cache", None, tools0, lambda c: LONG_FUT, 3, DBP, log=lambda *a: None)
check("futures file: at most the last 150 sessions of each instrument are kept (200 given)", m2["counts"]["futures_rows"] == 150 and pd.read_parquet(TMP / "o_long" / "fno" / FF.FUTURES_FILE).trade_date.min() == LONG_FUT.sort_values("trade_date").trade_date.iloc[50])
def bad_loader(con): raise RuntimeError("futures table missing")
m3 = FF.build(con, TMP / "o_nofut" / "fno", TMP / "o_nofut" / "cache", None, tools0, bad_loader, 3, DBP, log=lambda *a: None)
check("a futures history that cannot be read does not stop the build: an empty futures file, a note saying why, and the option files are all there", m3["counts"]["futures_rows"] == 0 and any("futures history could not be read" in n and "futures table missing" in n for n in m3["notes"]) and m3["counts"]["strike_rows"] > 1000)
# ---- the cache
before = dict(calls)
meta_b = FF.build(con, OUT / "fno", OUT / "cache", None, tools_c, fut_loader, 3, DBP, log=logs.append)
check("CACHE: building again with nothing new computes nothing (no volatility solved, no day summarised) and writes identical data", calls == before and meta_b["counts"]["computed_summaries"] == 0 and meta_b["counts"]["computed_strikes"] == 0
      and pd.read_parquet(OUT / "fno" / FF.STRIKES_FILE).equals(ST) and pd.read_parquet(OUT / "fno" / FF.HISTORY_FILE).equals(HI))
check("cache: the cache folder holds a summary for each of the 4 days, the strikes of the last 4 days (3 kept plus 1 for the change) and the version file", len(list((OUT / "cache").glob("summary_*.parquet"))) == 4 and len(list((OUT / "cache").glob("strikes_*.parquet"))) == 4 and (OUT / "cache" / "_version.json").exists())
DB2 = build_db(TMP / "b.duckdb", days=DAYS[:3], events=BON_EV)
con2 = duckdb.connect(str(DB2))
OUT2 = TMP / "o2"; calls.update(iv=0, sum=0)
FF.build(con2, OUT2 / "fno", OUT2 / "cache", None, tools_c, fut_loader, 3, DB2, log=lambda *a: None)
con2.close()
c2 = {"iv": calls["iv"], "sum": calls["sum"]}
cols = O.CHAIN_COLUMNS
con2 = duckdb.connect(str(DB2))
for code in INSTR:
    for exp in EXPIRIES[code]:
        d9 = make_chain(code, "2026-12-09", exp)
        con2.executemany("INSERT INTO option_chain_snapshots VALUES (" + ",".join("?" for _ in cols) + ")", [tuple(int(v) if c == "is_stale" else v for c, v in zip(cols, r)) for r in d9[cols].itertuples(index=False)])
calls.update(iv=0, sum=0)
m_inc = FF.build(con2, OUT2 / "fno", OUT2 / "cache", None, tools_c, fut_loader, 3, DB2, log=lambda *a: None)
check("CACHE: when a new day arrives only that day is worked on (one summary, the 7 chains of 9 Dec solved) and the files now run to 9 Dec", calls == {"iv": 7, "sum": 1} and m_inc["strike_days"][-1] == "2026-12-09" and m_inc["days"] == DAYS and c2["sum"] == 3 and c2["iv"] == 21)
ST2 = pd.read_parquet(OUT2 / "fno" / FF.STRIKES_FILE)
check("CACHE: the incremental build gives the same strikes file as the build from scratch (same rows, same volatilities, same changes)", ST2.sort_values(["snapshot_date", "stock_code", "expiry_date", "opt_type", "strike_price"]).reset_index(drop=True)
      .equals(ST.sort_values(["snapshot_date", "stock_code", "expiry_date", "opt_type", "strike_price"]).reset_index(drop=True)))
con2.close()
newer = FF.Tools(civ, csum, tools0.chain_columns, tools0.summary_columns, {**tools0.version, "RATE": 0.07})
calls.update(iv=0, sum=0); logs2 = []
FF.build(con, OUT / "fno", OUT / "cache", None, newer, fut_loader, 3, DBP, log=logs2.append)
check("CACHE: when the volatility settings change (here the interest rate) the cache is thrown away and every day is worked out again, and the log says why", calls == {"iv": 28, "sum": 4} and any("settings changed" in x for x in logs2))
FF.build(con, OUT / "fno", OUT / "cache", None, tools0, fut_loader, 3, DBP, log=lambda *a: None)
check("CACHE: with the current settings the cache holds the strikes of 4 days (3 kept plus 1 for the change)", len(list((OUT / "cache").glob("strikes_*.parquet"))) == 4)
FF.build(con, OUT / "fno", OUT / "cache", None, tools0, fut_loader, 2, DBP, log=lambda *a: None)
check("CACHE: keeping fewer days (2) then prunes the older strikes from the cache (3 files left) but keeps every day's summary (4)", len(list((OUT / "cache").glob("strikes_*.parquet"))) == 3 and len(list((OUT / "cache").glob("summary_*.parquet"))) == 4)
def failing_iv(g, dte, *a, **k):
    if g["stock_code"].iloc[0] == "WIDE": raise ValueError("solver blew up")
    return O.chain_iv(g, dte, *a, **k)
m_f = FF.build(con, TMP / "o_fail" / "fno", TMP / "o_fail" / "cache", None, FF.Tools(failing_iv, tools0.summarise, tools0.chain_columns, tools0.summary_columns, tools0.version), fut_loader, 3, DBP, log=lambda *a: None)
sf = pd.read_parquet(TMP / "o_fail" / "fno" / FF.STRIKES_FILE)
check("a chain whose volatility cannot be worked out costs only that chain: its strikes are kept with a blank volatility, the others are unaffected, and a note counts the failures", sf[sf.stock_code == "WIDE"].iv.isna().all() and len(sf[sf.stock_code == "WIDE"]) > 100 and sf[sf.stock_code == "NIFTY"].iv.notna().any()
      and any("could not be worked out" in n for n in m_f["notes"]))
# ---- failures leave the previous files alone
snap_before = {p.name: p.read_bytes() for p in (OUT / "fno").iterdir()}
real_pq = pd.DataFrame.to_parquet
def boom(self, path, *a, **k):
    if str(path).endswith(FF.HISTORY_FILE): raise OSError("disk full")
    return real_pq(self, path, *a, **k)
pd.DataFrame.to_parquet = boom
try:
    FF.build(con, OUT / "fno", OUT / "cache", None, tools0, fut_loader, 3, DBP, log=lambda *a: None); ok_ = False
except OSError:
    ok_ = True
finally:
    pd.DataFrame.to_parquet = real_pq
check("ALL OR NOTHING: a write that fails half way raises, removes its temporary folder and leaves the previous files byte for byte unchanged", ok_ and {p.name: p.read_bytes() for p in (OUT / "fno").iterdir()} == snap_before and not (OUT / "fno.tmp").exists() and not (OUT / "fno.old").exists())
real_replace = os.replace
def locked(src, dst):
    if str(src).rstrip("/\\").endswith("fno"): raise PermissionError("[WinError 32] The process cannot access the file because it is being used by another process")
    return real_replace(src, dst)
FF.os.replace = locked
try:
    FF.build(con, OUT / "fno", OUT / "cache", None, tools0, fut_loader, 3, DBP, log=lambda *a: None); ok2 = False
except PermissionError:
    ok2 = True
finally:
    FF.os.replace = real_replace
check("a folder that is locked (open in the workspace on Windows) raises, leaves the previous files unchanged and removes the temporary folder", ok2 and {p.name: p.read_bytes() for p in (OUT / "fno").iterdir()} == snap_before and not (OUT / "fno.tmp").exists())
EMPTY = TMP / "e.duckdb"
if EMPTY.exists(): EMPTY.unlink()
ce = duckdb.connect(str(EMPTY))
for d in DDL: ce.execute(d)
try:
    FF.build(ce, TMP / "o_empty" / "fno", TMP / "o_empty" / "cache", None, tools0, fut_loader, 3, EMPTY); ok3 = False
except FF.FnoFilesError as e:
    ok3 = "No end-of-day option-chain snapshot" in str(e)
check("a database with no end-of-day chain stops with a plain message (and writes nothing)", ok3 and not (TMP / "o_empty" / "fno").exists())
ce.execute("INSERT INTO option_chain_snapshots VALUES ('2026-12-08','probe','X','2026-12-29','CE',100,1,100,5,0,1,0)")
ce.execute("INSERT INTO option_chain_snapshots VALUES ('2026-12-09','eod','X','2026-12-29','CE',100,2,100,7,0,1,0)")
ce.execute("INSERT INTO option_chain_snapshots VALUES ('2026-12-09','probe','X','2026-12-29','CE',100,3,100,9,0,1,0)")
_rd = FF.read_day(ce, "2026-12-09", tools0)
check("a day's rows are the end-of-day rows only: with an end-of-day and a probe row for the same date and strike, only the end-of-day one is read (open interest 7, not 9)", len(_rd) == 1 and _rd.open_interest.iloc[0] == 7.0)
_dup = pd.concat([_rd, _rd.assign(open_interest=11.0, ltp=5.0)], ignore_index=True)
check("cleaning a day: a contract listed twice keeps the LAST row (open interest 11, price 5), and malformed rows (strike zero, an unknown option type) are dropped", FF.clean_day(_dup).open_interest.tolist() == [11.0] and FF.clean_day(_dup).ltp.tolist() == [5.0] and len(FF.clean_day(pd.concat([_rd, _rd.assign(strike_price=0.0), _rd.assign(opt_type="XX")]))) == 1)
check("probe snapshots are not end-of-day snapshots: 8 Dec has only a probe row so it is not listed; 9 Dec has an end-of-day row (and a probe row) so it is", FF.list_days(ce) == ["2026-12-09"])
ce.close()
nocorp = build_db(TMP / "nc.duckdb", days=DAYS[:2], skip_events_table=True)
cn = duckdb.connect(str(nocorp))
check("a database without a corporate_actions table still works: no events, and a blank events frame", FF.read_events(cn).empty and list(FF.read_events(cn).columns) == ["breeze_code", "ex_date", "kind", "factor"]
      and FF.build(cn, TMP / "o_nc" / "fno", TMP / "o_nc" / "cache", None, tools0, fut_loader, 3, nocorp, log=lambda *a: None)["counts"]["strike_rows"] > 500)
cn.close()
GAPDB = build_db(TMP / "gap.duckdb", days=["2026-12-01", "2026-12-09"])
cg = duckdb.connect(str(GAPDB))
FF.build(cg, TMP / "o_gap" / "fno", TMP / "o_gap" / "cache", None, tools0, fut_loader, 3, GAPDB, log=lambda *a: None)
cg.close()
sg = pd.read_parquet(TMP / "o_gap" / "fno" / FF.STRIKES_FILE)
check("a missed week (1 Dec then 9 Dec) is a 'gap': every 9 Dec row has a blank change, none is compared", set(sg[sg.snapshot_date == TS("2026-12-09")].d_status) == {"gap"} and sg[sg.snapshot_date == TS("2026-12-09")].d_oi.isna().all())
# ---- reading the files
check("reading: history is the whole file; strikes and futures are read for one instrument at a time, sorted; an unknown instrument gives an empty frame", len(FF.read_history(OUT / "fno")) == 28 and set(FF.read_strikes(OUT / "fno", "NIFTY").stock_code) == {"NIFTY"}
      and FF.read_strikes(OUT / "fno", "NIFTY").snapshot_date.is_monotonic_increasing and FF.read_strikes(OUT / "fno", "NOPE").empty and list(FF.read_futures(OUT / "fno", "NIFTY").stock_code.unique()) == ["NIFTY"] and FF.read_futures(OUT / "fno", "NOPE").empty)
# ---- status
FF.build(con, OUT / "fno", OUT / "cache", datetime(2026, 12, 9, 18, 0, 0), tools0, fut_loader, 3, DBP, log=lambda *a: None)
FFS = folder("status_ws")
shutil.copytree(OUT / "fno", FFS / "fno")
mt = FF.read_meta(FFS / "fno")
NOW19 = datetime(2026, 12, 9, 19, 0, 0)
st1 = FF.status(FFS / "fno", {"dates": {"options": "2026-12-09"}}, None, NOW19)
check("status: fresh when the files reach the newest option day the snapshot saw; the age is in hours", st1["state"] == "fresh" and st1["built_at"] == "2026-12-09 18:00" and st1["age_hours"] == 1.0 and st1["meta"]["strike_days"][-1] == "2026-12-09")
st2 = FF.status(FFS / "fno", {"dates": {"options": "2026-12-10"}}, None, NOW19)
check("status: 'behind' when the snapshot has an option day newer than the files, and the message names both dates", st2["state"] == "behind" and "2026-12-10" in st2["message"] and "2026-12-09" in st2["message"])
dbf = TMP / "stat.duckdb"; dbf.write_text("x"); os.utime(dbf, (1000.0, 1000.0))
mt2 = dict(mt, source={"db_mtime": 1000.0}); (FFS / "fno" / FF.META_FILE).write_text(json.dumps(mt2))
st_same = FF.status(FFS / "fno", None, dbf, NOW19)["state"]
os.utime(dbf, (5000.0, 5000.0))
st_changed = FF.status(FFS / "fno", None, dbf, NOW19)
check("status: fresh when the database file is unchanged since the build, 'behind' when it changed afterwards (with a message saying so)", st_same == "fresh" and st_changed["state"] == "behind" and "database changed after" in st_changed["message"])
check("status: a database path that does not exist cannot make the files behind; no snapshot meta is fine", FF.status(FFS / "fno", None, TMP / "nope.duckdb", NOW19)["state"] == "fresh" and FF.status(FFS / "fno")["state"] == "fresh")
check("status: no folder is 'missing'", FF.status(TMP / "none_here")["state"] == "missing")
(FFS / "fno" / FF.META_FILE).write_text("{not json")
check("status: an unreadable meta.json is 'corrupt', not an exception", FF.status(FFS / "fno")["state"] == "corrupt")
shutil.copytree(OUT / "fno", FFS / "fno2"); (FFS / "fno2" / FF.HISTORY_FILE).write_bytes(b"short")
check("status: a data file whose size changed since the build is 'corrupt' and the message names it", FF.status(FFS / "fno2")["state"] == "corrupt" and FF.HISTORY_FILE in FF.status(FFS / "fno2")["message"])
shutil.copytree(OUT / "fno", FFS / "fno3"); m99 = FF.read_meta(FFS / "fno3"); m99["version"] = 99; (FFS / "fno3" / FF.META_FILE).write_text(json.dumps(m99))
check("status: another format version is 'incompatible'", FF.status(FFS / "fno3")["state"] == "incompatible" and "99" in FF.status(FFS / "fno3")["message"])
con.close()
# ---- the standalone script, run for real on a copy of the database in a temporary data folder
SD = folder("script_data")
shutil.copy(DBP, SD / "bzw.duckdb")
def run_script(*extra, data=SD):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "build_fno_files.py"), "--data", str(data), *extra], capture_output=True, text=True, cwd=str(ROOT),
                          env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT)] + [x for x in sys.path if "shim" in x or "oai-pkgs" in x])))
rs = run_script("--days", "3")
check("build_fno_files.py runs on a data folder, prints the days, rows and the change-in-open-interest counts, and writes the files there (the futures history is missing in this mock database, and the script says so instead of failing)",
      rs.returncode == 0 and "F&O files written" in rs.stdout and "Chain days stored: 4 (2026-12-04 to 2026-12-09)" in rs.stdout and "ok " in rs.stdout and (SD / "fno" / FF.META_FILE).exists() and (SD / "fno_cache" / "_version.json").exists())
rs2 = run_script("--days", "3")
check("build_fno_files.py a second time computes nothing new (0 summary days, 0 strike days)", rs2.returncode == 0 and "computed this run: 0 summary day(s), 0 strike day(s)" in rs2.stdout)
rs3 = run_script(data=folder("no_db"))
check("build_fno_files.py with no database stops with a plain message, not a traceback", rs3.returncode != 0 and "there is no database" in rs3.stdout + rs3.stderr and "Traceback" not in rs3.stderr)

# ================================================================ 4. the charts
def n_layers(ch): return len(ch.to_dict().get("layer", [None]))
def spec_ok(ch): return ch.properties(width=600).to_dict().get("$schema", "").startswith("https://vega.github.io/schema/vega-lite")
def dataset_rows(ch, layer=0):
    d = ch.to_dict()
    data = d["layer"][layer].get("data") if "layer" in d else None
    name = (data or d["data"])["name"]
    return d["datasets"][name]
STK = pd.read_parquet(OUT / "fno" / FF.STRIKES_FILE)
HIS = pd.read_parquet(OUT / "fno" / FF.HISTORY_FILE)
nrow = STK[(STK.stock_code == "NIFTY") & (STK.snapshot_date == TS("2026-12-09")) & (STK.expiry_date == TS("2026-12-15"))]
nsum = HIS[(HIS.stock_code == "NIFTY") & (HIS.snapshot_date == TS("2026-12-09")) & (HIS.expiry_date == TS("2026-12-15"))].iloc[0]
LADF = M.ladder(nrow)
WIN = M.in_window(LADF, nsum.forward, nsum.expected_move_pct)
REFS = C.reference_lines(nsum.spot, nsum.forward, nsum.call_wall, nsum.put_wall, nsum.max_pain)
check("reference lines: spot, forward, call wall, put wall and max pain in that order with their prices; a missing level is left out; the forward is left out when it sits on the spot",
      [r[0] for r in REFS] == ["Spot", "Forward", "Call wall", "Put wall", "Max pain"] and [r[0] for r in C.reference_lines(100.0, NAN, 110.0, None, 105.0)] == ["Spot", "Call wall", "Max pain"]
      and [r[0] for r in C.reference_lines(100.0, 100.0, 110.0, 90.0, 100.0)] == ["Spot", "Call wall", "Put wall", "Max pain"] and C.reference_lines(NAN, NAN, None, None, NAN) == [])
check("chart step: the median spacing of the strikes (50 here), and a sensible value for one strike or none", C._step(LADF.strike) == 50.0 and C._step([200.0]) == 1.0 and C._step([]) == 1.0 and C._step([100.0, 100.0]) == 0.5)
LP = C.label_plan([("Call wall", 150.0, "c", []), ("Spot", 100.0, "s", []), ("Forward", 101.0, "f", []), ("Put wall", 40.0, "p", []), ("Max pain", 99.0, "m", [])], (80.0, 120.0), 5.0)
bylabel = {o["label"].split(" ")[0] if not o["label"][0] in "▲▼" else o["label"].split(" ")[1]: o for o in LP}
check("label plan: a level inside the axis is drawn as a line and a label; a level above it becomes an edge label with an up arrow at the top, one below it an edge label with a down arrow at the bottom, and neither gets a line",
      bylabel["Spot"]["inside"] and bylabel["Call"]["label"].startswith("▲ Call wall 150") and not bylabel["Call"]["inside"] and bylabel["Call"]["y"] == 120.0 - 4.5 and bylabel["Put"]["label"].startswith("▼ Put wall 40") and bylabel["Put"]["y"] == 80.0 + 4.5 and bylabel["Put"]["baseline"] == "top")
check("label plan: labels closer than 1.5 strike steps to the one above go below their line, so they do not overprint (forward 101 first, then spot 100 below it, max pain 99 below it)", [o["baseline"] for o in LP if o["inside"]] == ["bottom", "top", "top"] and [o["label"].split(" ")[0] for o in LP if o["inside"]] == ["Forward", "Spot", "Max"])
check("label plan: numbers of 1,000 and over are written without decimals, smaller ones with two", C._label("Spot", 26211.4) == "Spot 26,211" and C._label("Spot", 99.5) == "Spot 99.50")
ladder_ch = C.oi_ladder_chart(WIN, REFS)
d0 = ladder_ch.to_dict()
yscale = d0["layer"][0]["encoding"]["y"]["scale"]["domain"]
check("OI ladder: a valid specification whose price axis follows the SHOWN strikes (a call wall 5% away does not stretch it), bars for both sides, and the lines and labels for the levels inside the axis",
      spec_ok(ladder_ch) and abs(yscale[0] - (WIN.strike.min() - 2 * 50 * 0.42)) < 1e-6 and abs(yscale[1] - (WIN.strike.max() + 2 * 50 * 0.42)) < 1e-6 and len(dataset_rows(ladder_ch)) == int((WIN.call_oi > 0).sum() + (WIN.put_oi > 0).sum())
      and n_layers(ladder_ch) >= 1 + 3 + 2)
bars = pd.DataFrame(dataset_rows(ladder_ch))
check("OI ladder: calls are drawn to the right (0 to open interest) and puts to the left (minus open interest to 0), each bar between its strike's explicit bounds so the thickness is exact",
      (bars[bars.Side == "Calls"].x0 == 0).all() and (bars[bars.Side == "Calls"].x1 > 0).all() and (bars[bars.Side == "Puts"].x1 == 0).all() and (bars[bars.Side == "Puts"].x0 < 0).all() and np.allclose(bars.hi - bars.lo, 2 * 50 * 0.42))
check("OI ladder: no open interest or no strikes gives a message instead of a chart", spec_ok(C.oi_ladder_chart(WIN.iloc[:0], REFS)) and spec_ok(C.oi_ladder_chart(WIN.assign(call_oi=0.0, put_oi=0.0), REFS)) and spec_ok(C.oi_ladder_chart(None)))
doi = C.doi_chart(WIN, REFS)
dbars = pd.DataFrame(dataset_rows(doi))
check("change chart: only comparable strikes are drawn - one bar per comparable strike and side - calls in the upper half of the strike's band and puts in the lower half; only the spot line is drawn", spec_ok(doi)
      and len(dbars) == int((WIN.call_status == "ok").sum() + (WIN.put_status == "ok").sum()) and (dbars[dbars.Side == "Calls"].lo == dbars[dbars.Side == "Calls"].Strike).all() and (dbars[dbars.Side == "Puts"].hi == dbars[dbars.Side == "Puts"].Strike).all())
WIN_PART = WIN.copy(); WIN_PART.loc[WIN_PART.index[:3], "call_status"] = "not_in_prev"; WIN_PART.loc[WIN_PART.index[-2:], "put_status"] = "event"
check("change chart: strikes that cannot be compared (3 call strikes 'not_in_prev', 2 put strikes 'event') are left out - exactly 5 bars fewer", len(dataset_rows(C.doi_chart(WIN_PART, REFS))) == len(dbars) - 5)
check("change chart: the bars run from zero to the change, so a reduction goes left and an addition goes right; nothing comparable gives a message", (dbars.x0 == 0).all() and (dbars.d.min() < 0 < dbars.d.max()) and spec_ok(C.doi_chart(WIN.assign(call_status="no_prev", put_status="no_prev"), REFS)))
sm = C.smile_chart(nrow, nsum.forward)
smd = pd.DataFrame(dataset_rows(sm)) if "layer" in sm.to_dict() else None
check("smile chart: only strikes with a volatility are drawn (the usable ones), the volatility is in percent, calls and puts are two series, and the forward is marked", spec_ok(sm) and len(smd) == int(nrow.iv.notna().sum()) and 12.5 < smd["IV %"].min() < 14 and set(smd.Side) == {"Calls", "Puts"} and n_layers(sm) == 3)
check("smile chart: no usable volatility (or no rows) gives a message", spec_ok(C.smile_chart(nrow.assign(iv=np.nan))) and spec_ok(C.smile_chart(nrow.iloc[:0])) and spec_ok(C.smile_chart(None)))
TERM = M.term_structure(HIS[(HIS.stock_code == "NIFTY") & (HIS.snapshot_date == TS("2026-12-09"))])
tc = C.term_chart(TERM)
check("expiry chart: one bar per expiry from the lower to the upper end of its range, labelled with the date and the days, and the price axis covers every range completely (the last bar is not cut off)", spec_ok(tc) and len(dataset_rows(tc)) == 3 and pd.DataFrame(dataset_rows(tc)).Expiry.tolist()[0].endswith("· 1d")
      and tc.to_dict()["layer"][0]["encoding"]["x"]["scale"]["domain"][0] < TERM.low.min() and tc.to_dict()["layer"][0]["encoding"]["x"]["scale"]["domain"][1] > TERM.high.max())
check("expiry chart: expiries without an expected move are left out and an empty table gives a message", len(dataset_rows(C.term_chart(TERM.assign(low=[NAN, TERM.low.iloc[1], TERM.low.iloc[2]])))) == 2 and spec_ok(C.term_chart(TERM.iloc[:0])) and spec_ok(C.term_chart(None)))
FRONT = M.front_by_day(HIS, "NIFTY")
check("history chart: a line with points for each day that has a value; all-blank or empty input gives a message", spec_ok(C.history_chart(FRONT, "atm_iv", "ATM IV %", scale=100)) and len(dataset_rows(C.history_chart(FRONT, "atm_iv", "ATM IV %", scale=100))) == len(FRONT)
      and spec_ok(C.history_chart(FRONT.assign(atm_iv=np.nan), "atm_iv", "x")) and spec_ok(C.history_chart(FRONT.iloc[:0], "atm_iv", "x")) and spec_ok(C.history_chart(None, "atm_iv", "x")))
FUTD = FF.read_futures(OUT / "fno", "NIFTY")
fc = C.futures_charts(FUTD)
check("futures charts: a price line and open-interest bars coloured by that day's buildup type (a green and a red for the two directions of buildup); no open interest gives only the price chart; nothing gives no charts",
      [n for n, _ in fc] == ["Price", "Open interest"] and all(spec_ok(c) for _, c in fc) and C.BUILDUP_COLOURS["long_buildup"] == C.GREEN and C.BUILDUP_COLOURS["short_buildup"] == C.RED
      and [n for n, _ in C.futures_charts(FUTD.assign(oi=np.nan))] == ["Price"] and C.futures_charts(FUTD.iloc[:0]) == [] and C.futures_charts(None) == [])
import vl_convert as vlc
png = vlc.vegalite_to_png(ladder_ch.properties(width=640).to_dict())
check("the ladder renders to an image (PNG header) - this also proves the axis label expressions are valid", png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 8000)
check("the other charts render to images too (change, smile, expiries, history, futures)", all(vlc.vegalite_to_png(c.properties(width=600).to_dict())[:8] == b"\x89PNG\r\n\x1a\n" for c in (doi, sm, tc, C.history_chart(FRONT, "atm_iv", "ATM IV %", scale=100), fc[0][1], fc[1][1])))

# ================================================================ 5. what the page works out
UNI = pd.DataFrame({"stock_code": ["NIFTY", "RELIND", "BONUS", "WIDE", "NIFFIN", "CNXBAN"], "symbol": ["NIFTY", "RELIANCE", "BONUSCO", "ACMEWIDE", "FINNIFTY", "BANKNIFTY"], "name": ["NIFTY", "Reliance Industries", "Bonus Co", "Acme Wide", "FINNIFTY", "BANKNIFTY"],
                    "is_index": [True, False, False, False, True, True]})
IC = T.instrument_choices(["WIDE", "RELIND", "NIFFIN", "NIFTY", "BONUS", "CNXBAN", "UNKNOWN", "NIFTY"], UNI, lambda s, n: {"NIFTY": "Nifty 50", "BANKNIFTY": "Bank Nifty"}.get(s, n))
check("instrument choices: Nifty first, Bank Nifty second, other indices next, then the stocks A to Z by symbol; codes not in the universe fall back to the code; no repeats", [c[1] for c in IC] == ["NIFTY", "BANKNIFTY", "FINNIFTY", "ACMEWIDE", "BONUSCO", "RELIANCE", "UNKNOWN"] and len(IC) == 7)
check("instrument choices: the label is 'symbol · name' with the friendly names for the two main indices; the stock code is kept; no universe at all still works", IC[0][2] == "NIFTY · Nifty 50" and IC[1][2] == "BANKNIFTY · Bank Nifty" and IC[5][2] == "RELIANCE · Reliance Industries" and IC[5][0] == "RELIND"
      and [c[1] for c in T.instrument_choices(["B", "A"], None)] == ["A", "B"] and T.instrument_choices([], UNI) == [])
EC = T.expiry_choices(HIS[(HIS.stock_code == "NIFTY") & (HIS.snapshot_date == TS("2026-12-09"))])
check("expiry choices: soonest first, 'dd Mon yyyy · n days' ('1 day' in the singular), and 'expiry day' on the day itself", [l for _, l in EC] == ["10 Dec 2026 · 1 day", "15 Dec 2026 · 6 days", "22 Dec 2026 · 13 days"] and T.expiry_choices(HS.assign(dte=0.0).iloc[:1])[0][1].endswith("expiry day") and T.expiry_choices(None) == [])
CTX = T.build_context(HIS, FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY")
check("context: the newest day and the default expiry (the first with 3 or more days: 15 Dec), the chain's own numbers, the quality, and every piece the page draws", CTX["day"] == TS("2026-12-09") and CTX["latest_day"] == TS("2026-12-09") and CTX["expiry"] == TS("2026-12-15") and abs(CTX["spot"] - nsum.spot) < 1e-9
      and abs(CTX["forward"] - nsum.forward) < 1e-9 and CTX["quality"] == "good" and len(CTX["lad"]) == len(LADF) and len(CTX["win"]) < len(CTX["lad"]) and len(CTX["term"]) == 3 and len(CTX["front"]) == 4 and CTX["prev_date"] == TS("2026-12-08") and CTX["status"]["comparable"] > 100)
check("context: the facts (10 lines: spot, volatility, both walls, max pain, ratio, change, the biggest call and put additions, the caution), the totals, the biggest changes and the strikes that trade are filled, and the days offered are the stored ones, oldest first", len(CTX["facts"]) == 10 and CTX["totals"]["put_oi"] > 0 and len(CTX["changes"]) > 0 and len(CTX["trades"]) > 0 and CTX["days"] == [TS(d) for d in DAYS[1:]])
c_old = T.build_context(HIS, FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY", "2026-12-07", "2026-12-22")
check("context: an earlier day and another expiry can be chosen (7 Dec, 22 Dec), and the banners then say it is not the newest day", c_old["day"] == TS("2026-12-07") and c_old["expiry"] == TS("2026-12-22") and c_old["prev_date"] == TS("2026-12-04") and any("not the newest stored day" in t for _, t in T.banners(c_old)))
c_fb = T.build_context(HIS, FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY", "2020-01-01", "2030-01-01")
check("context: an unknown day or expiry falls back to the newest day and the default expiry instead of failing", c_fb["day"] == TS("2026-12-09") and c_fb["expiry"] == TS("2026-12-15") and T.build_context(HIS, FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY", None, None)["expiry"] == TS("2026-12-15"))
check("context: an instrument with no chain, empty history or empty strikes gives nothing (None), never an error", T.build_context(HIS, FF.read_strikes(OUT / "fno", "NOPE"), "NOPE") is None and T.build_context(HIS.iloc[:0], FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY") is None and T.build_context(None, None, "X") is None)
c_exp = T.build_context(HIS, FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY", "2026-12-07", "2026-12-10")
check("context: on 7 Dec the default expiry is the 10 Dec one (3 days away), and an expiry chosen by hand is honoured", c_exp["expiry"] == TS("2026-12-10") and c_exp["row"]["dte"] == 3.0 and T.build_context(HIS, FF.read_strikes(OUT / "fno", "NIFTY"), "NIFTY", "2026-12-07", None)["expiry"] == TS("2026-12-10"))
def with_row(**kw):
    r = CTX["row"].copy()
    for k, v in kw.items(): r[k] = v
    return {**CTX, "row": r}
check("banners: a normal chain (no untraded rows, good quality, newest day) has none", T.banners(CTX) == [])
check("banners: an expiry day warns that prices are settling; an approximate, stale or missing volatility warns with the reason; a thin one is only information",
      [l for l, t in T.banners(with_row(dte=0.0)) if "expiry day" in t] == ["warning"] and [l for l, t in T.banners({**CTX, "quality": "approx"}) if "approximate" in t] == ["warning"] and [l for l, t in T.banners({**CTX, "quality": "stale"}) if "over 90%" in t] == ["warning"]
      and [l for l, t in T.banners({**CTX, "quality": "none"}) if "no volatility" in t] == ["warning"] and [l for l, _ in T.banners({**CTX, "quality": "thin"})] == ["info"])
check("banners: a chain with 60% of its rows untraded says their prices are not used for volatility but their open interest counts; at 49% it says nothing; when the whole chain is stale only the stale warning appears (no duplicate)",
      [t for l, t in T.banners(with_row(stale_share=0.6)) if "60% of this chain's rows did not trade" in t and "open interest still counts" in t] != [] and T.banners(with_row(stale_share=0.49)) == [] and len(T.banners({**with_row(stale_share=0.95), "quality": "stale"})) == 1)
LAD_OK = M.ladder(pd.DataFrame([lrow("CE", 100, 5, 1), lrow("PE", 100, 5, 1)]))
check("change message: with nothing comparable the reason is spelled out ('there is no earlier snapshot'), and for the first day it says when the first comparison will be possible",
      T.change_message({"counts": {"no_prev": 8}, "comparable": 0, "total": 8, "reason": "no_prev"}, None)[0] == "info" and "no earlier snapshot of this instrument" in T.change_message({"counts": {"no_prev": 8}, "comparable": 0, "total": 8, "reason": "no_prev"}, None)[1]
      and "after the next evening's collection" in T.change_message({"counts": {"no_prev": 8}, "comparable": 0, "total": 8, "reason": "no_prev"}, None)[1] and "bonus, split or demerger" in T.change_message({"counts": {"event": 8}, "comparable": 0, "total": 8, "reason": "event"}, TS("2026-12-08"))[1])
check("change message: when only some strikes compare it says how many and why the others do not; when all do, it says so", "40 of 50 strikes can be compared" in T.change_message({"counts": {"ok": 40, "not_in_prev": 10}, "comparable": 40, "total": 50, "reason": None}, TS("2026-12-08"))[1]
      and "10 the strike was not in the previous snapshot" in T.change_message({"counts": {"ok": 40, "not_in_prev": 10}, "comparable": 40, "total": 50, "reason": None}, TS("2026-12-08"))[1] and "all 8 strikes can be compared" in T.change_message({"counts": {"ok": 8}, "comparable": 8, "total": 8, "reason": None}, TS("2026-12-08"))[1])
LV = T.level_table(CTX)
check("level table: the seven levels, highest price first (call wall 27,550, range top 26,693, max pain 26,350, forward 26,239, spot 26,211, range bottom 25,784, put wall 24,950), each with its distance from spot in percent; the spot is 0.00%", LV.Level.tolist() == ["Call wall", "Expected range, upper end (1 s.d.)", "Max pain", "Forward", "Spot", "Expected range, lower end (1 s.d.)", "Put wall"] and LV.Price.is_monotonic_decreasing and abs(LV[LV.Level == "Spot"]["From spot %"].iloc[0]) < 1e-12 and len(LV) == 7
      and abs(LV[LV.Level == "Call wall"]["From spot %"].iloc[0] - (nsum.call_wall / nsum.spot - 1) * 100) < 1e-9)
check("level table: levels without a price (no expected move) sort last and are blank, not zero", T.level_table({**CTX, "em_pct": NAN}).Price.isna().sum() == 2 and sorted(T.level_table({**CTX, "em_pct": NAN}).Level.tolist()[-2:]) == ["Expected range, lower end (1 s.d.)", "Expected range, upper end (1 s.d.)"])

# ================================================================ 6. the page, run headlessly with Streamlit's own test runner
if os.environ.get("BZW_SKIP_PAGES") == "1":
    print(f"\nAll {passed} checks passed (page tests skipped).")
    raise SystemExit(0)
from contextlib import contextmanager
from streamlit.testing.v1 import AppTest

UNI_PAGE = pd.DataFrame({"stock_code": ["NIFTY", "RELIND", "BONUS", "WIDE"], "symbol": ["NIFTY", "RELIANCE", "BONUSCO", "WIDECO"], "name": ["NIFTY", "Reliance Industries", "Bonus Co", "Wide Co"],
                         "is_index": [True, False, False, False], "close": 1.0, "px_date": pd.Timestamp("2026-12-09")})
def make_ws(name, days=DAYS, events=BON_EV, fut=True, snap_options="2026-12-09", build=True, futures_codes=("NIFTY", "RELIND"), **dbkw):
    data = folder(name)
    (data / "snapshot").mkdir()
    db = build_db(data / "bzw.duckdb", days=days, events=events, **dbkw)
    UNI_PAGE.to_parquet(data / "snapshot" / "universe.parquet", index=False)
    (data / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "2026-12-09 17:30:00", "version": 1, "dates": {"prices": "2026-12-09", "futures": "2026-12-09", "options": snap_options}}))
    if build:
        con_ = duckdb.connect(str(db))
        loader = (lambda c: fut_frame(futures_codes, n=4)) if fut else (lambda c: (_ for _ in ()).throw(RuntimeError("no futures table")))
        FF.build(con_, data / "fno", data / "fno_cache", datetime(2026, 12, 9, 17, 45, 0), FF.default_tools(), loader, 6, db, log=lambda *a: None)
        con_.close()
    return data, db
@contextmanager
def env(**kw):
    old = {k: os.environ.get(k) for k in kw}
    os.environ.update({k: str(v) for k, v in kw.items()})
    try:
        yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
WRAP = """
import sys
sys.path.insert(0, {root!r})
import streamlit as st
st.set_page_config(layout="wide")
from workspace import nav, ui
from workspace.views import fno_move
{register}
fno_move.render()
"""
REGISTER_FAKE = """
nav.register("stock360", object())
def _jump(page):
    st.session_state["_jumped"] = True
st.switch_page = _jump
"""
def wrapper(register=False):
    p = TMP / f"wrap_fno_{int(register)}.py"
    p.write_text(WRAP.format(root=str(ROOT), register=REGISTER_FAKE if register else "pass"), encoding="utf-8")
    return str(p)
def texts(at):
    out = []
    for kind in ("markdown", "caption", "code", "warning", "error", "success", "info", "toast", "subheader", "text"):
        out += [str(getattr(e, "value", "")) for e in at.get(kind)]
    return "\n".join(out)
def app(data, db=None, register=False):
    """Run the page once with the environment pointing at `data` (the environment only exists while this runs) and return the finished AppTest."""
    with env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=db if db else data / "bzw.duckdb", BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
        return AppTest.from_file(wrapper(register), default_timeout=120).run()
def n_charts(at): return len(at.get("vega_lite_chart"))
def metric(at, label): return next(m.value for m in at.metric if m.label == label)

WS, WSDB = make_ws("ws_main")
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WSDB, BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
    at = AppTest.from_file(wrapper(), default_timeout=120).run()
    t = texts(at)
    check("F&O Move page: renders with no exception; opens on NIFTY, the newest stored day (9 Dec) and the front expiry with 3 or more days to run (15 Dec, 6 days)", not at.exception and at.selectbox(key="fm_symbol").value == "NIFTY" and at.selectbox(key="fm_day").value == TS("2026-12-09") and at.selectbox(key="fm_expiry").value == TS("2026-12-15"))
    check("page: the headline numbers are the chain's - spot 26,211, forward 26,239 (+0.11% vs spot), volatility 13.5%, expected move ±1.7%, range 25,784 to 26,693, 6 days - with the quality badge",
          metric(at, "Spot") == "26,211" and metric(at, "Forward") == "26,239" and any(m.label == "Forward" and "+0.11% vs spot" in str(m.delta) for m in at.metric) and metric(at, "At-the-money volatility") == "13.5%" and metric(at, "Expected move (1 s.d.)") == "±1.7%"
          and metric(at, "Range implied by expiry") == "25,784 – 26,693" and metric(at, "Days to expiry") == "6" and ":green-badge[Volatility quality: good]" in t)
    facts = [m.value for m in at.markdown if m.value.startswith("- ")]
    check("page: 'What the chain shows' lists the ten fact lines in words, ending with the caution about who is behind open interest", len(facts) >= 10 and any("one-standard-deviation move of about ±1.7%" in f for f in facts) and any("Since 08 Dec: call open interest" in f for f in facts) and any("does not show which" in f for f in facts))
    check("page: five tabs; the levels, change, volatility (smile, expiries, two history lines) and futures (price, open interest) tabs together draw 8 charts, and the closing note says nothing here is a forecast",
          [x.label for x in at.tabs] == ["Levels and open interest", "Change in open interest", "Volatility", "Futures", "Strikes that trade"] and n_charts(at) == 8 and "Nothing on this page is a forecast, a signal or advice" in t)
    check("page: the change tab shows the totals (call and put open interest with their change since 8 Dec, put/call ratio, strikes compared) and the biggest additions and reductions", any(m.label == "Call open interest" and "-5,808" in str(m.delta) for m in at.metric) and any(m.label == "Put open interest" and "+10,885" in str(m.delta) for m in at.metric)
          and any("compared" in m.label for m in at.metric) and any(set(d.value.columns) >= {"Side", "Kind", "Strike", "Change"} for d in at.dataframe))
    levels = next(d.value for d in at.dataframe if "Level" in d.value.columns)
    check("page: the level table lists the seven levels with their prices and distances", len(levels) == 7 and levels.Level.tolist()[1] == "Expected range, upper end (1 s.d.)")
    trades = next(d.value for d in at.dataframe if "Volume" in d.value.columns and "Type" in d.value.columns)
    check("page: the strikes-that-trade table has calls and puts, each with a price, volatility, delta, open interest and volume, and the closing line says it is not a suggestion", set(trades.Type) == {"Call", "Put"} and trades["IV %"].notna().all() and "not a suggestion to buy or sell anything" in t)
    check("page: the futures tab shows the latest futures day, buildup, streak and basis for NIFTY", any(m.label == "Latest futures day" for m in at.metric) and metric(at, "Basis (annualised)") == "+6.0%")
    at.selectbox(key="fm_symbol").select("RELIANCE").run()
    check("switching to RELIANCE (a stock): its own chain opens at its front expiry (29 Dec, 20 days) with its own volatility 24.0%; the day and the expiry are kept valid", not at.exception and at.selectbox(key="fm_expiry").value == TS("2026-12-29") and metric(at, "At-the-money volatility") == "24.0%" and metric(at, "Days to expiry") == "20")
    check("RELIANCE has a futures series in this data set, so its futures tab shows the latest day; the instrument list offers the four instruments, NIFTY first", any(m.label == "Latest futures day" for m in at.metric) and len(at.selectbox(key="fm_symbol").options) == 4 and at.selectbox(key="fm_symbol").options[0].startswith("NIFTY"))
    at.selectbox(key="fm_symbol").select("NIFTY").run()
    at.selectbox(key="fm_expiry").select(TS("2026-12-22")).run()
    check("choosing the 22 Dec expiry: the numbers follow (13 days) and the days-to-expiry metric, the range and the term table agree", not at.exception and metric(at, "Days to expiry") == "13" and metric(at, "Range implied by expiry") != "25,784 – 26,693")
    at.selectbox(key="fm_expiry").select(TS("2026-12-15")).run()
    at.selectbox(key="fm_day").select(TS("2026-12-07")).run()
    check("choosing an earlier day (7 Dec): the page shows that day's chain, the banner says it is not the newest stored day, and the change tab compares it with 4 Dec", not at.exception and "not the newest stored day" in texts(at) and "Since 04 Dec" in texts(at))
    at.selectbox(key="fm_day").select(TS("2026-12-09")).run()
    at.selectbox(key="fm_symbol").select("BONUSCO").run()
    check("another stock (BONUSCO) opens normally on its newest day (9 Dec), comparing with 8 Dec", not at.exception and at.selectbox(key="fm_symbol").value == "BONUSCO" and "Since 08 Dec" in texts(at))
    at.selectbox(key="fm_day").select(TS("2026-12-08")).run()
    t_bon = texts(at)
    check("EVENT on the page: BONUSCO's bonus on 8 Dec makes its 8 Dec change not comparable - the change tab says a bonus, split or demerger falls between the two days, shows no totals ('Strikes compared' is absent) and draws no change chart (5 charts: ladder, smile, expiries and two history lines)",
          "bonus, split or demerger falls between the two days" in t_bon and not any(m.label == "Strikes compared" for m in at.metric) and n_charts(at) == 5)
    at.selectbox(key="fm_symbol").select("NIFTY").run()
    at.selectbox(key="fm_day").select(TS("2026-12-09")).run()
    check("back on NIFTY the page is as at the start (no stale state from the other instruments)", not at.exception and metric(at, "Days to expiry") == "6" and n_charts(at) == 8)
    at.selectbox(key="fm_symbol").select("BONUSCO").run()
    check("an instrument with no futures series: the futures tab says so, and the rest of the page still works", "No near-month futures series is stored for this instrument" in texts(at) and not at.exception)
    at.session_state["fm_request"] = "RELIANCE"; at.run()
    check("a request from another page (fm_request) selects that symbol and is used up", at.selectbox(key="fm_symbol").value == "RELIANCE" and "fm_request" not in at.session_state)
    check("the Open in Stock 360 button is not drawn when that page is not registered (the page running on its own)", not [b for b in at.button if b.key == "fm_open_360"])
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WSDB, BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
    a2 = AppTest.from_file(wrapper(register=True), default_timeout=120).run()
    check("with the pages registered (as main.py does) the Open in Stock 360 button is drawn", [b for b in a2.button if b.key == "fm_open_360"] != [])
    a2.button(key="fm_open_360").click().run()
    check("clicking it asks Stock 360 for the same symbol and switches page", a2.session_state["s360_request"] == "NIFTY" and a2.session_state["_jumped"] is True)

WS1, WS1DB = make_ws("ws_one", days=DAYS[:1])
a3 = app(WS1, WS1DB)
check("one stored day: the page works, the change tab says there is no earlier snapshot and that the first comparison comes after the next evening's collection, and only 5 charts are drawn (ladder, smile, expiries, futures price and open interest: no change chart, no history lines)", not a3.exception and "no earlier snapshot of this instrument" in texts(a3) and "after the next evening's collection" in texts(a3) and n_charts(a3) == 5)
check("one stored day: the volatility tab shows the day's numbers in a table (charts need three days) and says so", "Charts appear once three days are stored" in texts(a3) and "Compared with" not in texts(a3))
a4 = app(folder("ws_nofno"))
check("no F&O files: the page explains and shows the build command, nothing crashes", not a4.exception and "have not been built yet" in texts(a4) and "python scripts/build_snapshot.py" in texts(a4))
WSC, WSCDB = make_ws("ws_corrupt")
(WSC / "fno" / FF.HISTORY_FILE).write_bytes(b"garbage")
a5 = app(WSC, WSCDB)
check("damaged F&O files: the page says they cannot be read and shows the command", not a5.exception and "cannot be read" in texts(a5) and "python scripts/build_snapshot.py" in texts(a5))
WSB, WSBDB = make_ws("ws_behind", snap_options="2026-12-10")
a6 = app(WSB, WSBDB)
check("files behind the snapshot (the snapshot has a chain from 10 Dec, the files stop at 9 Dec): a warning with the command, and the page still shows what there is", not a6.exception and "2026-12-10" in texts(a6) and "Run `python scripts/build_snapshot.py`" in texts(a6) and metric(a6, "Spot") == "26,211")
WSF, WSFDB = make_ws("ws_nofut", fut=False)
a7 = app(WSF, WSFDB)
check("a futures history that could not be read: the option side is complete, and the futures tab says none is stored", not a7.exception and "No near-month futures series is stored" in texts(a7) and metric(a7, "Spot") == "26,211")
WSN = make_ws("ws_nosnap", build=True)[0]
shutil.rmtree(WSN / "snapshot")
a8 = app(WSN)
check("no snapshot at all (so no universe and no names): the page still works from the F&O files, labelling instruments by their code", not a8.exception and a8.selectbox(key="fm_symbol").value == "NIFTY" and metric(a8, "Spot") == "26,211")

WSA, WSADB = make_ws("ws_approx", stale_fns={"RELIND": lambda code, typ, k, F: (typ == "PE" and abs(k / F - 1) > 0.0075) or abs(k / F - 1) > 0.08})        # calls trade widely, puts only at the money: two call/put pairs
with env(BZW_WORKSPACE_DATA=WSA, BZW_WORKSPACE_DB=WSADB, BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
    a9 = AppTest.from_file(wrapper(), default_timeout=120).run()
    a9.selectbox(key="fm_symbol").select("RELIANCE").run()
t9 = texts(a9)
check("an approximate chain (only two strikes have both a call and a put that traded, but a volatility can still be read): the badge is RED 'approx', a warning says the volatility is approximate and why, and the page still draws and says nothing is a forecast",
      not a9.exception and ":red-badge[Volatility quality: approx]" in t9 and "Implied volatility is approximate: fewer than 3 pairs traded" in t9 and "Nothing on this page is a forecast" in t9)
from workspace.views import fno_move as PG
check("the badge colours by quality: good green, thin orange, approx and stale red, none grey", PG.QUALITY_COLOUR == {"good": "green", "thin": "orange", "approx": "red", "stale": "red", "none": "gray"})

# ---- main.py as the user will run it
with env(BZW_WORKSPACE_DATA=WS, BZW_WORKSPACE_DB=WSDB, BZW_WORKSPACE_NOW="2026-12-09 17:30:00"):
    from workspace import nav as navmod
    navmod.PAGES.clear()
    am = AppTest.from_file(str(ROOT / "workspace" / "main.py"), default_timeout=120).run()
    check("main.py: starts without an exception and registers the six pages (watchlist, screener, stock360, fno_move, evidence, data_health) for jumps", not am.exception and set(navmod.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "evidence", "data_health"})

# ---- the read-only check script, run for real
def run_check(data, *extra):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "check_fno_move.py"), "--data", str(data), *extra], capture_output=True, text=True, cwd=str(ROOT),
                          env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT)] + [x for x in sys.path if "shim" in x or "oai-pkgs" in x])))
before_files = {p_.name: p_.read_bytes() for p_ in (WS / "fno").iterdir()}
rc = run_check(WS, "--symbols", "NIFTY,RELIANCE,NOSUCH", "--strikes", "5")
check("check_fno_move.py runs on the F&O files, exits 0 and prints all six sections", rc.returncode == 0 and all(f"\n{n}. " in rc.stdout for n in "123456"))
check("check_fno_move: section 2 counts the strikes by reason (ok and not_in_prev here), and section 3 reports the two checks of the change (stale strikes; Breeze's own field is empty here so it says it cannot be used)", " ok " in rc.stdout and "not_in_prev" in rc.stdout and "Strikes that did not trade today but have a change" in rc.stdout and "cannot be used as a cross-check" in rc.stdout)
check("check_fno_move: a named symbol gets its facts in words and a strike table with calls left, strike in the middle and puts right (11 strikes for 5 either side), plus the expiries side by side; an unknown symbol is reported", "--- NIFTY: expiry 2026-12-15 (6 days)" in rc.stdout and "Call OI  Call chg OI  Call LTP  Call IV  STRIKE  Put IV  Put LTP  Put chg OI  Put OI" in rc.stdout
      and "Expiries side by side" in rc.stdout and "NOSUCH: no chain stored" in rc.stdout and "--- RELIANCE: expiry 2026-12-29" in rc.stdout)
check("check_fno_move: the universe section reports the quality counts and that every call wall is at or above spot and every put wall at or below it, and the futures section reports the coverage", "call wall at or above spot and put wall at or below it: 4 of 4" in rc.stdout and "good 4" in rc.stdout and "6. FUTURES" in rc.stdout and "2 instruments" in rc.stdout)
check("check_fno_move: it only reads - the F&O files are byte for byte unchanged - and it writes the printed chains to data/exports as CSV", {p_.name: p_.read_bytes() for p_ in (WS / "fno").iterdir()} == before_files and (WS / "exports" / "fno_ladder_NIFTY_20261215.csv").exists() and len(pd.read_csv(WS / "exports" / "fno_ladder_NIFTY_20261215.csv")) > 40)
check("check_fno_move: the unit check reports the common divisor of the open-interest values - in this data set the values are whole numbers with no common factor, so it says they look like lots already", "Unit check: every open-interest value in this chain is a multiple of 1." in rc.stdout and "looks like it is already in lots" in rc.stdout)
WSU = make_ws("ws_units", oi_scale={"NIFTY": 65})[0]
ru = run_check(WSU, "--symbols", "NIFTY")
_oi = pd.read_parquet(WSU / "fno" / FF.STRIKES_FILE).query("stock_code == 'NIFTY'")
_oi = _oi[(_oi.snapshot_date == _oi.snapshot_date.max()) & (_oi.expiry_date == TS("2026-12-15"))].open_interest
_g = int(np.gcd.reduce(_oi[_oi > 0].astype("int64").to_numpy()))
check(f"check_fno_move: when every open interest is a multiple of the lot size (NIFTY scaled by 65 here, common divisor {_g}) it says open interest is in UNITS and that the lot size is probably {_g}", _g % 65 == 0 and f"every open-interest value in this chain is a multiple of {_g}." in ru.stdout and "open interest is in UNITS" in ru.stdout and f"lot size is probably {_g}" in ru.stdout)
r1 = run_check(WS1, "--symbols", "NIFTY")
check("check_fno_move on a single stored day: it says only one snapshot day exists, so nothing can be compared yet, and skips the checks of the change", r1.returncode == 0 and "Only one snapshot day is stored" in r1.stdout and "TWO INDEPENDENT CHECKS" not in r1.stdout)
r2 = run_check(WSN, "--symbols", "NIFTY")
check("check_fno_move without a snapshot still works, labelling instruments by code", r2.returncode == 0 and "--- NIFTY:" in r2.stdout)
r3 = run_check(folder("check_missing"))
check("check_fno_move with no F&O files stops with the command to run, not a traceback", r3.returncode != 0 and "build_snapshot.py" in r3.stdout + r3.stderr and "Traceback" not in r3.stderr)
print(f"\nAll {passed} checks passed.")
