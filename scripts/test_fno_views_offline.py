"""Offline test of the two new workspace pages, F&O Overview and Swing F&O Check, and their shared loaders. No network, no Breeze, no secrets; every project and data folder is a temporary one.

Each page is run with Streamlit's own test harness (AppTest): it executes the script exactly as the browser would, and the test reads what the page shows and changes its choices. The data is the same constructed
market as the tools test (four symbols over six days in a database with the shapes the earlier steps use, signals for 11 and 14 Dec), so every figure on the screen is worked out BY HAND in the checks: UP is a
long-buildup symbol (5 days), DN a short-buildup symbol, RL's future rolls, NOF has no future; on 14 Dec the swing check scores UP +3 and DN +2 ('supports'), NOF +1 ('neutral'), ZZZ has no data, BAD is an invalid idea."""
import hashlib
import math
import os
import shutil
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(HERE))
try:
    import duckdb
    ENGINE = "duckdb" if getattr(duckdb, "__version__", "") != "shim" else "sqlite stand-in"
except ImportError:
    raise SystemExit("STOP: neither the duckdb package nor a stand-in is available. Run:  pip install duckdb")
print(f"Database engine used by this test: {ENGINE}" + ("" if ENGINE == "duckdb" else "  (the DuckDB dialect itself is NOT checked)"))
if ENGINE != "duckdb":
    import sqlite3
    sqlite3.register_adapter(date, lambda d_: d_.isoformat())
    sqlite3.register_adapter(datetime, lambda d_: d_.isoformat(" "))
from streamlit.testing.v1 import AppTest
from core import fno_data as FD
from core import fno_metrics as E
from core import opt_greeks as G
from core import swing_log as SL
from workspace.views import fno_overview as OV
import fno_tools as TOOLS
_real_load_all = FD.load_all
FD.load_all = lambda db, history_days=60, now=None, **kw: _real_load_all(db, history_days=history_days, now=datetime(2026, 12, 15, 9, 0), **kw)      # the world is dated December 2026: count the look-back from then

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1
TMP = Path(tempfile.mkdtemp(prefix="bzw_s33v_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p

# ================================================================ the world (as in the tools test)
DAYS = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
EXP = "2026-12-29"
BASIS = [0.002, 0.002, 0.003, 0.004, 0.005, 0.006]
UPF, DNF = [100, 101, 102, 103, 104, 105], [100, 99, 98, 97, 96, 95]
def chain_rows(sym, d, spot, sup, res, iv=0.20, extra_put=0.0):
    t = (pd.Timestamp(EXP) - pd.Timestamp(d)).days / 365.0
    return [(d, "eod", sym, EXP, k, side, float(100 + (800 if (side == "Put" and k == sup) else 0) + (600 if (side == "Call" and k == res) else 0) + (extra_put if (side == "Put" and k == 100.0) else 0)), G.bs_price("CE" if side == "Call" else "PE", spot, k, t, iv, G.RATE), spot)
            for k in (90.0, 100.0, 110.0) for side in ("Call", "Put")]
def build_db(path, with_chains=True):
    con = duckdb.connect(str(path))
    if with_chains:
        con.execute('CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price DOUBLE, "right" VARCHAR, open_interest DOUBLE, ltp DOUBLE, spot_price DOUBLE)')
        con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date VARCHAR, trade_date VARCHAR, close DOUBLE, open_interest DOUBLE, volume DOUBLE)")
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
    con.execute("CREATE TABLE instruments (nse_symbol VARCHAR, breeze_code VARCHAR, is_index BOOLEAN, has_fno BOOLEAN)")
    if with_chains:
        rows_c, rows_f = [], []
        for i, d in enumerate(DAYS):
            rows_c += chain_rows("UP", d, UPF[i] / (1 + BASIS[i]), [90, 90, 90, 90, 90, 100][i], 110)
            rows_c += chain_rows("DN", d, DNF[i] / 1.001, 90, [110, 110, 110, 110, 110, 100][i])
            rows_c += chain_rows("RL", d, 100.0, 90, 110)
            rows_c += chain_rows("NOF", d, 100.0, 90, 110, extra_put=400.0)            # NOF alone has a different put/call ratio: (900 + 500 + 100) / 900 = 1.67 against the others' 1.22
            rows_f += [("UP", EXP, d, float(UPF[i]), 1000.0 + 100 * i, 1.0), ("DN", EXP, d, float(DNF[i]), 1000.0 + 100 * i, 1.0)]
            if i <= 3: rows_f += [("RL", "2026-12-10", d, 100.0 + i, 1000.0, 1.0), ("RL", EXP, d, 101.0 + i, 500.0, 1.0)]
        rows_f += [("RL", EXP, DAYS[4], 104.0, 700.0, 1.0), ("RL", EXP, DAYS[5], 105.0, 770.0, 1.0)]
        con.executemany("INSERT INTO option_chain_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_c)
        con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?)", rows_f)
    bd = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
    cand = []
    for sym, base in (("UP", 104.0), ("DN", 95.0), ("NOF", 100.0)):
        for d in bd:
            o = h = l = c = base
            if sym == "UP" and d == "2026-12-14": o, h, l, c = 104.0, 120.0, 80.0, 104.0
            if sym == "UP" and d == "2026-12-15": o, h, l, c = 104.0, 109.0, 103.0, 108.0
            if sym == "UP" and d > "2026-12-15": o = h = l = c = 108.0
            if sym == "DN" and d == "2026-12-15": o, h, l, c = 96.0, 101.0, 93.0, 98.0
            if sym == "DN" and d > "2026-12-15": o = h = l = c = 98.0
            cand.append((sym, "1day", datetime.strptime(d, "%Y-%m-%d"), o, h, l, c, 1.0))
    con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", cand)
    con.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?)", [("UPNSE", "UP", False, True), ("DNNSE", "DN", False, True)])
    con.close()
