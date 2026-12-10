"""F&O data collection: daily futures candles and option-chain snapshots.

Two jobs, both safe to stop and run again:

FUTURES  For each F&O instrument, the nearest N live contracts (default 2).
         Each contract is fetched from its last stored day to the latest
         finished trading day, so a contract's whole life is stored as it
         trades. Contracts that have already expired are not requested here.

CHAINS   For indices and your chosen stocks, the nearest N option expiries,
         calls and puts. Breeze gives only the CURRENT chain, so a missed day
         cannot be recovered later. This is the data that cannot be backfilled.

Contract expiry dates come from Breeze's own security master (NSE F&O file),
never from guesses. Every response is checked against what was asked for:
a response for a different contract is rejected, not stored.

Nothing here places orders. Every call goes through core.breeze_client, so
pacing, the daily budget and secret-scrubbing all apply.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from core import db, master, rawsave, transform
from core.breeze_client import BreezeError, DailyLimitReached, SessionExpired
from core.history import MARKET_CLOSE, expected_complete

DDL = """
CREATE TABLE IF NOT EXISTS futures_status (
    stock_code      VARCHAR,
    expiry_date     DATE,
    checked_through DATE,
    updated_at      TIMESTAMP,
    PRIMARY KEY (stock_code, expiry_date)
)
"""
DATE_FORMATS = ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y")
LTT_FORMAT = "%d-%b-%Y %H:%M:%S"
NARROW_PCT = 3.0        # my threshold: flag a chain whose strikes reach less than 3% from spot
MAX_RUN_DATE_AGE = 7    # a chain whose newest trade is older than this many days is refused
PRE_OPEN = time(9, 0)


class RunCap(Exception):
    """The per-run call limit (--max-calls) was reached. Progress is saved."""


class ChainTimeError(Exception):
    """A chain snapshot was requested while the market may be open."""


def ensure_tables(con) -> None:
    con.execute(DDL)


def _to_date(x):
    if x is None:
        return None
    t = pd.Timestamp(x)
    return None if pd.isna(t) else t.date()


# ================================================================ expiries
def parse_expiry(text: str):
    t = (text or "").strip()
    if not t:
        return None
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            continue
    return None


def load_expiries(fno_path: Path):
    """Read the NSE F&O master. Returns ({code: {'fut': [dates], 'opt': [dates]}}, info)."""
    headers = master.read_headers(fno_path)
    keys = {master.norm(h) for h in headers}
    need = {"shortname", "instrumentname", "expirydate"}
    if need - keys:
        raise master.MasterError(
            f"{Path(fno_path).name}: missing columns {sorted(need - keys)}.\n"
            f"Headers: {headers}\nPaste this message into the chat so the reader can be adjusted.")
    _, rows = master.read_table(fno_path, need)
    combos = {(r["shortname"], r["instrumentname"].strip().upper(), r["expirydate"]) for r in rows}
    parsed, bad, out = {}, Counter(), {}
    for code, ins, txt in combos:
        if not code or master.kind_of(ins) is None:
            continue
        if txt not in parsed:
            parsed[txt] = parse_expiry(txt)
        d = parsed[txt]
        if d is None:
            bad[txt] += 1
            continue
        slot = out.setdefault(code, {"fut": set(), "opt": set()})
        slot["fut" if ins.startswith("FUT") else "opt"].add(d)
    info = {"rows": len(rows), "combos": len(combos), "unparsed": sum(bad.values()),
            "unparsed_samples": list(bad)[:5]}
    if not out or info["unparsed"] > 0.05 * max(1, sum(1 for c in combos if master.kind_of(c[1]))):
        raise master.MasterError(
            f"{Path(fno_path).name}: could not read the expiry dates. Samples that failed: "
            f"{info['unparsed_samples']}. Formats tried: {list(DATE_FORMATS)}.\n"
            "Paste this message into the chat so the reader can be adjusted.")
    return ({c: {"fut": sorted(v["fut"]), "opt": sorted(v["opt"])} for c, v in out.items()}, info)


def pick_expiries(dates, exp: date, n: int):
    """The nearest n expiries that have not yet passed."""
    return [d for d in dates if d >= exp][:n]


# ================================================================ universe
def read_symbol_file(path) -> list[str]:
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.split("#", 1)[0].strip().upper()
        if s:
            out.append(s)
    return out


def select_universe(con, mode: str = "all", symbols=None, chain_symbols=None):
    """Return (list of instrument dicts, report lines).

    mode 'all'  = every F&O stock and index (used for futures)
    mode 'core' = indices plus the symbols in `chain_symbols` (used for chains)
    `symbols` (explicit list) overrides the mode.
    """
    rows = con.execute(
        "SELECT nse_symbol, breeze_code, is_index, has_fno, mapping_status FROM instruments "
        "WHERE (has_fno OR is_index) ORDER BY is_index DESC, nse_symbol").fetchall()
    allf = {s: {"symbol": s, "code": c, "is_index": bool(i), "mapping": m}
            for s, c, i, f, m in rows if m != "failed"}
    failed = {s for s, c, i, f, m in rows if m == "failed"}
    notes = []
    if symbols:
        wanted = [s.strip().upper() for s in symbols if s.strip()]
    elif mode == "core":
        wanted = [s for s, v in allf.items() if v["is_index"]] + [s.upper() for s in (chain_symbols or [])]
    else:
        wanted = list(allf)
    out, seen = [], set()
    for s in wanted:
        if s in seen:
            continue
        seen.add(s)
        if s in allf:
            out.append(allf[s])
        elif s in failed:
            notes.append(f"{s}: skipped, its Breeze code failed verification")
        else:
            notes.append(f"{s}: not an F&O instrument in the instruments table (skipped)")
    return out, notes


# ================================================================ futures
def _fut_range(con, code, expiry):
    r = con.execute("SELECT min(trade_date), max(trade_date), count(*) FROM futures_daily "
                    "WHERE stock_code = ? AND expiry_date = ?", [code, expiry]).fetchall()[0]
    return _to_date(r[0]), _to_date(r[1]), int(r[2])


def _fut_checked(con, code, expiry):
    r = con.execute("SELECT checked_through FROM futures_status WHERE stock_code = ? AND expiry_date = ?",
                    [code, expiry]).fetchall()
    return _to_date(r[0][0]) if r else None


def _supported_day(con, code, expiry, d):
    """The marker a run may record for a contract: never later than the newest candle stored for THAT contract (see core.history.supported_marker)."""
    if d is None:
        return None
    _, newest, _ = _fut_range(con, code, expiry)
    return d if newest is None or d <= newest else newest


def _marker_supported(con, code, expiry, checked):
    """True when the candles stored for this contract reach the marker. A marker the data does not support (written by the older code, which recorded
    the clock's 'latest finished day' even when the provider had not published it) is not trusted."""
    _, newest, _ = _fut_range(con, code, expiry)
    return newest is not None and newest >= checked


def _set_fut_checked(con, code, expiry, d):
    _write_fut_checked(con, code, expiry, _supported_day(con, code, expiry, d))


def _write_fut_checked(con, code, expiry, d):
    con.execute("INSERT OR REPLACE INTO futures_status (stock_code, expiry_date, checked_through, updated_at) "
                "VALUES (?, ?, ?, ?)", [code, expiry, d, datetime.now()])


def clean_futures(df: pd.DataFrame):
    if df.empty:
        return df, 0
    bad = (df[["open", "high", "low", "close"]].isna().any(axis=1) | df["trade_date"].isna()
           | (df["close"] <= 0) | (df["high"] < df["low"]))
    return df[~bad], int(bad.sum())


def futures_needs_call(con, code, expiry, exp: date) -> bool:
    checked = _fut_checked(con, code, expiry)
    if checked is not None and checked >= exp and _marker_supported(con, code, expiry, checked):
        return False
    _, mx, _ = _fut_range(con, code, expiry)
    return not (mx is not None and mx >= expiry)


def sync_future(client, con, code: str, expiry: date, exp: date, lookback_days: int) -> dict:
    out = {"status": "up_to_date", "rows": 0, "bad": 0, "notes": [], "calls": 0}
    if not futures_needs_call(con, code, expiry, exp):
        return out
    _, mx, _ = _fut_range(con, code, expiry)
    start = min(mx if mx is not None else exp - timedelta(days=lookback_days), exp)
    calls0 = client.calls_this_run
    raw = client.historical(interval="1day", from_date=start, to_date=exp, stock_code=code,
                            exchange_code="NFO", product_type="futures", expiry_date=expiry,
                            right="others", strike_price="0")
    out["calls"] = client.calls_this_run - calls0
    out["status"] = "ok"
    if raw.empty:
        if mx is None:
            out["status"] = "failed"
            out["notes"].append("no candles returned")
        else:
            _set_fut_checked(con, code, expiry, exp)     # a holiday: nothing new, do not ask again today
        return out
    raw = raw.copy()
    raw["stock_code"] = code
    if "expiry_date" not in raw:
        raw["expiry_date"] = expiry.strftime("%d-%b-%Y")
        out["notes"].append("response had no expiry column; contract not cross-checked")
    df = transform.futures_daily(raw)
    got = {_to_date(d) for d in df["expiry_date"].dropna().unique()}
    if got != {expiry}:
        out["status"] = "mismatch"
        out["notes"].append(f"asked for expiry {expiry}, response was for {sorted(str(g) for g in got)}")
        return out
    df, out["bad"] = clean_futures(df)
    if df.empty:
        out["status"] = "failed" if mx is None else "ok"
        out["notes"].append("no valid candles after cleaning")
        if mx is not None:
            _set_fut_checked(con, code, expiry, exp)
        return out
    out["rows"] = db.upsert(con, "futures_daily", df)
    _set_fut_checked(con, code, expiry, exp)
    newest = max(_to_date(d) for d in df["trade_date"])
    if (exp - newest).days > 5:
        out["notes"].append(f"newest candle {newest} is older than expected {exp}")
    return out


def plan_futures(con, universe, expiries, exp: date, contracts: int):
    """List the (symbol, code, expiry) contracts to sync, and how many need a call."""
    jobs, missing = [], []
    for inst in universe:
        dates = pick_expiries(expiries.get(inst["code"], {}).get("fut", []), exp, contracts)
        if not dates:
            missing.append(inst["symbol"])
        for d in dates:
            jobs.append({"symbol": inst["symbol"], "code": inst["code"], "expiry": d,
                         "needs_call": futures_needs_call(con, inst["code"], d, exp)})
    return jobs, missing


def run_futures(client, con, jobs, exp: date, lookback_days: int = 100,
                max_calls: int | None = None, progress=None) -> dict:
    results, stopped, consecutive = [], None, 0
    todo = [j for j in jobs if j["needs_call"]]
    for i, job in enumerate(todo, 1):
        try:
            if max_calls is not None and client.calls_this_run >= max_calls:
                raise RunCap()
            res = sync_future(client, con, job["code"], job["expiry"], exp, lookback_days)
            consecutive = 0
        except SessionExpired:
            stopped = "session"
            break
        except DailyLimitReached:
            stopped = "daily_cap"
            break
        except RunCap:
            stopped = "run_cap"
            break
        except BreezeError as e:
            consecutive += 1
            res = {"status": "error", "rows": 0, "bad": 0, "calls": 0, "notes": [str(e)[:160]]}
            if consecutive >= 5:
                res.update(symbol=job["symbol"], code=job["code"], expiry=job["expiry"])
                results.append(res)
                stopped = "errors"
                break
        res.update(symbol=job["symbol"], code=job["code"], expiry=job["expiry"])
        results.append(res)
        if progress:
            progress(i, len(todo), res)
    return {"results": results, "stopped": stopped, "skipped": len(jobs) - len(todo)}


# ================================================================ chains
def label_for(now: datetime, force: bool = False) -> str:
    """'eod' when the market is closed, otherwise refuse (or label as intraday if forced)."""
    t = now.time()
    if now.weekday() >= 5 or t >= MARKET_CLOSE or t < PRE_OPEN:
        return "eod"
    if force:
        return f"intraday_{now:%H%M}"
    raise ChainTimeError(
        f"It is {now:%H:%M} on a weekday. The market may be open, and a chain taken now is not an "
        f"end-of-day snapshot. Run after {MARKET_CLOSE:%H:%M}, or add --force-intraday to store it "
        "under an intraday label.")


def chain_stats(df: pd.DataFrame) -> dict:
    strikes = pd.to_numeric(df["strike_price"], errors="coerce").dropna()
    spot_s = pd.to_numeric(df["spot_price"], errors="coerce").dropna() if "spot_price" in df else pd.Series(dtype=float)
    oi = pd.to_numeric(df["open_interest"], errors="coerce") if "open_interest" in df else pd.Series(dtype=float)
    spot = float(spot_s.median()) if len(spot_s) else None
    st = {"rows": len(df), "strikes": int(strikes.nunique()),
          "min": float(strikes.min()) if len(strikes) else None,
          "max": float(strikes.max()) if len(strikes) else None,
          "spot": spot, "oi_rows": int((oi > 0).sum())}
    if spot and st["min"] is not None:
        st["below_pct"] = round((spot - st["min"]) / spot * 100, 1)
        st["above_pct"] = round((st["max"] - spot) / spot * 100, 1)
        st["narrow"] = st["below_pct"] < NARROW_PCT or st["above_pct"] < NARROW_PCT
    return st


def validate_chain(df: pd.DataFrame, code: str, expiry: date):
    """Return a problem text, or None if the response is the chain we asked for."""
    if "expiry_date" not in df or "strike_price" not in df:
        return "response is missing expiry_date or strike_price"
    got = {_to_date(d) for d in transform._date(df["expiry_date"]).dropna().unique()}
    if got != {expiry}:
        return f"asked for expiry {expiry}, response was for {sorted(str(g) for g in got)}"
    if "stock_code" in df and set(df["stock_code"].astype(str).str.upper()) != {code.upper()}:
        return f"asked for {code}, response was for {sorted(set(df['stock_code'].astype(str)))[:3]}"
    return None


def fetch_chain(client, code: str, expiry: date, guard=None):
    """Calls then puts for one expiry. Returns (DataFrame or None, notes)."""
    frames, notes = [], []
    for right in ("call", "put"):
        if guard:
            guard()
        df = client.option_chain(stock_code=code, expiry_date=expiry, right=right)
        if df.empty:
            notes.append(f"no {right} rows")
        else:
            frames.append(df)
    if len(frames) < 2:
        return None, notes + ["incomplete chain, not stored"]
    return pd.concat(frames, ignore_index=True), notes


def store_chains(con, chains, label: str, now: datetime) -> dict:
    """Save fetched chains. All chains of one run share one snapshot date: the newest trade date found."""
    res = {"run_date": None, "rows": 0, "chains": 0, "error": None}
    if not chains:
        return res
    ltts = pd.concat([pd.to_datetime(df["ltt"], format=LTT_FORMAT, errors="coerce")
                      for _, _, df in chains if "ltt" in df], ignore_index=True)
    if ltts.notna().sum() == 0:
        sample = [str(x) for _, _, df in chains[:1] for x in df.get("ltt", pd.Series(dtype=str)).head(3)]
        res["error"] = (f"could not read the trade times (ltt). Samples: {sample}. "
                        f"Expected format like {datetime(2026, 12, 8, 10, 40, 21).strftime(LTT_FORMAT)}.")
        return res
    run_date = ltts.max().date()
    if not (now.date() - timedelta(days=MAX_RUN_DATE_AGE) <= run_date <= now.date()):
        res["error"] = (f"the newest trade time in the data is {run_date}, which is outside the last "
                        f"{MAX_RUN_DATE_AGE} days. Nothing was stored.")
        return res
    res["run_date"] = run_date
    ts_run = pd.Timestamp(run_date)
    for code, expiry, df in chains:
        out = transform.option_chain(df, label, captured_at=pd.Timestamp(now))
        out["snapshot_date"] = run_date
        out["is_stale"] = ~(out["ltt"].dt.normalize() >= ts_run)       # missing trade time counts as stale
        out = out.drop_duplicates(["snapshot_date", "snapshot_label", "stock_code",
                                   "expiry_date", "opt_type", "strike_price"])
        res["rows"] += db.upsert(con, "option_chain_snapshots", out)
        res["chains"] += 1
    return res


def plan_chains(universe, expiries, exp: date, n_expiries: int):
    jobs, missing = [], []
    for inst in universe:
        dates = pick_expiries(expiries.get(inst["code"], {}).get("opt", []), exp, n_expiries)
        if not dates:
            missing.append(inst["symbol"])
        for d in dates:
            jobs.append({"symbol": inst["symbol"], "code": inst["code"], "expiry": d})
    return jobs, missing


def run_chains(client, con, jobs, now: datetime, label: str, max_calls: int | None = None,
               progress=None, save_raw: bool = False) -> dict:
    fetched, results, state = [], [], {"stopped": None}

    def guard():
        if max_calls is not None and client.calls_this_run >= max_calls:
            raise RunCap()

    def loop():
        consecutive = 0
        for i, job in enumerate(jobs, 1):
            res = {"symbol": job["symbol"], "code": job["code"], "expiry": job["expiry"],
                   "status": "ok", "notes": [], "stats": None}
            calls0 = client.calls_this_run
            try:
                df, notes = fetch_chain(client, job["code"], job["expiry"], guard)
                consecutive = 0
                res["notes"] += notes
                if df is None:
                    res["status"] = "incomplete"
                else:
                    problem = validate_chain(df, job["code"], job["expiry"])
                    if problem:
                        res["status"] = "mismatch"
                        res["notes"].append(problem)
                    else:
                        res["stats"] = chain_stats(df)
                        if res["stats"].get("narrow"):
                            res["notes"].append(
                                f"strikes reach only {res['stats']['below_pct']}% below and "
                                f"{res['stats']['above_pct']}% above the spot price")
                        fetched.append((job["code"], job["expiry"], df))
            except SessionExpired:
                state["stopped"] = "session"
                return
            except DailyLimitReached:
                state["stopped"] = "daily_cap"
                return
            except RunCap:
                state["stopped"] = "run_cap"
                return
            except BreezeError as e:
                consecutive += 1
                res["status"] = "error"
                res["notes"].append(str(e)[:160])
                if consecutive >= 5:
                    res["calls"] = client.calls_this_run - calls0
                    results.append(res)
                    state["stopped"] = "errors"
                    return
            res["calls"] = client.calls_this_run - calls0
            results.append(res)
            if progress:
                progress(i, len(jobs), res)

    raw_folder = None
    try:
        loop()
    finally:                      # chains already fetched are saved even if the run is cut short
        if save_raw:              # first the raw responses go to disk; a full disk must never stop the real save
            try:
                raw_folder = rawsave.save_raw_chains(fetched, now, label)
            except Exception:
                raw_folder = None
        try:
            stored = store_chains(con, fetched, label, now)
        except Exception as e:    # a bug in the saving step becomes a message, not a lost run
            where = f" The raw chains are in {raw_folder}." if raw_folder else ""
            stored = {"run_date": None, "rows": 0, "chains": 0,
                      "error": f"saving failed ({type(e).__name__}: {str(e)[:160]}).{where}"}
    if stored["error"]:
        for r in results:
            if r["status"] == "ok":
                r["status"] = "not_stored"
    return {"results": results, "stopped": state["stopped"], "stored": stored, "raw_folder": raw_folder}
