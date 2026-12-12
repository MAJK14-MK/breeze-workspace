"""Offline test of core/vwap.py and scripts/vwap.py (the VWAP of the index futures). No network, no Breeze, no secrets: the Breeze client is a FAKE that records what it is asked and can return rows, nothing, rows with
strange columns, or raise; the futures table is a small synthetic database (the real duckdb package when installed, otherwise a SQLite stand-in: the first line says which).

EVERY FIGURE IS WORKED OUT BY HAND. A five-minute day is built so each running VWAP can be done on paper (the arithmetic is in the check's text). A full 375-minute session is built so that the closes rise by 0.01 a
minute with the same volume every minute: its VWAP is then the plain mean of the closes, 100 + 0.01 x 187 = 101.87, and its last close 103.74 is 1.84% above it; a falling twin (200 - 0.02 per minute) has a VWAP of
196.26 and a last close 1.91% below it. The script is tested on both, and on everything that can go wrong around them."""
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
from core import vwap as V
import vwap as S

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
def close(a, b, tol=1e-9): return a is not None and b is not None and not (isinstance(a, float) and math.isnan(a)) and abs(a - b) <= tol
def nan(x): return x is None or (isinstance(x, float) and math.isnan(x))
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001 - a broken tool must FAIL a named check, not crash the test
        return default
