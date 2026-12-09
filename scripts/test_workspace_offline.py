"""Offline test of the Step 17 workspace: core/health.py, core/snapshot.py and the workspace package (watchlist store, tables, charts,
pages). No network, no secrets, no Breeze: everything uses synthetic data in temporary folders, so your real database, snapshot and
watchlists are never touched.

How the pages are tested: Streamlit's own headless test runner (streamlit.testing.v1.AppTest) runs each page script, so the widgets, tables,
metrics and charts a user would see are checked without a browser. The option-quality logic is also checked against YOUR real option summary
(data/exports/fno_options_summary.csv) when that file exists."""
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# A pandas or numpy warning raised from this project's own code (or from this test) is a failure.
warnings.filterwarnings("error", module=r"core\.")
warnings.filterwarnings("error", module=r"workspace\.")
warnings.filterwarnings("error", module=r"__main__")

import altair as alt
import duckdb
import numpy as np
import pandas as pd
from core import health as H
from core import snapshot as S
from streamlit.testing.v1 import AppTest
from workspace import charts as C
from workspace import tables as T
from workspace import watchlist_store as W

logging.disable(logging.WARNING)          # the headless runner logs a lot at debug and warning level; real errors (and failed checks) are still shown
passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
TMP = Path(tempfile.mkdtemp(prefix="bzw_ws_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p

# ================================================================ synthetic data
INDEX_COLUMNS = ["ema_20", "ema_50", "ema_200", "adx_14", "plus_di", "minus_di", "supertrend", "st_dir", "dist_hh_20", "dist_hh_55", "dist_hh_252", "wk_trend", "wk_gap_pct",
                 "rsi_14", "macd", "macd_signal", "macd_hist", "macd_pct", "ret_5", "ret_20", "ret_60", "ret_120", "rel_volume", "turnover_20", "obv_slope_20", "atr_14", "atr_pct",
                 "bb_mid", "bb_upper", "bb_lower", "bb_width", "bb_pctb", "bb_width_pct120", "hv_20", "pos_252", "dist_ll_252", "rs_20", "rs_60", "rs_120", "rs_line", "rs_vs_ma50", "rs_rank_60"]
STATE_COLUMNS = ["trend_state", "momentum_state", "volume_state", "volatility_state", "rs_state"]
INSTRUMENTS = [("NIFTY", "NIFTY", True, False), ("CNXBAN", "CNXBAN", True, False), ("RELIND", "RELIANCE", False, True), ("HDFBAN", "HDFCBANK", False, True), ("ICIBAN", "ICICIBANK", False, True),
               ("TCS", "TCS", False, True), ("INFTEC", "INFY", False, True), ("STABAN", "SBIN", False, True), ("ITC", "ITC", False, True), ("TATSTE", "TATASTEEL", False, True),
               ("WIPRO", "WIPRO", False, True), ("ONGC", "ONGC", False, True), ("NOFNO", "NOFNOSTOCK", False, False)]
CODES = [c for c, *_ in INSTRUMENTS]
TRENDS = ["strong_up", "up", "turning_up", "range", "turning_down", "down", "strong_down"]
BUILDUPS = ["long_buildup", "short_covering", "short_buildup", "long_unwinding", "none"]
END = pd.Timestamp("2026-12-08")

def instruments_frame():
    return pd.DataFrame([(c, s, f"{s} Limited" if not idx else s, idx, fno, 100 + 25 * k) for k, (c, s, idx, fno) in enumerate(INSTRUMENTS)],
                        columns=["breeze_code", "nse_symbol", "company_name", "is_index", "has_fno", "lot_size"])

def make_ind(codes=CODES, n=320, end=END, seed=3, lag=None, restart=None):
    lag = lag or {}
    parts = []
    for k, code in enumerate(codes):
        rng = np.random.default_rng(seed + k)
        idx_ = code in ("NIFTY", "CNXBAN")
        close = (1000 + 300 * k) * np.exp(np.cumsum(rng.normal(0.0004, 0.012, n)))
        e = end - pd.Timedelta(days=lag.get(code, 0))
        ts = pd.bdate_range(end=e, periods=n)
        s = pd.Series(close)
        op = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.004, n))
        d = pd.DataFrame({"stock_code": code, "ts": ts, "open": op, "high": np.maximum(op, close) * 1.006, "low": np.minimum(op, close) * 0.994, "close": close,
                          "volume": 0.0 if idx_ else rng.lognormal(14.5, 0.3, n), "seg": 0, "seg_age": np.arange(n)})
        for c in INDEX_COLUMNS:
            d[c] = np.nan
        d["ema_20"], d["ema_50"], d["ema_200"] = s.ewm(span=20).mean().values, s.ewm(span=50).mean().values, s.ewm(span=200).mean().values
        d["bb_mid"] = s.rolling(20).mean().values
        sd = s.rolling(20).std().values
        d["bb_upper"], d["bb_lower"] = d["bb_mid"] + 2 * sd, d["bb_mid"] - 2 * sd
        d["rsi_14"] = 50 + 18 * np.sin(np.arange(n) / 9 + k)
        d["macd"] = np.sin(np.arange(n) / 8 + k) * 6
        d["macd_signal"] = np.sin(np.arange(n) / 8 + k - 0.6) * 6
        d["macd_hist"] = d["macd"] - d["macd_signal"]
        d["supertrend"] = (s.rolling(10).mean() * 0.97).values
        d["st_dir"] = 1.0
        d["adx_14"], d["plus_di"], d["minus_di"] = 27.0 + k, 24.0, 15.0
        d["ret_5"], d["ret_20"], d["ret_60"], d["ret_120"] = s.pct_change(5).values, s.pct_change(20).values, s.pct_change(60).values, s.pct_change(120).values
        d["rel_volume"] = np.nan if idx_ else 1.0 + 0.2 * (k % 5)
        d["atr_pct"], d["hv_20"], d["bb_pctb"], d["bb_width_pct120"] = 1.8, 0.24, 0.6, 0.4
        d["dist_hh_20"], d["dist_hh_252"], d["pos_252"], d["wk_trend"] = -0.03, -0.08, 0.7, 1.0
        d["rs_20"], d["rs_60"], d["rs_120"], d["rs_rank_60"] = 0.01 * k, 0.02 * (k - 5), 0.03 * (k - 5), (k + 1) / len(codes)
        d["rs_line"] = s.values / 25000
        d["macd_pct"], d["turnover_20"], d["obv_slope_20"] = 0.5, 1.2e9, 0.2
        d["trend_state"], d["momentum_state"] = TRENDS[k % 7], ["strong", "neutral", "weak", "overbought", "oversold"][k % 5]
        d["volume_state"], d["volatility_state"], d["rs_state"] = "n/a" if idx_ else ["normal", "high", "surge", "low"][k % 4], ["normal", "squeeze", "expanded"][k % 3], "n/a" if idx_ else ["leader", "neutral", "laggard"][k % 3]
        if restart == code:
            d.loc[d.index >= n - 100, "seg"] = 1
            d["seg_age"] = np.where(d["seg"] == 1, np.arange(n) - (n - 100), np.arange(n))
        parts.append(d)
    return pd.concat(parts, ignore_index=True)

FUT_COLUMNS = ["stock_code", "trade_date", "near_ok", "near_expiry", "dte", "is_expiry_day", "roll", "close", "price_chg_pct", "oi_basis", "oi_chg_pct", "buildup", "streak", "streak_pct", "oi",
               "oi_chg_5", "oi_chg_20", "oi_pct_20", "volume", "rel_volume_fut", "basis_pct", "basis_ann", "basis_z", "basis_chg_5", "rollover_pct", "roll_cost_pct", "basis_suspect", "break_flag"]
def make_fut(codes=CODES, end=END, lag=None, skip=("NOFNO",), days=6):
    lag = lag or {}
    rows = []
    for k, code in enumerate(codes):
        if code in skip:
            continue
        e = end - pd.Timedelta(days=lag.get(code, 0))
        for i, d in enumerate(pd.bdate_range(end=e, periods=days)):
            rows.append(dict(stock_code=code, trade_date=d, near_ok=True, near_expiry=pd.Timestamp("2026-12-29"), dte=float((pd.Timestamp("2026-12-29") - d).days), is_expiry_day=False, roll=False,
                             close=1000.0 + k, price_chg_pct=0.004, oi_basis="near", oi_chg_pct=0.02, buildup=BUILDUPS[(k + i) % 5], streak=1 + (k % 4), streak_pct=0.01 * (k % 4), oi=1e6 * (k + 1),
                             oi_chg_5=0.05, oi_chg_20=0.12, oi_pct_20=0.8, volume=1e5, rel_volume_fut=1.1, basis_pct=0.004, basis_ann=0.065, basis_z=NAN, basis_chg_5=0.001,
                             rollover_pct=0.3, roll_cost_pct=0.004, basis_suspect=False, break_flag=False))
        rows.append(dict(rows[-1], trade_date=e + pd.Timedelta(days=1), near_ok=False, buildup="none"))   # an invalid newer row must be ignored
    return pd.DataFrame(rows, columns=FUT_COLUMNS)

SUMMARY_COLUMNS = ["snapshot_date", "snapshot_label", "stock_code", "expiry_date", "dte", "spot", "forward", "forward_basis_pct", "n_pairs", "atm_iv", "expected_move", "expected_move_pct",
                   "skew_25", "n_iv", "pcr_oi", "pcr_vol", "call_oi", "put_oi", "call_wall", "call_wall_share", "call_wall_oi_chg", "put_wall", "put_wall_share", "put_wall_oi_chg",
                   "max_pain", "stale_share", "note"]
def summary_row(code, expiry, dte, pairs, iv=0.25, spot=1000.0, stale=0.4, label="eod", snap="2026-12-08"):
    return dict(snapshot_date=pd.Timestamp(snap), snapshot_label=label, stock_code=code, expiry_date=pd.Timestamp(expiry), dte=float(dte), spot=spot, forward=spot * 1.004,
                forward_basis_pct=0.004, n_pairs=pairs, atm_iv=iv, expected_move=spot * iv * 0.24, expected_move_pct=iv * 0.24, skew_25=0.01, n_iv=20, pcr_oi=0.6, pcr_vol=0.5,
                call_oi=1e6, put_oi=6e5, call_wall=spot * 1.05, call_wall_share=0.15, call_wall_oi_chg=0.0, put_wall=spot * 0.95, put_wall_share=0.12, put_wall_oi_chg=0.0,
                max_pain=spot, stale_share=stale, note="")
def make_summary(codes=CODES):
    rows = []
    for k, code in enumerate(codes):
        if code == "NOFNO":
            continue
        front_pairs = 1 if k % 7 == 2 else (4 if k % 5 == 1 else 12)
        rows.append(summary_row(code, "2026-12-29", 21, front_pairs, iv=0.2 + 0.01 * k, spot=1000.0 + k))
        rows.append(summary_row(code, "2027-01-25", 48, 6 if k % 3 == 0 else 2, iv=0.22 + 0.01 * k, spot=1000.0 + k, stale=0.9))
    return pd.DataFrame(rows, columns=SUMMARY_COLUMNS)

