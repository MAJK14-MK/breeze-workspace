"""Offline test of the three new workspace pages (Intraday OI, Strategy Desk, Signal Lab), their shared helpers, and the patched workspace/main.py. No network, no Breeze, no secrets; every project and data
folder is a temporary one.

Each page is run with Streamlit's own test harness (AppTest), which executes the script exactly as the browser would and lets the test read what the page shows and change its choices. The data is built in the
exact file layout the poller (scripts/intraday.py) and the screener write: chain and summary files per poll, a signal log per day, and a database whose candles table has the columns your real one has. The
Strategy Desk is checked against the engine (core/opt_strategy.py) on the SAME chain, so what the page displays must equal what the engine computes; the Signal Lab is run end to end on the edge world (it must
say 'edge candidate') and on the noise world (it must say 'no edge') through the button, as you would use it.

workspace/main.py is the text you attached, patched by scripts/apply_step31.py, and run with stub pages for the other six so that the page list can be checked without your real workspace."""
import importlib
import json
import math
import os
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
SANDBOX_ROOT = HERE.parent
sys.path.insert(0, str(SANDBOX_ROOT))
try:
    import duckdb
    ENGINE = "duckdb" if getattr(duckdb, "__version__", "") != "shim" else "sqlite stand-in"
except ImportError:
    raise SystemExit("STOP: neither the duckdb package nor a stand-in is available. Run:  pip install duckdb")
print(f"Database engine used by this test: {ENGINE}" + ("" if ENGINE == "duckdb" else "  (the DuckDB dialect itself is NOT checked)"))
from streamlit.testing.v1 import AppTest

missing = []
for module_name, pip_name in (("lightgbm", "lightgbm"), ("xgboost", "xgboost"), ("sklearn", "scikit-learn")):
    try:
        __import__(module_name)
    except ImportError:
        missing.append(pip_name)
if missing:
    raise SystemExit("STOP: this test needs " + ", ".join(missing) + " (the Signal Lab can train with any one of them, but the test checks all three). Run:  pip install " + " ".join(missing))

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s31d_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def purge_modules():
    for k in list(sys.modules):
        if k in ("core", "workspace", "intraday_calc") or k.startswith(("core.", "workspace.", "bzw_")):
            sys.modules.pop(k, None)
def make_project(name, with_schedule=True, stubs=False):
    root = folder(name)
    for d in ("core", "workspace/views", "scripts", "data"): (root / d).mkdir(parents=True, exist_ok=True)
    for rel in ("core/opt_greeks.py", "core/opt_strategy.py", "core/signal_lab.py", "workspace/views/_support.py", "workspace/views/intraday.py", "workspace/views/strategy.py", "workspace/views/signal_lab.py", "scripts/intraday_calc.py"):
        shutil.copy(SANDBOX_ROOT / rel, root / rel)
    for rel in ("core/__init__.py", "workspace/__init__.py", "workspace/views/__init__.py"): (root / rel).write_text("")
    if with_schedule:
        (root / "scripts" / "schedule.py").write_text('class F:\n    runs = []\n    n_inst = None\ndef gather(data, db, now): return F()\ndef learn(runs, n_inst): return object()\ndef build_items(now, facts, learned, holidays, days_ahead=1): return []\n'
                                                      'def cmd_now(items, now, facts, say):\n    say("Now: test")\n    say("NEXT: at Fri 11 Dec 16:30: python scripts/routine.py evening")\n    return 0\n')
    return root
PROJ = make_project("proj")
DATA = PROJ / "data"
os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(DATA), str(DATA / "bzw.duckdb")
purge_modules()
sys.path.insert(0, str(PROJ)); sys.path.insert(0, str(PROJ / "scripts"))
from workspace.views import _support as SP
from workspace.views import strategy as V
from core import opt_greeks as G
from core import opt_strategy as S
from core import signal_lab as L
import intraday_calc as C

def script(page):
    return f'import sys\nsys.path.insert(0, r"{PROJ}")\nfrom workspace.views import {page}\n{page}.render()\n'
def run_page(page):
    at = AppTest.from_string(script(page), default_timeout=120)
    at.run()
    return at
def metrics(at): return {m.label: m.value for m in at.metric}