def write_signals(data, day, rows, cols=("symbol", "close", "stop", "t1", "t2", "fo_verdict")):
    p = Path(data) / "signals"; p.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=list(cols)).to_parquet(p / f"signals_{day}.parquet", index=False)
SIG14 = [("UP", 104.0, 100.0, 108.5, 115.0, "Supports"), ("DNNSE", 95.0, 100.0, 90.0, 85.0, "Against"), ("NOF", 100.0, 95.0, 104.0, np.nan, "Neutral"), ("ZZZ", 50.0, 48.0, 54.0, np.nan, "Neutral"), ("BAD", 100.0, 105.0, 108.0, np.nan, "Neutral")]
SIG11 = [("UP", 103.0, 99.0, 107.0, np.nan, "Neutral")]
def make_world(name, signals=True, with_chains=True):
    root = folder(name); data = root / "data"; data.mkdir()
    build_db(data / "bzw.duckdb", with_chains)
    if signals:
        write_signals(data, "2026-12-14", SIG14); write_signals(data, "2026-12-11", SIG11)
    return data
def page_app(page, data, db=None):
    os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(data), str(db or (Path(data) / "bzw.duckdb"))
    at = AppTest.from_string(f'import sys\nsys.path.insert(0, r"{ROOT}")\nfrom workspace.views import {page}\n{page}.render()\n', default_timeout=120)
    at.run()
    return at
def metrics(at): return {m.label: m.value for m in at.metric}
def text_of(at, *kinds): return " ".join(getattr(e, "value", "") for k in (kinds or ("markdown", "caption", "info", "warning", "error", "success")) for e in getattr(at, k))
def table(at, i=0): return at.dataframe[i].value
def factors(at): return next(d.value for d in at.dataframe if "factor" in d.value.columns)          # the table of reasons, wherever it sits on the page

