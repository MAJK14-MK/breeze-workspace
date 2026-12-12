"""Offline test of the workspace page Stops & VWAP (workspace/views/stops_vwap.py). No network, no Breeze, no database, no secrets; every data folder is a temporary one.

The page is run with Streamlit's own test harness (AppTest): it executes the script exactly as the browser would, and the test reads what the page shows and changes its choices. The page gets its implied volatility
and spot from your F&O loaders (workspace/views/_fno.py); here those three functions are replaced INSIDE THE TEST SCRIPT by doubles that return a small overview (NIFTY at 25,800 with an ATM IV of 15%, UP at 104
with 20%, NOIV with no IV) or fail in each way they can (no database, a locked database, no chains, an empty overview, a surprise), so what is tested is the page, not your loaders. The VWAP tab reads real files
written with core/vwap.py. What the page shows is compared with core/stops.py and core/vwap.py run directly on the same numbers, and those are themselves checked by hand in their own tests."""
import math
import os
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(HERE))
from streamlit.testing.v1 import AppTest
from core import stops as ST
from core import vwap as V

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
def close(a, b, tol=1e-9): return a is not None and b is not None and abs(a - b) <= tol
TMP = Path(tempfile.mkdtemp(prefix="bzw_s35p_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p

SCRIPT = '''import sys
sys.path.insert(0, r"@ROOT@")
import pandas as pd
import streamlit as st
from pathlib import Path
from workspace.views import _fno
MODE = "@MODE@"
OV = pd.DataFrame({"symbol": ["NIFTY", "UP", "NOIV"], "spot": [25800.0, 104.0, 50.0], "atm_iv": [0.15, 0.20, float("nan")]})
_fno.database = lambda: (Path(r"@DB@"), 1)
def _load(p, m, h=60):
    if MODE == "loaderr": return {"error": "another program has the database open (the workspace, or a script). Close it and try again.", "chains": pd.DataFrame()}
    if MODE == "nochains": return {"error": None, "chains": pd.DataFrame({"date": pd.to_datetime([])})}
    return {"error": None, "chains": pd.DataFrame({"date": pd.to_datetime(["2026-12-11", "2026-12-14"])})}
def _overview(p, m, asof, h=60):
    if MODE == "boom": raise KeyError("SECRET-TOKEN")
    if MODE == "emptyov": return OV.iloc[0:0], ["No option chain is stored for 14 Dec 2026."]
    st.session_state["asof"] = asof
    return OV, []
_fno.load = _load
_fno.overview = _overview
from workspace.views import stops_vwap
stops_vwap.render()
'''
def purge():
    for k in list(sys.modules):
        if k == "workspace" or k.startswith("workspace."):
            sys.modules.pop(k, None)
def run_page(mode="ok", data=None, db_exists=True, setup=None):
    data = Path(data) if data else folder("data_" + mode)
    db = data / "bzw.duckdb"
    if db_exists and not db.exists(): db.write_bytes(b"x")
    if not db_exists and db.exists(): db.unlink()
    os.environ["BZW_DATA"], os.environ["BZW_DB"] = str(data), str(db)
    purge()
    at = AppTest.from_string(SCRIPT.replace("@ROOT@", str(ROOT)).replace("@MODE@", mode).replace("@DB@", str(db)), default_timeout=120)
    if setup: setup(at)
    at.run()
    return at
def metrics(at): return {m.label: m.value for m in at.metric}
def texts(at): return " ".join(e.value for k in ("markdown", "caption", "info", "warning", "error", "success") for e in getattr(at, k))
def num(at, key): return at.number_input(key=key).value
EM_N = 25800 * 0.15 * math.sqrt(5 / 365)
EM_U = 104 * 0.20 * math.sqrt(5 / 365)

# ================================================================ 1. the stop tab on the normal overview
A = run_page("ok")
check("THE PAGE OPENS WITH ITS TITLE, THE DISCLAIMER AND TWO TABS: 'Stops & VWAP'; descriptions not advice, a model, assumed thresholds, nothing tested yet (principle 4); the tabs are 'Stop distance' and 'VWAP'; no error", lambda: not A.exception and A.subheader[0].value == "Stops & VWAP" and "not buy or sell advice" in A.caption[0].value and "roadmap principle 4" in A.caption[0].value and [t.label for t in A.tabs] == ["Stop distance", "VWAP"])
check("THE OVERVIEW IS READ FOR THE NEWEST DAY WITH A STORED CHAIN (14 Dec 2026, not the 11th) and the page says so: the caption names that day; the symbols offered are NIFTY, NOIV and UP in order", lambda: A.session_state["asof"] == "2026-12-14" and any("those of Mon 14 Dec 2026, the newest day with a stored option chain" in c.value for c in A.caption) and A.selectbox(key="wv_sym").options == ["NIFTY", "NOIV", "UP"] and A.selectbox(key="wv_sym").value == "NIFTY")
check("THE DEFAULTS FOR NIFTY, BY HAND: the volatility box starts at the 15% the overview gives; 5 days; long; the entry is the spot 25,800; the stop is the 0.75-expected-move one, 25,800 - 0.75 x 452.95 = 25,460.29, and target 1 the one at 1.5 times that risk, 25,800 + 1.5 x 0.75 x 452.95 = 26,309.57",
      lambda: num(A, "wv_iv_NIFTY") == 15.0 and num(A, "wv_days") == 5.0 and A.radio(key="wv_side").value == "Long" and num(A, "wv_entry_NIFTY") == 25800.0 and close(num(A, "wv_stop_NIFTY_Long"), round(25800 - 0.75 * EM_N, 2)) and close(num(A, "wv_t1_NIFTY_Long"), round(25800 + 1.5 * 0.75 * EM_N, 2)) and round(num(A, "wv_stop_NIFTY_Long"), 2) == 25460.29)
J = ST.judge_stop(25800.0, num(A, "wv_stop_NIFTY_Long"), num(A, "wv_t1_NIFTY_Long"), 1, 0.15, 5.0)
m = metrics(A)
check("THE VERDICT AND THE NUMBERS ARE core/stops.py's OWN for those inputs: 'WITHIN THE USUAL RANGE (0.75 expected moves)' (an information box, not a green endorsement); one expected move 452.9; the stop 0.75 moves away and target 1 1.125 = 1.13 (1.5 times the stop distance); the stop is touched about 45% of the time; the reward:risk is 1:1.50; the target comes before the stop 40% of the time (the stop is 1 part and the target 1.5 parts of the way: 1 / 2.5)",
      lambda: J["status"] == "ok" and any(i.value == "WITHIN THE USUAL RANGE (0.75 expected moves)" for i in A.info) and m["Expected move"] == f"{J['expected_move']:,.1f}" == "452.9" and m["Stop (expected moves)"] == "0.75" and m["Target 1 (expected moves)"] == "1.13" and m["Stop touched (model)"] == "45%" and m["Reward : risk"] == "1 : 1.50" and m["Target before stop (model)"] == "40%")
lv = ST.stop_levels(25800.0, 1, 0.15, 5.0)
tb = next((d.value for d in A.dataframe if "Expected moves" in d.value.columns), pd.DataFrame())
check("THE TABLE OF STOPS HAS FOUR ROWS (0.5, 0.75, 1.0, 1.5 expected moves) EQUAL TO core.stops.stop_levels: stop, target, risk in points and in percent of the entry, and the chance the stop is touched (62%, 45%, 32%, 13%)", lambda: list(tb["Expected moves"]) == [0.5, 0.75, 1.0, 1.5] and np.allclose(tb["Stop"].to_numpy(), [round(r["stop"], 2) for r in lv]) and np.allclose(tb["Target"].to_numpy(), [round(r["target"], 2) for r in lv]) and np.allclose(tb["Risk (points)"].to_numpy(), [round(r["risk_pts"], 2) for r in lv])
      and list(tb["Chance the stop is touched"]) == ["62%", "45%", "32%", "13%"] and np.allclose(tb["Risk (% of entry)"].to_numpy(), [round(r["risk_pct"], 2) for r in lv]))
check("THE FOOTNOTE SAYS WHAT THE NUMBERS ARE: the side, entry, volatility and days it used, that the chance of touching is a random walk with no drift, and that it is a guide to scale, not a forecast", lambda: any("long from 25,800.00, an implied volatility of 15.0% and 5 day(s)" in c.value and "random walk with no drift" in c.value and "not a forecast" in c.value for c in A.caption))

# ---- changing the inputs
A.number_input(key="wv_stop_NIFTY_Long").set_value(25700.0).run()
check("A TIGHT STOP IS FLAGGED IN WORDS: a stop 100 points away is 0.22 expected moves: an orange 'TIGHT STOP' warning, the under-0.5 sentence ('ordinary day-to-day noise is likely to hit it') and the touch probability of 2 x (1 - N(0.22)) = 83%", lambda: not A.exception and any(w.value == "TIGHT STOP (0.22 expected moves)" for w in A.warning) and any("under 0.5: ordinary day-to-day noise is likely to hit it" in x.value for x in A.markdown) and metrics(A)["Stop touched (model)"] == "83%")
A.number_input(key="wv_stop_NIFTY_Long").set_value(24900.0).run()
check("A WIDE STOP IS FLAGGED: 900 points = 1.99 expected moves: 'WIDE STOP (1.99 expected moves)' and the over-1.5 sentence ('when it is hit the loss is large')", lambda: any(w.value == "WIDE STOP (1.99 expected moves)" for w in A.warning) and any("over 1.5: when it is hit the loss is large" in x.value for x in A.markdown))
A.number_input(key="wv_stop_NIFTY_Long").set_value(25900.0).run()
check("A STOP ON THE WRONG SIDE IS NOT SCORED, WITH THE REASON: a long whose stop is 25,900 (above its entry) gives 'NOT SCORED. The stop must be on the other side of the entry ...' - no metrics, no verdict box, no error", lambda: not A.exception and any(i.value.startswith("NOT SCORED. The stop must be on the other side of the entry") for i in A.info) and "Expected move" not in metrics(A) and not A.warning)
A.number_input(key="wv_stop_NIFTY_Long").set_value(round(25800 - 0.75 * EM_N, 2)).run()
A.number_input(key="wv_iv_NIFTY").set_value(30.0).run()
check("A HIGHER VOLATILITY WIDENS THE EXPECTED MOVE AND MAKES THE SAME STOP RELATIVELY TIGHTER: at 30% the expected move doubles (905.9) and the stop typed earlier (0.75 moves at 15%) is now about 0.38 moves: 'TIGHT STOP'; the table's rows double their risk in points", lambda: not A.exception and metrics(A)["Expected move"] == f"{2 * EM_N:,.1f}" and any(w.value.startswith("TIGHT STOP") for w in A.warning)
      and close(next(d.value for d in A.dataframe if "Expected moves" in d.value.columns)["Risk (points)"].iloc[0], round(0.5 * 2 * EM_N, 2), 0.01))
A.number_input(key="wv_iv_NIFTY").set_value(15.0).run()
A.number_input(key="wv_days").set_value(20.0).run()
check("MORE DAYS WIDEN IT TOO (the square root of time): over 20 days the expected move is exactly twice that over 5 (905.9 at 15%)", lambda: not A.exception and metrics(A)["Expected move"] == f"{2 * EM_N:,.1f}")
A.number_input(key="wv_days").set_value(5.0).run()
A.radio(key="wv_side").set_value("Short").run()
check("A SHORT GETS ITS OWN BOXES WITH FRESH DEFAULTS (not the long's numbers): the stop starts ABOVE the entry at 25,800 + 0.75 x 452.95 = 26,139.71 and target 1 BELOW at 25,290.43; the verdict is the same 'within the usual range' and the footnote says short", lambda: not A.exception and close(num(A, "wv_stop_NIFTY_Short"), round(25800 + 0.75 * EM_N, 2)) and close(num(A, "wv_t1_NIFTY_Short"), round(25800 - 1.5 * 0.75 * EM_N, 2)) and round(num(A, "wv_stop_NIFTY_Short"), 2) == 26139.71
      and any(i.value == "WITHIN THE USUAL RANGE (0.75 expected moves)" for i in A.info) and any("short from 25,800.00" in c.value for c in A.caption))
A.radio(key="wv_side").set_value("Long").run()
A.selectbox(key="wv_sym").select("UP").run()
check("CHOOSING ANOTHER SYMBOL RESTARTS FROM ITS OWN FIGURES: UP's volatility box starts at 20%, its entry at the spot 104, its stop at 104 - 0.75 x 2.43 = 102.17; the expected move shown is 2.4", lambda: not A.exception and num(A, "wv_iv_UP") == 20.0 and num(A, "wv_entry_UP") == 104.0 and close(num(A, "wv_stop_UP_Long"), round(104 - 0.75 * EM_U, 2)) and metrics(A)["Expected move"] == f"{EM_U:,.1f}" == "2.4")
A.selectbox(key="wv_sym").select("NOIV").run()
check("A SYMBOL WITH NO IMPLIED VOLATILITY STARTS AT A STATED DEFAULT (15%) AND WORKS: NOIV's entry is its spot 50 and its volatility box 15.0; no error", lambda: not A.exception and num(A, "wv_iv_NOIV") == 15.0 and num(A, "wv_entry_NOIV") == 50.0)

# ================================================================ 2. the stop tab when the overview is not available
A_nodb = run_page("ok", db_exists=False)
check("WITH NO DATABASE THE TAB STILL WORKS WITH A TYPED VOLATILITY: a caption says there is no database and to type it; a symbol text box ('NIFTY', a label only), a volatility box at the 15% default and an entry of 100; it is scored like any other", lambda: not A_nodb.exception and any("There is no database at" in c.value and "type it yourself" in c.value for c in A_nodb.caption) and A_nodb.text_input(key="wv_sym_text").value == "NIFTY" and num(A_nodb, "wv_iv_NIFTY") == 15.0 and num(A_nodb, "wv_entry_NIFTY") == 100.0 and metrics(A_nodb)["Stop (expected moves)"] == "0.75")
A_nodb.text_input(key="wv_sym_text").set_value("abc").run()
check("THE TYPED SYMBOL IS A LABEL: 'abc' becomes ABC and gets its own boxes; an empty label becomes SYMBOL; no error", lambda: not A_nodb.exception and num(A_nodb, "wv_iv_ABC") == 15.0 and (lambda at: (at.text_input(key="wv_sym_text").set_value("  ").run(), not at.exception and num(at, "wv_iv_SYMBOL") == 15.0)[1])(A_nodb))
cases = {"loaderr": "another program has the database open", "nochains": "No option chains are stored yet", "emptyov": "No option chain is stored for 14 Dec 2026.", "boom": "could not be read (KeyError)"}
res = {k: run_page(k) for k in cases}
check("EVERY WAY THE LOADERS CAN FAIL GIVES A PLAIN SENTENCE AND A WORKING TAB: a locked database (its own message), no chains stored, an empty overview (the notes it gave) and a surprise (named by TYPE only - the text 'SECRET-TOKEN' never appears); each time the typed-volatility boxes are there, the caption tells the user to type the volatility, and nothing raises",
      lambda: all(not a.exception and any(cases[k] in c.value for c in a.caption) and "wv_sym_text" in [t.key for t in a.text_input] for k, a in res.items()) and "SECRET-TOKEN" not in texts(res["boom"]) and all(any("ype the implied volatility yourself" in c.value or "type it yourself" in c.value for c in a.caption) for a in res.values()))

# ================================================================ 3. the VWAP tab
D0 = folder("novwap")
A_v0 = run_page("ok", data=D0)
check("WITH NO VWAP DAY SAVED THE TAB SAYS SO AND HOW TO GET ONE: 'No VWAP day is saved yet ... After 15:40 on a trading day run: python scripts/vwap.py fetch (3 Breeze calls ...)'; no metrics for it, no error", lambda: not A_v0.exception and any("No VWAP day is saved yet" in i.value and "python scripts/vwap.py fetch" in i.value and "3 Breeze calls" in i.value for i in A_v0.info) and "VWAP" not in metrics(A_v0))
def bars_for(closes, vols=None, oi0=5000.0, day="2026-12-14"):
    n = len(closes)
    return pd.DataFrame({"dt": pd.date_range(f"{day} 09:15", periods=n, freq="min"), "open": closes, "high": [c + 0.5 for c in closes], "low": [c - 0.5 for c in closes], "close": closes, "volume": vols if vols is not None else [100.0] * n, "oi": [oi0 + i for i in range(n)]})
D1 = folder("vwapdata")
V.write_bars(D1, "2026-12-14", "NIFTY", bars_for([100 + 0.01 * i for i in range(375)]))
V.write_bars(D1, "2026-12-14", "CNXBAN", bars_for([200 - 0.02 * i for i in range(375)]))
V.write_bars(D1, "2026-12-11", "NIFTY", bars_for([100 + 0.01 * i for i in range(300)], day="2026-12-11"))
A_v = run_page("ok", data=D1)
mv = metrics(A_v)
check("THE VWAP TAB OPENS ON THE NEWEST DAY AND THE FIRST FUTURE (CNXBAN, alphabetical), BY HAND: 375 minutes of closes 200 falling by 0.02 with equal volume: VWAP 196.26 (200 - 0.02 x 187), last close 192.52, -1.91% below it, above the running VWAP in 0% of the minutes, 0 crossings; the days offered are 14 and 11 Dec and the futures CNXBAN and NIFTY",
      lambda: not A_v.exception and A_v.selectbox(key="wv_day").options == ["Mon 14 Dec 2026", "Fri 11 Dec 2026"] and A_v.selectbox(key="wv_fut").options == ["CNXBAN", "NIFTY"] and A_v.selectbox(key="wv_fut").value == "CNXBAN" and mv["Minutes"] == "375" and mv["VWAP"] == "196.26" and mv["Last close"] == "192.52" and mv["Close vs VWAP"] == "-1.91%" and mv["Minutes above VWAP"] == "0%" and mv["Crossings"] == "0")
A_v.selectbox(key="wv_fut").select("NIFTY").run()
mn = metrics(A_v)
check("CHOOSING NIFTY, BY HAND (375 minutes, closes 100 rising by 0.01, equal volume): VWAP 101.87 (the mean of the closes), last close 103.74, +1.84% above it, above the running VWAP in 100% of the minutes (374 of 375), 0 crossings, and a sentence in words: 'The NIFTY future closed above its VWAP (+1.84%), spent 100% of the minutes above it and crossed it 0 time(s); ... its volume was 37,500 ...; Open interest changed by +374.'",
      lambda: not A_v.exception and mn["VWAP"] == "101.87" and mn["Last close"] == "103.74" and mn["Close vs VWAP"] == "+1.84%" and mn["Minutes above VWAP"] == "100%" and mn["Crossings"] == "0"
      and any("The NIFTY future closed above its VWAP (+1.84%), spent 100% of the minutes above it and crossed it 0 time(s)" in m.value and "its volume was 37,500" in m.value and "Open interest changed by +374." in m.value for m in A_v.markdown))
check("THE MINUTE CHART IS DRAWN (the close against the running VWAP) and, for a full day, there is no quality note; the closing caption says the VWAP is the future's and that it is not a signal", lambda: len(A_v.get("vega_lite_chart")) == 1 and not any("minutes of a full session are missing" in c.value for c in A_v.caption) and any("The VWAP is that of the near-month future" in c.value and "not a signal" in c.value for c in A_v.caption))
A_v.selectbox(key="wv_day").select(date(2026, 12, 11)).run()
check("AN EARLIER, SHORTER DAY (11 Dec, only NIFTY, 300 minutes) HAS ITS OWN NUMBERS AND A QUALITY NOTE: 300 minutes; the futures offered are just NIFTY; '75 of the 375 minutes of a full session are missing (300 bars).'", lambda: not A_v.exception and metrics(A_v)["Minutes"] == "300" and A_v.selectbox(key="wv_fut").options == ["NIFTY"] and any("75 of the 375 minutes of a full session are missing (300 bars)." in c.value for c in A_v.caption))
D2 = folder("vwapbad")
V.write_bars(D2, "2026-12-14", "NIFTY", bars_for([100.0] * 10))
(D2 / "vwap" / "2026-12-14" / "NIFTY.parquet").write_bytes(b"not parquet")
A_bad = run_page("ok", data=D2)
check("A DAMAGED FILE GIVES A WARNING WITH THE COMMAND TO FETCH IT AGAIN ('python scripts/vwap.py fetch --day 2026-12-14') and no crash", lambda: not A_bad.exception and any("could not be read" in w.value and "python scripts/vwap.py fetch --day 2026-12-14" in w.value for w in A_bad.warning))
D3 = folder("vwapnovol")
V.write_bars(D3, "2026-12-14", "NIFTY", bars_for([100.0] * 10, vols=[0.0] * 10))
A_nv = run_page("ok", data=D3)
check("A DAY WITH NO VOLUME AT ALL SAYS THERE IS NO VWAP FOR IT, instead of showing nan", lambda: not A_nv.exception and any("None of the saved minutes has any volume, so there is no VWAP for this day." in w.value for w in A_nv.warning) and "VWAP" not in metrics(A_nv))
check("THE PAGE NEVER TELLS YOU TO TRADE: no 'buy signal', 'sell signal', 'go long', 'go short', 'you should' or 'recommend' anywhere on it, in either tab", lambda: not any(w in (texts(A) + " " + texts(A_v)).lower().replace("not buy or sell advice", "") for w in ("buy signal", "sell signal", "go long", "go short", "you should", "recommend")))
src = (ROOT / "workspace" / "views" / "stops_vwap.py").read_text(encoding="utf-8")
check("THE PAGE ONLY READS: no order call, no Breeze library, no network library, no file or database writes, no SQL of its own, and it imports nothing but core.stops, core.vwap and your two existing helpers (_fno and _support)", lambda: all(w not in src for w in ("place_order", "breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "write_text", "write_bytes", "to_parquet", "to_csv", "write_bars", "duckdb", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE "))
      and sorted(l.strip() for l in src.splitlines() if l.startswith(("from core", "from workspace"))) == ["from core import stops as ST", "from core import vwap as V", "from workspace.views import _fno as F", "from workspace.views import _support as sp"])
print(f"\nAll {passed} checks passed.")