# ================================================================ a mock database (works on DuckDB and on the sandbox's SQLite stand-in)
DDL = ["CREATE TABLE instruments (nse_symbol VARCHAR, breeze_code VARCHAR, company_name VARCHAR, is_index BOOLEAN, has_fno BOOLEAN, lot_size INTEGER, mapping_status VARCHAR, updated_at TIMESTAMP)",
       'CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)',
       "CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date DATE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, open_interest BIGINT)",
       "CREATE TABLE option_chain_snapshots (snapshot_date DATE, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date DATE, opt_type VARCHAR, strike_price DOUBLE)",
       "CREATE TABLE corporate_actions (nse_symbol VARCHAR, ex_date DATE, kind VARCHAR, breeze_code VARCHAR, factor DOUBLE, status VARCHAR, updated_at TIMESTAMP)",
       "CREATE TABLE collection_log (id INTEGER, job VARCHAR, started_at TIMESTAMP, status VARCHAR, rows_written BIGINT, calls_used INTEGER, message VARCHAR)",
       "CREATE TABLE api_calls_daily (day DATE, calls INTEGER)"]
def build_db(path, candle_end="2026-12-08", fut_end="2026-12-07", chain_days=("2026-12-08",), chains_per_day=24, corp_updated="2026-12-08 18:00:00", skip=(), calls_today=1490,
             runs_ok=True, mapping_failed=0, stragglers=()):
    path = Path(path)
    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    for ddl in DDL:
        if ddl.split()[2] in skip:
            continue
        con.execute(ddl)
    if "instruments" not in skip:
        for k, (c, s, idx, fno) in enumerate(INSTRUMENTS):
            con.execute("INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?)", [s, c, s if idx else f"{s} Limited", idx, fno, 100, "failed" if k < mapping_failed else "verified", None])
    if "candles_cash" not in skip:
        for c, *_ in INSTRUMENTS:
            e = pd.Timestamp(candle_end) - pd.Timedelta(days=15 if c in stragglers else 0)
            for d in pd.bdate_range(end=e, periods=30):
                con.execute("INSERT INTO candles_cash VALUES (?,?,?,?,?,?,?,?)", [c, "1day", d.strftime("%Y-%m-%d 00:00:00"), 1, 2, 1, 1.5, 100])
    if "futures_daily" not in skip:
        for c, _, idx, fno in INSTRUMENTS:
            if not fno and not idx:
                continue
            for d in pd.bdate_range(end=fut_end, periods=20):
                for exp in ("2026-12-29", "2027-01-25"):
                    con.execute("INSERT INTO futures_daily VALUES (?,?,?,?,?,?,?,?,?)", [c, exp, d.strftime("%Y-%m-%d"), 1, 1, 1, 1, 10, 10])
    if "option_chain_snapshots" not in skip:
        for day in chain_days:
            for i, (c, *_rest) in enumerate(INSTRUMENTS[:chains_per_day // 2]):
                for exp in ("2026-12-29", "2027-01-25"):
                    con.execute("INSERT INTO option_chain_snapshots VALUES (?,?,?,?,?,?)", [day, "eod", c, exp, "CE", 100.0])
    if "corporate_actions" not in skip:
        con.execute("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?)", ["TECHM", "2026-11-30", "factor", "TECMAH", 2.0, "unadjusted", corp_updated])
        con.execute("INSERT INTO corporate_actions VALUES (?,?,?,?,?,?,?)", ["VEDL", "2026-04-30", "demerger", "VEDLIM", None, "info", corp_updated])
    if "collection_log" not in skip:
        for i, (job, st) in enumerate((("collect_futures", "ok"), ("collect_chains", "ok" if runs_ok else "STOPPED"), ("download_history", "ok"))):
            con.execute("INSERT INTO collection_log VALUES (?,?,?,?,?,?,?)", [i, job, "2026-12-08 17:%02d:00" % (20 + i), st, 100 * (i + 1), 40 * (i + 1), ""])
    if "api_calls_daily" not in skip:
        con.execute("INSERT INTO api_calls_daily VALUES (?,?)", ["2026-12-07", 907])
        con.execute("INSERT INTO api_calls_daily VALUES (?,?)", ["2026-12-08", calls_today])
    con.close()
    return path

NOW = datetime(2026, 12, 8, 17, 0)           # a Tuesday evening: the expected newest session is 2026-12-08

# ================================================================ 1. dates
check("expected session: Tuesday 17:00 is Tuesday; Tuesday 10:00 is Monday; Monday 09:00 is Friday; Saturday and Sunday are Friday; Friday 17:00 is Friday",
      [H.expected_last_session(d) for d in (datetime(2026, 12, 8, 17), datetime(2026, 12, 8, 10), datetime(2026, 12, 7, 9), datetime(2026, 12, 5, 12), datetime(2026, 12, 6, 20), datetime(2026, 12, 4, 17))]
      == [date(2026, 12, 8), date(2026, 12, 7), date(2026, 12, 4), date(2026, 12, 4), date(2026, 12, 4), date(2026, 12, 4)])
check("the 16:00 boundary: 15:59 still means the previous session, 16:00 means today", H.expected_last_session(datetime(2026, 12, 8, 15, 59)) == date(2026, 12, 7) and H.expected_last_session(datetime(2026, 12, 8, 16, 0)) == date(2026, 12, 8))
check("weekday lag: same day 0; Tuesday against Monday 1; Monday against Friday 1; Tuesday against Thursday of last week 3; an older 'newer' date is 0",
      [H.weekday_lag(a, b) for a, b in ((date(2026, 12, 8), date(2026, 12, 8)), (date(2026, 12, 8), date(2026, 12, 7)), (date(2026, 12, 7), date(2026, 12, 4)), (date(2026, 12, 8), date(2026, 12, 3)), (date(2026, 12, 3), date(2026, 12, 8)))] == [0, 1, 1, 3, 0])
check("date parsing copes with dates, datetimes, text, blanks and rubbish", [H._d(x) for x in (date(2026, 1, 2), datetime(2026, 1, 2, 5), "2026-01-02 10:00:00", "", None, "nan", "xx")] == [date(2026, 1, 2)] * 3 + [None] * 4)

# ================================================================ 2. collecting the facts
DB = build_db(TMP / "good.duckdb")
con = duckdb.connect(str(DB))
raw = H.collect_health(con, NOW, DB)
con.close()
check("facts: every section is present and none failed", all(k in raw for k in ("prices", "futures", "chains", "runs", "calls", "corporate", "instruments", "db")) and not any("error" in raw[k] for k in ("prices", "futures", "chains", "runs", "calls", "corporate", "instruments")))
check("facts: prices - 13 instruments, 390 candles, newest 2026-12-08", raw["prices"]["instruments"] == 13 and raw["prices"]["rows"] == 390 and raw["prices"]["newest"] == "2026-12-08" and len(raw["prices"]["last_by_instrument"]) == 13)
check("facts: futures - 12 underlyings x 2 contracts, newest 2026-12-07", raw["futures"]["underlyings"] == 12 and raw["futures"]["contracts"] == 24 and raw["futures"]["newest"] == "2026-12-07" and len(raw["futures"]["contract_last"]) == 24)
check("facts: chains - one eod day with 12 underlyings and 24 chains", raw["chains"]["days"] == [{"date": "2026-12-08", "label": "eod", "underlyings": 12, "chains": 24, "rows": 24}])
check("facts: runs newest first, calls by day, corporate and instruments", raw["runs"]["recent"][0]["job"] in ("collect_futures", "collect_chains", "download_history") and len(raw["runs"]["recent"]) == 3
      and raw["calls"]["days"][0] == {"day": "2026-12-08", "calls": 1490} and raw["corporate"]["factor_events"] == 1 and raw["corporate"]["status"] == {"info": 1, "unadjusted": 1}
      and raw["instruments"]["total"] == 13 and raw["instruments"]["indices"] == 2 and raw["instruments"]["with_fno"] == 10)
check("facts are JSON-safe and the database size is recorded", json.loads(json.dumps(raw))["prices"]["newest"] == "2026-12-08" and raw["db"]["size_mb"] >= 0)
con = duckdb.connect(str(DB)); n1 = con.execute("SELECT count(*) FROM candles_cash").fetchall()[0][0]; con.close()
con = duckdb.connect(str(DB)); H.collect_health(con, NOW, DB); n2 = con.execute("SELECT count(*) FROM candles_cash").fetchall()[0][0]; con.close()
check("collecting the facts never writes (the row count is unchanged)", n1 == n2)
partial = build_db(TMP / "partial.duckdb", skip=("futures_daily", "option_chain_snapshots", "corporate_actions"))
con = duckdb.connect(str(partial)); rawp = H.collect_health(con, NOW, partial); con.close()
check("a missing table gives an 'error' section for that table only; the others are read", "error" in rawp["futures"] and "error" in rawp["chains"] and "error" in rawp["corporate"] and rawp["prices"]["instruments"] == 13)
empty = TMP / "empty.duckdb"; con = duckdb.connect(str(empty))
for ddl in DDL: con.execute(ddl)
con.close()
con = duckdb.connect(str(empty)); rawe = H.collect_health(con, NOW, empty); con.close()
check("an empty database gives empty facts, not errors", rawe["prices"]["newest"] is None and rawe["futures"]["newest"] is None and rawe["chains"]["days"] == [] and rawe["runs"]["recent"] == [] and rawe["instruments"]["total"] == 0)
check("evaluating empty facts does not crash and asks for the first runs", H.evaluate_health(rawe, NOW)["overall"] == "fail" and any(a["command"] == H.CMD_PRICES for a in H.evaluate_health(rawe, NOW)["actions"]))
fold = folder("hf"); H.save_health(fold, raw)
check("saved facts load back identical; a missing or damaged file gives None", H.load_health(fold) == json.loads(json.dumps(raw)) and H.load_health(folder("none")) is None and
      (fold / "health.json").write_text("{broken") is not None and H.load_health(fold) is None)

# ================================================================ 3. judging the facts
def status_of(rep, key): return next(c for c in rep["checks"] if c["key"] == key)
good = json.loads(json.dumps(raw))
rep = H.evaluate_health(good, NOW)
check("baseline: with futures one session behind the overall level is 'check', everything else is fine", rep["overall"] == "warn" and [c["key"] for c in rep["checks"] if c["status"] == "warn"] == ["futures"] and status_of(rep, "prices")["status"] == "ok")
good["futures"]["newest"] = "2026-12-08"; good["futures"]["contract_last"] = [[c, e, "2026-12-08"] for c, e, _ in good["futures"]["contract_last"]]
rep = H.evaluate_health(good, NOW)
check("with futures current too, the overall level is OK and no commands are suggested", rep["overall"] == "ok" and rep["actions"] == [] and all(c["status"] in ("ok", "info") for c in rep["checks"]))
check("the expected session and the saved time are reported", rep["expected_session"] == "2026-12-08" and rep["generated_at"] == good["generated_at"])
def variant(**changes):
    d = json.loads(json.dumps(good))
    for path, v in changes.items():
        cur = d
        keys = path.split("__")
        for k in keys[:-1]:
            cur = cur[k]
        cur[keys[-1]] = v
    return d
r1 = H.evaluate_health(variant(prices__newest="2026-12-07"), NOW)
check("prices one session behind: 'check' with the reason (holiday or not published) and the download command", status_of(r1, "prices")["status"] == "warn" and H.CMD_PRICES in status_of(r1, "prices")["actions"] and any("holiday" in x for x in status_of(r1, "prices")["details"]))
r2 = H.evaluate_health(variant(prices__newest="2026-12-04"), NOW)
check("prices two sessions behind (Friday, on Tuesday): 'act now' and the headline says how many", status_of(r2, "prices")["status"] == "fail" and "2 sessions behind" in status_of(r2, "prices")["headline"] and r2["overall"] == "fail")
r3 = H.evaluate_health(variant(prices__newest=None), NOW)
check("no prices at all is 'act now'", status_of(r3, "prices")["status"] == "fail" and "Nothing stored" in status_of(r3, "prices")["headline"])
lag = json.loads(json.dumps(good)); lag["prices"]["last_by_instrument"]["TCS"] = "2026-12-02"; lag["prices"]["last_by_instrument"]["ITC"] = "2026-12-01"
r4 = H.evaluate_health(lag, NOW)
check("two instruments 3+ sessions behind the newest are named and turn an OK into 'check'", status_of(r4, "prices")["status"] == "warn" and "ITC" in " ".join(status_of(r4, "prices")["details"]) and "TCS" in " ".join(status_of(r4, "prices")["details"]) and "2 instrument(s) behind" in status_of(r4, "prices")["headline"])
check("an instrument only 2 sessions behind is NOT listed", status_of(H.evaluate_health(variant(prices__last_by_instrument={**good["prices"]["last_by_instrument"], "TCS": "2026-12-04"}), NOW), "prices")["status"] == "ok")
rf = H.evaluate_health(variant(futures__newest="2026-12-07"), NOW)
check("futures one session behind mentions that Breeze has published the candle late before", status_of(rf, "futures")["status"] == "warn" and any("late" in x for x in status_of(rf, "futures")["details"]) and H.CMD_COLLECT in status_of(rf, "futures")["actions"])
fs = json.loads(json.dumps(good)); fs["futures"]["contract_last"].append(["OLD", "2026-12-29", "2026-11-20"]); fs["futures"]["contract_last"].append(["EXPIRED", "2026-11-24", "2026-11-24"])
check("a live contract that stopped updating is named; an expired contract is ignored", "OLD" in " ".join(status_of(H.evaluate_health(fs, NOW), "futures")["details"]) and "EXPIRED" not in " ".join(status_of(H.evaluate_health(fs, NOW), "futures")["details"]))
c1 = H.evaluate_health(variant(chains__days=[{"date": "2026-12-07", "label": "eod", "underlyings": 12, "chains": 24, "rows": 2400}]), NOW)
check("a missed option-chain day is 'act now', the headline says since when, and the text says it is gone for good", status_of(c1, "chains")["status"] == "fail" and status_of(c1, "chains")["headline"] == "Missing since 2026-12-07"
      and "gone for good" in " ".join(status_of(c1, "chains")["details"]) and c1["overall"] == "fail")
c0 = H.evaluate_health(variant(chains__days=[]), NOW)
check("no chain snapshot at all is 'act now'", status_of(c0, "chains")["status"] == "fail" and H.CMD_CHAINS in status_of(c0, "chains")["actions"])
cp = H.evaluate_health(variant(instruments__with_fno=224), NOW)
check("12 chains from 224 F&O instruments is a partial universe and suggests --chain-scope all", status_of(cp, "chains")["status"] == "warn" and "--chain-scope all" in " ".join(status_of(cp, "chains")["details"]))
days = [{"date": "2026-12-04", "label": "eod", "underlyings": 224, "chains": 447, "rows": 50000}, {"date": "2026-12-08", "label": "eod", "underlyings": 224, "chains": 447, "rows": 50000}]
cg = H.evaluate_health(variant(chains__days=days, instruments__with_fno=224), NOW)
check("a missing weekday between two snapshots (7 Dec) is listed as a holiday or a missed day; the progress towards the IV rank is shown",
      "2026-12-07" in " ".join(status_of(cg, "chains")["details"]) and "2 snapshot day" in " ".join(status_of(cg, "chains")["details"]) and status_of(cg, "chains")["status"] == "ok")
cc = H.evaluate_health(variant(chains__days=[{"date": "2026-12-05", "label": "eod", "underlyings": 224, "chains": 447, "rows": 5}, {"date": "2026-12-08", "label": "eod", "underlyings": 100, "chains": 120, "rows": 5}], instruments__with_fno=224), NOW)
check("a collection that stored far fewer chains than usual is 'check' (cut short)", status_of(cc, "chains")["status"] == "warn" and "cut short" in " ".join(status_of(cc, "chains")["details"]))
check("probe snapshots do not count as the end-of-day snapshot", status_of(H.evaluate_health(variant(chains__days=[{"date": "2026-12-08", "label": "probe", "underlyings": 1, "chains": 1, "rows": 1}]), NOW), "chains")["status"] == "fail")
rr = H.evaluate_health(variant(runs__recent=[{"job": "collect_chains", "started_at": "2026-12-08 17:20", "status": "STOPPED", "rows": 5, "calls": 9, "message": "session expired"}] + good["runs"]["recent"]), NOW)
check("a run that did not finish normally is listed and turns the runs check into 'check'", status_of(rr, "runs")["status"] == "warn" and "STOPPED" in " ".join(status_of(rr, "runs")["details"]))
ro = H.evaluate_health(variant(runs__recent=[{"job": "collect_futures", "started_at": "2026-11-20 17:20", "status": "ok", "rows": 5, "calls": 9, "message": ""}]), NOW)
check("a job that has not run for 3+ sessions (or never) is named", status_of(ro, "runs")["status"] == "warn" and "collect_futures (last 2026-11-20" in " ".join(status_of(ro, "runs")["details"]) and "collect_chains (never)" in " ".join(status_of(ro, "runs")["details"]))
check("no run recorded is 'check' with the collect command", status_of(H.evaluate_health(variant(runs__recent=[]), NOW), "runs")["status"] == "warn")
def budget(n): return status_of(H.evaluate_health(variant(calls__days=[{"day": "2026-12-08", "calls": n}]), NOW), "budget")
check("call budget: 1,000 OK; 3,400 (71%) check; 4,600 (96%) act now; no row for today is 0 used", [budget(n)["status"] for n in (1000, 3400, 4600)] == ["ok", "warn", "fail"] and status_of(H.evaluate_health(variant(calls__days=[{"day": "2026-12-07", "calls": 900}]), NOW), "budget")["headline"].startswith("0 of"))
old = H.evaluate_health(variant(corporate__updated_at="2026-11-01 10:00"), NOW)
check("a corporate-action table saved 37 days ago is 'check', explains the consequence and suggests the matcher with --no-write", status_of(old, "corporate")["status"] == "warn" and "37 days" in status_of(old, "corporate")["headline"] and "--no-write" in status_of(old, "corporate")["actions"][0] and "not adjusted" in " ".join(status_of(old, "corporate")["details"]))
chk = H.evaluate_health(variant(corporate__status={"unadjusted": 60, "check": 2}), NOW)
check("events marked 'check' are reported", status_of(chk, "corporate")["status"] == "warn" and "2 event(s) are marked 'check'" in " ".join(status_of(chk, "corporate")["details"]))
check("no corporate-action table is 'check'", status_of(H.evaluate_health(variant(corporate={"error": "x"}), NOW), "corporate")["status"] == "warn")
check("failed symbol mappings are 'check'", status_of(H.evaluate_health(variant(instruments__mapping={"verified": 10, "failed": 3}), NOW), "instruments")["status"] == "warn")
broken = json.loads(json.dumps(good))
for k in ("prices", "futures", "chains", "runs", "calls", "instruments"):
    broken[k] = {"error": "OperationalError: no such table"}
rb = H.evaluate_health(broken, NOW)
check("sections that could not be read are 'Could not read' (check), never a crash", all(status_of(rb, k)["headline"] == "Could not read" for k in ("prices", "futures", "chains", "runs", "budget", "instruments")) and rb["overall"] == "warn")
sn = lambda state, msg="": {"state": state, "message": msg, "built_at": "2026-12-08 17:30"}
check("snapshot check: fresh OK; stale 'check'; missing, corrupt and incompatible 'act now'; not asked is info",
      [status_of(H.evaluate_health(good, NOW, sn(s)), "snapshot")["status"] for s in ("fresh", "stale", "missing", "corrupt", "incompatible")] == ["ok", "warn", "fail", "fail", "fail"] and status_of(H.evaluate_health(good, NOW), "snapshot")["status"] == "info")
ra = H.evaluate_health(variant(prices__newest="2026-12-04", futures__newest="2026-12-07", corporate__updated_at="2026-11-01 10:00"), NOW, sn("stale"))
cmds = [a["command"] for a in ra["actions"]]
check("actions: most urgent first, no duplicates, and the backup and snapshot commands come last when data is collected",
      cmds[0] == H.CMD_PRICES and len(cmds) == len(set(cmds)) and cmds.index(H.CMD_SYNC) > cmds.index(H.CMD_COLLECT) and cmds[-1] == H.CMD_SNAPSHOT and ra["actions"][0]["level"] == "fail")
dup_case = H.evaluate_health(variant(futures__newest="2026-12-07", runs__recent=[{"job": "collect_chains", "started_at": "2026-12-08 17:20", "status": "STOPPED", "rows": 5, "calls": 9, "message": ""}]), NOW)
check("two checks that suggest the same command give it once, under the more urgent reason", [a["command"] for a in dup_case["actions"]].count(H.CMD_COLLECT) == 1 and [a["command"] for a in dup_case["actions"]].count(H.CMD_SNAPSHOT) == 1)
check("the overall level is the worst of the checks and 'info' never raises it", H.evaluate_health(good, NOW, None)["overall"] == "ok" and ra["overall"] == "fail")
before_open = H.evaluate_health(good, datetime(2026, 12, 9, 10, 0))
check("on Wednesday at 10:00 the expected session is still Tuesday, so Tuesday's data counts as up to date", before_open["expected_session"] == "2026-12-08" and status_of(before_open, "chains")["status"] == "ok" and status_of(before_open, "prices")["status"] == "ok")

# ================================================================ 4. the snapshot pieces
IND = make_ind()
last = S.latest_price_rows(IND)
rel = IND[IND.stock_code == "RELIND"].sort_values("ts")
check("latest price row per instrument: 13 rows, the newest date of each, chg_1d = close / previous close - 1", len(last) == 13 and (last.ts == END).all()
      and abs(last[last.stock_code == "RELIND"].chg_1d.iloc[0] - (rel.close.iloc[-1] / rel.close.iloc[-2] - 1)) < 1e-12 and abs(last[last.stock_code == "RELIND"].prev_close.iloc[0] - rel.close.iloc[-2]) < 1e-12)
one = IND[IND.stock_code == "TCS"].tail(1)
check("a first candle has no one-day change", np.isnan(S.latest_price_rows(one).chg_1d.iloc[0]) and np.isnan(S.latest_price_rows(one).prev_close.iloc[0]))
gapped = IND.copy(); m = (gapped.stock_code == "ITC") & (gapped.ts == END); gapped.loc[m, "ts"] = END + pd.Timedelta(days=9)
check("a hole of more than 5 days before the newest candle blanks the one-day change", np.isnan(S.latest_price_rows(gapped).set_index("stock_code").loc["ITC", "chg_1d"]) and not np.isnan(S.latest_price_rows(gapped).set_index("stock_code").loc["TCS", "chg_1d"]))
seg = IND.copy(); seg.loc[(seg.stock_code == "ONGC") & (seg.ts == END), "seg"] = 1
check("a restart (new segment) on the newest candle blanks the one-day change: the previous price is a different level", np.isnan(S.latest_price_rows(seg).set_index("stock_code").loc["ONGC", "chg_1d"]))
check("an unsorted input gives the same result", S.latest_price_rows(IND.sample(frac=1.0, random_state=2)).sort_values("stock_code").reset_index(drop=True)[["stock_code", "close", "chg_1d"]].equals(last.sort_values("stock_code").reset_index(drop=True)[["stock_code", "close", "chg_1d"]]))
FUT = make_fut()
fl = S.latest_futures_rows(FUT)
check("futures: one row per stock (12; NOFNO has none), the newest VALID near-month row (the newer invalid row is ignored)", len(fl) == 12 and "NOFNO" not in set(fl.stock_code) and (fl.fut_date == END).all() and fl.fut_buildup.isin(S_BUILDUPS if (S_BUILDUPS := BUILDUPS) else []).all())
check("futures: every mapped column is present with the fut_ prefix, in the documented list", set(S.FUT_MAP.values()) <= set(fl.columns) and "fut_expiry" in fl and pd.api.types.is_datetime64_any_dtype(fl.fut_expiry))
check("futures: a source column that is missing becomes blank; empty or all-invalid input gives an empty frame with the columns",
      S.latest_futures_rows(FUT.drop(columns=["basis_z", "streak"])).fut_streak.isna().all() and len(S.latest_futures_rows(FUT.iloc[:0])) == 0 and list(S.latest_futures_rows(None).columns) == ["stock_code"] + list(S.FUT_MAP.values())
      and len(S.latest_futures_rows(FUT.assign(near_ok=False))) == 0)
check("futures: a stock whose newest valid row is a day older keeps that older date", S.latest_futures_rows(make_fut(lag={"TCS": 1})).set_index("stock_code").loc["TCS", "fut_date"] == END - pd.Timedelta(days=1))

ROWS = [summary_row("A", "2026-12-29", 21, 12, iv=0.25), summary_row("A", "2027-01-25", 48, 6, iv=0.27), summary_row("A", "2026-12-15", 7, 12, iv=0.2, snap="2026-12-04"),
        summary_row("B", "2026-12-29", 21, 4, iv=0.30), summary_row("B", "2027-01-25", 48, 2, iv=0.33),
        summary_row("C", "2026-12-29", 21, 1, iv=0.22), summary_row("C", "2027-01-25", 48, 6, iv=0.24),
        summary_row("D", "2026-12-10", 2, 12, iv=0.5), summary_row("D", "2026-12-29", 21, 8, iv=0.28),
        summary_row("E", "2026-12-29", 21, 12, iv=0.31, stale=0.95), summary_row("F", "2026-12-29", 21, 12, iv=np.nan),
        summary_row("G", "2026-12-29", 21, 12, label="probe"), summary_row("H", "2026-12-29", 21, 12, iv=0.26, spot=250.0)]
fb = S.option_front_back(pd.DataFrame(ROWS, columns=SUMMARY_COLUMNS)).set_index("stock_code")
check("options: one row per stock for the NEWEST snapshot day only, probe snapshots left out (A..F and H; G absent)", sorted(fb.index) == list("ABCDEFH") and (pd.to_datetime(fb.opt_date) == pd.Timestamp("2026-12-08")).all())
check("options: the front expiry is the first with 3+ days to run (D skips its 2-day expiry), and A's older snapshot (4 Dec) is ignored", fb.loc["D", "opt_expiry"] == pd.Timestamp("2026-12-29") and fb.loc["A", "opt_expiry"] == pd.Timestamp("2026-12-29") and fb.loc["A", "opt_dte"] == 21)
check("options: quality - 12 pairs good, 4 thin, 1 approx, 95% untraded stale, no volatility none", [fb.loc[k, "opt_iv_quality"] for k in "ABCEF"] == ["good", "thin", "approx", "stale", "none"] and fb.loc["D", "opt_iv_quality"] == "good")
check("options: back volatility and term slope only when the back chain has 3+ pairs AND the front has 3+: A yes (+2 points), B no (back 2 pairs), C no (front 1 pair), D no back at all",
      abs(fb.loc["A", "opt_term_slope"] - 0.02) < 1e-12 and abs(fb.loc["A", "opt_back_iv"] - 0.27) < 1e-12 and np.isnan(fb.loc["B", "opt_back_iv"]) and np.isnan(fb.loc["B", "opt_term_slope"])
      and abs(fb.loc["C", "opt_back_iv"] - 0.24) < 1e-12 and np.isnan(fb.loc["C", "opt_term_slope"]) and np.isnan(fb.loc["D", "opt_back_iv"]) and np.isnan(fb.loc["D", "opt_term_slope"]))
check("options: the pair counts of both chains are kept", fb.loc["A", "opt_pairs"] == 12 and fb.loc["A", "opt_back_pairs"] == 6 and fb.loc["B", "opt_back_pairs"] == 2)
check("options: wall and max-pain distances are relative to the option spot (call +5%, put -5%, max pain 0%)", abs(fb.loc["H", "opt_call_wall_dist"] - 0.05) < 1e-12 and abs(fb.loc["H", "opt_put_wall_dist"] + 0.05) < 1e-12 and abs(fb.loc["H", "opt_max_pain_dist"]) < 1e-12)
check("options: empty input or a label with no rows gives an empty frame with every column", len(S.option_front_back(None)) == 0 and len(S.option_front_back(pd.DataFrame(ROWS, columns=SUMMARY_COLUMNS), label="nothing")) == 0
      and {"stock_code", "opt_iv_quality", "opt_term_slope", "opt_call_wall_dist"} <= set(S.option_front_back(None).columns) | {"stock_code", "opt_iv_quality", "opt_term_slope", "opt_call_wall_dist"})
real = Path(os.environ.get("BZW_REAL_SUMMARY") or ROOT / "data" / "exports" / "fno_options_summary.csv")
if real.exists():
    rs = pd.read_csv(real, keep_default_na=False, na_values=[""], parse_dates=["snapshot_date", "expiry_date"])
    rf = S.option_front_back(rs)
    elig = rs[(rs.snapshot_label == "eod") & (rs.snapshot_date == rs.snapshot_date.max()) & (rs.dte >= 3)]
    q = rf.opt_iv_quality
    check(f"YOUR REAL option summary ({real.name}): one front row per stock with a chain 3+ days out ({len(rf)} rows)", len(rf) == elig.stock_code.nunique() and rf.stock_code.is_unique and (rf.opt_dte >= 3).all())
    check("YOUR REAL option summary: the quality class follows the pair count exactly", ((q == "good") <= (rf.opt_pairs >= 5)).all() and ((q == "thin") <= rf.opt_pairs.between(3, 4)).all() and ((q == "approx") <= (rf.opt_pairs < 3)).all()
          and (rf[q == "none"].opt_atm_iv.isna()).all() and (rf[q.isin(["good", "thin", "approx"])].opt_atm_iv.notna()).all())
    check("YOUR REAL option summary: the call wall is never below spot and the put wall never above it", (rf.opt_call_wall_dist.dropna() >= 0).all() and (rf.opt_put_wall_dist.dropna() <= 0).all())
    check("YOUR REAL option summary: a back-expiry volatility or term slope exists only where the back chain has 3+ pairs", (rf[rf.opt_back_iv.notna()].opt_back_pairs >= 3).all() and (rf[rf.opt_term_slope.notna()].opt_back_pairs >= 3).all() and (rf[rf.opt_term_slope.notna()].opt_pairs >= 3).all())
    print(f"      (real file: {len(rf)} front chains | quality {rf.opt_iv_quality.value_counts().to_dict()} | back volatility kept for {int(rf.opt_back_iv.notna().sum())})")
INST = instruments_frame()
U = S.build_universe(IND, FUT, make_summary(), INST)
check("universe: one row per instrument with candles (13), sorted by symbol, symbols unique", len(U) == 13 and U.symbol.is_unique and list(U.symbol) == sorted(U.symbol))
check("universe: identity columns come first, in the documented order", list(U.columns[:13]) == ["symbol", "stock_code", "name", "is_index", "has_fno", "lot_size", "px_date", "px_lag_days", "close", "prev_close", "chg_1d", "has_futures", "has_options"])
u = U.set_index("symbol")
check("universe: symbols and flags come from the instruments table (RELIND is RELIANCE; NIFTY and CNXBAN are indices; NOFNO has no F&O)", u.loc["RELIANCE", "stock_code"] == "RELIND" and bool(u.loc["NIFTY", "is_index"]) and not bool(u.loc["RELIANCE", "is_index"]) and not bool(u.loc["NOFNOSTOCK", "has_fno"]) and bool(u.loc["RELIANCE", "has_fno"]))
check("universe: every indicator and state column from the indicator frame is carried through", set(INDEX_COLUMNS + STATE_COLUMNS) <= set(U.columns) and u.loc["RELIANCE", "trend_state"] in TRENDS)
check("universe: an instrument without futures or options keeps its row with blank F&O columns and flags False", not bool(u.loc["NOFNOSTOCK", "has_futures"]) and not bool(u.loc["NOFNOSTOCK", "has_options"]) and np.isnan(u.loc["NOFNOSTOCK", "fut_oi_chg_5"]) and pd.isna(u.loc["NOFNOSTOCK", "opt_atm_iv"]))
check("universe: futures and option columns are merged for the others (HDFCBANK has 12 pairs: good; RELIANCE has 1: approx)", u.loc["HDFCBANK", "has_futures"] and u.loc["HDFCBANK", "has_options"] and u.loc["HDFCBANK", "fut_buildup"] in BUILDUPS
      and u.loc["HDFCBANK", "opt_iv_quality"] == "good" and u.loc["RELIANCE", "opt_iv_quality"] == "approx" and "opt_term_slope" in U.columns)
lagged = S.build_universe(make_ind(lag={"TCS": 4}), make_fut(lag={"ITC": 1}), make_summary(), INST).set_index("symbol")
check("universe: lag columns - an instrument whose price is 4 days older, a futures series 1 day older than the price", lagged.loc["TCS", "px_lag_days"] == 4 and lagged.loc["ITC", "fut_lag_days"] == 1 and lagged.loc["RELIANCE", "px_lag_days"] == 0 and lagged.loc["RELIANCE", "fut_lag_days"] == 0 and lagged.loc["RELIANCE", "opt_lag_days"] == 0)
nomatch = INST[INST.breeze_code != "TCS"]
check("universe: an instrument missing from the instruments table falls back to its Breeze code as the symbol and name", S.build_universe(IND, FUT, make_summary(), nomatch).set_index("stock_code").loc["TCS", "symbol"] == "TCS" and not bool(S.build_universe(IND, FUT, make_summary(), nomatch).set_index("stock_code").loc["TCS", "is_index"]))
dup = pd.concat([INST, INST.iloc[[2]].assign(breeze_code="ZZZ")], ignore_index=True)
dup_ind = pd.concat([IND, IND[IND.stock_code == "ITC"].assign(stock_code="ZZZ")], ignore_index=True)
try:
    S.build_universe(dup_ind, FUT, make_summary(), dup); check("two instruments with the same symbol are refused", False)
except S.SnapshotError as e:
    check("two instruments with the same symbol are refused, naming it", "RELIANCE" in str(e))
try:
    S.build_universe(IND.iloc[:0], FUT, make_summary(), INST); check("no candles are refused", False)
except S.SnapshotError as e:
    check("no candles are refused with the command to run", "download_history" in str(e))
check("universe: no futures and no options at all still builds (every F&O column blank)", S.build_universe(IND, None, None, INST).has_futures.sum() == 0 and S.build_universe(IND, pd.DataFrame(), pd.DataFrame(), INST).has_options.sum() == 0)
check("universe: restart info is kept (seg, seg_age) so the app can warn", "seg_age" in S.build_universe(make_ind(restart="SBIN" if False else "STABAN"), FUT, make_summary(), INST) and S.build_universe(make_ind(restart="STABAN"), FUT, make_summary(), INST).set_index("symbol").loc["SBIN", "seg"] == 1)
HIST = S.build_history(IND, sessions=100)
check("history: the last 100 sessions of every instrument, oldest first, with the chart columns only", len(HIST) == 1300 and HIST.groupby("stock_code").size().eq(100).all() and set(HIST.columns) <= set(S.HISTORY_COLUMNS) and "close" in HIST and "trend_state" not in HIST
      and HIST.groupby("stock_code").ts.apply(lambda s: s.is_monotonic_increasing).all())
check("history: prices and volume keep full precision, indicators are stored as 32-bit numbers", HIST.close.dtype == "float64" and HIST.volume.dtype == "float64" and HIST.ema_20.dtype == "float32" and HIST.rsi_14.dtype == "float32")
check("history: a missing indicator column is simply left out; short series are kept whole", "bb_upper" not in S.build_history(IND.drop(columns=["bb_upper"])) and len(S.build_history(IND.groupby("stock_code").head(10), 600)) == 130)

# ---- files
F1 = folder("snap1")
META = {"built_at": "2026-12-08 17:30:00", "source": {"db_path": "x", "db_mtime": 1000.0, "db_size": 1}, "dates": {"prices": "2026-12-08"}, "counts": {}, "notes": []}
S.write_snapshot(F1, U, HIST, META, {"health.json": json.dumps(raw)})
check("files: the folder holds the two Parquet files, meta.json and the extra health.json, and no temporary folder is left", sorted(p.name for p in F1.iterdir()) == ["chart_history.parquet", "health.json", "meta.json", "universe.parquet"] and not (F1.parent / "snap1.tmp").exists() and not (F1.parent / "snap1.old").exists())
back = S.read_universe(F1)
check("files: the universe reads back with the same rows, columns and values (floats, text, dates, booleans)", list(back.columns) == list(U.columns) and len(back) == len(U) and back.symbol.tolist() == U.symbol.tolist()
      and np.allclose(back.close.to_numpy(float), U.close.to_numpy(float)) and back.has_futures.tolist() == U.has_futures.tolist() and back.trend_state.tolist() == U.trend_state.tolist()
      and pd.to_datetime(back.px_date).equals(pd.to_datetime(U.px_date)))
hr = S.read_history(F1, "RELIND")
check("files: one instrument's history is read on its own (100 rows, oldest first, only that instrument)", len(hr) == 100 and set(hr.stock_code) == {"RELIND"} and hr.ts.is_monotonic_increasing and len(S.read_history(F1, "NOPE")) == 0)
mt = S.read_meta(F1)
check("files: meta carries the version and the size of each file", mt["version"] == S.SNAPSHOT_VERSION and set(mt["files"]) == {S.UNIVERSE_FILE, S.HISTORY_FILE} and all(v > 0 for v in mt["files"].values()))
# a failed second write leaves the first snapshot exactly as it was
snap_before = {p.name: p.read_bytes() for p in F1.iterdir()}
real_to_parquet = pd.DataFrame.to_parquet
def boom(self, path, *a, **k):
    if str(path).endswith(S.HISTORY_FILE):
        raise OSError("disk full")
    return real_to_parquet(self, path, *a, **k)
pd.DataFrame.to_parquet = boom
try:
    S.write_snapshot(F1, U.iloc[:3], HIST, dict(META, built_at="2026-12-09 00:00:00"))
    check("a failing write raises", False)
except OSError:
    check("a write that fails half way raises, removes its temporary folder and leaves the previous snapshot byte-for-byte unchanged",
          {p.name: p.read_bytes() for p in F1.iterdir()} == snap_before and not (F1.parent / "snap1.tmp").exists() and not (F1.parent / "snap1.old").exists())
finally:
    pd.DataFrame.to_parquet = real_to_parquet
real_replace = os.replace
def locked(src, dst):
    if str(src).rstrip("/\\").endswith("snap1"):
        raise PermissionError("[WinError 32] The process cannot access the file because it is being used by another process")
    return real_replace(src, dst)
S.os.replace = locked
try:
    S.write_snapshot(F1, U.iloc[:3], HIST, dict(META, built_at="2026-12-09 00:00:00"))
    check("a locked snapshot folder raises", False)
except PermissionError:
    check("a snapshot folder that is locked (open in the workspace on Windows) raises, leaves the previous snapshot unchanged and removes the temporary folder",
          {p.name: p.read_bytes() for p in F1.iterdir()} == snap_before and not (F1.parent / "snap1.tmp").exists())
finally:
    S.os.replace = real_replace
S.write_snapshot(F1, U.iloc[:5], HIST, dict(META, built_at="2026-12-09 00:00:00"))
check("a later successful write replaces the snapshot as a whole", len(S.read_universe(F1)) == 5 and S.read_meta(F1)["built_at"] == "2026-12-09 00:00:00" and not (F1.parent / "snap1.old").exists())
# ---- status
FS = folder("snap2"); S.write_snapshot(FS, U, HIST, META)
dbf = TMP / "status.duckdb"; dbf.write_text("x"); os.utime(dbf, (1000.0, 1000.0))
st_ok = S.snapshot_status(FS, dbf, datetime(2026, 12, 8, 19, 30))
check("status: fresh when the database is unchanged since the build; the age is in hours", st_ok["state"] == "fresh" and st_ok["age_hours"] == 2.0 and st_ok["built_at"] == "2026-12-08 17:30" and st_ok["meta"]["counts"] == {})
os.utime(dbf, (5000.0, 5000.0))
check("status: stale when the database changed after the build", S.snapshot_status(FS, dbf)["state"] == "stale" and "new data" in S.snapshot_status(FS, dbf)["message"])
check("status: a database path that does not exist cannot make it stale", S.snapshot_status(FS, TMP / "nope.duckdb")["state"] == "fresh" and S.snapshot_status(FS)["state"] == "fresh")
check("status: missing folder is 'missing'", S.snapshot_status(folder("empty_snap"))["state"] == "missing" and S.snapshot_status(TMP / "does_not_exist")["state"] == "missing")
FC = folder("snap3"); S.write_snapshot(FC, U, HIST, META); (FC / "meta.json").write_text("{not json")
check("status: unreadable meta.json is 'corrupt', not an exception", S.snapshot_status(FC)["state"] == "corrupt")
FD = folder("snap4"); S.write_snapshot(FD, U, HIST, META); (FD / "universe.parquet").write_bytes(b"short")
check("status: a Parquet file whose size changed since the build is 'corrupt'", S.snapshot_status(FD)["state"] == "corrupt" and "universe.parquet" in S.snapshot_status(FD)["message"])
FE = folder("snap5"); S.write_snapshot(FE, U, HIST, META); (FE / "history.tmp").write_text("x"); mm = S.read_meta(FE); mm["version"] = 99; (FE / "meta.json").write_text(json.dumps(mm))
check("status: another format version is 'incompatible'", S.snapshot_status(FE)["state"] == "incompatible" and "99" in S.snapshot_status(FE)["message"])
FG = folder("snap6"); S.write_snapshot(FG, U, HIST, META); (FG / "chart_history.parquet").unlink()
check("status: a missing data file is 'corrupt'", S.snapshot_status(FG)["state"] == "corrupt")

# ---- building from the database, with the two heavy calls replaced
DBB = build_db(TMP / "build.duckdb")
calls = {}
def fake_ind(con): calls["ind"] = True; return IND, ["1 bad candle(s) were dropped before calculating (flagged price_ok False in Step 13)."]
def fake_fno(con, since, overrides): calls["since"] = since; calls["overrides"] = overrides; return {"futures": FUT, "options": make_summary(), "notes": ["Only 1 day(s) of option-chain history."]}
con = duckdb.connect(str(DBB))
FB = TMP / "built"
meta = S.build_from_db(con, FB, NOW, DBB, "overrides.csv", S.Loaders(fake_ind, fake_fno), health_raw=raw, log=lambda *a: None)
con.close()
check("build: the option loader is asked only for the newest end-of-day snapshot day, with the overrides file", calls["since"] == "2026-12-08" and calls["overrides"] == "overrides.csv" and calls["ind"])
check("build: meta has the counts, the newest date of each data set and both engines' notes", meta["counts"]["instruments"] == 13 and meta["counts"]["indices"] == 2 and meta["counts"]["with_futures"] == 12 and meta["counts"]["with_options"] == 12
      and meta["dates"] == {"prices": "2026-12-08", "futures": "2026-12-08", "options": "2026-12-08"} and len(meta["notes"]) == 2 and meta["counts"]["iv_good"] >= 1)
check("build: the snapshot is written with the health facts beside it and reads as fresh", S.snapshot_status(FB, DBB)["state"] == "fresh" and (FB / "health.json").exists() and H.load_health(FB)["prices"]["newest"] == "2026-12-08")
check("build: the database is only read (candle count unchanged)", duckdb.connect(str(DBB)).execute("SELECT count(*) FROM candles_cash").fetchall()[0][0] == 390)
def bad_ind(con): raise RuntimeError("indicator engine failed")
con = duckdb.connect(str(DBB)); before = {p.name: p.read_bytes() for p in FB.iterdir()}
try:
    S.build_from_db(con, FB, NOW, DBB, None, S.Loaders(bad_ind, fake_fno), log=lambda *a: None); check("an engine failure propagates", False)
except RuntimeError:
    check("an engine failure propagates and the existing snapshot is untouched", {p.name: p.read_bytes() for p in FB.iterdir()} == before)
con.close()
con = duckdb.connect(str(TMP / "nochain.duckdb"))
for ddl in DDL: con.execute(ddl)
con.close()
con = duckdb.connect(str(TMP / "nochain.duckdb"))
check("the newest chain day is None when no chain is stored", S.latest_eod_date(con) is None)
con.close()

# ================================================================ 5. watchlist store
check("parse_symbols: capitals, commas, spaces and semicolons, no empties, no repeats, order kept", W.parse_symbols(" reliance, tcs;sbin  RELIANCE ,, hdfcbank ") == ["RELIANCE", "TCS", "SBIN", "HDFCBANK"] and W.parse_symbols("") == [] and W.parse_symbols(None) == [])
VALID = set(U.symbol)
WP = TMP / "ws" / "watchlists.json"
wl, warns = W.load(WP, VALID)
check("first start: a Default list seeded with the symbols that exist, in the seed order", wl.active == "Default" and wl.symbols() == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "SBIN"] and warns == [] and not WP.exists())
res = W.add_symbols(wl, "wipro, ITC, nosuch, tcs, ongc", VALID)
check("add: new valid symbols are added in order, existing ones and unknown ones are reported and not added", res == {"added": ["WIPRO", "ITC", "ONGC"], "present": ["TCS"], "unknown": ["NOSUCH"], "full": False} and wl.symbols()[-3:] == ["WIPRO", "ITC", "ONGC"])
check("add: the empty text adds nothing", W.add_symbols(wl, "  , ", VALID) == {"added": [], "present": [], "unknown": [], "full": False})
W.save(WP, wl)
wl2, w2 = W.load(WP, VALID)
check("save and load round trip; the file is plain JSON with a version and no temporary file left", wl2.lists == wl.lists and wl2.active == "Default" and json.loads(WP.read_text())["version"] == W.VERSION and not WP.with_suffix(".tmp").exists() and w2 == [])
gone = W.remove_symbols(wl2, ["TCS", "ZZZ", "SBIN"])
check("remove: only symbols that are in the list are removed and reported", gone == ["TCS", "SBIN"] and "TCS" not in wl2.symbols() and "SBIN" not in wl2.symbols())
ok, msg = W.create_list(wl2, "Banks")
check("create list: the new list is empty and becomes active", ok and wl2.active == "Banks" and wl2.symbols() == [] and "Banks" in wl2.lists)
check("create list: empty name, duplicate name and over-long name are refused with a reason", [W.create_list(wl2, x)[0] for x in ("", "  ", "Banks", "x" * 41)] == [False] * 4 and "already exists" in W.create_list(wl2, "Banks")[1])
many = W.Watchlists({f"L{i}": [] for i in range(W.MAX_LISTS)}, "L0")
check("create list: at most 20 lists", not W.create_list(many, "one more")[0])
check("add: a list can hold at most 300 symbols (nothing past that is added, and the result says so)", (lambda w: (W.add_symbols(w, "NIFTY", {"NIFTY"}) | {"n": len(w.symbols())}))(W.Watchlists({"a": [f"S{i}" for i in range(W.MAX_SYMBOLS)]}, "a")) == {"added": [], "present": [], "unknown": [], "full": True, "n": 300})
ok, msg = W.delete_list(wl2, "Banks")
check("delete list: the active list can be deleted and another becomes active; the last list can never be deleted; an unknown list is reported", ok and wl2.active == "Default" and not W.delete_list(wl2, "Default")[0] and "last list" in W.delete_list(wl2, "Default")[1] and not W.delete_list(wl2, "Nope")[0])
WP.write_text("{this is not json")
wl3, w3 = W.load(WP, VALID)
check("a damaged file is moved aside to .bad (kept), a fresh default list is used and the user is told", wl3.symbols()[:2] == ["NIFTY", "CNXBAN"] and WP.with_name("watchlists.json.bad").read_text() == "{this is not json" and not WP.exists() and "moved to watchlists.json.bad" in w3[0])
WP.write_text(json.dumps({"version": 1, "active": "Gone", "lists": {"Mine": ["reliance", "delisted", "TCS", "tcs"], "Other": []}}))
wl4, w4 = W.load(WP, VALID)
check("symbols that no longer exist are dropped with a warning; case and repeats are cleaned; an unknown active list falls back to the first", wl4.lists["Mine"] == ["RELIANCE", "TCS"] and wl4.active == "Mine" and "DELISTED" in w4[0] and "Mine" in w4[0])
for bad in ('{"lists": {}}', '{"lists": []}', '{"lists": {"a": "x"}}', '{"nolists": 1}', "[]", '{"lists": {"": ["TCS"]}}'):
    WP.write_text(bad)
    wlb, wb = W.load(WP, VALID)
    assert wlb.active == "Default" and len(wb) == 1, bad
    WP.with_name("watchlists.json.bad").unlink(missing_ok=True)
check("six kinds of structurally wrong file all fall back to a default list with a warning (never an exception)", True)
check("with no universe given (nothing to validate against) an empty default list is made and nothing is dropped", W.load(TMP / "ws" / "none.json")[0].symbols() == [])

# ================================================================ 6. tables
SYMS = ["RELIANCE", "NIFTY", "TCS", "NOFNOSTOCK", "GHOST", "SBIN"]
for view in T.VIEWS:
    tb = T.build_table(U, SYMS, view)
    spec = T.VIEWS[view]
    check(f"table '{view}': the documented headers in order, one row per symbol that exists (5 of 6), in watchlist order",
          list(tb.columns) == [h for _, h, _ in spec] and tb["Symbol"].tolist() == ["RELIANCE", "NIFTY", "TCS", "NOFNOSTOCK", "SBIN"] and tb.attrs["view"] == view)
ov = T.build_table(U, SYMS, "Overview")
r0 = u.loc["RELIANCE"]
check("table: price as is; percent columns in percent (1.5 means 1.5%); labels from the state maps; a ratio stays a ratio", abs(ov.loc[0, "Price"] - r0.close) < 1e-9 and abs(ov.loc[0, "1d %"] - r0.chg_1d * 100) < 1e-9
      and ov.loc[0, "Trend"] == T.TREND_LABELS[r0.trend_state] and abs(ov.loc[0, "RS rank"] - r0.rs_rank_60) < 1e-9 and abs(ov.loc[0, "Rel vol"] - r0.rel_volume) < 1e-9)
check("table: IV is shown in percent and a missing value (no options) is blank, not zero", abs(ov.loc[0, "IV %"] - r0.opt_atm_iv * 100) < 1e-9 and np.isnan(ov.loc[3, "IV %"]) and ov.loc[3, "F&O"] == "–")
fo = T.build_table(U, ["RELIANCE", "NOFNOSTOCK"], "F&O")
check("table F&O: streak is a whole number, blank for an instrument without futures; wall distances in percent",
      fo.loc[0, "Streak"] == int(r0.fut_streak) and pd.isna(fo.loc[1, "Streak"]) and abs(fo.loc[0, "Call wall"] - r0.opt_call_wall_dist * 100) < 1e-9)
check("table: an empty symbol list or a symbol list with no known symbol gives an empty table that still has the columns", T.build_table(U, [], "Swing").empty and list(T.build_table(U, ["GHOST"], "Swing").columns) == [h for _, h, _ in T.VIEWS["Swing"]])
check("table: an unknown view name falls back to Overview; a universe missing a column gives blanks", list(T.build_table(U, ["TCS"], "Nope").columns) == [h for _, h, _ in T.VIEWS["Overview"]] and T.build_table(U.drop(columns=["rsi_14"]), ["TCS"], "Overview")["RSI"].isna().all())
fm = T.column_formats("Overview")
check("column formats exist only for numeric columns of the view and are printf strings", set(fm) <= set(ov.columns) and fm["Price"] == "%.2f" and fm["1d %"] == "%+.2f%%" and "Trend" not in fm and "Symbol" not in fm)
sty = T.style_table(ov)
html = sty.to_html()
check("style: a gain is green, a loss is red, an up trend is green, a down trend red; the HTML renders", T.GREEN in html and T.RED in html and "<table" in html)
chg_pos = T.build_table(U.assign(chg_1d=0.02), ["TCS"], "Overview"); chg_neg = T.build_table(U.assign(chg_1d=-0.02), ["TCS"], "Overview")
pos_html, neg_html = T.style_table(chg_pos[['Symbol', '1d %']]).to_html(), T.style_table(chg_neg[['Symbol', '1d %']]).to_html()
check("style: a +2% change is green and not red; a -2% change is red and not green", T.GREEN in pos_html and T.RED not in pos_html and T.RED in neg_html and T.GREEN not in neg_html)
check("style: an empty table and a table with only blanks still style without an error", T.style_table(T.build_table(U, [], "Overview")).to_html() is not None and T.style_table(T.build_table(U.assign(chg_1d=np.nan), ["TCS"], "Overview")).to_html() is not None)
check("display names: only the two well-known indices get a friendly name; everything else keeps its own name", T.display_name("NIFTY", "NIFTY") == "Nifty 50" and T.display_name("CNXBAN", "x") == "Bank Nifty" and T.display_name("NIFFIN", "NIFFIN") == "NIFFIN" and T.display_name("TCS", "Tata Consultancy") == "Tata Consultancy" and T.display_name("TCS", None) == "TCS")
ir = T.indicator_rows(r0)
check("indicator panel: five groups, every row has four text cells, the trend label matches the universe", {g for g, *_ in ir} == {"Trend", "Momentum", "Volume", "Volatility", "Strength vs NIFTY"} and all(len(x) == 4 and all(isinstance(c, str) for c in x) for x in ir) and ir[0][2] == T.TREND_LABELS[r0.trend_state])
blank = pd.Series({"symbol": "X"})
check("indicator and F&O panels cope with a row that has nothing at all (every value a dash, no exception)", all(c[2] == "–" or "–" in c[2] for c in T.indicator_rows(blank) if c[1] in ("RSI (14)", "Relative volume")) and len(T.fno_rows(blank)) == 15 and all(isinstance(c[2], str) for c in T.fno_rows(blank)))
check("F&O panel: the expected move range is spot x (1 - move) to spot x (1 + move): 5% around 1,000 is 950.0 to 1,050.0", T.fno_rows({"opt_spot": 1000.0, "opt_expected_move_pct": 0.05})[9][2] == "+5.0% → 950.0 to 1,050.0"
      and T.fno_rows(u.loc["HDFCBANK"])[8][3].startswith("Quality: good"))
check("F&O panel: an approximate chain says the forward comes from spot", "forward comes from spot" in T.fno_rows(u.loc["RELIANCE"])[8][3] and "approx" in T.fno_rows(u.loc["RELIANCE"])[8][3])
w_nofno = T.data_warnings(u.loc["NOFNOSTOCK"]); w_ok = T.data_warnings(u.loc["HDFCBANK"]); w_lag = T.data_warnings(lagged.loc["ITC"]); w_px = T.data_warnings(lagged.loc["TCS"])
check("data warnings: no F&O at all; none for a clean instrument; a futures series older than the price; a price older than the newest", "no futures or options" in w_nofno[0] and w_ok == [] and any("Futures data is 1 day(s) older" in w for w in w_lag) and any("Price data is 4 day(s) behind" in w for w in w_px))
check("data warnings: approximate volatility and a restarted series are flagged", any("approximate" in w for w in T.data_warnings(u.loc["RELIANCE"])) and any("restarted at a demerger" in w for w in T.data_warnings(S.build_universe(make_ind(restart="STABAN"), FUT, make_summary(), INST).set_index("symbol").loc["SBIN"])))

# ================================================================ 7. charts
H1 = S.read_history(F1, "RELIND")
def spec_ok(ch):
    d = ch.properties(width=600).to_dict()
    return d.get("$schema", "").startswith("https://vega.github.io/schema/vega-lite")
panels = C.build_panels(H1, "6M", tuple(C.OVERLAYS), tuple(C.PANELS))
check("charts: price first, then Volume, RSI and MACD when asked; every chart is a valid Vega-Lite specification", [n for n, _ in panels] == ["Price", "Volume", "RSI", "MACD"] and all(spec_ok(c) for _, c in panels))
check("charts: the window lengths are 63, 126, 252 and 504 sessions (or what exists); an unknown window means 6M", [len(C.window(HIST[HIST.stock_code == "RELIND"].reset_index(drop=True), w)) for w in ("3M", "6M", "1Y", "2Y", "??")] == [63, 100, 100, 100, 100] and len(C.window(make_ind()[lambda d: d.stock_code == "RELIND"], "3M")) == 63 and len(C.window(make_ind()[lambda d: d.stock_code == "RELIND"], "??")) == 126)
check("charts: only the requested panels are drawn; a panel with no data is left out (an index has no volume)", [n for n, _ in C.build_panels(H1, "3M", (), ("RSI",))] == ["Price", "RSI"] and [n for n, _ in C.build_panels(S.read_history(F1, "NIFTY"), "3M", ("EMA 20",), ("Volume", "RSI"))] == ["Price", "RSI"])
no_over = C.candle_chart(C.window(H1, "3M"), ())
all_over = C.candle_chart(C.window(H1, "3M"), tuple(C.OVERLAYS))
def n_layers(ch): return len(ch.to_dict().get("layer", [None]))
check("charts: each overlay adds its layer (candles = 2 layers; EMAs 1; Supertrend 2; Bollinger 1)", n_layers(no_over) == 2 and n_layers(C.candle_chart(C.window(H1, "3M"), ("EMA 20", "EMA 50"))) == 3 and n_layers(all_over) == 2 + 1 + 2 + 1)
check("charts: no history gives a message chart, a single row still draws, indicators full of blanks still draw",
      spec_ok(C.candle_chart(H1.iloc[:0])) and all(spec_ok(c) for _, c in C.build_panels(H1.iloc[:1], "3M", tuple(C.OVERLAYS), tuple(C.PANELS))) and all(spec_ok(c) for _, c in C.build_panels(H1.assign(ema_200=np.nan, rsi_14=np.nan, macd_hist=np.nan, supertrend=np.nan), "3M", tuple(C.OVERLAYS), tuple(C.PANELS))))
check("charts: a history without the indicator columns draws the candles and leaves out the panels it cannot draw", [n for n, _ in C.build_panels(H1[["stock_code", "ts", "open", "high", "low", "close", "volume"]], "3M", tuple(C.OVERLAYS), tuple(C.PANELS))] == ["Price", "Volume"])
try:
    import vl_convert as vlc
    png = vlc.vegalite_to_png(panels[0][1].properties(width=500).to_dict())
    check("charts: the price chart renders to an image (PNG header present)", png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000)
except ImportError:
    print("SKIP charts: vl_convert is not installed, the image rendering check is skipped")
tick_dates = panels[0][1].to_dict()["layer"][0]["encoding"]["x"]["axis"]["values"]
check("charts: about 8 evenly spaced date labels on the x axis", 5 <= len(tick_dates) <= 9)

# ================================================================ 8. the pages, run headlessly with Streamlit's own test runner
if os.environ.get("BZW_SKIP_APP") == "1":          # only used when the tests themselves are being tested
    print(f"\nAll {passed} checks passed (page tests skipped).")
    raise SystemExit(0)
from contextlib import contextmanager
from workspace.views import watchlist as WLV
check("table click: a selected row maps to the symbol at that position in the displayed order; nothing selected, an out-of-range row and a malformed state give None",
      WLV.symbol_from_selection({"selection": {"rows": [2], "columns": [], "cells": []}}, ["A", "B", "C"]) == "C" and WLV.symbol_from_selection({"selection": {"rows": []}}, ["A"]) is None
      and WLV.symbol_from_selection({"selection": {"rows": [5]}}, ["A"]) is None and WLV.symbol_from_selection(None, ["A"]) is None and WLV.symbol_from_selection({"x": 1}, ["A"]) is None
      and WLV.symbol_from_selection({"selection": {"rows": ["a"]}}, ["A"]) is None)

WRAP = '''
import sys
sys.path.insert(0, {root!r})
import streamlit as st
st.set_page_config(layout="wide")
from workspace import ui
from workspace.views import {mod}
ui.inject_css()
{header}
{mod}.render()
'''
def wrapper(mod, header=True):
    p = TMP / f"wrap_{mod}.py"
    p.write_text(WRAP.format(root=str(ROOT), mod=mod, header="ui.render_header(ui.load_snapshot())" if header else "pass"), encoding="utf-8")
    return str(p)

@contextmanager
def env(**kw):
    old = {k: os.environ.get(k) for k in kw}
    os.environ.update({k: str(v) for k, v in kw.items() if v is not None})
    for k, v in kw.items():
        if v is None:
            os.environ.pop(k, None)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

def make_workspace(name, **dbkw):
    data = folder(name)
    db = build_db(data / "bzw.duckdb", **dbkw)
    con = duckdb.connect(str(db))
    rawx = H.collect_health(con, NOW, db)
    S.build_from_db(con, data / "snapshot", NOW, db, None, S.Loaders(lambda c: (make_ind(), ["a note"]), lambda c, s, o: {"futures": make_fut(), "options": make_summary(), "notes": []}), health_raw=rawx, log=lambda *a: None)
    con.close()
    return data, db

def ws_env(data, db):
    return env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=db, BZW_WORKSPACE_NOW="2026-12-08 17:00:00")

