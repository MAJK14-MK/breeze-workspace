"""Reads the F&O data your database already holds (end-of-day option chains, futures, daily candles) into clean tables for core/fno_metrics.py, WITHOUT assuming column names.

WHY. The Step 31 pages were built before anyone had looked inside option_chain_snapshots and futures_daily, so this layer asks the database what the columns are called (PRAGMA table_info), matches them against
the usual names, and says plainly what it found and what is missing. Nothing is guessed silently: a column that can not be matched is listed, the facts that depend on it are left empty, and the page that shows
them says so. Read-only: the database is opened read-only and closed again, and nothing is written.

CLEAN TABLES RETURNED
  chains   date, symbol, expiry, strike, side ('CE'/'PE'), oi, ltp, spot       (end-of-day chains only: snapshot_label 'eod', when the table has that column)
  futures  date, symbol, expiry, close, oi, volume
  candles  symbol, date, open, high, low, close, volume                        (1day candles only; rows of other bar intervals never count)
Dates are timestamps at midnight. Text numbers ('1,234') are read as numbers; what can not be read becomes empty.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

CHAIN_TABLE, FUTURES_TABLE, CANDLE_TABLE, INSTRUMENT_TABLE = "option_chain_snapshots", "futures_daily", "candles_cash", "instruments"
CANDIDATES = {
    "chain": {"date": ["snapshot_date", "trade_date", "date"], "label": ["snapshot_label", "label"], "symbol": ["stock_code", "symbol"], "expiry": ["expiry_date", "expiry"], "strike": ["strike_price", "strike"],
              "right": ["right", "opt_type", "option_type", "option_right", "call_put", "cp", "type"], "oi": ["open_interest", "oi"], "ltp": ["ltp", "last_traded_price", "last_price", "close"],
              "spot": ["spot_price", "underlying_price", "spot"]},
    "futures": {"symbol": ["stock_code", "symbol"], "expiry": ["expiry_date", "expiry"], "date": ["trade_date", "date", "ts"], "close": ["close", "ltp"], "oi": ["open_interest", "oi"], "volume": ["volume", "total_quantity_traded"]},
}
REQUIRED = {"chain": ["date", "symbol", "expiry", "strike", "right", "oi"], "futures": ["symbol", "expiry", "date", "close"]}
NEEDED_FOR = {"chain": {"ltp": "the at-the-money implied volatility", "spot": "the spot price, the wall window and the basis", "label": "keeping only end-of-day chains"},
              "futures": {"oi": "the open-interest buildup", "volume": "nothing yet"}}
CHAIN_COLUMNS = ["date", "symbol", "expiry", "strike", "side", "oi", "ltp", "spot"]
FUTURES_COLUMNS = ["date", "symbol", "expiry", "close", "oi", "volume"]
CANDLE_COLUMNS = ["symbol", "date", "open", "high", "low", "close", "volume"]
LOCK_WORDS = ("lock", "busy", "conflicting", "being used")


class DataError(Exception):
    """The database could not be read. The message says why and what to do."""


def qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def open_ro(db, retries: int = 3, wait: float = 2.0, sleep=time.sleep):
    """The database, read-only. A lock held by another program is retried, then reported plainly."""
    try:
        import duckdb
    except ImportError:
        raise DataError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    if db is None or not Path(db).exists():
        raise DataError(f"there is no database at {db}.")
    last = None
    for i in range(max(1, retries)):
        try:
            return duckdb.connect(str(db), read_only=True)
        except Exception as e:                                       # noqa: BLE001
            last = e
            if any(w in str(e).lower() for w in LOCK_WORDS) and i + 1 < retries:
                sleep(wait)
                continue
            break
    busy = any(w in str(last).lower() for w in LOCK_WORDS)
    raise DataError("another program has the database open (the workspace, or a script). Close it and try again." if busy else f"the database could not be opened read-only ({type(last).__name__}: {str(last)[:100]}).")


def table_columns(con, table: str) -> list:
    """The column names of a table ([] when the table does not exist)."""
    try:
        return [str(r[1]) for r in con.execute(f"PRAGMA table_info('{table}')").fetchall()]
    except Exception as e:                                           # noqa: BLE001
        if "does not exist" in str(e).lower() or "no such table" in str(e).lower():
            return []                                                # DuckDB says so for a missing table; anything else is a real problem and must be reported, not read as 'no table'
        raise


def map_columns(columns: list, kind: str) -> dict:
    """{'columns': {logical: actual}, 'missing_required': [...], 'missing_optional': [...]}: which real column holds each fact (names compared without regard to case)."""
    lower = {c.lower(): c for c in columns}
    found = {}
    for logical, names in CANDIDATES[kind].items():
        hit = next((lower[n] for n in names if n in lower), None)
        if hit:
            found[logical] = hit
    return {"columns": found, "missing_required": [k for k in REQUIRED[kind] if k not in found], "missing_optional": [k for k in CANDIDATES[kind] if k not in found and k not in REQUIRED[kind]]}


def _num(s: pd.Series) -> pd.Series:
    out = pd.to_numeric(s, errors="coerce")
    bad = out.isna() & s.notna() & (s.astype(str).str.strip() != "")
    if bad.any():
        out = pd.to_numeric(s.astype(str).str.replace(",", "", regex=False).str.strip(), errors="coerce")
    return out


def _day(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s.astype(str).str[:10], errors="coerce")


def _side(s: pd.Series) -> pd.Series:
    first = s.astype(str).str.strip().str.upper().str[:1]
    return first.map({"C": "CE", "P": "PE"})


def _select(con, table: str, cols: dict, order: list, where: str = "", params=()) -> pd.DataFrame:
    parts, names = [], []
    for logical in order:
        if logical in cols:
            actual = qi(cols[logical])
            parts.append(f"CAST({actual} AS VARCHAR) AS {qi(logical)}" if logical in ("date", "expiry", "symbol", "right", "label") else f"{actual} AS {qi(logical)}")
            names.append(logical)
    rows = con.execute(f"SELECT {', '.join(parts)} FROM {table}" + (f" WHERE {where}" if where else ""), list(params)).fetchall()
    return pd.DataFrame(rows, columns=names)


def load_chains(con, since: str | None = None) -> tuple:
    """(clean chains, report) for the end-of-day option chains on or after `since` (YYYY-MM-DD). Returns an empty table and a report that says what is wrong when the table or a required column is missing."""
    cols = table_columns(con, CHAIN_TABLE)
    base = map_columns(cols, "chain") if cols else {"columns": {}, "missing_required": list(REQUIRED["chain"]), "missing_optional": []}
    rep = {"table": CHAIN_TABLE, "found": bool(cols), "columns": cols, "mapped": base["columns"], "missing_required": base["missing_required"], "missing_optional": base["missing_optional"], "rows": 0}
    empty = pd.DataFrame(columns=CHAIN_COLUMNS)
    if not cols or rep["missing_required"]:
        return empty, rep
    m = rep["mapped"]
    where, params = [], []
    if "label" in m:
        where.append(f"{qi(m['label'])} = 'eod'")
    if since:
        where.append(f"SUBSTR(CAST({qi(m['date'])} AS VARCHAR), 1, 10) >= ?")
        params.append(since)
    raw = _select(con, CHAIN_TABLE, m, ["date", "symbol", "expiry", "strike", "right", "oi", "ltp", "spot"], " AND ".join(where), params)
    df = pd.DataFrame({"date": _day(raw["date"]), "symbol": raw["symbol"].astype(str).str.strip(), "expiry": _day(raw["expiry"]), "strike": _num(raw["strike"]), "side": _side(raw["right"]), "oi": _num(raw["oi"]),
                       "ltp": _num(raw["ltp"]) if "ltp" in raw else float("nan"), "spot": _num(raw["spot"]) if "spot" in raw else float("nan")})
    df = df.dropna(subset=["date", "expiry", "strike", "side"])
    rep["rows"] = len(df)
    return df[CHAIN_COLUMNS].sort_values(["symbol", "date", "expiry", "strike", "side"]).reset_index(drop=True), rep


def load_futures(con, since: str | None = None) -> tuple:
    cols = table_columns(con, FUTURES_TABLE)
    base = map_columns(cols, "futures") if cols else {"columns": {}, "missing_required": list(REQUIRED["futures"]), "missing_optional": []}
    rep = {"table": FUTURES_TABLE, "found": bool(cols), "columns": cols, "mapped": base["columns"], "missing_required": base["missing_required"], "missing_optional": base["missing_optional"], "rows": 0}
    empty = pd.DataFrame(columns=FUTURES_COLUMNS)
    if not cols or rep["missing_required"]:
        return empty, rep
    m = rep["mapped"]
    where, params = [], []
    if since:
        where.append(f"SUBSTR(CAST({qi(m['date'])} AS VARCHAR), 1, 10) >= ?")
        params.append(since)
    raw = _select(con, FUTURES_TABLE, m, ["date", "symbol", "expiry", "close", "oi", "volume"], " AND ".join(where), params)
    df = pd.DataFrame({"date": _day(raw["date"]), "symbol": raw["symbol"].astype(str).str.strip(), "expiry": _day(raw["expiry"]), "close": _num(raw["close"]),
                       "oi": _num(raw["oi"]) if "oi" in raw else float("nan"), "volume": _num(raw["volume"]) if "volume" in raw else float("nan")})
    df = df.dropna(subset=["date", "expiry", "close"])
    rep["rows"] = len(df)
    return df[FUTURES_COLUMNS].sort_values(["symbol", "date", "expiry"]).reset_index(drop=True), rep


def load_candles(con, since: str | None = None) -> tuple:
    """(daily candles, report). The candle table is the one every other script uses; its columns are fixed (stock_code, interval, ts, open, high, low, close, volume)."""
    cols = table_columns(con, CANDLE_TABLE)
    rep = {"table": CANDLE_TABLE, "found": bool(cols), "columns": cols, "rows": 0, "missing_required": [] if cols else ["table"]}
    if not cols:
        return pd.DataFrame(columns=CANDLE_COLUMNS), rep
    where = "CAST(" + qi("interval") + " AS VARCHAR) = '1day'" + (" AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) >= ?" if since else "")
    rows = con.execute(f"SELECT CAST(stock_code AS VARCHAR), CAST(ts AS VARCHAR), open, high, low, close, volume FROM {CANDLE_TABLE} WHERE {where}", [since] if since else []).fetchall()
    df = pd.DataFrame(rows, columns=CANDLE_COLUMNS)
    df["date"] = _day(df["date"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = _num(df[c])
    df = df.dropna(subset=["date", "close"]).sort_values(["symbol", "date"]).reset_index(drop=True)
    rep["rows"] = len(df)
    return df, rep


def symbol_map(con) -> dict:
    """{NSE symbol: Breeze code} from the instruments table; {} when it can not be read."""
    try:
        return {str(a): str(b) for a, b in con.execute(f"SELECT nse_symbol, breeze_code FROM {INSTRUMENT_TABLE}").fetchall() if a and b}
    except Exception:                                                # noqa: BLE001
        return {}


def load_all(db, history_days: int = 60, now: datetime | None = None, **kw) -> dict:
    """Everything the F&O pages need, read once: {'chains', 'futures', 'candles', 'symbols', 'report', 'error'}. A database that can not be opened gives empty tables and a plain 'error'; it never raises."""
    now = now or datetime.now()
    since = (now - timedelta(days=history_days)).strftime("%Y-%m-%d")
    empty = {"chains": pd.DataFrame(columns=CHAIN_COLUMNS), "futures": pd.DataFrame(columns=FUTURES_COLUMNS), "candles": pd.DataFrame(columns=CANDLE_COLUMNS), "symbols": {}, "report": {}, "error": None}
    try:
        con = open_ro(db, **kw)
    except DataError as e:
        return {**empty, "error": str(e)}
    try:
        chains, r1 = load_chains(con, since)
        futures, r2 = load_futures(con, since)
        candles, r3 = load_candles(con, since)
        return {"chains": chains, "futures": futures, "candles": candles, "symbols": symbol_map(con), "report": {"chains": r1, "futures": r2, "candles": r3}, "error": None}
    except Exception as e:                                           # noqa: BLE001 - a surprise while reading must not crash a page
        return {**empty, "error": f"the data could not be read ({type(e).__name__}: {str(e)[:120]})"}
    finally:
        try:
            con.close()
        except Exception:                                            # noqa: BLE001
            pass


def describe(report: dict) -> list:
    """Plain lines saying what was found, what was matched to what, and what is missing."""
    lines = []
    for key in ("chains", "futures", "candles"):
        r = report.get(key)
        if not r:
            continue
        if not r["found"]:
            lines.append(f"{r['table']}: the table does not exist.")
            continue
        lines.append(f"{r['table']}: {r['rows']:,} usable rows; columns: {', '.join(r['columns'])}")
        if r.get("mapped"):
            lines.append("   matched: " + ", ".join(f"{k} = {v}" for k, v in r["mapped"].items()))
        if r["missing_required"]:
            lines.append("   MISSING (needed): " + ", ".join(r["missing_required"]))
        for k in r.get("missing_optional", []):
            what = NEEDED_FOR.get({"chains": "chain", "futures": "futures"}.get(key, ""), {}).get(k)
            if what:
                lines.append(f"   not found (optional): {k}, used for {what}")
    return lines