# ================================================================ 1. F&O Overview
DATA = make_world("w")
A0 = page_app("fno_overview", folder("nodb") / "data")
check("WITH NO DATABASE the overview shows its title, the disclaimer, and one plain warning naming the path it looked at - no error", lambda: not A0.exception and A0.subheader[0].value == "F&O Overview" and "not buy or sell advice" in A0.caption[0].value and len(A0.warning) == 1 and "There is no database at" in A0.warning[0].value)
D_empty = make_world("w_nochain", signals=False, with_chains=False)
A1 = page_app("fno_overview", D_empty)
check("WITH A DATABASE THAT HAS NO OPTION-CHAIN TABLE it says so ('the option-chain table (option_chain_snapshots) does not exist') and points to 'fno_tools.py describe' - never an error", lambda: not A1.exception and len(A1.info) == 1 and "the option-chain table (option_chain_snapshots) does not exist" in A1.info[0].value and "fno_tools.py describe" in A1.info[0].value)
junk = folder("junk") / "bzw.duckdb"; junk.write_bytes(b"this is not a database" * 50)
A2 = page_app("fno_overview", junk.parent)
check("A FILE THAT IS NOT A DATABASE shows the plain read error on the page, never a traceback", lambda: not A2.exception and len(A2.error) == 1 and "Traceback" not in A2.error[0].value and len(A2.metric) == 0)
A3 = page_app("fno_overview", DATA)
check("THE OVERVIEW OF THE WORLD runs without an error and shows, in its main area, the five controls (day, buildup, run length, symbol search, sort) and nothing in the sidebar; the days are newest first", lambda: not A3.exception and [s.label for s in A3.selectbox][:2] == ["Day", "Sort by"] and A3.selectbox[0].options[0] == "Mon 14 Dec 2026" and A3.selectbox[0].options[-1] == "Mon 07 Dec 2026" and len(A3.selectbox[0].options) == 6 and len(A3.sidebar.selectbox) == 0 and len(A3.sidebar.button) == 0
      and [w.label for w in A3.multiselect] == ["Buildup"] and [w.label for w in A3.number_input][:1] == ["Run of at least (days)"] and A3.text_input[0].label == "Symbol contains")
check("THE COUNTS, by hand: 4 symbols; on 14 Dec UP and RL are in a long buildup (2), DN in a short buildup (1), none in short covering or long unwinding (NOF has no future, so no buildup)", lambda: (lambda m: m["Symbols"] == "4" and m["Long buildup"] == "2" and m["Short buildup"] == "1" and m["Short covering"] == "0" and m["Long unwinding"] == "0")(metrics(A3)))
tb = table(A3)
check("THE TABLE: 4 rows in the order longest run first (DN and UP with 5 days - ties in symbol order - then RL with 1, NOF with 0); UP's row, by hand: long buildup, 5 days, price +0.96%, OI +7.14%, PCR 1.22, support 100, resistance 110, max pain 100, floor rising, ceiling flat, ATM IV 20.0%, no IV rank, basis 0.6% widening, 15 days to expiry, expected move to expiry 4.1%",
      lambda: list(tb["Symbol"]) == ["DN", "UP", "RL", "NOF"] and (lambda r: r["Buildup"] == "long buildup" and r["Days"] == 5 and r["Price %"] == 0.96 and r["OI %"] == 7.14 and r["PCR"] == 1.22 and r["Support"] == 100.0 and r["Resistance"] == 110.0 and r["Max pain"] == 100.0 and r["Floor"] == "rising" and r["Ceiling"] == "flat"
      and r["ATM IV %"] == 20.0 and pd.isna(r["IV rank"]) and r["Basis %"] == 0.6 and r["Basis"] == "widening" and r["Expiry (days)"] == 15 and r["Move to expiry %"] == 4.1)(tb[tb["Symbol"] == "UP"].iloc[0]))