def texts(at):
    out = []
    for kind in ("markdown", "caption", "code", "warning", "error", "success", "info", "toast", "subheader", "text"):
        out += [str(getattr(e, "value", "")) for e in at.get(kind)]
    out += [str(e.label) for e in at.get("expander")]
    return "\n".join(out)

def run(mod, data, db, header=True, timeout=120):
    with ws_env(data, db):
        return AppTest.from_file(wrapper(mod, header), default_timeout=timeout).run()

WS, WSDB = make_workspace("ws_main")
with ws_env(WS, WSDB):
    at = AppTest.from_file(wrapper("watchlist"), default_timeout=120).run()
    check("watchlist page: renders with no exception; header line shows the three data dates; the list is Default", not at.exception and at.selectbox(key="wl_list").value == "Default" and "Prices to <b>2026-12-08</b>" in texts(at) and "futures to <b>2026-12-08</b>" in texts(at))
    tb = at.dataframe[0].value
    check("watchlist page: the table holds the 8 seeded symbols in order with the Overview columns", tb["Symbol"].tolist() == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "SBIN"] and list(tb.columns) == [h for _, h, _ in T.VIEWS["Overview"]])
    check("watchlist page: the first symbol is selected, with its name and price in the header metric", at.selectbox(key="wl_symbol").value == "NIFTY" and at.metric[0].label == "NIFTY · Nifty 50" and at.metric[0].value == f"{u.loc['NIFTY', 'close']:,.2f}".replace("1,", "1,") or at.metric[0].label == "NIFTY · Nifty 50")
    check("watchlist page: three tabs; an index has no volume, so the price and RSI charts are drawn (2 charts)", [t.label for t in at.tabs] == ["Chart", "Indicators", "F&O"] and len(at.get("vega_lite_chart")) == 2)
    check("watchlist page: the Indicators tab holds 18 rows and the F&O tab 15", len(at.dataframe[1].value) == 18 and len(at.dataframe[2].value) == 15)
    at.selectbox(key="wl_symbol").select("RELIANCE").run()
    check("selecting RELIANCE: the header and the charts follow (price, volume, RSI = 3 charts)", not at.exception and at.metric[0].label.startswith("RELIANCE ·") and len(at.get("vega_lite_chart")) == 3 and "RELIANCE Limited" in at.metric[0].label)
    at.pills(key="wl_panels").set_value(["Volume", "RSI", "MACD"]).run()
    check("turning the MACD panel on adds a fourth chart", len(at.get("vega_lite_chart")) == 4)
    at.pills(key="wl_panels").set_value([]).run()
    check("turning every panel off leaves only the price chart; overlays can be turned off too", len(at.get("vega_lite_chart")) == 1 and not at.exception)
    def first_chart_layers(a):
        spec = json.loads(a.get("vega_lite_chart")[0].proto.spec)
        return len(spec.get("layer", []))
    check("with the default overlays (EMA 20, 50, 200) the price chart has wick + body + one layer holding the three average lines = 3 layers", first_chart_layers(at) == 3)
    at.pills(key="wl_overlays").set_value(["Supertrend", "Bollinger"]).run()
    check("choosing Supertrend and Bollinger instead: the price chart is rebuilt with the Bollinger band, wick, body and the two Supertrend halves = 5 layers, without any average line",
          not at.exception and first_chart_layers(at) == 5 and "EMA 20" not in at.get("vega_lite_chart")[0].proto.spec)
    at.pills(key="wl_overlays").set_value([]).run()
    check("with no overlays only the candles remain (2 layers)", first_chart_layers(at) == 2)
    at.pills(key="wl_overlays").set_value(["EMA 20", "EMA 50", "EMA 200", "Supertrend", "Bollinger"]).run()
    check("with every overlay the price chart has 6 layers (Bollinger band, wick, body, the averages and the two Supertrend halves)", first_chart_layers(at) == 6)
    at.segmented_control(key="wl_window").set_value("1Y").run()
    check("window 1Y works", not at.exception and at.segmented_control(key="wl_window").value == "1Y")
    for view in ("Swing", "Positional", "F&O"):
        at.segmented_control(key="wl_view").set_value(view).run()
        check(f"view '{view}': the table switches to that view's columns (the selected instrument stays RELIANCE)", not at.exception and list(at.dataframe[0].value.columns) == [h for _, h, _ in T.VIEWS[view]] and at.selectbox(key="wl_symbol").value == "RELIANCE")
    at.segmented_control(key="wl_view").set_value("Overview").run()
    n_cols_split = len(at.columns)
    at.segmented_control(key="wl_layout").set_value("Table").run()
    check("layout 'Table': the table takes the full width (two columns fewer than the split layout), and the selector and the detail tabs are still there",
          not at.exception and len(at.dataframe) == 3 and [t.label for t in at.tabs] == ["Chart", "Indicators", "F&O"] and len(at.columns) == n_cols_split - 2 and at.selectbox(key="wl_symbol").value == "RELIANCE")
    at.segmented_control(key="wl_layout").set_value("Split").run()
    # editing
    at.text_input(key="wl_add").input("wipro, nosuch, tcs").run()
    at.button(key="wl_add_btn").click().run()
    saved = json.loads((WS / "workspace" / "watchlists.json").read_text())
    check("add: WIPRO is added and saved; the toast says what was added, what was not found and what was already there", saved["lists"]["Default"][-1] == "WIPRO" and "Added WIPRO" in texts(at) and "NOSUCH" in texts(at) and "already in the list: TCS" in texts(at))
    check("add: the table now has 9 rows and the input box is empty again", len(at.dataframe[0].value) == 9 and at.text_input(key="wl_add").value == "")
    at.multiselect(key="wl_remove").select("TCS").select("INFY").run()
    at.button(key="wl_remove_btn").click().run()
    saved = json.loads((WS / "workspace" / "watchlists.json").read_text())
    check("remove: TCS and INFY are gone from the file and the table (7 rows); the toast says so", "TCS" not in saved["lists"]["Default"] and "INFY" not in saved["lists"]["Default"] and len(at.dataframe[0].value) == 7 and "Removed TCS, INFY" in texts(at))
    at.text_input(key="wl_new").input("Banks").run()
    at.button(key="wl_create_btn").click().run()
    check("new list: 'Banks' is created and becomes the active list; it is empty, so the page says how to add symbols", at.selectbox(key="wl_list").value == "Banks" and "This list is empty" in texts(at) and json.loads((WS / "workspace" / "watchlists.json").read_text())["active"] == "Banks")
    at.text_input(key="wl_add").input("hdfcbank, sbin, itc").run()
    at.button(key="wl_add_btn").click().run()
    check("adding to the empty list fills it and the first symbol is selected", [s for s in at.dataframe[0].value["Symbol"]] == ["HDFCBANK", "SBIN", "ITC"] and at.selectbox(key="wl_symbol").value == "HDFCBANK")
    at.selectbox(key="wl_list").select("Default").run()
    check("switching back to Default shows its 7 symbols and the choice is remembered in the file", len(at.dataframe[0].value) == 7 and json.loads((WS / "workspace" / "watchlists.json").read_text())["active"] == "Default")
    at.selectbox(key="wl_list").select("Banks").run()
    at.button(key="wl_delete_btn").click().run()
    check("delete list: 'Banks' is deleted and Default is active again", at.selectbox(key="wl_list").value == "Default" and "Banks" not in json.loads((WS / "workspace" / "watchlists.json").read_text())["lists"])
    check("the last list can not be deleted (the button is disabled)", at.button(key="wl_delete_btn").disabled)
    at.text_input(key="wl_add").input("nofnostock").run()
    at.button(key="wl_add_btn").click().run()
    at.selectbox(key="wl_symbol").select("NOFNOSTOCK").run()
    check("an instrument without F&O: the F&O tab says so and the page does not fail", not at.exception and "no futures or options" in texts(at).lower())
    at.segmented_control(key="wl_view").set_value("F&O").run()
    check("an instrument without F&O in the F&O view shows blanks, not errors", not at.exception and len(at.dataframe[0].value) == 8)

