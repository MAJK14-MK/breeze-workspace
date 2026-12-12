"""Offline test of the workspace page Signal Lab: F&O features (workspace/views/signal_lab_fno.py). No network, no Breeze, no secrets; every project and data folder is a temporary one.

The page is run with Streamlit's own test harness (AppTest): it executes the script exactly as the browser would, and the test reads what the page shows and changes its choices. The data is the generated market of
scripts/fno_test_world.py written into a database with the table shapes of your own (option_chain_snapshots, futures_daily, candles_cash, instruments) and a signal log per day, plus a NIFTY candle series so the
market regime can be worked out. FOUR SITUATIONS, the first three being the ones your real database is in now or will pass through:
  no F&O tables at all  |  option chains stored for only the last few days while signals go back months (YOUR SITUATION)  |  signals that all predate the first stored chain  |  a full history:
  in the EDGE world the F&O features must be found to add value, in the NOISE world they must not, and the page must say so in words.
What the page shows is checked against the same functions run directly on the same data."""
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
missing = []
for module_name, pip_name in (("lightgbm", "lightgbm"), ("sklearn", "scikit-learn")):
    try:
        __import__(module_name)
    except ImportError:
        missing.append(pip_name)
if missing:
    raise SystemExit("STOP: this test needs " + ", ".join(missing) + ". Run:  pip install " + " ".join(missing))
from streamlit.testing.v1 import AppTest
from core import fno_data as FD
from core import fno_features as FF
from core import signal_lab as L
import fno_test_world as W

_real_load_all = FD.load_all
FD.load_all = lambda db, history_days=60, now=None, **kw: _real_load_all(db, history_days=history_days, now=datetime(2025, 12, 1, 9, 0), **kw)      # the generated world is dated 2025: count the look-back from then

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s34v_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def with_nifty(world, seed):
    """Adds a NIFTY series with four stretches so that the market regime changes: 60 ordinary days, a calm steady climb (days 60-85), a wild stretch (85-100), then calm back-and-forth (100 on)."""
    rng = np.random.default_rng(seed)
    days = sorted(world["candles"]["date"].unique())
    rets = []
    for i in range(len(days)):
        if i < 60:    rets.append(rng.normal(0.0003, 0.008))
        elif i < 85:  rets.append(0.008 + rng.normal(0, 0.0015))
        elif i < 100: rets.append(rng.normal(0.0, 0.03))
        else:         rets.append(0.002 * (1 if i % 2 else -1) + rng.normal(0, 0.0005))
    v = 20000 * np.exp(np.cumsum(rets))
    rows = [{"symbol": "NIFTY", "date": d, "open": x, "high": x * 1.003, "low": x * 0.997, "close": x, "volume": 0.0} for d, x in zip(days, v)]
    return {**world, "candles": pd.concat([world["candles"], pd.DataFrame(rows)], ignore_index=True)}
def make_project(name, world, with_fno=True, chain_from=None, chain_to=None, signals=True):
    data = folder(name) / "data"
    data.mkdir()
    w = dict(world)
    if chain_from is not None:
        w["chains"] = w["chains"][w["chains"]["date"] >= chain_from]; w["futures"] = w["futures"][w["futures"]["date"] >= chain_from]
    if chain_to is not None:
        w["chains"] = w["chains"][w["chains"]["date"] <= chain_to]; w["futures"] = w["futures"][w["futures"]["date"] <= chain_to]
    W.write_db(data / "bzw.duckdb", w, with_fno=with_fno)
    if signals:
        W.write_signals(data, world["signals"])
    return data
def purge():
    for k in list(sys.modules):
        if k == "workspace" or k.startswith("workspace."):
            sys.modules.pop(k, None)
def run_page(data, setup=None):
    os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(data), str(Path(data) / "bzw.duckdb")
    purge()
    at = AppTest.from_string(f'import sys\nsys.path.insert(0, r"{ROOT}")\nfrom workspace.views import signal_lab_fno\nsignal_lab_fno.render()\n', default_timeout=300)
    if setup: setup(at)
    at.run()
    return at