check("THE NOTES say what is empty and why: one symbol has no future stored for that day, and the IV rank needs 20 days of chains and there are 6", lambda: any("1 symbol(s) have no future stored for 14 Dec 2026" in c.value for c in A3.caption) and any("The IV rank is empty: it needs 20 days of saved chains and there are 6." in c.value for c in A3.caption))
check("THE DATABASE EXPANDER shows what was read and how the columns were matched (144 chain rows, snapshot_date = date, open_interest = oi, the futures and candle tables)", lambda: any("option_chain_snapshots: 144 usable rows" in c.value and "date = snapshot_date" in c.value and "oi = open_interest" in c.value and "futures_daily: 22 usable rows" in c.value and "candles_cash: 33 usable rows" in c.value for c in A3.code))
A3.multiselect(key="wf_kinds").select("short_buildup").run()
check("THE BUILDUP FILTER keeps only the chosen type: 'short buildup' leaves DN alone ('1 of 4 symbols shown')", lambda: not A3.exception and list(table(A3)["Symbol"]) == ["DN"] and any("1 of 4 symbols shown for Mon 14 Dec 2026." in m.value for m in A3.markdown))
A3.multiselect(key="wf_kinds").set_value([]).run()
A3.number_input(key="wf_streak").set_value(5).run()
check("THE RUN FILTER: 'a run of at least 5 days' leaves DN and UP", lambda: list(table(A3)["Symbol"]) == ["DN", "UP"])
A3.number_input(key="wf_streak").set_value(6).run()
check("...with 6 nothing matches and the page says so in words: no main table is drawn (only the one-symbol history table remains), and there is no error", lambda: not A3.exception and any("No symbol matches these filters." in m.value for m in A3.markdown) and len(A3.dataframe) == 1 and "Day" in A3.dataframe[0].value.columns)
A3.number_input(key="wf_streak").set_value(0).run()
A3.text_input(key="wf_search").set_value("u").run()
check("THE SEARCH finds symbols containing the text whatever its case: 'u' leaves UP", lambda: not A3.exception and list(table(A3)["Symbol"]) == ["UP"])
A3.text_input(key="wf_search").set_value("").run()
A3.selectbox(key="wf_sort").select("Symbol").run()
check("SORTING BY SYMBOL puts them in alphabetical order (DN, NOF, RL, UP)", lambda: list(table(A3)["Symbol"]) == ["DN", "NOF", "RL", "UP"])
A3.selectbox(key="wf_sort").select("Put/call ratio (high first)").run()
check("SORTING BY THE PUT/CALL RATIO puts the highest first and breaks ties by symbol: NOF alone has a ratio of 1.67 (puts 900 + 500 + 100 over calls 900), the others 1.22 (1,100 over 900), so the order is NOF, then DN, RL, UP", lambda: not A3.exception and list(table(A3)["Symbol"]) == ["NOF", "DN", "RL", "UP"] and list(table(A3)["PCR"]) == [1.67, 1.22, 1.22, 1.22])
A3.selectbox(key="wf_sort").select("Longest buildup run").run()
A3.selectbox(key="wf_day").select(date(2026, 12, 11)).run()
t11 = table(A3)
check("AN EARLIER DAY (Fri 11 Dec) shows that day's figures: UP's run was 4 days and its support still 90 (the floor was flat); RL, whose near month rolled to the next contract ON 11 Dec itself, has no buildup that day (0 days) and the page notes that there is no previous-day open interest to compare with",
      lambda: not A3.exception and (lambda r: r["Days"] == 4 and r["Support"] == 90.0 and r["Floor"] == "flat")(t11[t11["Symbol"] == "UP"].iloc[0]) and (lambda r: r["Buildup"] == "none" and r["Days"] == 0)(t11[t11["Symbol"] == "RL"].iloc[0]) and any("no previous-day open interest to compare with" in c.value for c in A3.caption))
A3.selectbox(key="wf_day").select(date(2026, 12, 14)).run()
A3.selectbox(key="wf_symbol").select("UP").run()
check("ONE SYMBOL, DAY BY DAY: UP's six days are listed in order with the buildup ('none' on the first day, which has no day before it, then long buildup), the support (90 five times then 100), the future's close and the ATM IV 20.0; a line chart of spot, support and resistance is drawn",
      lambda: not A3.exception and len(A3.dataframe) == 2 and (lambda h: len(h) == 6 and list(h["Buildup"]) == ["none"] + ["long buildup"] * 5 and list(h["Support"]) == [90.0] * 5 + [100.0] and h.iloc[-1]["Future"] == 105.0 and (h["ATM IV %"] == 20.0).all() and h.iloc[0]["Day"] == "Mon 07 Dec")(A3.dataframe[1].value) and len(A3.get("vega_lite_chart")) == 1)
check("THE PAGE DOES NOT TELL YOU TO TRADE: no 'buy signal', 'sell signal', 'go long', 'go short', 'you should' or 'recommend' anywhere on it", lambda: not any(w in text_of(A3).lower().replace("not buy or sell advice", "") for w in ("buy signal", "sell signal", "go long", "go short", "you should", "recommend")))
rng = np.random.default_rng(5)
bad = []
for k in range(8):
    at = page_app("fno_overview", DATA)
    at.selectbox(key="wf_day").select(at.selectbox(key="wf_day").options[int(rng.integers(0, 6))])
    at.multiselect(key="wf_kinds").set_value([["long_buildup"], ["short_buildup", "long_unwinding"], []][int(rng.integers(0, 3))])
    at.number_input(key="wf_streak").set_value(int(rng.integers(0, 7)))
    at.text_input(key="wf_search").set_value(["", "N", "zz", "p"][int(rng.integers(0, 4))])
    at.selectbox(key="wf_sort").select(list(OV.SORTS)[int(rng.integers(0, 7))])
    at.run()
    if at.exception: bad.append(str([e.value[:80] for e in at.exception]))