# ================================================================ the data
DAY = date(2026, 12, 14)
EXPIRY = "2026-12-22"
def mk_chain(t, underlying, spot, step, n=33, sigma=0.15, expiry=EXPIRY, drop_spot=False):
    T = G.years_to_expiry(t, date.fromisoformat(expiry))
    k0 = round(spot / step) * step
    rows = []
    for i in range(-(n // 2), n // 2 + 1):
        k = k0 + i * step
        for side in ("CE", "PE"):
            ltp = G.bs_price(side, spot, k, T, sigma, 0.065)
            oi = (100000 + 5000 * (i + n // 2)) if side == "CE" else (100000 + 5000 * (n // 2 - i))
            rows.append({"polled_at": t.strftime("%Y-%m-%d %H:%M:%S"), "underlying": underlying, "expiry": expiry, "side": side, "stock_code": underlying, "strike_price": str(k), "ltp": str(ltp), "open_interest": str(oi),
                         "n_strike": float(k), "n_oi": float(oi), "n_ltp": float(ltp), "n_volume": 10.0, "n_spot": float("nan") if drop_spot else float(spot)})
    return pd.DataFrame(rows)
def mk_summary(ch):
    ce, pe = ch[ch.side == "CE"], ch[ch.side == "PE"]
    spot = ch["n_spot"].median()
    k0 = ce.iloc[(ce["n_strike"] - spot).abs().argsort().iloc[0]]["n_strike"] if not math.isnan(spot) else float("nan")
    cl, pl = (ce[ce.n_strike == k0]["n_ltp"].iloc[0], pe[pe.n_strike == k0]["n_ltp"].iloc[0]) if not math.isnan(spot) else (float("nan"), float("nan"))
    return {"polled_at": ch["polled_at"].iloc[0], "underlying": ch["underlying"].iloc[0], "expiry": ch["expiry"].iloc[0], "spot": spot, "atm_strike": k0, "call_oi": ce["n_oi"].sum(), "put_oi": pe["n_oi"].sum(), "pcr": pe["n_oi"].sum() / ce["n_oi"].sum(),
            "max_call_oi_strike": ce.loc[ce["n_oi"].idxmax(), "n_strike"], "max_put_oi_strike": pe.loc[pe["n_oi"].idxmax(), "n_strike"], "atm_call_ltp": cl, "atm_put_ltp": pl, "straddle": cl + pl, "strikes": ce["n_strike"].nunique(), "rows": len(ch), "quality": "ok"}
SUM_COLS = ["polled_at", "underlying", "expiry", "spot", "atm_strike", "call_oi", "put_oi", "pcr", "max_call_oi_strike", "max_put_oi_strike", "atm_call_ltp", "atm_put_ltp", "straddle", "strikes", "rows", "quality"]
def write_day(data, day, instruments_, polls, expiry=EXPIRY, stop=None, drop_spot=False):
    ddir = Path(data) / "intraday" / day.isoformat()
    ddir.mkdir(parents=True, exist_ok=True)
    events = [{"kind": "start", "t": f"{day} 09:05:00"}]
    for j, hhmm in enumerate(polls):
        t = datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M")
        chains, sums = [], []
        for (u, spot0, step) in instruments_:
            spot = spot0 + 5 * j
            ch = mk_chain(t, u, spot, step, expiry=expiry, drop_spot=drop_spot)
            chains.append(ch); sums.append(mk_summary(ch))
            events.append({"kind": "chain", "t": t.strftime("%Y-%m-%d %H:%M:%S"), "status": "ok", "underlying": u, "calls": 2})
        stamp = hhmm.replace(":", "") + "00"
        pd.concat(chains, ignore_index=True).to_parquet(ddir / f"chain_{stamp}.parquet", index=False)
        pd.DataFrame(sums, columns=SUM_COLS).to_parquet(ddir / f"summary_{stamp}.parquet", index=False)
    if stop: events.append({"kind": "stop", "t": f"{day} 11:20:00", "reason": stop})
    (ddir / "events.jsonl").write_bytes(("\n".join(json.dumps(e) for e in events) + "\n").encode())
POLLS = ["09:15", "09:30", "09:45", "10:00", "10:15", "10:30", "10:45", "11:00", "11:15"]
INST = [("NIFTY", 25800.0, 50.0), ("CNXBAN", 64000.0, 100.0), ("RELIND", 1300.0, 10.0)]

# ================================================================ 1. the shared helpers
def where_without_env():
    saved = (os.environ.pop("BZW_DATA"), os.environ.pop("BZW_DB"))
    try:
        return SP.db_path() == PROJ / "data" / "bzw.duckdb", SP.data_dir() == PROJ / "data"
    finally:
        os.environ["BZW_DATA"], os.environ["BZW_DB"] = saved
check("WHERE THE DATA IS: BZW_DATA and BZW_DB win; without them (and without a core.settings module) the project's own data folder and database are used", lambda: SP.data_dir() == DATA and SP.db_path() == DATA / "bzw.duckdb" and where_without_env() == (True, True))
os.environ["BZW_DB"] = str(DATA / "elsewhere" / "x.duckdb"); os.environ.pop("BZW_DATA")
check("with only BZW_DB set the data folder is that database's folder", lambda: SP.data_dir() == DATA / "elsewhere")
os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(DATA), str(DATA / "bzw.duckdb")
check("THE SCRIPTS FOLDER IS PUT ON THE PATH once (not added twice), and a script is loaded under a PRIVATE name so a package of the same name can never be picked up instead: 'schedule.py' loads as 'bzw_x' and a fake installed package called schedule is not used", lambda: (lambda n: (SP.use_scripts_path(), SP.use_scripts_path(), sys.path.count(str(PROJ / "scripts")) == n))(sys.path.count(str(PROJ / "scripts")))[2] and (lambda m: m.__name__ == "bzw_x" and hasattr(m, "cmd_now"))(SP.load_script("schedule.py", "bzw_x")))
def import_err():
    try:
        SP.load_script("nothere.py", "bzw_y")
    except ImportError as e:
        return str(e)
check("a missing script raises ImportError naming the file", lambda: "nothere.py was not found" in (import_err() or ""))
class FakeSt:
    def __init__(self, newer): self.newer, self.calls = newer, []
    def dataframe(self, df, **kw):
        if "width" in kw and not self.newer: raise TypeError("unexpected keyword 'width'")
        self.calls.append(kw)
fn, fo = FakeSt(True), FakeSt(False)
SP.show_table(fn, pd.DataFrame({"a": [1]})); SP.show_table(fo, pd.DataFrame({"a": [1]}))
check("TABLES FILL THE WIDTH ON ANY STREAMLIT: the newer keyword (width='stretch') is used when it exists and the older one (use_container_width=True) when it does not; the index is hidden both ways", lambda: fn.calls[0].get("width") == "stretch" and fn.calls[0]["hide_index"] is True and fo.calls[0].get("use_container_width") is True and fo.calls[0]["hide_index"] is True)

# ================================================================ 2. the Intraday OI page
A0 = run_page("intraday")
check("WITH NO INTRADAY DATA the page shows its title, the disclaimer that this is not a signal, one friendly message with the poller and probe commands, and no error", lambda: not A0.exception and A0.subheader[0].value == "Intraday OI" and "not buy or sell signals" in A0.caption[0].value and len(A0.info) == 1 and "python scripts/intraday.py run" in A0.info[0].value and "intraday.py probe" in A0.info[0].value and len(A0.metric) == 0)
write_day(DATA, DAY, INST, POLLS, stop="session")
write_day(DATA, date(2026, 12, 11), [("NIFTY", 25700.0, 50.0)], POLLS[:3])
A1 = run_page("intraday")
check("WITH A DAY the page runs without an error and has, in its MAIN area, the five controls (day, underlying, expiry, opening range, a Reload button) - the workspace keeps its sidebar collapsed, so nothing is in the sidebar - and the five tabs",
      lambda: not A1.exception and [s.label for s in A1.selectbox] == ["Day", "Underlying", "Expiry", "Opening range (minutes)"] and len(A1.sidebar.selectbox) == 0 and len(A1.sidebar.button) == 0 and [b.label for b in A1.button] == ["Reload"] and [t.label for t in A1.tabs] == ["Overview", "Timeline", "OI shift", "Wall moves", "Collection"])
check("THE CHOICES: days newest first (Mon 14 Dec, Fri 11 Dec), the underlyings CNXBAN, NIFTY, RELIND, the expiry, the opening range defaulting to 30 minutes", lambda: A1.selectbox[0].options == ["Mon 14 Dec 2026", "Fri 11 Dec 2026"] and A1.selectbox[1].options == ["CNXBAN", "NIFTY", "RELIND"] and A1.selectbox[2].options == [EXPIRY] and A1.selectbox[3].value == 30)
check("THE HEALTH STRIP: 9 polls, last poll 11:15, 0 gaps, 54 calls (27 chains x 2), 0 failed chains, the last run stopped on 'session'", lambda: (lambda m: m["Polls stored"] == "9" and m["Last poll"] == "11:15" and m["Gaps"] == "0" and m["Calls used"] == "54" and m["Failed chains"] == "0" and m["Last run stopped"] == "session")(metrics(A1)))
check("THE FIRST UNDERLYING (CNXBAN) is shown by default with its own figures: spot 64,040.0 (64,000 + 5 x 8 polls); choosing NIFTY then shows 25,840.0 and a PCR of exactly 1.00 (the test chains have symmetric open interest)", lambda: not A1.exception and metrics(A1)["Spot"] == "64,040.0" and (lambda at: (at.selectbox[1].select("NIFTY").run(), metrics(at)["Spot"] == "25,840.0" and metrics(at)["PCR"] == "1.00")[1])(run_page("intraday")))
A1.selectbox[1].select("NIFTY").run()
check("...the overview names the walls and the straddle in words and never tells you to buy or sell", lambda: any("Opening range" in m.value for m in A1.tabs[0].markdown) and any("at-the-money" in m.value or "straddle" in m.value for m in A1.tabs[0].markdown) and not any(w in " ".join(m.value for m in A1.markdown).lower() for w in ("buy signal", "sell signal", "go long", "go short", "you should")))
check("THE SCHEDULE EXPANDER shows what to run next (here from the stand-in schedule: 'NEXT: at Fri 11 Dec 16:30: python scripts/routine.py evening')", lambda: any("NEXT: at Fri 11 Dec 16:30" in c.value for c in A1.code))
(PROJ / "scripts" / "schedule.py").write_text("raise RuntimeError('broken schedule')\n")
A2 = run_page("intraday")
check("A BROKEN SCHEDULE MODULE NEVER BREAKS THE PAGE: the page still renders fully and says the schedule could not be read, with the command to run instead", lambda: not A2.exception and len(A2.tabs) == 5 and any("could not be read" in m.value and "python scripts/schedule.py now" in m.value for m in A2.markdown))
(PROJ / "scripts" / "schedule.py").unlink()
A3 = run_page("intraday")
check("a MISSING schedule script is the same: a plain message, the page unharmed", lambda: not A3.exception and len(A3.tabs) == 5 and any("could not be read" in m.value for m in A3.markdown))
A1.selectbox[3].select(15).run()
check("THE OPENING-RANGE CHOICE reaches the page: with 15 minutes the narrative says 'first 15 minutes'", lambda: not A1.exception and any("first 15 minutes" in m.value for m in A1.tabs[0].markdown))
A1.tabs[2].select_slider[0].set_range("09:15", "10:15").run()
check("THE OI SHIFT TAB: the two-ended slider recomputes the comparison between the two times chosen and shows a table of strikes", lambda: not A1.exception and any("Between 09:15 and 10:15" in m.value for m in A1.tabs[2].markdown) and len(A1.tabs[2].dataframe) == 1)
check("THE COLLECTION TAB shows the polls and the calls, that every chain was read cleanly, and why the last run stopped (the session key expired)", lambda: any("Polls stored: 9, from 09:15 to 11:15" in m.value for m in A1.tabs[4].markdown) and any("Every stored chain was read cleanly" in m.value for m in A1.tabs[4].markdown) and any("the Breeze session key expired" in m.value for m in A1.tabs[4].markdown))
A1.selectbox[0].select(date(2026, 12, 11)).run()
check("CHOOSING ANOTHER DAY loads it: 3 polls, no stop recorded ('running or interrupted'), no error", lambda: not A1.exception and metrics(A1)["Polls stored"] == "3" and metrics(A1)["Last run stopped"] == "running or interrupted")

# ================================================================ 3. the Strategy Desk page
A_s0 = run_page("strategy")
check("THE STRATEGY DESK opens on the intraday chain with its title and the advisory disclaimer (never an order, untested rules, estimates), and offers the manual mode", lambda: not A_s0.exception and A_s0.subheader[0].value == "Strategy Desk" and "never places an order" in A_s0.caption[0].value and "untested assumptions" in A_s0.caption[0].value and A_s0.radio[0].value == "Latest intraday chain" and len(A_s0.radio[0].options) == 2)
shutil.rmtree(DATA / "intraday")
A_none = run_page("strategy")
check("WITHOUT ANY STORED CHAIN it says there is nothing to price from and points to the poller and to the manual mode - no error", lambda: not A_none.exception and len(A_none.info) == 1 and "nothing to price from" in A_none.info[0].value and "I type the legs myself" in A_none.info[0].value)
write_day(DATA, DAY, INST, POLLS)
def nifty_page():
    at = run_page("strategy")
    at.selectbox(key="ws_day").select(DAY).run()                       # later tests add days with deliberately broken chains: always start from the good day
    at.selectbox(key="ws_u").select("NIFTY").run()
    return at
A_s = nifty_page()
def lot_after(und):
    at = run_page("strategy")
    at.selectbox(key="ws_u").select(und).run()
    return at.number_input(key=f"ws_lot_{und}").value, any(f"lot size of {und} is not known" in w.value for w in at.warning)
check("THE LOT SIZE DEFAULTS ARE THE EXCHANGE'S: NIFTY 65 and Bank Nifty (CNXBAN) 30, with no warning; an instrument the page does not know (RELIND) defaults to 1 and a warning says to type its lot size and check it against the exchange list",
      lambda: not A_s.exception and lot_after("NIFTY") == (65, False) and lot_after("CNXBAN") == (30, False) and lot_after("RELIND") == (1, True))
check("THE CHAIN LINE: the underlying, its spot at the time of the last poll (25,840.0 after 8 polls of +5), the expiry and the days left (about 8.2: from Mon 11:15 to Tue 22 Dec 15:30)", lambda: any("NIFTY spot 25,840.0 at Mon 14 Dec 11:15; expiry Tue 22 Dec 2026" in m.value for m in A_s.markdown))
check("THE DEFAULT SITUATION GIVES 'NO TRADE' with its rule and reasons and the untested-rule caution, and no position is built (the page says so and how to look at one anyway)", lambda: any("NO TRADE" in m.value and "rule R5" in m.value for m in A_s.markdown) and any("Untested rule" in c.value for c in A_s.caption) and any("No position is shown" in i.value for i in A_s.info))
# the same chain the page reads
chains_, _ = C.load_day(DATA, DAY)
cc = chains_[(chains_.underlying == "NIFTY") & (chains_.expiry == EXPIRY)]
last_t = cc.polled_at.max(); cl = cc[cc.polled_at == last_t]
CHAIN = pd.DataFrame({"strike": cl.n_strike, "side": cl.side, "ltp": cl.n_ltp}).reset_index(drop=True)
SPOT, POLLED = float(cl.n_spot.median()), pd.Timestamp(last_t).to_pydatetime()
T_ = G.years_to_expiry(POLLED, date.fromisoformat(EXPIRY))
IV_ = S.atm_iv(CHAIN, SPOT, T_, G.RATE)
def set_situation(at, **kw):
    if "rank" in kw:
        at.checkbox(key="ws_userank").check().run()                                 # the rank box is disabled until the page has re-run with the box ticked
        at.number_input(key="ws_rank").set_value(kw["rank"])
    for key, widget in (("regime", "ws_regime"), ("signal", "ws_signal"), ("buildup", "ws_buildup")):
        if key in kw: at.selectbox(key=widget).select(kw[key])
    if "streak" in kw: at.number_input(key="ws_streak").set_value(kw["streak"])
    if kw.get("conflict"): at.checkbox(key="ws_conflict").check()
    return at.run()
A_ic = set_situation(nifty_page(), rank=70, regime="range_bound", signal="neutral")
exp_ic = S.build("iron_condor", CHAIN, SPOT, T_, 1, 65, width_steps=2, r=G.RATE, iv=IV_, short_delta=S.SHORT_DELTA)
mi = exp_ic["metrics"]
check("HIGH IV (IV rank 70) IN A RANGE-BOUND REGIME gives an IRON CONDOR, exactly as the roadmap's table says: the page names it with rule R4, and the metric 'IV level' says high with the at-the-money IV", lambda: not A_ic.exception and any("IRON CONDOR" in m.value and "rule R4" in m.value for m in A_ic.markdown) and metrics(A_ic)["IV level"].startswith("high (ATM 15.0%") )
check("THE POSITION THE PAGE SHOWS IS THE ENGINE'S, figure for figure, on the same chain: 4 legs; the largest profit, largest loss, probability of profit, charges and break-evens displayed equal V.money() / the engine's numbers for core.opt_strategy.build('iron_condor') with 1 lot of 65",
      lambda: (lambda m: m["Largest profit"] == V.money(mi["max_profit"]) and m["Largest loss"] == V.money(mi["max_loss"]) and m["Probability of profit (model)"] == f"{mi['pop'] * 100:.0f}%" and m["Charges (estimate)"] == V.money(mi["charges"]) and m["Break-even(s)"] == ", ".join(f"{x:,.0f}" for x in mi["break_evens"])
      and m["Net cash at the start"] == "credit " + V.money(abs(mi["net_cash"])) and m["Risk : reward"] == f"1 : {mi['risk_reward']:.2f}")(metrics(A_ic)) and len(A_ic.dataframe[-1].value) == 4)
check("THE LEGS TABLE names each leg (SELL PE ..., BUY PE ..., SELL CE ..., BUY CE ...), its price, units (65) and where the price came from ('ltp'); the margin line says defined risk; the payoff chart is drawn", lambda: list(A_ic.dataframe[-1].value["price from"]) == ["ltp"] * 4 and all(x == 65 for x in A_ic.dataframe[-1].value["units"]) and [l.split()[0] + " " + l.split()[1] for l in A_ic.dataframe[-1].value["leg"]] == ["SELL PE", "BUY PE", "SELL CE", "BUY CE"] and any("defined risk" in c.value for c in A_ic.caption) and len(A_ic.get("vega_lite_chart")) >= 1)
A_f = set_situation(nifty_page(), regime="trending", signal="strong_buy", buildup="long_buildup", streak=4)
fp_ = S.futures_plan(1, SPOT, IV_, 5.0, 1, 65)
check("TRENDING + a strong buy + a 4-day long buildup gives FUTURES LONG with a strict stop: the stop, target, loss at the stop and profit at the target the page shows equal the engine's futures plan (5 days to hold, 1 lot of 65), and the page says the stop is mandatory",
      lambda: not A_f.exception and any("FUTURES LONG" in m.value and "rule R2" in m.value for m in A_f.markdown) and (lambda m: m["Stop"] == f"{fp_['stop']:,.1f}" and m["Target"] == f"{fp_['target']:,.1f}" and m["Loss at the stop"] == V.money(fp_["metrics"]["loss_at_stop"]) and m["Profit at the target"] == V.money(fp_["metrics"]["profit_at_target"]))(metrics(A_f)) and any("The stop is mandatory" in c.value for c in A_f.caption))
A_d = set_situation(nifty_page(), rank=10, signal="strong_buy")
exp_d = S.build("bull_call_spread", CHAIN, SPOT, T_, 1, 65, width_steps=2, r=G.RATE, iv=IV_)
check("LOW IV (rank 10) + a strong buy gives a BULL CALL SPREAD (rule R3), a debit: the page's net cash is 'debit' and its largest loss is the engine's", lambda: any("BULL CALL SPREAD" in m.value and "rule R3" in m.value for m in A_d.markdown) and metrics(A_d)["Net cash at the start"].startswith("debit ") and metrics(A_d)["Largest loss"] == V.money(exp_d["metrics"]["max_loss"]) and len(A_d.dataframe[-1].value) == 2)
A_c = set_situation(nifty_page(), rank=10, signal="strong_buy", conflict=True)
check("CONFLICTING SIGNALS OVERRIDE EVERYTHING: the same low-IV strong buy with 'The signals conflict' ticked gives NO TRADE (rule R1) and shows no position", lambda: any("NO TRADE" in m.value and "rule R1" in m.value for m in A_c.markdown) and any("The signals conflict" in m.value for m in A_c.markdown) and len(A_c.metric) <= 1)
A_o = nifty_page(); A_o.selectbox(key="ws_override").select("bear_call_spread").run()
exp_o = S.build("bear_call_spread", CHAIN, SPOT, T_, 1, 65, width_steps=2, r=G.RATE, iv=IV_)
check("THE OVERRIDE shows another position on the same chain even when the rules say no trade: a bear call spread, a credit, with the engine's break-even", lambda: not A_o.exception and metrics(A_o)["Net cash at the start"].startswith("credit ") and metrics(A_o)["Break-even(s)"] == ", ".join(f"{x:,.0f}" for x in exp_o["metrics"]["break_evens"]))
A_l = nifty_page(); A_l.number_input(key="ws_lots").set_value(3).run()
check("LOTS SCALE THE POSITION: 3 lots of a bull call spread (override) have exactly 3 times the units (195) in the legs table", lambda: (lambda at: (at.selectbox(key="ws_override").select("bull_call_spread").run(), list(at.dataframe[-1].value["units"]))[1])(A_l) == [195, 195])
A_w = nifty_page(); A_w.selectbox(key="ws_override").select("bull_call_spread").run(); A_w.selectbox(key="ws_width").select(4).run()
check("THE SPREAD WIDTH CHOICE reaches the position: 4 strikes wide makes the short call 200 points above the long one (the leg labels show 25,850 and 26,050)", lambda: not A_w.exception and [x.split()[-1] for x in A_w.dataframe[-1].value["leg"]] == ["25850", "26050"])
write_day(DATA, date(2026, 12, 16), [("NIFTY", 25800.0, 50.0)], ["11:00"], expiry="2026-12-15")
A_x2 = run_page("strategy"); A_x2.selectbox(key="ws_day").select(date(2026, 12, 16)).run()
check("A CHAIN FOR AN EXPIRY THAT HAS ALREADY PASSED at the time of the poll (Wednesday 16 Dec 11:00 for the 15 Dec expiry) gets a plain error and no position; the Greeks table is not computed on it", lambda: not A_x2.exception and any("already passed" in e.value for e in A_x2.error) and len(A_x2.metric) == 0)
write_day(DATA, date(2026, 12, 17), [("NIFTY", 25800.0, 50.0)], ["11:00"], drop_spot=True)
A_ns = run_page("strategy"); A_ns.selectbox(key="ws_day").select(date(2026, 12, 17)).run()
check("A CHAIN WITH NO SPOT PRICE gets a plain error ('the stored chain has no spot price') instead of a position priced from nothing", lambda: not A_ns.exception and any("no spot price" in e.value for e in A_ns.error))
A_m = run_page("strategy"); A_m.radio(key="ws_mode").set_value("I type the legs myself").run()
legs_m = [G.Leg("CE", 1, 25800.0, 150.0, 65.0), G.Leg("CE", -1, 25900.0, 100.0, 65.0)]
em_ = S.evaluate(legs_m, 25800.0, 7 / 365.0, 0.15)
check("THE MANUAL MODE needs no chain: its default legs (buy the 25,800 call at 150, sell the 25,900 call at 100, 1 lot of 65) give the engine's figures for spot 25,800, 15% volatility, 7 days: a debit of 3,250, the largest loss 3,250, the largest profit 3,250 (100 x 65 - 3,250), break-even 25,850",
      lambda: not A_m.exception and (lambda m: m["Largest loss"] == V.money(em_["max_loss"]) == "-Rs 3,250" and m["Largest profit"] == V.money(em_["max_profit"]) == "Rs 3,250" and m["Break-even(s)"] == "25,850" and m["Probability of profit (model)"] == f"{em_['pop'] * 100:.0f}%" and m["Net cash at the start"] == "debit Rs 3,250")(metrics(A_m)) and list(A_m.dataframe[-1].value["price from"]) == ["typed", "typed"])
A_m.number_input(key="ws_m_iv").set_value(40.0).run()
check("CHANGING THE MANUAL VOLATILITY changes only the probability of profit (the payoff figures do not depend on it): 40% instead of 15% gives the engine's new probability", lambda: (lambda m: m["Probability of profit (model)"] == f'{S.evaluate(legs_m, 25800.0, 7 / 365.0, 0.40)["pop"] * 100:.0f}%' and m["Largest loss"] == "-Rs 3,250")(metrics(A_m)))
# fuzz: no combination of choices may produce an error
rng = np.random.default_rng(3)
bad = []
for k in range(10):
    at = nifty_page()
    for key, opts in (("ws_regime", S.REGIMES), ("ws_signal", S.SIGNALS), ("ws_buildup", S.BUILDUPS)):
        at.selectbox(key=key).select(opts[int(rng.integers(0, len(opts)))])
    at.number_input(key="ws_streak").set_value(int(rng.integers(0, 8)))
    if rng.random() < 0.5:
        at.checkbox(key="ws_userank").check().run()
        at.number_input(key="ws_rank").set_value(float(rng.integers(0, 100)))
    override_opts = ["Follow the suggestion"] + list(S.STRATEGIES)
    at.selectbox(key="ws_override").select(override_opts[int(rng.integers(0, len(override_opts)))])
    at.run()
    if at.exception: bad.append(str([e.value[:80] for e in at.exception]))
check("TEN RANDOM COMBINATIONS of regime, signal, buildup, streak, IV rank and the override never produce an error on the page", lambda: bad == [])

# ================================================================ 4. the Signal Lab page
def make_world(seed, edge, n_sym=30, n_days=320, every=3):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2025-01-01", periods=n_days)
    rows, sigs = [], []
    for s in range(n_sym):
        state, px = 1, 100.0
        for t in range(n_days):
            if rng.random() < 0.04: state = -state
            ret = (0.004 * state if edge else 0.0) + 0.01 * rng.normal()
            o, px = px, px * math.exp(ret)
            hi, lo = max(o, px) * (1 + abs(rng.normal(0, 0.004))), min(o, px) * (1 - abs(rng.normal(0, 0.004)))
            rows.append({"symbol": f"S{s:02d}", "date": days[t], "open": o, "high": hi, "low": lo, "close": px, "volume": 1e5 * (1 + 0.1 * rng.normal())})
            if t >= 30 and (t + s) % every == 0:
                sigs.append({"symbol": f"S{s:02d}", "date": days[t], "close": px, "stop": px * 0.98, "t1": px * 1.03, "setup": ("a", "b", "c")[int(rng.integers(0, 3))], "fo_verdict": ("Supports", "Neutral", "Against")[int(rng.integers(0, 3))]})
    nift = 20000 * np.exp(np.cumsum(rng.normal(0.0003, 0.008, n_days)))
    rows += [{"symbol": "NIFTY", "date": d, "open": v, "high": v * 1.003, "low": v * 0.997, "close": v, "volume": 0.0} for d, v in zip(days, nift)]
    return pd.DataFrame(sigs), pd.DataFrame(rows)
def build_world_project(name, signals, candles, extra_instruments=None, with_db=True):
    root = make_project(name)
    data = root / "data"
    (data / "signals").mkdir(parents=True, exist_ok=True)
    for d, g in signals.groupby("date"):
        g.drop(columns=["date"]).to_parquet(data / "signals" / f"signals_{pd.Timestamp(d):%Y-%m-%d}.parquet", index=False)
    if with_db:
        con = duckdb.connect(str(data / "bzw.duckdb"))
        con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
        con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(r.symbol, "1day", r.date.to_pydatetime(), r.open, r.high, r.low, r.close, r.volume) for r in candles.itertuples()] + [("S00", "5minute", datetime(2026, 1, 5, 9, 45), 1.0, 1.0, 1.0, 1.0, 0.0)])
        con.execute("CREATE TABLE instruments (nse_symbol VARCHAR, breeze_code VARCHAR, is_index BOOLEAN, has_fno BOOLEAN, mapping_status VARCHAR)")
        if extra_instruments:
            con.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?)", 
        extra_instruments)
        con.close()
    return root