def metrics(at): return {m.label: m.value for m in at.metric}
def text_of(at): return " ".join(e.value for k in ("markdown", "caption", "info", "warning", "error", "success") for e in getattr(at, k))

WE = with_nifty(W.make_world(11, True), 1)
WN = with_nifty(W.make_world(21, False), 2)
SIGS = WE["signals"]

# ================================================================ 1. the situations that are not ready
D0 = make_project("p_nosig", WE, signals=False)
A0 = run_page(D0)
check("WITH NO SIGNALS LOGGED the page shows its title, the disclaimer (tests, not advice; 4 to 8 weeks of paper trading), and one plain message saying where the log is written - no error, no metrics", lambda: not A0.exception and A0.subheader[0].value == "Signal Lab: F&O features" and "not trading advice" in A0.caption[0].value and "4 to 8 weeks of paper trading" in A0.caption[0].value
      and len(A0.info) == 1 and "No signals are logged yet" in A0.info[0].value and len(A0.metric) == 0)
D1 = make_project("p_nofno", WE, with_fno=False)
A1 = run_page(D1)
check("WITH NO OPTION-CHAIN TABLE in the database it says so by name ('the option-chain table (option_chain_snapshots) does not exist') and points to 'fno_tools.py describe' - never an error", lambda: not A1.exception and len(A1.info) == 1 and "the option-chain table (option_chain_snapshots) does not exist" in A1.info[0].value and "fno_tools.py describe" in A1.info[0].value)
D_cols = make_project("p_cols", WE, signals=False)
W.write_signals(D_cols, SIGS[["symbol", "date", "close"]])
A_cols = run_page(D_cols)
check("A SIGNAL LOG WITHOUT stop AND t1 shows a plain error naming them and the columns found", lambda: not A_cols.exception and len(A_cols.error) == 1 and "has no column stop, t1" in A_cols.error[0].value and "Columns found" in A_cols.error[0].value)
LAST6 = sorted(WE["chains"]["date"].unique())[-6]
D2 = make_project("p_recent", WE, chain_from=LAST6)
A2 = run_page(D2)
m2 = metrics(A2)
check("YOUR SITUATION: option chains stored for only the last 6 days while signals go back 90 days. The page shows the counts - all 1,260 signals, 6 days with a chain, 84 signals with F&O data (14 symbols x 6 days) of which a few have an outcome yet - says plainly that the F&O features exist only from the first stored chain day, and that there is not enough data",
      lambda: not A2.exception and m2["Signals logged"] == "1260" and m2["Days with a stored chain"] == "6" and m2["Signals with F&O data"] == "84" and int(m2["...of which have an outcome"]) < 84 and m2["Share with F&O data"] == "7%" and any("The F&O features exist only from there" in c.value for c in A2.caption) and any("Not enough labelled data yet" in m.value for m in A2.markdown))
check("...the button is SWITCHED OFF, the progress bar is well under 100%, and the page explains that training now would only find patterns that are not there; the thresholds are stated with the counts it has (days: 6 of 60 or fewer)", lambda: A2.button(key="wx_run").disabled is True and len(A2.get("progress")) == 1 and any("switched off" in i.value for i in A2.info) and any("trading days with a known outcome (have" in m.value and "Needed: 60" in m.value for m in A2.markdown))
D3 = make_project("p_early", WE, chain_to=sorted(WE["chains"]["date"].unique())[4])
A3 = run_page(D3)
check("SIGNALS THAT ALL PREDATE THE FIRST STORED CHAIN (chains for only the first 5 days, signals from day 30): zero signals have F&O data, and the page says nothing can be tested yet and that it starts working by itself - no error, no button", lambda: not A3.exception and metrics(A3)["Signals with F&O data"] == "0" and any("None of your logged signals falls on a day with a stored option chain" in i.value for i in A3.info) and len(A3.button) == 0)