check("EIGHT RANDOM COMBINATIONS of day, buildup filter, run length, search and sort never produce an error", lambda: bad == [])

# ================================================================ 2. Swing F&O Check
S0 = page_app("swing_check", make_world("s_nosig", signals=False))
check("THE SWING CHECK WITH NO SIGNALS LOGGED says so and where the log is written (the Screener's daily log), with the disclaimer that the rules are untested - no error", lambda: not S0.exception and S0.subheader[0].value == "Swing F&O Check" and "Untested rules" in S0.caption[0].value and any("No signals are logged yet" in i.value for i in S0.info))
S1 = page_app("swing_check", DATA)
m1 = metrics(S1)
check("THE SWING CHECK OF 14 DEC (the newest signal day): 2 supports, 1 neutral, 0 against, 1 no data (ZZZ has no chain), 1 invalid idea (BAD: a long whose stop is above its entry)", lambda: not S1.exception and m1["Supports"] == "2" and m1["Neutral"] == "1" and m1["Against"] == "0" and m1["No data"] == "1" and m1["Invalid idea"] == "1" and S1.selectbox[0].options == ["Mon 14 Dec 2026", "Fri 11 Dec 2026"])
tw = table(S1)
def srow(sym): return tw[tw["Symbol"] == sym].iloc[0]
check("THE TABLE, by hand: UP long from 104 (stop 100, target 108.5) scores +3 supports; DN (given as the NSE symbol DNNSE) short from 95 scores +2 supports; NOF +1 neutral; ZZZ and BAD have no score; the Screener's own verdict sits beside each (supports, against, neutral...); the buildup and walls it used are shown",
      lambda: list(tw["Symbol"]) == ["UP", "DNNSE", "NOF", "ZZZ", "BAD"] and srow("UP")["Verdict"] == "supports" and srow("UP")["Score"] == 3 and srow("UP")["Side"] == "long" and srow("DNNSE")["Verdict"] == "supports" and srow("DNNSE")["Score"] == 2 and srow("DNNSE")["Side"] == "short" and srow("NOF")["Verdict"] == "neutral" and srow("NOF")["Score"] == 1
      and srow("ZZZ")["Verdict"] == "no_data" and srow("BAD")["Verdict"] == "invalid" and srow("UP")["Screener's F&O verdict"] == "supports" and srow("DNNSE")["Screener's F&O verdict"] == "against" and srow("UP")["Buildup"] == "long buildup" and srow("UP")["Support"] == 100.0 and srow("UP")["Resistance"] == 110.0 and srow("UP")["Points"] == "buildup +1; floor +1; wall +1; expected move +0")
check("WHY, FOR UP: a green SUPPORTS banner with the score +3 and the four factors with their points and their reasons - buildup +1, floor +1, wall +1 (target 2 115 lies beyond the 110 wall), expected move 0 (1.8 times the move)",
      lambda: len(S1.success) == 1 and S1.success[0].value == "SUPPORTS (score +3)" and (lambda f: list(f["factor"]) == ["buildup", "floor", "wall", "expected move"] and list(f["points"]) == [1, 1, 1, 0] and "Target 2 115 lies beyond that wall" in f.iloc[2]["why"] and "1.8 times it" in f.iloc[3]["why"])(factors(S1)))
for sym, kind, expect in (("ZZZ", "info", "NO DATA (score +0)"), ("BAD", "info", "INVALID IDEA (score +0)")):
    S1.selectbox(key="wc_why").select(sym).run()
    check(f"WHY, FOR {sym}: the banner says {expect.split(' (')[0]} (not green, not red) and the factor table says why in words", lambda sym=sym, expect=expect: not S1.exception and any(i.value == expect for i in S1.info) and len(S1.success) == 0 and len(factors(S1)) == 1)