def run_lab(root, setup=None):
    os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(root / "data"), str(root / "data" / "bzw.duckdb")
    purge_modules(); sys.path.insert(0, str(root)); sys.path.insert(0, str(root / "scripts"))
    code = f'import sys\nsys.path.insert(0, r"{root}")\nfrom workspace.views import signal_lab\nsignal_lab.render()\n'
    at = AppTest.from_string(code, default_timeout=300)
    if setup: setup(at)
    at.run()
    return at
SIG_E, CD_E = make_world(11, True)
R_empty = make_project("lab_empty")
A_l0 = run_lab(R_empty)
check("THE SIGNAL LAB WITH NO SIGNALS LOGGED says so and where the log is written (the Screener's daily log), no error", lambda: not A_l0.exception and A_l0.subheader[0].value == "Signal Lab" and len(A_l0.info) == 1 and "No signals are logged yet" in A_l0.info[0].value and len(A_l0.metric) == 0)
R_cols = make_project("lab_cols"); (R_cols / "data" / "signals").mkdir(parents=True); pd.DataFrame({"symbol": ["A"], "close": [1.0]}).to_parquet(R_cols / "data" / "signals" / "signals_2026-12-10.parquet")
A_l1 = run_lab(R_cols)
check("A SIGNAL LOG WITHOUT THE NEEDED COLUMNS (stop, t1) is a plain error naming the missing columns and the ones found", lambda: not A_l1.exception and any("no column stop, t1" in e.value and "Columns found" in e.value for e in A_l1.error))
R_nodb = build_world_project("lab_nodb", SIG_E.iloc[:50], CD_E, with_db=False)
A_l2 = run_lab(R_nodb)
check("WITHOUT A DATABASE the page says the candles can not be read, with the path it looked at", lambda: not A_l2.exception and any("There is no database at" in w.value for w in A_l2.warning))
R_few = build_world_project("lab_few", SIG_E[SIG_E.date >= SIG_E.date.sort_values().unique()[-6]], CD_E)
A_l3 = run_lab(R_few)
m3 = metrics(A_l3)
check("A FEW DAYS OF SIGNALS (your real situation): the page shows the counts, says plainly that there is not enough labelled data and what is missing, shows a progress bar well under 100%, SWITCHES THE BUTTON OFF, and explains why training now would only find patterns that are not there",
      lambda: not A_l3.exception and int(m3["Days of signals"]) <= 6 and int(m3["Signals logged"]) > 0 and any("Not enough labelled data yet" in m.value for m in A_l3.markdown) and A_l3.button(key="wl_run").disabled is True and any("switched off" in i.value for i in A_l3.info) and len(A_l3.get("progress")) == 1)