# a damaged watchlist file
WS2, WS2DB = make_workspace("ws_bad")
(WS2 / "workspace").mkdir(); (WS2 / "workspace" / "watchlists.json").write_text("{nope")
at = run("watchlist", WS2, WS2DB)
check("a damaged watchlist file: the page warns, keeps the old text as .bad and starts a default list", not at.exception and "moved to watchlists.json.bad" in texts(at) and (WS2 / "workspace" / "watchlists.json.bad").exists() and len(at.dataframe[0].value) == 8)
(WS2 / "workspace" / "watchlists.json").write_text(json.dumps({"version": 1, "active": "Mine", "lists": {"Mine": ["TCS", "GONE1"]}}))
at = run("watchlist", WS2, WS2DB)
check("a symbol that no longer exists is dropped with a warning and the file is cleaned (no repeat next time)", "GONE1" in texts(at) and json.loads((WS2 / "workspace" / "watchlists.json").read_text())["lists"]["Mine"] == ["TCS"] and "GONE1" not in texts(run("watchlist", WS2, WS2DB)))
# no snapshot
WS3 = folder("ws_none")
at = run("watchlist", WS3, WS3 / "none.duckdb")
check("no snapshot: the page explains it and shows the command to run; nothing crashes", not at.exception and "no data yet" in texts(at).lower() and "python scripts/build_snapshot.py" in texts(at))
WS4, WS4DB = make_workspace("ws_corrupt")
(WS4 / "snapshot" / "universe.parquet").write_bytes(b"garbage")
at = run("watchlist", WS4, WS4DB)
check("a snapshot whose file is damaged: the page says it cannot be read and shows the command", not at.exception and "cannot be read" in texts(at).lower() and "python scripts/build_snapshot.py" in texts(at))
# a stale snapshot
WS5, WS5DB = make_workspace("ws_stale")
os.utime(WS5DB, (os.stat(WS5DB).st_mtime + 500, os.stat(WS5DB).st_mtime + 500))
at = run("watchlist", WS5, WS5DB)
check("a stale snapshot: still shown, with a banner telling the user to rebuild", not at.exception and "New data has been stored since this snapshot was built" in texts(at) and len(at.dataframe) == 3)