S1.selectbox(key="wc_why").select("DNNSE").run()
check("WHY, FOR DNNSE (a short): SUPPORTS +2 with the ceiling (not the floor) as its second factor: 'ceiling +1'", lambda: len(S1.success) == 1 and S1.success[0].value == "SUPPORTS (score +2)" and list(factors(S1)["factor"]) == ["buildup", "ceiling", "wall", "expected move"] and list(factors(S1)["points"]) == [1, 1, 1, -1])
S1.number_input(key="wc_hold").set_value(20).run()
S1.selectbox(key="wc_why").select("UP").run()
check("THE HOLDING PERIOD REACHES THE VERDICT AND THE TABLE: over 20 days one standard move is 4.87, target 1 (4.5 away) is 0.92 of it: +1 instead of 0, so UP scores +4 in the banner AND in the table row", lambda: not S1.exception and S1.success[0].value == "SUPPORTS (score +4)" and list(factors(S1)["points"]) == [1, 1, 1, 1] and (lambda tb_: tb_[tb_["Symbol"] == "UP"].iloc[0]["Score"])(table(S1)) == 4)
S1.number_input(key="wc_hold").set_value(5).run()
S1.selectbox(key="wc_day").select(date(2026, 12, 11)).run()
check("CHOOSING 11 DEC (one signal: UP long from 103, target 107): 1 supports, and its chain day is that same day so there is no 'using an earlier chain' note", lambda: not S1.exception and metrics(S1)["Supports"] == "1" and metrics(S1)["Neutral"] == "0" and not any("is used here" in c.value for c in S1.caption))
D2 = make_world("w_sun"); write_signals(D2, "2026-12-13", SIG11)
S2 = page_app("swing_check", D2)
S2.selectbox(key="wc_day").select(date(2026, 12, 13)).run()
check("A SIGNAL DAY WITH NO CHAIN OF ITS OWN (Sunday 13 Dec) uses the latest earlier chain (Fri 11 Dec) and SAYS SO, adding that the saved record only ever uses the signal day's own chain", lambda: not S2.exception and any("No option chain is stored for 13 Dec 2026; the latest one before it (11 Dec 2026) is used here. (The saved record only ever uses the signal day's own chain.)" in c.value for c in S2.caption))
D3 = make_world("w_cols"); write_signals(D3, "2026-12-14", [("UP", 104.0)], cols=("symbol", "close")); write_signals(D3, "2026-12-11", [("UP", 103.0)], cols=("symbol", "close"))
S3 = page_app("swing_check", D3)
check("A SIGNAL LOG WITHOUT stop AND t1 shows a plain error naming the missing columns and the ones found (so it can be pasted), no table", lambda: not S3.exception and len(S3.error) == 1 and "has no column stop, t1" in S3.error[0].value and "Columns found: symbol, close, date" in S3.error[0].value and len(S3.dataframe) == 0)
check("THE TRACK RECORD BEFORE ANYTHING IS LOGGED says so and when verdicts get logged", lambda: any("No verdicts have been logged yet" in m.value for m in S1.markdown))
os.environ["BZW_DATA"] = str(DATA)
TOOLS.main(["log", "--all", "--data", str(DATA), "--db", str(DATA / "bzw.duckdb")], out=lambda s: None)
S4 = page_app("swing_check", DATA)
rec = [d.value for d in S4.dataframe if "Hit %" in d.value.columns]
check("THE TRACK RECORD AFTER THE VERDICTS ARE LOGGED shows the record by hand: 2 signal days, 6 signals; 'supports' 3 signals, 3 outcomes, hit 33.3%, mean R after cost -0.342; 'neutral' 1 and 1, hit 0; 'no_data' 1 signal and no outcome; and none of the rows is flagged '30+ outcomes' (it is noise yet, and the page says so)",
      lambda: len(rec) == 1 and any("2 signal day(s), 6 signals; outcomes within 5 trading days" in m.value for m in S4.markdown) and (lambda r: r.loc["supports", "Signals"] == 3 and r.loc["supports", "With outcome"] == 3 and r.loc["supports", "Hit %"] == 33.3 and abs(r.loc["supports", "Mean R after cost"] + 0.342) < 1e-9 and r.loc["neutral", "Signals"] == 1 and r.loc["neutral", "Hit %"] == 0.0
      and r.loc["no_data", "Signals"] == 1 and r.loc["no_data", "With outcome"] == 0 and not r["30+ outcomes"].any())(rec[0].set_index("Verdict")) and any("Read a row only if '30+ outcomes' is True" in c.value for c in S4.caption))