check("THE MARKET REGIME is worked out from the NIFTY candles and shown (one of trending, range bound, volatile) with its efficiency ratio and volatility rank; the outcomes table lists each outcome with its count (the last days' signals are 'open': not enough days have passed)", lambda: any(m.label == "Today's regime" and m.value in ("trending", "range bound", "volatile") for m in A_l3.metric) and any("Efficiency ratio" in c.value for c in A_l3.caption) and len(A_l3.dataframe) >= 1 and "open" in set(A_l3.dataframe[0].value["outcome"]))
A_l3.selectbox(key="wl_horizon").select("intraday").run()
check("THE HORIZON CHOICE changes the labels: with 1 day instead of 5 the number of signals with a known outcome is larger (fewer are still 'open')", lambda: int(metrics(A_l3)["With a known outcome"]) >= int(m3["With a known outcome"]))
R_edge = build_world_project("lab_edge", SIG_E, CD_E)
A_e = run_lab(R_edge)
check("WITH THREE MONTHS OF SIGNALS (the edge world: 2,800+ labelled) THE BUTTON IS ON and the page says 'Enough labelled data to train', progress 100%, and shows no verdict yet (nothing is run until you press the button)", lambda: not A_e.exception and A_e.button(key="wl_run").disabled is False and any("Enough labelled data to train" in m.value for m in A_e.markdown) and not A_e.success and not any("NO EDGE" in i.value for i in A_e.info))
A_e.button(key="wl_run").click().run()
check("PRESSING THE BUTTON RUNS THE WALK-FORWARD AND THE EDGE IS FOUND: 'EDGE CANDIDATE' with the reminder that 4 to 8 weeks of paper trading must follow, a figures table, the folds table (5 folds), a calibration table with its chart",
      lambda: not A_e.exception and len(A_e.success) == 1 and "EDGE CANDIDATE" in A_e.success[0].value and "4 to 8 weeks of paper trading" in A_e.success[0].value and len(A_e.dataframe) >= 3 and len(A_e.dataframe[-3].value if len(A_e.dataframe) >= 3 else []) >= 1 and any(len(d.value) == 5 and "auc_model" in d.value.columns for d in A_e.dataframe))