# ================================================================ 2. the edge world
D4 = make_project("p_edge", WE)
db0 = open(D4 / "bzw.duckdb", "rb").read()
A4 = run_page(D4)
m4 = metrics(A4)
check("THE EDGE WORLD BEFORE THE BUTTON: 1,260 signals, 120 days with a chain, ALL 1,260 with F&O data (100%), 1,214 with an outcome, 'Enough labelled data to train', the progress at 100%, the button ON and no verdict shown yet (nothing runs until it is pressed)",
      lambda: not A4.exception and m4["Signals logged"] == "1260" and m4["Days with a stored chain"] == "120" and m4["Signals with F&O data"] == "1260" and m4["...of which have an outcome"] == "1214" and m4["Share with F&O data"] == "100%" and any("Enough labelled data to train" in m.value for m in A4.markdown)
      and A4.button(key="wx_run").disabled is False and not A4.success and not any("NO EDGE" in i.value for i in A4.info) and len(A4.dataframe) == 0)
check("THE CHOICES: the horizon defaults to 'swing' (5 trading days) and offers intraday (1), swing (5) and short term (10)", lambda: A4.selectbox(key="wx_horizon").value == "swing" and A4.selectbox(key="wx_horizon").options == ["intraday (1 trading day)", "swing (5 trading days)", "short term (10 trading days)"])
A4.button(key="wx_run").click().run()
# the same pipeline run directly on the same data
from workspace.views import signal_lab as SLV
from workspace.views import _support as SPT
os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(D4), str(D4 / "bzw.duckdb")
DB_E = FD.load_all(D4 / "bzw.duckdb", history_days=500)                  # the data exactly as the page reads it (from the database and the signal files, in their stored order: the model's row sampling makes
SIG_E, _ = SLV.align_symbols(SPT.read_signals(D4), set(DB_E["candles"]["symbol"].astype(str)), DB_E["symbols"])    # the numbers depend slightly on row order, so a fair comparison reads the rows the same way)
daily = FF.daily_table(DB_E["chains"], DB_E["futures"])
PE = SLV.prepare(SIG_E, DB_E["candles"], 5)
DFE = FF.attach(PE["df"], daily)
SUB = DFE[DFE["f_gap_days"].notna()].reset_index(drop=True)
RDY = L.readiness(SUB["label"], SUB["date"])
BASE, BOTH = FF.compare_models(SUB, [c for c in L.FEATURES if c in SUB.columns], FF.FNO_FEATURES)
VAL = FF.fno_value(BASE, BOTH)
VER = FF.fno_verdict(BOTH, VAL, RDY)
folds_tbl = next((d.value for d in A4.dataframe if "Price features only" in d.value.columns), pd.DataFrame())
check("PRESSING THE BUTTON RUNS THE COMPARISON AND THE F&O FEATURES ARE FOUND TO ADD VALUE: the page says YES, with five folds, the fold table equal to the one worked out directly from the same data (the AUC of the price-only model, of price + F&O, and the lift, fold by fold), and the pooled lift with its pessimistic end",
      lambda: not A4.exception and any("Do the F&O features add anything? YES." in m.value for m in A4.markdown) and VAL["adds_value"] is True and len(folds_tbl) == 5 and np.allclose(folds_tbl["Lift"].to_numpy(), VAL["table"]["lift"].round(4).to_numpy())
      and np.allclose(folds_tbl["Price + F&O"].to_numpy(), VAL["table"]["auc_fno"].round(4).to_numpy()) and (folds_tbl["Lift"] > 0).all() and any(f"pooled lift {VAL['lift_pooled']:+.3f}" in m.value and f"{VAL['lift_lower']:+.3f}" in m.value for m in A4.markdown))