# manual mode
S5 = page_app("swing_check", DATA)
S5.radio(key="wc_mode").set_value("I type an idea").run()
check("THE MANUAL MODE lists the symbols with an overview (DN, NOF, RL, UP), defaults to a long, and shows the symbol's own picture (its buildup, support, resistance, floor and ceiling) above the verdict", lambda: not S5.exception and S5.selectbox(key="wc_m_sym").options == ["DN", "NOF", "RL", "UP"] and any("DN on Mon 14 Dec 2026: short buildup for 5 day(s), support 90, resistance 100, floor flat, ceiling falling." in m.value for m in S5.markdown))
S5.selectbox(key="wc_m_sym").select("UP").run()
S5.number_input(key="wc_m_entry_UP").set_value(104.0)
S5.number_input(key="wc_m_stop_UP_Long").set_value(100.0)
S5.number_input(key="wc_m_t1_UP_Long").set_value(108.5)
S5.number_input(key="wc_m_t2_UP_Long").set_value(115.0).run()
check("A TYPED LONG ON UP (104, stop 100, target 108.5, target 2 115) gives exactly the engine's verdict: SUPPORTS +3 with target 2 mentioned", lambda: not S5.exception and any(s.value == "SUPPORTS (score +3)" for s in S5.success) and "Target 2 115 lies beyond that wall" in factors(S5).iloc[2]["why"])
S5.number_input(key="wc_m_stop_UP_Long").set_value(105.0).run()
check("A TYPED IDEA THAT IS NOT AN IDEA (a long whose stop is above its entry) is called INVALID with the reason, not scored", lambda: not S5.exception and any(i.value == "INVALID IDEA (score +0)" for i in S5.info) and "other side of the entry" in factors(S5).iloc[0]["why"])
def box(at, key):
    try:
        return at.number_input(key=key).value
    except KeyError:
        return None
S5.radio(key="wc_m_side").set_value("Short").run()
check("SWITCHING TO A SHORT GIVES THE SHORT'S OWN BOXES WITH FRESH DEFAULTS, not the long's numbers: the short's stop box starts at 3% above the spot (104.37 x 1.03 = 107.50), not at the 105 typed for the long, and its target box at 4% below (100.20)", lambda: not S5.exception and box(S5, "wc_m_stop_UP_Short") == 107.5 and box(S5, "wc_m_t1_UP_Short") == 100.2)
S5.number_input(key="wc_m_entry_UP").set_value(104.0)
S5.number_input(key="wc_m_stop_UP_Short").set_value(108.0)
S5.number_input(key="wc_m_t1_UP_Short").set_value(100.0).run()
check("SWITCHING TO A SHORT GIVES THE SHORT'S OWN BOXES (fresh defaults, not the long's numbers) and a short against a long buildup scores against it: buildup -1 (long buildup points the other way)", lambda: not S5.exception and (lambda f: f.iloc[0]["points"] == -1 and f.iloc[0]["factor"] == "buildup" and "points the other way" in f.iloc[0]["why"])(factors(S5)))
S5.number_input(key="wc_m_t1_UP_Short").set_value(99.0).run()
check("AN AGAINST VERDICT IS RED: the same short with target 1 at 99 (the 100 support wall now stands between the entry 104 and the target; 5 points is 2.05 standard moves) scores buildup -1, ceiling 0, wall -1, expected move -1 = -3: a red 'AGAINST (score -3)' error banner - and no green one", lambda: not S5.exception and any(e.value == "AGAINST (score -3)" for e in S5.error) and not S5.success)
src = "".join((ROOT / "workspace" / "views" / f).read_text(encoding="utf-8") for f in ("fno_overview.py", "swing_check.py", "_fno.py"))
check("THE PAGES ONLY READ: no order call, no Breeze library, no network library, no file or database writes, no SQL of their own; the data comes through core.fno_data (read-only)", lambda: all(w not in src for w in ("place_order", "breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "write_text", "write_bytes", "to_parquet", "to_csv", "duckdb", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ")))
print(f"\nAll {passed} checks passed.")