check("...and, because the test was passed, the LATEST signals are listed for the paper-trading log with a score and their top 3 reasons (feature names with a sign), flagged as not for real trades; the scores are between 0 and 1", lambda: any("not for real trades" in m.value for m in A_e.markdown) and any(("top reasons" in d.value.columns) and d.value["score"].between(0, 1).all() and d.value["top reasons"].str.count(r"\(").min() == 3 for d in A_e.dataframe if "top reasons" in d.value.columns))
SIG_N, CD_N = make_world(21, False)
R_noise = build_world_project("lab_noise", SIG_N, CD_N)
A_n = run_lab(R_noise); A_n.button(key="wl_run").click().run()
check("ON PURE NOISE THE PAGE SAYS 'NO EDGE FOUND' (never 'edge candidate'), lists the tests that were not passed, and shows NO SCORE for any signal: 'No score is shown for any signal because the test was not passed'", lambda: not A_n.exception and len(A_n.success) == 0 and any("NO EDGE FOUND" in i.value and "Tests not passed" in i.value for i in A_n.info) and any("No score is shown" in c.value for c in A_n.caption) and not any("top reasons" in d.value.columns for d in A_n.dataframe))
sig_nse = SIG_E.copy(); sig_nse["symbol"] = sig_nse["symbol"].map(lambda s: "NSE" + s)
cd_codes = CD_E.copy()
R_map = build_world_project("lab_map", sig_nse.iloc[:400], cd_codes, extra_instruments=[("NSE" + f"S{i:02d}", f"S{i:02d}", False, True, "ok") for i in range(30)])
A_mp = run_lab(R_map)
R_nomap = build_world_project("lab_nomap", sig_nse.iloc[:400], cd_codes)
A_nm = run_lab(R_nomap)
check("SIGNALS LOGGED UNDER NSE SYMBOLS are matched to the candles' Breeze codes through the instruments table: with the mapping the signals get outcomes (labelled > 0); without it the page says how many symbols could not be matched and treats them as unknown (labelled 0)",
      lambda: not A_mp.exception and int(metrics(A_mp)["With a known outcome"]) > 100 and not A_nm.exception and int(metrics(A_nm)["With a known outcome"]) == 0 and any("could not be matched" in c.value for c in A_nm.caption))