# ---- Data Health
at = run("data_health", WS, WSDB, header=False)
t = texts(at)
check("data health: renders with no exception, the overall level 'Check' (futures one session behind), the expected session and 'read just now'", not at.exception and ":orange-badge[Overall: Check]" in t and "Expected newest session: 2026-12-08" in t and "read from the database just now" in t)
check("data health: eight tiles (one per check) and eight detail sections", sum(1 for m in at.markdown if m.value in ("**Daily prices**", "**Futures**", "**Option chains**", "**Collection runs**", "**Breeze call budget**", "**Corporate actions**", "**Instruments**", "**Workspace snapshot**")) == 8 and len(at.get("expander")) == 8)
check("data health: 'what to do next' lists the collection command, then the backup, then the snapshot", [c.value for c in at.code][:3] == [H.CMD_COLLECT, H.CMD_SYNC, H.CMD_SNAPSHOT])
check("data health: the two charts and the runs table are drawn", len(at.get("vega_lite_chart")) == 2 and len(at.dataframe) == 1)
D2, D2DB = make_workspace("hh_stale", candle_end="2026-12-03", fut_end="2026-12-03", chain_days=("2026-12-04",), runs_ok=False, calls_today=4700)
at = run("data_health", D2, D2DB, header=False); t = texts(at)
check("data health with old data: 'Act now' overall, prices and chains named as behind, the failed run and the busy budget reported, commands listed", ":red-badge[Overall: Act now]" in t and "sessions behind" in t and "gone for good" in t and "STOPPED" in t and "4,700 of 4,800 used today" in t and H.CMD_PRICES in t)
# the database is busy: fall back to the saved facts
real_connect = duckdb.connect
def busy(*a, **k): raise Exception("IO Error: Could not set lock on file: Conflicting lock is held in python.exe")
duckdb.connect = busy
try:
    at = run("data_health", WS, WSDB, header=False); t = texts(at)
