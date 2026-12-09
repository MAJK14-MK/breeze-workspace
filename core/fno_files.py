"""The F&O files the F&O Move page reads: option-chain strikes (with implied volatility and the change in open interest), the summary of every chain
by day, and the futures history. READ-ONLY for the database; writes only into data/fno/ and data/fno_cache/.

WHY A SEPARATE FOLDER. data/snapshot/ is replaced as a whole by every snapshot build, so anything extra placed there would be lost. data/fno/ has its own
build time and checks.

THE FILES (data/fno/)
  fno_strikes.parquet   every option row of the last KEEP_STRIKE_DAYS end-of-day snapshot days: price, open interest, volume, stale flag, the implied
                        volatility and delta of each usable strike, and prev_date, oi_prev, d_oi, d_status (the change in open interest from the previous
                        snapshot day, see core/fno_move.py)
  fno_history.parquet   the summary row of every chain on every stored day (at-the-money volatility, expected move, walls, max pain, put/call ratio, ...)
  fno_futures.parquet   the near-month futures series of every instrument, the last FUTURES_SESSIONS sessions (price, open interest, buildup, basis)
  meta.json             when it was built, from which days, file sizes, and the versions the volatility maths used

THE CACHE (data/fno_cache/). A stored chain never changes, so each day's summary (and the last few days' strikes with their volatilities) is computed once
and kept. A build only works on days that are not cached yet. The cache is thrown away and rebuilt when the volatility settings change (rate, price floor,
bounds, ...), because the old numbers would no longer match the new rules.

ALL OR NOTHING. The files are written to a temporary folder and swapped in at the end; a failure leaves the previous files untouched.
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

from core import fno_move

FORMAT_VERSION = 1
STRIKES_FILE, HISTORY_FILE, FUTURES_FILE, META_FILE = "fno_strikes.parquet", "fno_history.parquet", "fno_futures.parquet", "meta.json"
KEEP_STRIKE_DAYS = 6
FUTURES_SESSIONS = 150
FUTURES_COLUMNS = ["stock_code", "trade_date", "close", "price_chg_pct", "buildup", "streak", "oi", "oi_chg_pct", "basis_ann", "rollover_pct", "dte", "roll", "near_expiry"]
STRIKE_COLUMNS = ["snapshot_date", "stock_code", "expiry_date", "opt_type", "strike_price", "ltp", "spot_price", "open_interest", "oi_change", "volume", "is_stale", "iv", "delta"]
OUT_STRIKE_COLUMNS = STRIKE_COLUMNS + ["prev_date", "oi_prev", "d_oi", "d_status"]
VERSION_KEYS = ("RATE", "MIN_PRICE", "IV_MIN", "IV_MAX", "ATM_BAND", "MIN_PAIR_STRIKES", "MIN_DAYS", "NEAR_STRIKES", "SKEW_DELTA")


class FnoFilesError(Exception):
    """A problem the user must see. The message says what to do."""


@dataclass
class Tools:
    """The three things taken from the Step 16 option module, injectable so the build can be tested without it."""
    chain_iv: callable
    summarise: callable
    chain_columns: list
    summary_columns: list
    version: dict


def default_tools() -> Tools:
    from core import fno_options as O
    ver = {k: getattr(O, k, None) for k in VERSION_KEYS}
    ver["format"] = FORMAT_VERSION
    return Tools(O.chain_iv, O.summarise_snapshots, list(O.CHAIN_COLUMNS), list(O.SUMMARY_COLUMNS), ver)


def default_futures_loader(overrides_path=None):
    def load(con):
        from core import fno_engine
        feat, _ = fno_engine.load_fno_features(con, overrides_path=overrides_path)
        return feat
    return load


# ================================================================ reading the database
def list_days(con) -> list:
    rows = con.execute("SELECT DISTINCT CAST(snapshot_date AS VARCHAR) FROM option_chain_snapshots WHERE snapshot_label = 'eod' ORDER BY 1").fetchall()
    return [str(r[0])[:10] for r in rows]


def read_day(con, day: str, tools: Tools) -> pd.DataFrame:
    cur = con.execute("SELECT " + ", ".join(tools.chain_columns) + " FROM option_chain_snapshots WHERE snapshot_label = 'eod' AND CAST(snapshot_date AS VARCHAR) = ?", [day])
    return pd.DataFrame(cur.fetchall(), columns=tools.chain_columns)


def read_events(con) -> pd.DataFrame:
    cols = ["breeze_code", "ex_date", "kind", "factor"]
    try:
        rows = con.execute("SELECT breeze_code, CAST(ex_date AS VARCHAR), kind, factor FROM corporate_actions WHERE kind IN ('factor', 'demerger', 'capital_reduction')").fetchall()
    except Exception:                                                # noqa: BLE001 - no table yet: no events
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(rows, columns=cols)


# ================================================================ one day
def clean_day(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["snapshot_date"] = pd.to_datetime(d["snapshot_date"]).dt.normalize().astype("datetime64[ns]")
    d["expiry_date"] = pd.to_datetime(d["expiry_date"]).dt.normalize().astype("datetime64[ns]")
    d["stock_code"] = d["stock_code"].astype(str)
    d["opt_type"] = d["opt_type"].astype(str).str.strip().str.upper()
    for c in ("strike_price", "ltp", "spot_price", "open_interest", "oi_change", "total_qty_traded"):
        d[c] = pd.to_numeric(d[c], errors="coerce").astype(float) if c in d else np.nan
    raw = d["is_stale"].to_numpy(dtype=object) if "is_stale" in d else np.full(len(d), True, dtype=object)
    d["is_stale"] = np.where(pd.isna(raw), True, raw).astype(bool)
    d = d[d["opt_type"].isin(["CE", "PE"]) & (d["strike_price"] > 0)]
    return d.drop_duplicates(["snapshot_date", "stock_code", "expiry_date", "opt_type", "strike_price"], keep="last").reset_index(drop=True)


def strikes_for_day(df: pd.DataFrame, tools: Tools) -> tuple:
    """(rows with iv and delta, number of chains whose volatility could not be worked out). The volatility of a strike is only given where the chain
    function says it is usable (traded today, priced above the floor, out of the money, within the bounds)."""
    d = clean_day(df).rename(columns={"total_qty_traded": "volume"})
    parts, failed = [], 0
    for (code, exp), g in d.groupby(["stock_code", "expiry_date"], sort=False):
        dte = float((exp - g["snapshot_date"].iloc[0]).days)
        try:
            tab = tools.chain_iv(g.rename(columns={"volume": "total_qty_traded"}), dte)[0]
        except Exception:                                            # noqa: BLE001 - one bad chain must not stop the build
            failed += 1
            continue
        parts.append(tab.assign(stock_code=code, expiry_date=exp)[["stock_code", "expiry_date", "opt_type", "strike", "iv", "delta"]]
                     .rename(columns={"strike": "strike_price"}))
    if parts:
        ivs = pd.concat(parts, ignore_index=True)
        ivs["opt_type"] = ivs["opt_type"].astype(str).str.upper()
        d = d.merge(ivs, how="left", on=["stock_code", "expiry_date", "opt_type", "strike_price"])
    else:
        d["iv"], d["delta"] = np.nan, np.nan
    for c in STRIKE_COLUMNS:
        if c not in d:
            d[c] = np.nan
    return d[STRIKE_COLUMNS].reset_index(drop=True), failed


# ================================================================ the cache
def _atomic_write(df: pd.DataFrame, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        df.to_parquet(tmp, index=False, compression="zstd")
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def update_cache(con, cache_dir, tools: Tools, keep_days: int = KEEP_STRIKE_DAYS, log=print) -> dict:
    """Make sure every stored day has its summary in the cache and the newest keep_days + 1 days have their strikes. Returns the counts of what was computed."""
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    days = list_days(con)
    vf = cache / "_version.json"
    reset = False
    try:
        old = json.loads(vf.read_text(encoding="utf-8")) if vf.exists() else None
    except (OSError, ValueError):
        old = None
    if old is not None and old != json.loads(json.dumps(tools.version)):
        reset = True
        for p in list(cache.glob("summary_*.parquet")) + list(cache.glob("strikes_*.parquet")):
            p.unlink()
        log("  The volatility settings changed since the last build, so the cache is rebuilt.")
    vf.write_text(json.dumps(tools.version), encoding="utf-8")
    need_strikes = days[-(keep_days + 1):]
    res = {"days": days, "summaries": 0, "strikes": 0, "failed_chains": 0, "reset": reset}
    for day in days:
        sp, kp = cache / f"summary_{day}.parquet", cache / f"strikes_{day}.parquet"
        want_s, want_k = not sp.exists(), (day in need_strikes and not kp.exists())
        if not (want_s or want_k):
            continue
        log(f"  Working on the chains of {day} ...")
        df = read_day(con, day, tools)
        if df.empty:
            continue
        if want_s:
            _atomic_write(tools.summarise(df).reindex(columns=tools.summary_columns), sp)
            res["summaries"] += 1
        if want_k:
            rows, failed = strikes_for_day(df, tools)
            _atomic_write(rows, kp)
            res["strikes"] += 1
            res["failed_chains"] += failed
    for p in cache.glob("strikes_*.parquet"):                        # strikes are only kept for the newest days
        if p.stem.replace("strikes_", "") not in need_strikes:
            p.unlink()
    return res


def _read_cached(cache_dir, prefix: str, days: list) -> pd.DataFrame:
    frames = [pd.read_parquet(Path(cache_dir) / f"{prefix}_{d}.parquet") for d in days if (Path(cache_dir) / f"{prefix}_{d}.parquet").exists()]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


# ================================================================ the build
def _write_folder(folder, files: dict, meta: dict) -> dict:
    folder = Path(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    tmp, old = folder.with_name(folder.name + ".tmp"), folder.with_name(folder.name + ".old")
    for p in (tmp, old):
        shutil.rmtree(p, ignore_errors=True)
    tmp.mkdir()
    try:
        for name, df in files.items():
            df.to_parquet(tmp / name, index=False, compression="zstd")
        meta = dict(meta, version=FORMAT_VERSION, files={n: int((tmp / n).stat().st_size) for n in files})
        (tmp / META_FILE).write_text(json.dumps(meta, indent=1, default=str), encoding="utf-8")
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if folder.exists():
        try:
            os.replace(folder, old)
        except OSError:                                              # on Windows: a file is open (the workspace is reading it)
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    try:
        os.replace(tmp, folder)
    except Exception:
        if old.exists() and not folder.exists():
            os.replace(old, folder)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return meta


def build(con, folder, cache_dir, now: datetime | None = None, tools: Tools | None = None, futures_loader=None, keep_days: int = KEEP_STRIKE_DAYS,
          db_path=None, log=print) -> dict:
    """Read the database (read-only), update the cache, write the files. Returns the meta dictionary."""
    now = now or datetime.now()
    tools = tools or default_tools()
    t0 = datetime.now()
    if not list_days(con):
        raise FnoFilesError("No end-of-day option-chain snapshot is stored yet. Run scripts/collect_fno.py chains first.")
    res = update_cache(con, cache_dir, tools, keep_days, log)
    days = res["days"]
    keep = days[-keep_days:]
    raw = _read_cached(cache_dir, "strikes", days[-(keep_days + 1):])
    if raw.empty:
        raise FnoFilesError("No option rows could be read for the newest days.")
    strikes = fno_move.add_oi_change(raw, read_events(con))
    strikes = strikes[strikes["snapshot_date"].isin(pd.to_datetime(keep))].reset_index(drop=True)
    strikes = strikes[OUT_STRIKE_COLUMNS]
    history = _read_cached(cache_dir, "summary", days)
    notes = []
    if res["failed_chains"]:
        notes.append(f"{res['failed_chains']} chain(s) could not be worked out and have no implied volatility.")
    try:
        fut = (futures_loader or default_futures_loader())(con)
    except Exception as e:                                           # noqa: BLE001 - the option side is still useful
        fut = pd.DataFrame(columns=FUTURES_COLUMNS)
        notes.append(f"The futures history could not be read ({type(e).__name__}: {str(e)[:120]}).")
    if len(fut):
        f = fut[fut["near_ok"].map(lambda v: False if pd.isna(v) else bool(v))].copy() if "near_ok" in fut else fut.copy()
        f["trade_date"] = pd.to_datetime(f["trade_date"]).dt.normalize().astype("datetime64[ns]")
        f = f.sort_values(["stock_code", "trade_date"], kind="stable").groupby("stock_code", sort=False).tail(FUTURES_SESSIONS)
        for c in FUTURES_COLUMNS:
            if c not in f:
                f[c] = np.nan
        f["near_expiry"] = pd.to_datetime(f["near_expiry"])
        fut = f[FUTURES_COLUMNS].reset_index(drop=True)
    else:
        fut = pd.DataFrame(columns=FUTURES_COLUMNS)
    src = {"db_path": str(db_path) if db_path else None}
    if db_path is not None and Path(db_path).exists():
        st = Path(db_path).stat()
        src.update(db_mtime=st.st_mtime, db_size=st.st_size)
    status_counts = strikes[strikes["snapshot_date"] == strikes["snapshot_date"].max()]["d_status"].value_counts().to_dict()
    meta = {"built_at": now.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round((datetime.now() - t0).total_seconds(), 1), "source": src, "days": days, "strike_days": keep,
            "counts": {"strike_rows": int(len(strikes)), "chains_on_newest_day": int(strikes[strikes["snapshot_date"] == strikes["snapshot_date"].max()][["stock_code", "expiry_date"]].drop_duplicates().shape[0]),
                       "history_rows": int(len(history)), "futures_rows": int(len(fut)), "computed_summaries": res["summaries"], "computed_strikes": res["strikes"]},
            "newest_day_status": {k: int(v) for k, v in status_counts.items()}, "volatility_settings": tools.version, "notes": notes}
    return _write_folder(folder, {STRIKES_FILE: strikes, HISTORY_FILE: history, FUTURES_FILE: fut}, meta)


def build_from_path(db_path, folder, cache_dir, overrides_path=None, now=None, log=print) -> dict:
    """Open the database read-only, build, close. Used by build_snapshot.py and scripts/build_fno_files.py."""
    import duckdb
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return build(con, folder, cache_dir, now, None, default_futures_loader(overrides_path), db_path=db_path, log=log)
    finally:
        con.close()


# ================================================================ reading the files (the page)
def read_meta(folder) -> dict:
    return json.loads((Path(folder) / META_FILE).read_text(encoding="utf-8"))


def read_history(folder) -> pd.DataFrame:
    return pd.read_parquet(Path(folder) / HISTORY_FILE)


def read_strikes(folder, code: str) -> pd.DataFrame:
    s = pd.read_parquet(Path(folder) / STRIKES_FILE, filters=[("stock_code", "==", str(code))])
    return s.sort_values(["snapshot_date", "expiry_date", "opt_type", "strike_price"], kind="stable").reset_index(drop=True)


def read_futures(folder, code: str) -> pd.DataFrame:
    f = pd.read_parquet(Path(folder) / FUTURES_FILE, filters=[("stock_code", "==", str(code))])
    return f.sort_values("trade_date", kind="stable").reset_index(drop=True)


def status(folder, snapshot_meta: dict | None = None, db_path=None, now: datetime | None = None) -> dict:
    """{'state': fresh|behind|missing|corrupt|incompatible, 'message', 'built_at', 'meta'}. Never raises."""
    folder = Path(folder)
    now = now or datetime.now()
    if not (folder / META_FILE).exists():
        return {"state": "missing", "message": "The F&O files have not been built yet.", "built_at": None, "meta": None}
    try:
        meta = read_meta(folder)
        built = datetime.strptime(meta["built_at"], "%Y-%m-%d %H:%M:%S")
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {"state": "corrupt", "message": f"meta.json cannot be read ({type(e).__name__}).", "built_at": None, "meta": None}
    base = {"built_at": meta["built_at"][:16], "meta": meta, "age_hours": round((now - built).total_seconds() / 3600, 1)}
    if meta.get("version") != FORMAT_VERSION:
        return dict(base, state="incompatible", message=f"The files were built with format {meta.get('version')}, this workspace reads format {FORMAT_VERSION}.")
    for name, size in (meta.get("files") or {}).items():
        p = folder / name
        if not p.exists() or p.stat().st_size != size:
            return dict(base, state="corrupt", message=f"{name} is missing or its size changed since the build.")
    newest = (meta.get("strike_days") or [None])[-1]
    snap_opt = ((snapshot_meta or {}).get("dates") or {}).get("options")
    if snap_opt and newest and str(snap_opt)[:10] > str(newest)[:10]:
        return dict(base, state="behind", message=f"The snapshot has an option chain from {str(snap_opt)[:10]} but these files stop at {newest}.")
    if db_path is not None and Path(db_path).exists():
        built_mtime = (meta.get("source") or {}).get("db_mtime")
        if built_mtime is not None and abs(Path(db_path).stat().st_mtime - float(built_mtime)) > 1.0:
            return dict(base, state="behind", message="The database changed after these files were built, so newer data is not shown yet.")
    return dict(base, state="fresh", message="Matches the database it was built from.")