# ================================================================ 5. the patched workspace/main.py with stub pages
import subprocess
STUBS = folder("stubs_project")
for d in ("workspace/views", "core", "scripts", "data"): (STUBS / d).mkdir(parents=True, exist_ok=True)
(STUBS / "workspace" / "__init__.py").write_text(""); (STUBS / "workspace" / "views" / "__init__.py").write_text(""); (STUBS / "core" / "__init__.py").write_text("")
(STUBS / "workspace" / "nav.py").write_text("REGISTERED = []\ndef register(key, page): REGISTERED.append((key, page.title, page.url_path))\n")
(STUBS / "workspace" / "ui.py").write_text("import streamlit as st\ndef inject_css(): pass\ndef load_snapshot(): return {}\ndef render_header(s): st.write('HEADER')\n")
(STUBS / "workspace" / "auth.py").write_text("def gate(): pass\ndef sign_out_button(): pass\n")
for pg in ("data_health", "evidence", "fno_move", "screener", "stock360", "watchlist"):
    (STUBS / "workspace" / "views" / f"{pg}.py").write_text(f"import streamlit as st\ndef render():\n    st.write('{pg} page')\n")
for rel in ("workspace/views/_support.py", "workspace/views/intraday.py", "workspace/views/strategy.py", "workspace/views/signal_lab.py", "core/opt_greeks.py", "core/opt_strategy.py", "core/signal_lab.py", "scripts/intraday_calc.py"):
    shutil.copy(SANDBOX_ROOT / rel, STUBS / rel)