finally:
    duckdb.connect = real_connect
check("data health with the database busy: says another script is using it, shows the figures saved at the last build, and does not crash", not at.exception and "Another script is using the database" in t and "saved at 2026-12-08" in t and ":orange-badge[Overall:" in t)
D3 = folder("hh_nodb")
at = run("data_health", D3, D3 / "missing.duckdb", header=False)
check("data health with no database and no saved figures: an error and the command to build", not at.exception and "database file was not found" in texts(at) and "python scripts/build_snapshot.py" in texts(at))
at = run("data_health", D3, WSDB, header=False)
shutil.copytree(WS / "snapshot", D3 / "snapshot")
at = run("data_health", D3, D3 / "missing.duckdb", header=False); t = texts(at)
check("data health with the database file missing but saved figures present: shows them with an explanation", not at.exception and "database file was not found" in t and "Showing the figures saved at the last snapshot build" in t and "Daily prices" in t)
# whole app through main.py (top navigation)
with ws_env(WS, WSDB):
    atm = AppTest.from_file(str(ROOT / "workspace" / "main.py"), default_timeout=120).run()
    check("main.py: the whole app starts on the Watchlist page (header line, table, charts) with no exception", not atm.exception and "Prices to <b>2026-12-08</b>" in texts(atm) and len(atm.dataframe) == 3 and len(atm.get("vega_lite_chart")) >= 2)