TMP = Path(tempfile.mkdtemp(prefix="bzw_s35v_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def T(s): return pd.Timestamp(s)
def err_of(fn):
    try:
        fn()
    except V.VwapError as e:
        return str(e)

# ================================================================ 1. reading Breeze's rows
RAW = pd.DataFrame({"Datetime": ["2026-12-14T09:16:00.000Z", "2026-12-14 09:15:00", "2026-12-14 09:17:00", "2026-12-14 09:17:00", "garbage", "2026-12-14 09:18:00"],
                    "OPEN": ["25,800.5", "25,790", "25,805", "25,806", "1", "n/a"], "High": ["25,810", "25,800", "25,815", "25,816", "1", "25,820"], "low": ["25,795", "25,785", "25,800", "25,801", "1", "25,810"],
                    "close": ["25,805.25", "25,795", "25,812", "25,813", "1", "25,815"], "volume": ["1,200", "900", "700", "800", "5", ""], "open_interest": ["1,000", "990", "1,010", "1,020", "1", "1,030"], "stock_code": ["NIFTY"] * 6})
PB = safely(lambda: V.parse_minute_rows(RAW), pd.DataFrame(columns=V.BAR_COLUMNS))
check("BREEZE'S ROWS BECOME A CLEAN TABLE in the documented columns: names matched without regard to case ('Datetime', 'OPEN', 'High'); both time spellings ('...T09:16:00.000Z' and '... 09:16:00') read; thousands commas removed ('25,805.25' is 25805.25, '1,200' is 1200); open interest read; sorted by time (09:15 first although it was the second row)",
      lambda: list(PB.columns) == V.BAR_COLUMNS and list(PB["dt"].dt.strftime("%H:%M")) == ["09:15", "09:16", "09:17", "09:18"] and PB.iloc[1]["close"] == 25805.25 and PB.iloc[1]["open"] == 25800.5 and PB.iloc[1]["volume"] == 1200.0 and PB.iloc[0]["oi"] == 990.0 and PB.iloc[1]["high"] == 25810.0)
check("A ROW WITH AN UNREADABLE TIME ('garbage') IS DROPPED; A MINUTE THAT APPEARS TWICE KEEPS ITS LAST ROW (09:17: close 25,813, volume 800, not the first 25,812 and 700); an empty volume ('') becomes 0 and the row is kept (09:18)", lambda: len(PB) == 4 and PB.iloc[2]["close"] == 25813.0 and PB.iloc[2]["volume"] == 800.0 and PB.iloc[3]["volume"] == 0.0 and PB.iloc[3]["close"] == 25815.0)
SHAPES = pd.DataFrame({"datetime": ["2026-12-14 09:15", "2026-12-14 09:16:00", "2026-12-14T09:17:00.000Z", "2026-12-14 09:18:00.000"], "close": ["1", "2", "3", "4"], "volume": ["1", "1", "1", "1"]})
PS = safely(lambda: V.parse_minute_rows(SHAPES), pd.DataFrame(columns=V.BAR_COLUMNS))
check("TIMES OF DIFFERENT SHAPES IN ONE TABLE ARE ALL READ (pandas would otherwise fix one format from the first row and drop the rest): '09:15' without seconds, '09:16:00', '...T09:17:00.000Z' and '09:18:00.000' give four rows at 09:15, 09:16, 09:17 and 09:18", lambda: list(PS["dt"].dt.strftime("%H:%M")) == ["09:15", "09:16", "09:17", "09:18"])
MIN = pd.DataFrame({"time": ["2026-12-14 09:15:00", "2026-12-14 09:16:00"], "close": ["100", "101"], "vol": ["10", "20"]})
PM = safely(lambda: V.parse_minute_rows(MIN), pd.DataFrame(columns=V.BAR_COLUMNS))
check("A TABLE WITH ONLY TIME, CLOSE AND VOLUME STILL WORKS (other column spellings: 'time', 'vol'): the missing high, low and open fall back to the close and the missing open interest is empty", lambda: len(PM) == 2 and list(PM["high"]) == [100.0, 101.0] and list(PM["low"]) == [100.0, 101.0] and list(PM["open"]) == [100.0, 101.0] and PM["oi"].isna().all() and list(PM["volume"]) == [10.0, 20.0])
check("A TABLE THAT CAN NOT BE USED RAISES VwapError WITH THE REASON: no volume column (a VWAP is impossible without it) names the columns found; no time column; no close column; no columns at all; each says what is missing", lambda: "no volume column" in (err_of(lambda: V.parse_minute_rows(RAW.drop(columns=["volume"]))) or "") and "columns found:" in (err_of(lambda: V.parse_minute_rows(RAW.drop(columns=["volume"]))) or "")
      and "no time column" in (err_of(lambda: V.parse_minute_rows(RAW.drop(columns=["Datetime"]))) or "") and "no close column" in (err_of(lambda: V.parse_minute_rows(RAW.drop(columns=["close"]))) or "") and "no columns" in (err_of(lambda: V.parse_minute_rows(pd.DataFrame())) or "") and "no columns" in (err_of(lambda: V.parse_minute_rows(None)) or ""))

# ================================================================ 2. the running VWAP, by hand
H = pd.DataFrame({"dt": pd.date_range("2026-12-14 09:15", periods=5, freq="min"), "open": [100, 100.5, 102.0, 103.0, 101.0], "high": [101, 103, 105, 104, 103], "low": [99, 101, 101, 100, 99], "close": [100, 102, 104, 101, 100],
                  "volume": [10.0, 30.0, 20.0, 40.0, 0.0], "oi": [1000.0, 1010.0, 1020.0, 1015.0, 1030.0]})
VS = safely(lambda: V.vwap_series(H), pd.DataFrame({"typical": [np.nan] * 5, "cum_volume": [np.nan] * 5, "vwap": [np.nan] * 5}))
check("THE RUNNING VWAP, BY HAND (five minutes, typical price = (high + low + close) / 3): 100, 102, 103.3333, 101.6667, 100.6667 with volumes 10, 30, 20, 40, 0: the sums of price x volume are 1,000, 4,060, 6,126.667, 10,193.333, 10,193.333 over cumulative volumes 10, 40, 60, 100, 100, so the VWAP is 100, 101.5, 102.1111, 101.9333, and - the last minute has no volume, so it adds nothing - 101.9333 again",
      lambda: all(close(a, b, 1e-9) for a, b in zip(VS["typical"], [100, 102, 310 / 3, 305 / 3, 302 / 3])) and list(VS["cum_volume"]) == [10.0, 40.0, 60.0, 100.0, 100.0] and all(close(a, b, 1e-9) for a, b in zip(VS["vwap"], [100.0, 101.5, 6126.666666666667 / 60, 10193.333333333334 / 100, 10193.333333333334 / 100])))
Z = H.copy(); Z["volume"] = [0.0, 0.0, 10.0, 40.0, 0.0]
VZ = V.vwap_series(Z)
check("A VWAP DOES NOT EXIST BEFORE THE FIRST MINUTE WITH VOLUME: with the first two minutes at zero volume the VWAP is EMPTY for them (not zero, not the price), then the third minute's own typical price (103.3333), then (103.3333 x 10 + 101.6667 x 40) / 50 = 102.0", lambda: nan(VZ["vwap"].iloc[0]) and nan(VZ["vwap"].iloc[1]) and close(VZ["vwap"].iloc[2], 310 / 3, 1e-9) and close(VZ["vwap"].iloc[3], (310 / 3 * 10 + 305 / 3 * 40) / 50, 1e-9) and close(VZ["vwap"].iloc[3], 102.0, 1e-9))
check("NEGATIVE VOLUME IS TREATED AS NONE (a bad tick must not pull the VWAP): the same day with a volume of -50 in the second minute gives the same VWAP as with 0 there", lambda: (lambda a, b: np.allclose(a["vwap"].to_numpy(dtype=float), b["vwap"].to_numpy(dtype=float), equal_nan=True))(V.vwap_series(H.assign(volume=[10.0, -50.0, 20.0, 40.0, 0.0])), V.vwap_series(H.assign(volume=[10.0, 0.0, 20.0, 40.0, 0.0]))))
SH = safely(lambda: V.summarize(H), {})
check("THE DAY IN NUMBERS, BY HAND: 5 bars; the day's VWAP is 101.9333; the last close 100 is (100 - 101.9333) / 101.9333 = -1.8967% BELOW it; the close was above the running VWAP in 2 of the 5 minutes (minutes 2 and 3; minute 1 closed exactly on it, minutes 4 and 5 below) = 40%; it crossed the VWAP once (from above to below); the high is 105, the low 99, the open 100, so the range is 6.0% of the open; volume 100; open interest rose by 30",
      lambda: SH["bars"] == 5 and close(SH["vwap"], 101.93333333333334, 1e-9) and close(SH["close_vs_vwap_pct"], (100 - 101.93333333333334) / 101.93333333333334 * 100, 1e-9) and SH["position"] == "below" and close(SH["above_share"], 0.4) and SH["crosses"] == 1 and SH["high"] == 105.0 and SH["low"] == 99.0 and SH["open"] == 100.0 and close(SH["range_pct"], 6.0, 1e-9)
      and SH["volume"] == 100.0 and SH["oi_change"] == 30.0 and SH["close"] == 100.0 and SH["first"] == T("2026-12-14 09:15") and SH["last"] == T("2026-12-14 09:19"))
A2 = H.copy(); A2["close"] = [100, 102, 104, 101, 103.0]
SA, SW = V.summarize(A2), V.summarize(H.assign(close=[100, 102, 104, 101, 101.9333333333]))      # only the last close changes (that minute has no volume, so the VWAP stays 101.9333)
check("ABOVE, BELOW AND AT: a last close of 103 is ABOVE the VWAP (+1.0%); a last close within 0.01% of the VWAP counts as 'at' (101.9333 against 101.9333) while one 0.2% away is above or below; a series with no volume anywhere has position 'unknown' and an empty VWAP - never an error", lambda: SA["position"] == "above" and SA["close_vs_vwap_pct"] > 0 and SW["position"] == "at" and V.summarize(H.assign(close=[100, 102, 104, 101, 101.9333333333 * 1.002]))["position"] == "above" and V.summarize(H.assign(close=[100, 102, 104, 101, 101.9333333333 * 0.998]))["position"] == "below" and (lambda s0: s0["position"] == "unknown" and nan(s0["vwap"]) and nan(s0["close_vs_vwap_pct"]))(V.summarize(H.assign(volume=0.0))))
ALT = pd.DataFrame({"dt": pd.date_range("2026-12-14 09:15", periods=9, freq="min"), "open": 100.0, "high": 102.0, "low": 98.0, "close": [100, 101.5, 98.5, 101.5, 98.5, 101.5, 98.5, 101.5, 98.5], "volume": 10.0, "oi": np.nan})
RISE = pd.DataFrame({"dt": pd.date_range("2026-12-14 09:15", periods=5, freq="min"), "open": 100.0, "high": [100.5, 101.5, 102.5, 103.5, 104.5], "low": [99.5, 100.5, 101.5, 102.5, 103.5], "close": [100.0, 101.0, 102.0, 103.0, 104.0], "volume": 10.0, "oi": np.nan})
check("CROSSES ARE COUNTED BY SIGN CHANGES OF (close - VWAP), IGNORING MINUTES EXACTLY ON IT, BY HAND: closes 100, 101.5, 98.5, 101.5, ... with equal volumes have running VWAPs 100, 100.25, 100.0, 100.125, 100.0, 100.083, 100.0, 100.071, 100.0: the differences are 0, +1.25, -1.5, +1.375, -1.5, +1.417, -1.5, +1.429, -1.5: the first is exactly on the VWAP and ignored, the other eight alternate + - + - + - + - = 7 crosses; a close that rises every minute (typical price = close) is never below the running average: 0 crosses; empty bars give {'bars': 0}",
      lambda: V.summarize(ALT)["crosses"] == 7 and V.summarize(RISE)["crosses"] == 0 and V.summarize(H.iloc[0:0]) == {"bars": 0})

# ================================================================ 3. volume that is a running total
rngv = np.random.default_rng(7)
per_bar = rngv.integers(1, 100, size=60).astype(float)
BASE = pd.DataFrame({"dt": pd.date_range("2026-12-14 09:15", periods=60, freq="min"), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": per_bar, "oi": 1.0})
fx_a, cum_a = safely(lambda: V.fix_cumulative_volume(BASE), (BASE, None))
fx_b, cum_b = safely(lambda: V.fix_cumulative_volume(BASE.assign(volume=np.cumsum(per_bar))), (BASE, None))
check("A RUNNING TOTAL IS RECOGNISED AND UNDONE: 60 minutes of genuine per-minute volume (random 1 to 99) are left as they are (cumulative False); the cumulative sum of the same volumes is recognised (True) and turned back into EXACTLY the per-minute volumes", lambda: cum_a is False and np.array_equal(fx_a["volume"].to_numpy(), per_bar) and cum_b is True and np.allclose(fx_b["volume"].to_numpy(), per_bar))
SPARSE = np.cumsum(np.where(rngv.random(100) < 0.05, 0.0, rngv.integers(1, 50, size=100).astype(float)))
fx_c, cum_c = V.fix_cumulative_volume(pd.DataFrame({"dt": pd.date_range("2026-12-14 09:15", periods=100, freq="min"), "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": SPARSE, "oi": 1.0}))
DIP = np.cumsum(np.full(60, 10.0)); DIP[30:] -= 15.0                  # +10 a minute with one step of -5 at minute 30 (a reset)
fx_d, cum_d = V.fix_cumulative_volume(BASE.assign(volume=DIP))
FLAT20 = np.cumsum(np.where(np.arange(60) % 5 == 0, 0.0, 10.0))        # every fifth minute flat: 20% flat steps
DIPPY = np.cumsum(np.where(np.arange(100) % 12 == 11, -5.0, 10.0)) + 100.0  # a rise of 10 a minute with a dip of 5 every 12th minute: about 8% of the steps fall
check("THE RULE'S LIMITS: a running total with 5% flat minutes is still recognised; one with a single dip (a reset of -5 at minute 30) is recognised and that negative step becomes 0 (never a negative volume; the other minutes are 10); fewer than 20 minutes is never treated as cumulative (even five minutes that rise at every step: 10, 20, 30, 40, 50); a series with 20% flat minutes is NOT recognised (it needs a rise in 90% of the steps), and neither is one that dips in about 8% of the steps (it must fall in at most 2%)",
      lambda: cum_c is True and (fx_c["volume"] >= 0).all() and cum_d is True and fx_d["volume"].iloc[30] == 0.0 and fx_d["volume"].iloc[29] == 10.0 and (fx_d["volume"] >= 0).all() and V.fix_cumulative_volume(H.assign(volume=[10.0, 20.0, 30.0, 40.0, 50.0]))[1] is False and V.fix_cumulative_volume(BASE.assign(volume=FLAT20))[1] is False and V.fix_cumulative_volume(pd.DataFrame({'dt': pd.date_range('2026-12-14 09:15', periods=100, freq='min'), 'open': 1.0, 'high': 1.0, 'low': 1.0, 'close': 1.0, 'volume': DIPPY, 'oi': 1.0}))[1] is False)

# ================================================================ 4. the session and the quality
EDGES = pd.DataFrame({"dt": pd.to_datetime(["2026-12-14 08:59", "2026-12-14 09:14", "2026-12-14 09:15", "2026-12-14 12:00", "2026-12-14 15:30", "2026-12-14 15:31", "2026-12-15 10:00", "2026-12-13 10:00"]), "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0, "oi": 1.0})
SB = safely(lambda: V.session_bars(EDGES, "2026-12-14"), EDGES)
check("THE SESSION IS 09:15 TO 15:30 INCLUSIVE ON THE ASKED DAY: of eight bars (08:59, 09:14, 09:15, 12:00, 15:30, 15:31, and two on other days) exactly 09:15, 12:00 and 15:30 are kept; asking for another day keeps only that day's", lambda: list(SB["dt"].dt.strftime("%H:%M")) == ["09:15", "12:00", "15:30"] and list(V.session_bars(EDGES, "2026-12-15")["dt"].dt.strftime("%H:%M")) == ["10:00"] and len(V.session_bars(EDGES.iloc[0:0], "2026-12-14")) == 0)
FULL = pd.DataFrame({"dt": pd.date_range("2026-12-14 09:15", periods=375, freq="min"), "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 5.0, "oi": 1.0})
check("QUALITY NOTES: a full 375-minute session with volume in every minute has none; 300 bars say '75 of the 375 minutes of a full session are missing (300 bars)'; 3 zero-volume minutes are counted; all-zero volume says no VWAP can be worked out; no bars at all says every minute is missing",
      lambda: V.quality(FULL) == [] and V.quality(FULL.iloc[:300]) == ["75 of the 375 minutes of a full session are missing (300 bars)."] and V.quality(FULL.assign(volume=[0.0, 0.0, 0.0] + [5.0] * 372)) == ["3 minute(s) have no volume."] and V.quality(FULL.assign(volume=0.0)) == ["No minute has any volume: a VWAP can not be worked out."]
      and V.quality(FULL.iloc[0:0]) == ["375 of the 375 minutes of a full session are missing (0 bars)."])

# ================================================================ 5. the files
D = folder("files")
st1, p1 = safely(lambda: V.write_bars(D, "2026-12-14", "nifty", H), ("(crashed)", None))
back = safely(lambda: V.read_bars(D, "2026-12-14", "NIFTY"), pd.DataFrame(columns=V.BAR_COLUMNS))
check("A DAY IS SAVED AND READ BACK EXACTLY: data/vwap/2026-12-14/NIFTY.parquet (the symbol in capitals whatever case it was given), the same five bars with the same numbers and times", lambda: st1 == "written" and p1 == D / "vwap" / "2026-12-14" / "NIFTY.parquet" and p1.exists() and len(back) == 5 and np.allclose(back["close"].to_numpy(), H["close"].to_numpy()) and np.allclose(back["volume"].to_numpy(), H["volume"].to_numpy()) and list(back["dt"]) == list(H["dt"]) and list(back.columns) == V.BAR_COLUMNS)
st2, _ = safely(lambda: V.write_bars(D, "2026-12-14", "NIFTY", H.iloc[:3]), ("(crashed)", None))
st3, _ = safely(lambda: V.write_bars(D, "2026-12-14", "NIFTY", pd.concat([H, H.iloc[[4]].assign(dt=T("2026-12-14 09:20"))], ignore_index=True)), ("(crashed)", None))
check("A SHORTER FETCH NEVER OVERWRITES A FULLER ONE: saving 3 bars over 5 is 'kept_existing' and the file still has 5; saving 6 over 5 replaces it ('written', 6 bars); saving the same number replaces it too (the later fetch wins a tie)", lambda: st2 == "kept_existing" and st3 == "written" and len(V.read_bars(D, "2026-12-14", "NIFTY")) == 6 and V.write_bars(D, "2026-12-14", "NIFTY", V.read_bars(D, "2026-12-14", "NIFTY"))[0] == "written")
V.write_bars(D, "2026-12-11", "CNXBAN", H); V.write_bars(D, "2026-12-14", "CNXBAN", H); (D / "vwap" / "2026-12-10").mkdir(); (D / "vwap" / "not-a-day").mkdir(); (D / "vwap" / "not-a-day" / "X.parquet").write_bytes(b"x")
check("THE LISTINGS: days newest first (14 Dec, 11 Dec) - an empty folder (10 Dec) and a folder that is not a date are ignored; the symbols of a day in order (CNXBAN, NIFTY); nothing saved gives empty lists", lambda: V.list_days(D) == [T("2026-12-14"), T("2026-12-11")] and V.list_symbols(D, "2026-12-14") == ["CNXBAN", "NIFTY"] and V.list_symbols(D, "2026-12-11") == ["CNXBAN"] and V.list_days(TMP / "nowhere") == [] and V.list_symbols(TMP / "nowhere", "2026-12-14") == [])
(D / "vwap" / "2026-12-14" / "NIFTY.parquet").write_bytes(b"this is not parquet")
check("A DAMAGED OR MISSING FILE READS AS EMPTY BARS, never an error", lambda: len(V.read_bars(D, "2026-12-14", "NIFTY")) == 0 and list(V.read_bars(D, "2026-12-14", "NIFTY").columns) == V.BAR_COLUMNS and len(V.read_bars(D, "2026-12-14", "ZZZ")) == 0)
D2 = folder("atomic"); real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        V.write_bars(D2, "2026-12-14", "NIFTY", H); err_w = None
    except OSError as e:
        err_w = str(e)
finally:
    os.replace = real_replace
check("A WRITE THAT FAILS AT THE LAST STEP leaves neither the file nor a .tmp (a half-written file is never mistaken for a day)", lambda: err_w == "disk full" and not list((D2 / "vwap").rglob("*.parquet")) and not list((D2 / "vwap").rglob("*.tmp")))

# ================================================================ 6. the script: the near-month expiry from the futures table
def make_db(name, rows=None, table=True):
    path = folder(name) / "t.duckdb"
    con = duckdb.connect(str(path))
    if table:
        con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date VARCHAR, trade_date VARCHAR, close DOUBLE, open_interest DOUBLE, volume DOUBLE)")
        if rows: con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.close()
    return path
FROWS = [("NIFTY", "2026-12-29", "2026-12-11", 25800.0, 1.0, 1.0), ("NIFTY", "2027-01-26", "2026-12-11", 25850.0, 1.0, 1.0), ("NIFTY", "2026-12-29", "2026-12-14", 25810.0, 1.0, 1.0), ("NIFTY", "2027-01-26", "2026-12-14", 25860.0, 1.0, 1.0),
         ("NIFTY", "2026-12-29", "2026-12-28", 25900.0, 1.0, 1.0), ("NIFTY", "2027-01-26", "2026-12-28", 25950.0, 1.0, 1.0), ("NIFTY", "2026-12-10", "2026-12-09", 25000.0, 1.0, 1.0), ("CNXBAN", "2026-12-29", "2026-12-14", 60000.0, 1.0, 1.0)]
DBX = make_db("fut", FROWS)
ne = lambda sym, day: safely(lambda: S.near_month_expiry(DBX, sym, day), "(crashed)")
check("THE NEAR-MONTH EXPIRY COMES FROM YOUR FUTURES TABLE: on Monday 14 Dec NIFTY's near month is 29 Dec (not the later 26 Jan); on the expiry day itself (29 Dec, newest rows from 28 Dec) it is still 29 Dec; once that contract has expired (30 Dec) it rolls to 26 Jan; Bank Nifty's only contract is 29 Dec", lambda: ne("NIFTY", "2026-12-14") == date(2026, 12, 29) and ne("NIFTY", "2026-12-29") == date(2026, 12, 29) and ne("NIFTY", "2026-12-30") == date(2027, 1, 26) and ne("CNXBAN", "2026-12-14") == date(2026, 12, 29))
def raised(fn):
    try:
        fn()
    except Exception as e:                                           # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    return None
check("A DAY BEFORE ANY ROW, AN UNKNOWN SYMBOL AND A SYMBOL WHOSE ONLY CONTRACT HAS EXPIRED ALL GIVE None (never a guess): 1 Dec, ZZZ, and Bank Nifty on 30 Dec; a database without the futures table also gives None; a missing database raises a plain DataError",
      lambda: ne("NIFTY", "2026-12-01") is None and ne("ZZZ", "2026-12-14") is None and ne("CNXBAN", "2026-12-30") is None and safely(lambda: S.near_month_expiry(make_db("nofut", table=False), "NIFTY", "2026-12-14"), "(crashed)") is None
      and "DataError: there is no database at" in (raised(lambda: S.near_month_expiry(TMP / "nowhere.duckdb", "NIFTY", "2026-12-14")) or ""))

# ================================================================ 7. the script: fetching
class Fake:
    def __init__(self, frames=None, raises=None): self.frames, self.raises, self.calls = frames or {}, raises or {}, []
    def historical(self, **kw):
        self.calls.append(kw)
        if kw["stock_code"] in self.raises: raise self.raises[kw["stock_code"]]
        return self.frames.get(kw["stock_code"])
    def summary(self): return f"Calls this run: {1 + len(self.calls)} | today: {1 + len(self.calls)}/4800 (cap)"
class CoreError(Exception): pass
CoreError.__module__ = "core.breeze_client"
class SessionExpired(CoreError): pass
SessionExpired.__module__ = "core.breeze_client"
def raw_frame(closes, vols=None, day="2026-12-14", extra=(), code="NIFTY"):
    n = len(closes)
    times = pd.date_range(f"{day} 09:15", periods=n, freq="min").strftime("%Y-%m-%d %H:%M:%S")
    d = pd.DataFrame({"datetime": times, "stock_code": code, "expiry_date": "29-Dec-2026", "open": [f"{c:.2f}" for c in closes], "high": [f"{c + 0.5:.2f}" for c in closes], "low": [f"{c - 0.5:.2f}" for c in closes],
                      "close": [f"{c:.2f}" for c in closes], "volume": [f"{v:.0f}" for v in (vols if vols is not None else [100.0] * n)], "open_interest": [f"{5000 + i}" for i in range(n)]})
    if extra:
        d = pd.concat([d, pd.DataFrame({"datetime": [e[0] for e in extra], "stock_code": code, "expiry_date": "29-Dec-2026", "open": "1.00", "high": "1.00", "low": "1.00", "close": "1.00", "volume": "1", "open_interest": "1"})], ignore_index=True)
    return d
UP = [100 + 0.01 * i for i in range(375)]
DOWN = [200 - 0.02 * i for i in range(375)]
NOW = datetime(2026, 12, 14, 16, 0)
EXPECT = lambda db, sym, day: date(2026, 12, 29)
def run(args, fake=None, factory=None, data=None, now=NOW, lookup=EXPECT):
    out = []
    d = data or folder("run_" + str(abs(hash((tuple(args), id(fake), id(factory))))))
    code = safely(lambda: S.main(list(args) + ["--data", str(d), "--db", str(d / "none.duckdb")], out=out.append, client_factory=(factory or (lambda: fake)), now=now, expiry_lookup=lookup), -99)
    return code, "\n".join(out), d
def no_login(): raise AssertionError("it logged in when it should not have")
FK = Fake({"NIFTY": raw_frame(UP, extra=[("2026-12-14 08:00:00", ), ("2026-12-14 16:00:00", ), ("2026-12-13 10:00:00", )]), "CNXBAN": raw_frame(DOWN, code="CNXBAN")})
c1, t1, d1 = run(["fetch"], FK)
nb, cb = V.read_bars(d1, "2026-12-14", "NIFTY"), V.read_bars(d1, "2026-12-14", "CNXBAN")
check("THE FETCH, END TO END, BY HAND: NIFTY's session of 375 minutes (closes 100.00 rising by 0.01, equal volume of 100) has a VWAP of exactly 101.87 (the mean of the closes: 100 + 0.01 x 187) and its last close 103.74 is (103.74 - 101.87) / 101.87 = +1.84% above it, above the running VWAP in 374 of 375 minutes (the first minute closed ON it) = 100% when rounded, crossing it 0 times, volume 37,500; the three rows outside the session (08:00, 16:00 and another day) are dropped",
      lambda: c1 == 0 and len(nb) == 375 and "NIFTY (expiry 29 Dec 2026): 375 bars, VWAP 101.87, close 103.74 above it (+1.84%), closed above the running VWAP 100% of the minutes, crossed it 0 time(s), volume 37,500." in t1 and nb["dt"].min() == T("2026-12-14 09:15") and nb["dt"].max() == T("2026-12-14 15:29") and close(V.summarize(nb)["vwap"], 101.87, 1e-9))
check("...AND BANK NIFTY'S FALLING TWIN (closes 200 falling by 0.02, same volume): VWAP 196.26 (200 - 0.02 x 187), last close 192.52 = -1.91% BELOW it, 0% of the minutes above, volume 37,500; each symbol is saved in its own file under data/vwap/2026-12-14/", lambda: "CNXBAN (expiry 29 Dec 2026): 375 bars, VWAP 196.26, close 192.52 below it (-1.91%), closed above the running VWAP 0% of the minutes, crossed it 0 time(s), volume 37,500." in t1 and len(cb) == 375 and V.list_symbols(d1, "2026-12-14") == ["CNXBAN", "NIFTY"])
check("THE REQUEST IS EXACTLY WHAT BREEZE EXPECTS, one per symbol: 1-minute bars of the NFO futures, from the day's start to the NEXT day's start (a whole day), the near-month expiry, the stock code (NIFTY, then CNXBAN, the Breeze code for Bank Nifty); two requests in all and the client's own call counter is printed; the first line shows Breeze's columns",
      lambda: len(FK.calls) == 2 and FK.calls[0] == {"interval": "1minute", "from_date": datetime(2026, 12, 14), "to_date": datetime(2026, 12, 15), "stock_code": "NIFTY", "exchange_code": "NFO", "product_type": "futures", "expiry_date": datetime(2026, 12, 29)} and FK.calls[1]["stock_code"] == "CNXBAN" and "Calls this run: 3 | today: 3/4800 (cap)" in t1
      and any(l.startswith("Breeze's columns: datetime, stock_code, expiry_date, open, high, low, close, volume, open_interest") for l in t1.splitlines()) and t1.count("Breeze's columns:") == 1)
FKc = Fake({"NIFTY": raw_frame(UP, vols=list(np.cumsum([100.0] * 375)))})
c2, t2, d2 = run(["fetch", "--symbols", "NIFTY"], FKc)
check("A VOLUME THAT IS A RUNNING TOTAL IS UNDONE AND SAID SO: Breeze's volume 100, 200, ... 37,500 gives the same VWAP 101.87 and total 37,500 as the per-minute version, and the line adds that it 'looked like a running total and was turned into per-minute volume'", lambda: c2 == 0 and "VWAP 101.87" in t2 and "volume 37,500." in t2 and "looked like a running total and was turned into per-minute volume" in t2 and close(V.read_bars(d2, "2026-12-14", "NIFTY")["volume"].sum(), 37500.0))
c3, t3, d3 = run(["fetch", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP[:300])}))
check("A SHORT DAY IS SAVED WITH A NOTE ('75 of the 375 minutes of a full session are missing (300 bars)'), and a later FULLER fetch replaces it while a later SHORTER one is kept out: re-running with 375 bars gives 375 in the file; re-running that with 200 bars says a fuller fetch is already saved and the file stays at 375",
      lambda: c3 == 0 and "Note: 75 of the 375 minutes of a full session are missing (300 bars)." in t3 and len(V.read_bars(d3, "2026-12-14", "NIFTY")) == 300 and run(["fetch", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP)}), data=d3)[0] == 0 and len(V.read_bars(d3, "2026-12-14", "NIFTY")) == 375
      and "A fuller fetch of that day is already saved" in run(["fetch", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP[:200])}), data=d3)[1] and len(V.read_bars(d3, "2026-12-14", "NIFTY")) == 375)

# ---- when it should not go ahead (and must not even log in)
c4, t4, d4 = run(["fetch"], factory=no_login, now=datetime(2026, 12, 14, 14, 0))
c5, t5, d5 = run(["fetch", "--force"], Fake({"NIFTY": raw_frame(UP[:300]), "CNXBAN": raw_frame(DOWN[:300], code="CNXBAN")}), now=datetime(2026, 12, 14, 14, 0))
check("TOO EARLY IS A STOP BEFORE LOGGING IN: at 14:00 on the day itself it says the session is not over and to run after 15:40, exit 1, nothing fetched; --force lets it go ahead and save what is there; at exactly 15:40 it goes ahead without --force", lambda: c4 == 1 and "the session is not over (it is 14:00). Run this after 15:40" in t4 and c5 == 0 and len(V.list_symbols(d5, "2026-12-14")) == 2 and run(["fetch"], Fake({"NIFTY": raw_frame(UP), "CNXBAN": raw_frame(DOWN, code="CNXBAN")}), now=datetime(2026, 12, 14, 15, 40))[0] == 0 and run(["fetch"], factory=no_login, now=datetime(2026, 12, 14, 15, 39))[0] == 1)
c6, t6, _ = run(["fetch", "--day", "2026-12-13"], factory=no_login)
c7, t7, _ = run(["fetch", "--day", "2026-12-15"], factory=no_login)
c7b, t7b, _ = run(["fetch", "--day", "2026-12-12"], factory=no_login)
check("A WEEKEND (Sunday 13 and Saturday 12 Dec) AND A FUTURE DAY (15 Dec) ARE REFUSED BEFORE LOGGING IN, each with its reason and exit 1; an earlier weekday needs no wait (a past day can be fetched at any hour)", lambda: c6 == 1 and "is a weekend: there was no session" in t6 and c7b == 1 and "weekend" in t7b and c7 == 1 and "is in the future" in t7 and run(["fetch", "--day", "2026-12-11"], Fake({"NIFTY": raw_frame(UP, day="2026-12-11"), "CNXBAN": raw_frame(DOWN, day="2026-12-11", code="CNXBAN")}), now=datetime(2026, 12, 14, 8, 0), lookup=EXPECT)[0] == 0)
c8, t8, _ = run(["fetch", "--day", "2026-13-45"], factory=no_login)
c8b, t8b, _ = run(["fetch", "--expiry", "29/12/2026"], factory=no_login)
c8c, t8c, _ = run(["fetch", "--symbols", " , "], factory=no_login)
check("A DATE OR EXPIRY THAT IS NOT YEAR-MONTH-DAY, AND AN EMPTY SYMBOL LIST, ARE PLAIN STOPS before anything else", lambda: c8 == 1 and "--day must look like 2026-12-14" in t8 and c8b == 1 and "--expiry must look like" in t8b and c8c == 1 and "no symbols were given" in t8c)
c9, t9, _ = run(["fetch"], factory=no_login, lookup=lambda s, d, e: None)
c10, t10, _ = run(["fetch"], factory=no_login, lookup=lambda s, d, e: (_ for _ in ()).throw(KeyError("SECRET-TOKEN-123")))
class DataError(Exception): pass
c11, t11, _ = run(["fetch"], factory=no_login, lookup=lambda s, d, e: (_ for _ in ()).throw(DataError("there is no database at x.")))
check("AN UNKNOWN EXPIRY STOPS BEFORE LOGGING IN with the way out (--expiry); a lookup that fails with a surprise is named by its TYPE only (never its text, which could hold a secret); a database problem shows its plain message", lambda: c9 == 1 and "no future of NIFTY is stored" in t9 and "Give it with --expiry YYYY-MM-DD" in t9 and c10 == 1 and "(KeyError)" in t10 and "SECRET-TOKEN-123" not in t10 and c11 == 1 and "(there is no database at x.)" in t11)
looked = []
c12, t12, d12 = run(["fetch", "--expiry", "2027-01-26", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP)}), lookup=lambda s, d, e: looked.append(1) or date(2026, 12, 29))
FK12 = Fake({"NIFTY": raw_frame(UP)})
run(["fetch", "--expiry", "2027-01-26", "--symbols", "NIFTY"], FK12, lookup=lambda s, d, e: looked.append(1) or date(2026, 12, 29))
check("--expiry OVERRIDES THE LOOKUP (the lookup is not even called) and is what is requested: the request carries 26 Jan 2027", lambda: c12 == 0 and looked == [] and FK12.calls[0]["expiry_date"] == datetime(2027, 1, 26) and "expiry 26 Jan 2027" in t12)
FK13 = Fake({})
c13, t13, d13 = run(["fetch", "--dry-run"], factory=lambda: FK13)
check("A DRY RUN SHOWS THE PLAN AND SENDS NOTHING: each symbol with its expiry, 'Dry run: 2 request(s) would be sent (plus the login)', no login, no request, no file", lambda: c13 == 0 and "NIFTY: near-month future, expiry Tue 29 Dec 2026, bars of Mon 14 Dec 2026." in t13 and "Dry run: 2 request(s) would be sent (plus the login). Nothing was fetched and nothing was saved." in t13 and FK13.calls == [] and not (d13 / "vwap").exists())
# ---- when Breeze or the data misbehave
c14, t14, _ = run(["fetch"], factory=lambda: (_ for _ in ()).throw(CoreError("Missing in secrets.toml: ['BZW_BREEZE_SESSION']")))
c15, t15, _ = run(["fetch"], factory=lambda: (_ for _ in ()).throw(KeyError("API-SECRET-777")))
check("A LOGIN THAT FAILS: the project's own message is shown; any other error by type only (never its text); exit 1; no request", lambda: c14 == 1 and "STOP: Missing in secrets.toml: ['BZW_BREEZE_SESSION']" in t14 and c15 == 1 and t15.splitlines()[-1] == "STOP: KeyError" and "API-SECRET-777" not in t15)
FK16 = Fake({"CNXBAN": raw_frame(DOWN, code="CNXBAN")}, raises={"NIFTY": CoreError("Session key expired while running. Generate a new one.")})
c16, t16, d16 = run(["fetch"], FK16)
check("ONE SYMBOL FAILING DOES NOT STOP THE OTHER: NIFTY's request fails (its error is shown), Bank Nifty is fetched and saved, the exit code is 1 so it is not missed", lambda: c16 == 1 and "NIFTY: the bars could not be fetched (Session key expired while running. Generate a new one.)." in t16 and V.list_symbols(d16, "2026-12-14") == ["CNXBAN"] and len(FK16.calls) == 2)
FK17 = Fake({"CNXBAN": raw_frame(DOWN, code="CNXBAN")}, raises={"NIFTY": SessionExpired("Session key is expired or invalid.")})
c17, t17, d17 = run(["fetch"], FK17)
check("AN EXPIRED SESSION STOPS THE RUN (the next request would fail the same way): after NIFTY's SessionExpired Bank Nifty is not requested; exit 1", lambda: c17 == 1 and len(FK17.calls) == 1 and "Session key is expired or invalid." in t17 and V.list_symbols(d17, "2026-12-14") == [])
FK18 = Fake({"NIFTY": raw_frame(UP), "CNXBAN": pd.DataFrame()})
c18, t18, d18 = run(["fetch"], FK18)
check("NO ROWS (a holiday, or a future Breeze does not offer) IS SAID IN WORDS, NOTHING IS SAVED FOR THAT SYMBOL, THE OTHER IS, AND THE EXIT CODE IS 1: 'CNXBAN: Breeze returned no rows for 14 Dec 2026 ...'", lambda: c18 == 1 and "CNXBAN: Breeze returned no rows for 14 Dec 2026" in t18 and V.list_symbols(d18, "2026-12-14") == ["NIFTY"])
c19, t19, d19 = run(["fetch", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP).drop(columns=["volume"])}))
check("ROWS WITHOUT A VOLUME COLUMN ARE REFUSED WITH THE COLUMNS FOUND (so they can be pasted): 'no volume column ... (columns found: datetime, ...)'; nothing saved; exit 1", lambda: c19 == 1 and "no volume column" in t19 and "columns found: datetime, stock_code" in t19 and "Nothing was saved." in t19 and not (d19 / "vwap").exists())
c20, t20, d20 = run(["fetch", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP[:50], day="2026-12-11")}))
c21, t21, d21 = run(["fetch", "--symbols", "NIFTY"], Fake({"NIFTY": raw_frame(UP, vols=[0.0] * 375)}))
check("ROWS ALL OUTSIDE THE DAY'S SESSION (Breeze sent another day's) AND A DAY WITH NO VOLUME AT ALL ARE EACH REFUSED IN WORDS ('none of the 50 rows ... falls inside the 09:15 to 15:30 session'; '375 bars but no volume in any of them, so there is no VWAP'); nothing saved; exit 1", lambda: c20 == 1 and "none of the 50 rows Breeze returned falls inside the 09:15 to 15:30 session of 14 Dec 2026" in t20 and not (d20 / "vwap").exists() and c21 == 1 and "375 bars but no volume in any of them, so there is no VWAP" in t21 and not (d21 / "vwap").exists())
# ---- show and status
oshow, ostat, oempty = [], [], []
oone = []; S.main(["show", "--data", str(d1), "--day", "2026-12-01"], out=oone.append)
cs = S.main(["show", "--data", str(d1)], out=oshow.append); ct = S.main(["status", "--data", str(d1)], out=ostat.append); ce = S.main(["status", "--data", str(folder("empty"))], out=oempty.append); cs2 = S.main(["show", "--data", str(d1), "--day", "2026-12-14"], out=[].append)
check("SHOW AND STATUS READ THE FILES: show prints each saved day and symbol with its bars, VWAP, close against it, crosses and share above; status lists the days and symbols with their bar counts; an empty folder says how to start; --day picks one day; all exit 0",
      lambda: cs == 0 and ct == 0 and ce == 0 and cs2 == 0 and any(l.startswith("Mon 14 Dec 2026 NIFTY: 375 bars, VWAP 101.87, close 103.74 (+1.84% above it), crossed 0 time(s), above 100% of the minutes.") for l in oshow) and any("Mon 14 Dec 2026 CNXBAN: 375 bars, VWAP 196.26" in l and "-1.91% below it" in l for l in oshow)
      and "1 day(s) saved, newest Mon 14 Dec 2026." in ostat and any("CNXBAN (375 bars), NIFTY (375 bars)" in l for l in ostat) and any("Nothing saved yet. Run (after 15:40):  python scripts/vwap.py fetch" in l for l in oempty) and any("No VWAP days are saved for 2026-12-01" in l for l in oone))
src = (ROOT / "scripts" / "vwap.py").read_text(encoding="utf-8") + (ROOT / "core" / "vwap.py").read_text(encoding="utf-8")
check("NO ORDER CAN BE PLACED, NO SECRET IS READ OR PRINTED AND THE DATABASE IS ONLY READ (through core.fno_data's read-only opener): no order call, no secrets file, no password prompt, no SQL of its own, one single historical request per symbol, and the files are written atomically (one os.replace)",
      lambda: all(w not in src for w in ("place_order", "square_off", "tomllib", "tomli", "read_text", "getpass", "input(", "import duckdb", "duckdb.connect", "INSERT ", "UPDATE ", "DELETE ", "DROP ", "CREATE ")) and src.count(".historical(") == 1 and src.count("os.replace(") == 1)
print(f"\nAll {passed} checks passed.")