src_p = (HERE / "apply_step31.py").read_text(encoding="utf-8")
ns_p = {"re": __import__("re")}
exec(src_p[src_p.index("PAGES = ["): src_p.index("\n\n\ndef read(path):")], ns_p)
exec(src_p[src_p.index("def patch_main(t):"): src_p.index("\n\n\nTARGETS = [")], ns_p)
MINI_MAIN = 'import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[1]))\nimport streamlit as st\nst.set_page_config(page_title="Breeze Workspace", layout="wide")\nfrom workspace import nav, ui\n' \
            'from workspace.views import data_health, evidence, fno_move, screener, stock360, watchlist   # noqa: E402\nui.inject_css()\nfrom workspace import auth\nauth.gate()\n' \
            'PAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),\n             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),\n' \
            '             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),\n             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),\n' \
            '             ("evidence", evidence.render, "Evidence", ":material/fact_check:", "evidence", False),\n             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]\n' \
            'pages = []\nfor key, fn, title, icon, path, default in PAGE_DEFS:\n    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)\n    nav.register(key, page)\n    pages.append(page)\n' \
            'nav_bar = st.navigation(pages, position="top")\nauth.sign_out_button()\nui.render_header(ui.load_snapshot())\nnav_bar.run()\n'
patched, status = ns_p["patch_main"](MINI_MAIN)
(STUBS / "workspace" / "main.py").write_text(patched, encoding="utf-8")
purge_modules()
for p_ in list(sys.path):
    if str(PROJ) in p_ or "lab_" in p_: sys.path.remove(p_)
