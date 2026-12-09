"""The workspace snapshot: one small set of Parquet files that the Streamlit workspace reads.

WHY. The workspace never reads DuckDB for analysis. A build step reads the database once (read-only), runs the indicator and F&O
engines, and writes these files into data/snapshot/. The workspace then opens in a second or two, never fights a running collector
for the database lock, and the same files can later feed a phone or web viewer. NOTHING IS WRITTEN TO THE DATABASE.

THE FILES
  universe.parquet       one row per instrument: identity, newest price, every indicator and state label from Step 15, the futures
                         features from Step 16 (columns start with fut_) and the front-expiry option features (opt_)
  chart_history.parquet  the last HISTORY_SESSIONS sessions per instrument with the columns the charts draw
  meta.json              when and from what it was built, the newest date of each data set, counts and notes
  health.json            the data-health facts at build time (see core/health.py)

BUILD IS ALL OR NOTHING. The files are written to a temporary folder first and swapped in at the end, so a crash half way leaves the
previous snapshot untouched.

OPTION QUALITY. A chain's implied volatility is only as good as its forward price. When fewer than 3 call/put pairs traded, the forward
comes from spot and ignores dividends, so:
  opt_iv_quality  good (5+ pairs) | thin (3 or 4) | approx (fewer than 3: forward from spot) | stale (over 90% of rows did not trade today) | none
  The back expiry's volatility and the term slope are given only when the back chain has 3 or more pairs; in your 8 Dec snapshot that
  was 83 of 224 instruments (most January chains are too thinly traded to read).

BLANK MEANS UNKNOWN. A column is blank when the data does not exist (no futures for an index series, no chain for a stock). Nothing is filled in.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SNAPSHOT_VERSION = 1
UNIVERSE_FILE, HISTORY_FILE, META_FILE = "universe.parquet", "chart_history.parquet", "meta.json"
HISTORY_SESSIONS = 600
FRONT_MIN_DTE = 3                  # the same rule as core.fno_engine.MIN_FRONT_DTE
PAIRS_GOOD, PAIRS_THIN = 5, 3
STALE_SHARE = 0.90
MAX_GAP_DAYS_1D = 5                # no one-day change across a longer hole in the candles

HISTORY_COLUMNS = ["stock_code", "ts", "open", "high", "low", "close", "volume", "ema_20", "ema_50", "ema_200", "supertrend", "st_dir",
                   "bb_upper", "bb_mid", "bb_lower", "rsi_14", "macd", "macd_signal", "macd_hist", "adx_14", "plus_di", "minus_di",
                   "rel_volume", "rs_line", "atr_14", "seg"]
FLOAT64_HISTORY = {"open", "high", "low", "close", "volume"}

FUT_MAP = {"trade_date": "fut_date", "near_expiry": "fut_expiry", "dte": "fut_dte", "is_expiry_day": "fut_is_expiry_day", "roll": "fut_roll",
           "close": "fut_close", "price_chg_pct": "fut_price_chg", "oi_basis": "fut_oi_basis", "oi_chg_pct": "fut_oi_chg_pct", "buildup": "fut_buildup",
           "streak": "fut_streak", "streak_pct": "fut_streak_pct", "oi": "fut_oi", "oi_chg_5": "fut_oi_chg_5", "oi_chg_20": "fut_oi_chg_20",
           "oi_pct_20": "fut_oi_pct_20", "volume": "fut_volume", "rel_volume_fut": "fut_rel_volume", "basis_pct": "fut_basis_pct", "basis_ann": "fut_basis_ann",
           "basis_z": "fut_basis_z", "basis_chg_5": "fut_basis_chg_5", "rollover_pct": "fut_rollover_pct", "roll_cost_pct": "fut_roll_cost_pct",
           "basis_suspect": "fut_basis_suspect"}
OPT_MAP = {"snapshot_date": "opt_date", "expiry_date": "opt_expiry", "dte": "opt_dte", "spot": "opt_spot", "forward": "opt_forward", "atm_iv": "opt_atm_iv",
           "expected_move_pct": "opt_expected_move_pct", "skew_25": "opt_skew_25", "pcr_oi": "opt_pcr_oi", "pcr_vol": "opt_pcr_vol", "call_wall": "opt_call_wall",
           "call_wall_share": "opt_call_wall_share", "put_wall": "opt_put_wall", "put_wall_share": "opt_put_wall_share", "max_pain": "opt_max_pain",
           "stale_share": "opt_stale_share", "n_pairs": "opt_pairs", "note": "opt_note"}


class SnapshotError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


# ================================================================ pieces
def _day(s):
    return pd.to_datetime(s).dt.normalize().astype("datetime64[ns]")


def latest_price_rows(ind: pd.DataFrame) -> pd.DataFrame:
    """The newest indicator row of every instrument, with prev_close and chg_1d (blank across a restart, a hole or a first candle)."""
    d = ind.copy()
    d["stock_code"] = d["stock_code"].astype(str)
    d["ts"] = _day(d["ts"])
    d = d.sort_values(["stock_code", "ts"], kind="stable")
    g = d.groupby("stock_code", sort=False)
    d["prev_close"] = g["close"].shift(1)
    d["prev_ts"] = g["ts"].shift(1)
    d["prev_seg"] = g["seg"].shift(1) if "seg" in d else 0
    last = d.groupby("stock_code", sort=False).tail(1).copy()
    gap = (last["ts"] - last["prev_ts"]).dt.days
    same = (last["seg"] == last["prev_seg"]) if "seg" in last else pd.Series(True, index=last.index)
    ok = last["prev_close"].notna() & gap.le(MAX_GAP_DAYS_1D).fillna(False) & same & (last["prev_close"] > 0)
    last["chg_1d"] = np.where(ok, last["close"] / last["prev_close"] - 1.0, np.nan)
    last["prev_close"] = np.where(ok, last["prev_close"], np.nan)
    return last.drop(columns=["prev_ts", "prev_seg"]).reset_index(drop=True)


def latest_futures_rows(fut: pd.DataFrame) -> pd.DataFrame:
    """The newest valid near-month futures row per stock, renamed with the fut_ prefix. Columns of FUT_MAP that are missing become blank."""
    cols = ["stock_code"] + list(FUT_MAP.values())
    if fut is None or len(fut) == 0:
        return pd.DataFrame(columns=cols)
    f = fut[fut["near_ok"].fillna(False).astype(bool)].copy()
    if f.empty:
        return pd.DataFrame(columns=cols)
    f["stock_code"] = f["stock_code"].astype(str)
    f["trade_date"] = _day(f["trade_date"])
    f = f.sort_values(["stock_code", "trade_date"], kind="stable").groupby("stock_code", sort=False).tail(1)
    out = pd.DataFrame({"stock_code": f["stock_code"].to_numpy()})
    for src, dst in FUT_MAP.items():
        out[dst] = f[src].to_numpy() if src in f else np.nan
    out["fut_expiry"] = pd.to_datetime(out["fut_expiry"])
    return out


def option_front_back(summary: pd.DataFrame, label: str = "eod", min_dte: int = FRONT_MIN_DTE) -> pd.DataFrame:
    """Front-expiry option features of the NEWEST snapshot day, one row per stock, with quality flags and the back-expiry volatility.
    summary is the output of core.fno_options (summarise_snapshots). Columns start with opt_."""
    cols = ["stock_code"] + list(OPT_MAP.values())
    if summary is None or len(summary) == 0:
        return pd.DataFrame(columns=cols)
    s = summary[summary["snapshot_label"] == label].copy()
    if s.empty:
        return pd.DataFrame(columns=cols)
    s["snapshot_date"] = _day(s["snapshot_date"])
    s["expiry_date"] = _day(s["expiry_date"])
    s["stock_code"] = s["stock_code"].astype(str)
    s = s[(s["snapshot_date"] == s["snapshot_date"].max()) & (s["dte"] >= min_dte)].sort_values(["stock_code", "expiry_date"], kind="stable")
    if s.empty:
        return pd.DataFrame(columns=cols)
    s["rk"] = s.groupby("stock_code").cumcount()
    front = s[s["rk"] == 0].reset_index(drop=True)
    back = s[s["rk"] == 1][["stock_code", "atm_iv", "n_pairs", "expiry_date"]].rename(columns={"atm_iv": "b_iv", "n_pairs": "b_pairs", "expiry_date": "b_exp"})
    f = front.merge(back, how="left", on="stock_code")
    out = pd.DataFrame({"stock_code": f["stock_code"]})
    for src, dst in OPT_MAP.items():
        out[dst] = f[src] if src in f else np.nan
    spot = f["spot"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        for k in ("call_wall", "put_wall", "max_pain"):
            out[f"opt_{k}_dist"] = np.where(spot > 0, f[k].to_numpy(float) / spot - 1.0, np.nan)
    pairs = f["n_pairs"].to_numpy(float)
    quality = np.select([f["atm_iv"].isna().to_numpy(), (f["stale_share"] > STALE_SHARE).to_numpy(), pairs >= PAIRS_GOOD, pairs >= PAIRS_THIN],
                        ["none", "stale", "good", "thin"], "approx")
    out["opt_iv_quality"] = quality
    out["opt_back_expiry"] = f["b_exp"]
    good_back = (f["b_pairs"].to_numpy(float) >= PAIRS_THIN) & np.isfinite(f["b_iv"].to_numpy(float))
    out["opt_back_iv"] = np.where(good_back, f["b_iv"].to_numpy(float), np.nan)
    both = good_back & (pairs >= PAIRS_THIN) & f["atm_iv"].notna().to_numpy()
    out["opt_term_slope"] = np.where(both, f["b_iv"].to_numpy(float) - f["atm_iv"].to_numpy(float), np.nan)
    out["opt_back_pairs"] = f["b_pairs"]
    return out


def build_universe(ind: pd.DataFrame, fut: pd.DataFrame, summary: pd.DataFrame, instruments: pd.DataFrame, label: str = "eod") -> pd.DataFrame:
    """One row per instrument that has daily candles. instruments needs breeze_code, nse_symbol and may have company_name, is_index, has_fno, lot_size."""
    if ind is None or len(ind) == 0:
        raise SnapshotError("There are no daily candles to build from. Run scripts/download_history.py first.")
    last = latest_price_rows(ind)
    inst = instruments.copy()
    inst["breeze_code"] = inst["breeze_code"].astype(str)
    for c, default in (("company_name", None), ("is_index", False), ("has_fno", False), ("lot_size", np.nan)):
        if c not in inst:
            inst[c] = default
    inst = inst.drop_duplicates("breeze_code")[["breeze_code", "nse_symbol", "company_name", "is_index", "has_fno", "lot_size"]]
    inst = inst.rename(columns={"breeze_code": "stock_code", "nse_symbol": "symbol", "company_name": "name"})
    u = last.merge(inst, how="left", on="stock_code")
    u["symbol"] = u["symbol"].where(u["symbol"].notna(), u["stock_code"]).astype(str)
    u["name"] = u["name"].where(u["name"].notna(), u["symbol"]).astype(str)
    u["is_index"] = u["is_index"].map(lambda v: False if pd.isna(v) else bool(v)).astype(bool)
    u["has_fno"] = u["has_fno"].map(lambda v: False if pd.isna(v) else bool(v)).astype(bool)
    u = u.rename(columns={"ts": "px_date"})
    u["px_lag_days"] = (u["px_date"].max() - u["px_date"]).dt.days
    u = u.merge(latest_futures_rows(fut), how="left", on="stock_code").merge(option_front_back(summary, label), how="left", on="stock_code")
    u["fut_lag_days"] = (u["px_date"] - pd.to_datetime(u["fut_date"])).dt.days
    u["opt_lag_days"] = (u["px_date"] - pd.to_datetime(u["opt_date"])).dt.days
    u["has_futures"] = u["fut_date"].notna()
    u["has_options"] = u["opt_date"].notna()
    u = u.drop(columns=[c for c in ("open", "high", "low", "volume") if c in u])
    front = ["symbol", "stock_code", "name", "is_index", "has_fno", "lot_size", "px_date", "px_lag_days", "close", "prev_close", "chg_1d", "has_futures", "has_options"]
    u = u[front + [c for c in u.columns if c not in front]]
    if u["symbol"].duplicated().any():
        raise SnapshotError("Two instruments share a symbol: " + ", ".join(sorted(set(u.loc[u["symbol"].duplicated(keep=False), "symbol"]))[:5]) + ". Check the instruments table.")
    return u.sort_values("symbol", kind="stable").reset_index(drop=True)


def build_history(ind: pd.DataFrame, sessions: int = HISTORY_SESSIONS) -> pd.DataFrame:
    """The last `sessions` rows per instrument with the chart columns; missing indicator columns are left out."""
    d = ind.copy()
    d["stock_code"] = d["stock_code"].astype(str)
    d["ts"] = _day(d["ts"])
    d = d.sort_values(["stock_code", "ts"], kind="stable").groupby("stock_code", sort=False).tail(sessions)
    cols = [c for c in HISTORY_COLUMNS if c in d.columns]
    out = d[cols].copy()
    for c in cols:
        if c in ("stock_code", "ts"):
            continue
        out[c] = out[c].astype("float64" if c in FLOAT64_HISTORY else "float32")
    return out.reset_index(drop=True)


# ================================================================ files
def write_snapshot(folder, universe: pd.DataFrame, history: pd.DataFrame, meta: dict, extra_files: dict | None = None) -> Path:
    """Write the files to a temporary folder and swap it in. A failure leaves the existing snapshot exactly as it was."""
    folder = Path(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    tmp = folder.with_name(folder.name + ".tmp")
    old = folder.with_name(folder.name + ".old")
    for p in (tmp, old):
        shutil.rmtree(p, ignore_errors=True)
    tmp.mkdir()
    try:
        universe.to_parquet(tmp / UNIVERSE_FILE, index=False, compression="zstd")
        history.to_parquet(tmp / HISTORY_FILE, index=False, compression="zstd")
        meta = dict(meta, version=SNAPSHOT_VERSION, files={UNIVERSE_FILE: int((tmp / UNIVERSE_FILE).stat().st_size), HISTORY_FILE: int((tmp / HISTORY_FILE).stat().st_size)})
        (tmp / META_FILE).write_text(json.dumps(meta, indent=1, default=str), encoding="utf-8")
        for name, text in (extra_files or {}).items():
            (tmp / name).write_text(text, encoding="utf-8")
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if folder.exists():
        try:
            os.replace(folder, old)
        except OSError:                                    # on Windows: a file in the old snapshot is open (the workspace is reading it)
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    try:
        os.replace(tmp, folder)
    except Exception:
        if old.exists() and not folder.exists():
            os.replace(old, folder)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return folder


def read_meta(folder) -> dict:
    return json.loads((Path(folder) / META_FILE).read_text(encoding="utf-8"))


def read_universe(folder) -> pd.DataFrame:
    return pd.read_parquet(Path(folder) / UNIVERSE_FILE)


def read_history(folder, stock_code: str) -> pd.DataFrame:
    """The chart history of one instrument, oldest first. Empty when the instrument is not in the file."""
    h = pd.read_parquet(Path(folder) / HISTORY_FILE, filters=[("stock_code", "==", str(stock_code))])
    return h.sort_values("ts", kind="stable").reset_index(drop=True)


def snapshot_status(folder, db_path=None, now: datetime | None = None) -> dict:
    """{'state': fresh|stale|missing|corrupt|incompatible, 'message', 'built_at', 'age_hours', 'meta'}. Never raises."""
    folder = Path(folder)
    now = now or datetime.now()
    mf = folder / META_FILE
    if not mf.exists():
        return {"state": "missing", "message": "No snapshot has been built yet.", "built_at": None, "age_hours": None, "meta": None}
    try:
        meta = read_meta(folder)
        built = datetime.strptime(meta["built_at"], "%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {"state": "corrupt", "message": f"meta.json cannot be read ({type(e).__name__}).", "built_at": None, "age_hours": None, "meta": None}
    base = {"built_at": meta["built_at"][:16], "age_hours": round((now - built).total_seconds() / 3600, 1), "meta": meta}
    if meta.get("version") != SNAPSHOT_VERSION:
        return dict(base, state="incompatible", message=f"The snapshot was built with format {meta.get('version')}, this workspace reads format {SNAPSHOT_VERSION}.")
    for name, size in (meta.get("files") or {}).items():
        p = folder / name
        if not p.exists() or p.stat().st_size != size:
            return dict(base, state="corrupt", message=f"{name} is missing or its size changed since the build.")
    if db_path is not None and Path(db_path).exists():
        mtime = Path(db_path).stat().st_mtime
        built_mtime = (meta.get("source") or {}).get("db_mtime")
        if built_mtime is not None and abs(mtime - float(built_mtime)) > 1.0:
            return dict(base, state="stale", message="The database changed after this snapshot was built, so new data is not shown yet.")
    return dict(base, state="fresh", message="Matches the database it was built from.")


# ================================================================ building from the database
@dataclass
class Loaders:
    """The two heavy calls, injectable so the orchestration can be tested without the real engines."""
    indicators: callable
    fno: callable


def default_loaders() -> Loaders:
    from core import fno_engine, indicators
    return Loaders(indicators=lambda con: indicators.load_indicator_frame(con),
                   fno=lambda con, since, overrides_path: fno_engine.load_fno_engine(con, overrides_path=overrides_path, since=since))


def latest_eod_date(con):
    try:
        row = con.execute("SELECT CAST(max(snapshot_date) AS VARCHAR) FROM option_chain_snapshots WHERE snapshot_label = 'eod'").fetchall()[0][0]
    except Exception:
        return None
    return None if row is None else str(row)[:10]


def read_instruments(con) -> pd.DataFrame:
    rows = con.execute("SELECT breeze_code, nse_symbol, company_name, is_index, has_fno, lot_size FROM instruments").fetchall()
    return pd.DataFrame(rows, columns=["breeze_code", "nse_symbol", "company_name", "is_index", "has_fno", "lot_size"])


def build_from_db(con, folder, now: datetime | None = None, db_path=None, overrides_path=None, loaders: Loaders | None = None,
                  health_raw: dict | None = None, log=print) -> dict:
    """Read the database (read-only), run the engines, write the snapshot. Returns the meta dictionary."""
    now = now or datetime.now()
    loaders = loaders or default_loaders()
    t0 = datetime.now()
    log("Reading prices and computing indicators ...")
    ind, notes = loaders.indicators(con)
    log("Reading futures and option chains ...")
    since = latest_eod_date(con)
    res = loaders.fno(con, since, overrides_path)
    notes = list(notes or []) + list(res.get("notes", []))
    instruments = read_instruments(con)
    universe = build_universe(ind, res.get("futures"), res.get("options"), instruments)
    history = build_history(ind)
    src = {"db_path": str(db_path) if db_path else None}
    if db_path is not None and Path(db_path).exists():
        st = Path(db_path).stat()
        src.update(db_mtime=st.st_mtime, db_size=st.st_size)
    meta = {"built_at": now.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round((datetime.now() - t0).total_seconds(), 1), "source": src,
            "dates": {"prices": str(universe["px_date"].max())[:10], "futures": None if not universe["fut_date"].notna().any() else str(universe["fut_date"].max())[:10],
                      "options": None if not universe["opt_date"].notna().any() else str(universe["opt_date"].max())[:10]},
            "counts": {"instruments": int(len(universe)), "indices": int(universe["is_index"].sum()), "with_futures": int(universe["has_futures"].sum()),
                       "with_options": int(universe["has_options"].sum()), "history_rows": int(len(history)),
                       "iv_good": int((universe.get("opt_iv_quality") == "good").sum()) if "opt_iv_quality" in universe else 0},
            "history_sessions": HISTORY_SESSIONS, "notes": [str(n) for n in notes]}
    extra = {"health.json": json.dumps(health_raw, indent=1, default=str)} if health_raw else None
    write_snapshot(folder, universe, history, meta, extra)
    return meta