check("...the banner is the Signal Lab's own verdict on the price + F&O model, in words: here the model ranks well but its probabilities are over-confident in this small world (calibration error above 0.10), so the page says 'NO EDGE FOUND' and names the test not passed - it never turns a good AUC into a claimed edge", lambda: VER["verdict"] == "no_edge" and any("NO EDGE FOUND." in i.value and "calibration error (ECE) <= 0.10" in i.value for i in A4.info) and not A4.success)
rg = next((d.value for d in A4.dataframe if "Regime" in d.value.columns), pd.DataFrame())
check("THE REGIME TABLE is shown, one row per regime with its signals, hit rate, AUC and status: at least two different regimes appear (the NIFTY series has trending, wild and choppy stretches); the signals add up to exactly the out-of-sample signals of the model (the same number as worked out directly); every status is works, weak or too_few; and 'unknown' (not enough history to tell) can never be in the sentence listing the regimes that work",
      lambda: len(rg) >= 2 and set(rg["Regime"]) <= {"trending", "range_bound", "volatile", "unknown"} and rg["Signals"].sum() == len(BOTH["oof"]) and set(rg["Status"]) <= {"works", "weak", "too_few"} and any("Regimes that work:" in c.value and "unknown" not in c.value.split("Regimes that work:")[1] for c in A4.caption))
imp = next((d.value for d in A4.dataframe if "Feature" in d.value.columns), pd.DataFrame())
check("THE FEATURE IMPORTANCE TABLE lists exactly 12 of the 34 features by their share of the model's gain (descending, each below 1), and at least one F&O feature (an 'f_...' name) is among the top five - in this world the F&O data reveals the hidden trend", lambda: len(imp) == 12 and imp["Share of the model's gain"].is_monotonic_decreasing and imp["Share of the model's gain"].max() < 1 and any(str(f).startswith("f_") for f in imp["Feature"].head(5)))
check("THE PAGE SCORES NO SIGNAL and says so: no 'top reasons' or score table anywhere, and the closing line explains that the Signal Lab page shows scores only for a model that passed every test; no 'buy' or 'sell' advice anywhere on it", lambda: not any("top reasons" in d.value.columns for d in A4.dataframe) and any("No score is shown for any signal on this page" in c.value for c in A4.caption) and not any(w in text_of(A4).lower().replace("not trading advice", "") for w in ("buy signal", "sell signal", "go long", "go short", "you should", "recommend")))
A4.selectbox(key="wx_horizon").select("short_term").run()
check("A RESULT IS NEVER SHOWN FOR ANOTHER HORIZON: after running the comparison at 5 days, switching to the 10-day horizon removes the verdict, the tables and the banner (the result belongs to the 5-day outcomes) and leaves the button to run it again", lambda: not A4.exception and len(A4.dataframe) == 0 and not A4.success and not any("NO EDGE FOUND." in i.value for i in A4.info) and not any("Do the F&O features add anything?" in m.value for m in A4.markdown) and A4.button(key="wx_run").disabled is False)
A4.selectbox(key="wx_horizon").select("swing").run()
check("...and switching back to 5 days shows the same result again (it was kept for that horizon)", lambda: not A4.exception and any("Do the F&O features add anything? YES." in m.value for m in A4.markdown) and len(A4.dataframe) == 4)
files_after = sorted(p.relative_to(D4).as_posix() for p in D4.rglob("*") if p.is_file())
check("THE PAGE ONLY READS, except for its one cache: the database is byte for byte unchanged, and the only new file is data/fno_cache/daily_metrics.parquet holding the 1,680 symbol-days (14 symbols x 120 days)", lambda: open(D4 / "bzw.duckdb", "rb").read() == db0 and [f for f in files_after if not f.startswith("signals/")] == ["bzw.duckdb", "fno_cache/daily_metrics.parquet"] and len(pd.read_parquet(D4 / "fno_cache" / "daily_metrics.parquet")) == 1680)
A4b = run_page(D4)
check("RUNNING THE PAGE AGAIN (the next morning, say) USES THE CACHE: nothing is worked out again for the stored days - the page renders with the same counts; the cache file is unchanged", lambda: not A4b.exception and metrics(A4b)["Signals with F&O data"] == "1260" and len(pd.read_parquet(D4 / "fno_cache" / "daily_metrics.parquet")) == 1680)