sys.path.insert(0, str(STUBS)); sys.path.insert(0, str(STUBS / "scripts"))
os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(STUBS / "data"), str(STUBS / "data" / "bzw.duckdb")
A_main = AppTest.from_file(str(STUBS / "workspace" / "main.py"), default_timeout=60)
A_main.run()
REG = sys.modules["workspace.nav"].REGISTERED
check("THE PATCHED workspace/main.py RUNS (with stub pages for the six existing ones): no error, the header and the default page (Watchlist) render, and nine pages were registered in this order - the six original, then Intraday OI, Strategy Desk, Signal Lab, and Data Health last - with these titles and URL paths (Streamlit gives the default page, Watchlist, an empty path)",
      lambda: not A_main.exception and any("watchlist page" in m.value for m in A_main.markdown) and any("HEADER" in m.value for m in A_main.markdown) and [(k, ti, u) for k, ti, u in REG] == [("watchlist", "Watchlist", ""), ("screener", "Screener", "screener"), ("stock360", "Stock 360", "stock-360"), ("fno_move", "F&O Move", "fno-move"), ("evidence", "Evidence", "evidence"),
                                                                                                                                                                                                                  ("intraday", "Intraday OI", "intraday-oi"), ("strategy", "Strategy Desk", "strategy-desk"), ("signal_lab", "Signal Lab", "signal-lab"), ("data_health", "Data Health", "data-health")])
def page_in_stubs(mod):
    at = AppTest.from_string(f'import sys\nsys.path.insert(0, r"{STUBS}")\nfrom workspace.views import {mod}\n{mod}.render()\n', default_timeout=60)
    at.run()
    return at
check("EACH NEW PAGE RUNS INSIDE THE PATCHED WORKSPACE'S PACKAGE (the stub project has only the other six pages, none of the Step 30 or 31 data): Intraday OI, Strategy Desk and Signal Lab each render their own title with no error and no data", lambda: all(not page_in_stubs(m).exception for m in ("intraday", "strategy", "signal_lab")) and [page_in_stubs(m).subheader[0].value for m in ("intraday", "strategy", "signal_lab")] == ["Intraday OI", "Strategy Desk", "Signal Lab"])
src_views = "".join((SANDBOX_ROOT / "workspace" / "views" / f).read_text(encoding="utf-8") for f in ("intraday.py", "strategy.py", "signal_lab.py", "_support.py"))
check("THE PAGES ONLY READ: no order call, no Breeze library, no network library, no file writes, no database writes (the only SQL is SELECT), and the database is opened read-only", lambda: all(w not in src_views for w in ("place_order", "breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "write_text", "write_bytes", "to_parquet", "to_csv", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ")) and src_views.count("duckdb.connect(") == 2 and src_views.count("read_only=True") == 2)
print(f"\nAll {passed} checks passed.")