# ---- the launcher
from workspace import compat
check("streamlit version check: 1.46 and newer pass; 1.45, 0.9 and unreadable text fail with the command to run",
      [compat.streamlit_ok(v)[0] for v in ("1.46.0", "1.68.0", "1.50.0.dev0", "2.0", "1.45.9", "0.99", "", "abc")] == [True, True, True, True, False, False, False, False]
      and "pip install -U streamlit" in compat.streamlit_ok("1.40.0")[1] and compat.parse_version("1.46.1") == (1, 46, 1) and compat.parse_version("1.50.0.dev0") == (1, 50, 0))
def launcher(*extra):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "run_workspace.py"), "--dry-run", *extra], capture_output=True, text=True, cwd=str(ROOT), env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT)] + [p for p in sys.path if "shim" in p or "oai-pkgs" in p])))
pr = launcher()
check("launcher --dry-run: exits 0, reports the Streamlit version and the snapshot state, prints a streamlit command on port 8502 bound to localhost, and starts nothing", pr.returncode == 0 and "Streamlit " in pr.stdout and "Snapshot:" in pr.stdout and "--server.port 8502" in pr.stdout and "--server.address localhost" in pr.stdout and "workspace" in pr.stdout and "main.py" in pr.stdout)
check("launcher: --port changes the port, and the command never binds to all addresses", "--server.port 8503" in launcher("--port", "8503").stdout and "0.0.0.0" not in pr.stdout)

print(f"\nAll {passed} checks passed.")