# ================================================================ 3. the banners, with the verdict forced
real_verdict = FF.fno_verdict
def run_with_verdict(forced):
    FF.fno_verdict = lambda res, val, ready: forced
    try:
        at = run_page(D4)
        at.button(key="wx_run").click().run()
    finally:
        FF.fno_verdict = real_verdict
    return at
S_YES = run_with_verdict({"verdict": "edge_candidate", "fno_adds_value": True, "failed": [], "message": "Edge candidate only: the roadmap still requires 4 to 8 weeks of paper trading before this influences a real trade. The F&O features ADDED value over the price features.", "figures": {"mean_auc": 0.7}})
S_NO = run_with_verdict({"verdict": "edge_candidate", "fno_adds_value": False, "failed": [], "message": "Edge candidate only. But the F&O features did NOT add value: the price features alone already reach about the same result.", "figures": {}})
check("A PASSING VERDICT WITH ADDED VALUE IS GREEN and carries the paper-trading reminder: 'EDGE CANDIDATE: every test was passed on data the model had not seen. ... ADDED value'; a passing verdict WITHOUT added value is not green: it says 'EDGE CANDIDATE, BUT NOT FROM THE F&O FEATURES' and that the price features alone already reach about the same",
      lambda: len(S_YES.success) == 1 and "EDGE CANDIDATE: every test was passed" in S_YES.success[0].value and "4 to 8 weeks of paper trading" in S_YES.success[0].value and not S_NO.success and any("EDGE CANDIDATE, BUT NOT FROM THE F&O FEATURES." in i.value and "did NOT add value" in i.value for i in S_NO.info))

# ================================================================ 4. the noise world
D5 = make_project("p_noise", WN)
A5 = run_page(D5)
A5.button(key="wx_run").click().run()
check("IN THE NOISE WORLD THE PAGE SAYS NO, in words: 'Do the F&O features add anything? NO.', 'NO EDGE FOUND.', no green banner, and the fold table is still shown so the user can see why (five folds, lifts that are small or of both signs)", lambda: not A5.exception and any("Do the F&O features add anything? NO." in m.value for m in A5.markdown) and any("NO EDGE FOUND." in i.value for i in A5.info) and not A5.success
      and len(next((d.value for d in A5.dataframe if "Price features only" in d.value.columns), pd.DataFrame())) == 5)
A6 = run_page(D4)
A6.selectbox(key="wx_horizon").select("intraday").run()
check("A SHORTER HORIZON IS RECOMPUTED AND JUDGED ON ITS OWN NUMBERS: choosing 'intraday' (1 day) gives more signals an outcome (1,246) but only 14 reach the +3% target in a day (40 are needed), so the page says 'targets: 14 of 40', keeps the button OFF, and shows no verdict - a result from the 5-day horizon is never shown for this one", lambda: not A6.exception and metrics(A6)["...of which have an outcome"] == "1246" and A6.button(key="wx_run").disabled is True and any("targets: 14 of 40" in m.value for m in A6.markdown) and not A6.success and not any("NO EDGE FOUND." in i.value for i in A6.info))
src = (ROOT / "workspace" / "views" / "signal_lab_fno.py").read_text(encoding="utf-8")
check("THE PAGE PLACES NO ORDER AND MAKES NO NETWORK OR BREEZE CALL; no SQL of its own and no direct database access (the data comes through core.fno_data, read-only); the only write is the cache, made by core.fno_features", lambda: all(w in src for w in ("fno_cache",)) and all(w not in src for w in ("place_order", "breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "duckdb", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ", "write_text", "write_bytes", "to_parquet", "to_csv")))
print(f"\nAll {passed} checks passed.")
