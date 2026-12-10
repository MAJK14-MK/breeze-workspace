"""Step 24: find out why the newest day's candles are missing from the workspace. READ-ONLY: makes no Breeze calls, needs no secrets, changes nothing (it opens the database read-only).

THE PUZZLE IT ANSWERS. download_history.py can say 'already up to date' while the snapshot still ends a day earlier. There are three possible causes, and each needs a different fix:
  A  the DATABASE has no candles for the newest trading day (so download_history.py's idea of 'up to date' is wrong, or Breeze had nothing to give)
  B  the candles are in the database but EMPTY or FLAGGED as bad (a placeholder row, a price_ok flag), so the snapshot leaves them out
  C  the candles are in the database and look fine, but the SNAPSHOT builder stops a day short
This tool looks at what is really stored and says which of them it is, in plain words, with the numbers behind it.

WHAT IT DOES (it never assumes a table name: it looks at what is in your database)
  1. lists every table and view with its row count;
  2. finds every table that has open, high, low and close columns (the equity candles, the futures candles, an intraday table if you have one) and, for each, shows the newest days: how many
     rows and instruments each day has, how many closes or volumes are blank or zero, any flag columns (names with ok / valid / flag / status ...) counted by value, and a few sample rows;
  3. shows how many instruments end on each of the newest days (a day with only some instruments is a partly downloaded day);
  4. shows the last rows of any table that looks like a download log or state (names with fetch, download, log, state, progress, run, status ...); columns with 'token', 'secret',
     'password', 'session' or 'api key' in their name are never printed;
  5. reads the snapshot's own dates (data/snapshot_scratch and data/snapshot) and compares them with the database;
  6. gives a verdict for each candle table.

  python scripts/diagnose_prices.py
  python scripts/diagnose_prices.py --expect 2026-12-09        the trading day you expect the newest candles to be for (default: worked out from today's date and time)
  python scripts/diagnose_prices.py --table prices_daily       look at one table only
  python scripts/diagnose_prices.py --days 12 --db path\\to\\bzw.duckdb

Close the workspace and any other script first: the database allows one program at a time. Exit code 0 when every candle table reaches the expected day and looks sound, 2 when something is wrong, 1 when it
could not look (database missing, locked, or no candle table found).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPEN_COLS = ("open", "high", "low", "close")
DATE_NAMES = ("ts", "date", "trade_date", "trading_date", "datetime", "timestamp", "candle_date", "candle_time", "day", "dt", "time")
INST_NAMES = ("stock_code", "breeze_code", "symbol", "instrument", "instrument_id", "code", "ticker", "token", "isin", "nse_symbol", "instrument_token")
FLAG_RE = re.compile(r"(ok|valid|flag|status|good|bad|partial|complete|final|adjust|source|stale|error|missing)", re.I)
SECRET_RE = re.compile(r"(token|secret|passw|session|api_?key|apikey)", re.I)
STATE_RE = re.compile(r"(fetch|download|progress|log|state|ingest|run|status|checkpoint|queue|job|call|collect|sync)", re.I)
INTRADAY_RE = re.compile(r"(1m|5m|15m|30m|60m|minute|intraday|tick|hourly)", re.I)
GOOD_TRUE, BAD_TRUE = "good_true", "bad_true"
FALSE_LIKE = {"false", "f", "0", "no", "n", "bad", "none", "null", "0.0"}
TRUE_LIKE = {"true", "t", "1", "yes", "y", "1.0"}
BAD_SHARE = 0.5                 # half of a day's rows empty or flagged counts as 'the day is bad'
THIN_SHARE = 0.9                # a newest day with fewer than 90% of the previous day's instruments is a partly downloaded day
PRICE_FILE = "chart_history.parquet"


# ================================================================ small helpers
def qi(name: str) -> str:
    """A quoted identifier."""
    return '"' + str(name).replace('"', '""') + '"'


def day_expr(col: str) -> str:
    """The first 10 characters of a date or timestamp column, as text: 'YYYY-MM-DD' for a DATE, a TIMESTAMP or an ISO string."""
    return f"SUBSTR(CAST({qi(col)} AS VARCHAR), 1, 10)"


def q(con, sql: str, params=()):
    return con.execute(sql, list(params)).fetchall()


def to_int(x) -> int:
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def prev_weekday(d: date) -> date:
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_day(now: datetime) -> date:
    """The latest FINISHED trading day: today from 16:30 on a weekday, otherwise the last weekday before today. NSE holidays are not known here (use --expect)."""
    d = now.date()
    if d.weekday() < 5 and (now.hour, now.minute) >= (16, 30):
        return d
    return prev_weekday(d)


def clip(v, n: int = 40) -> str:
    s = "" if v is None else str(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def show_value(col: str, v) -> str:
    return "***" if SECRET_RE.search(str(col)) else clip(v)


def flag_semantics(name: str):
    """GOOD_TRUE when a true-like value means the row is fine (price_ok, is_valid), BAD_TRUE when a true-like value means it is not (is_partial, has_error), None when it can not be said."""
    n = str(name).lower()
    if re.search(r"(partial|bad|error|missing|stale)", n):
        return BAD_TRUE
    if re.search(r"(ok|valid|good|complete|final)", n):
        return GOOD_TRUE
    return None


def is_bad_value(semantics, value) -> bool:
    v = str(value).strip().lower()
    if semantics == GOOD_TRUE:
        return v in FALSE_LIKE
    if semantics == BAD_TRUE:
        return v in TRUE_LIKE
    return False


# ================================================================ the catalogue
def list_objects(con) -> list:
    """[(name, kind)] of the tables and views in the main schema. Uses information_schema (DuckDB) and falls back to sqlite_master."""
    try:
        rows = q(con, "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema = 'main' ORDER BY table_name")
        return [(str(n), "view" if "VIEW" in str(t).upper() else "table") for n, t in rows]
    except Exception:                                                # noqa: BLE001
        rows = q(con, "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name")
        return [(str(n), str(t)) for n, t in rows]


def list_columns(con, table: str) -> list:
    """[(column name, data type)] in table order."""
    try:
        rows = q(con, "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = 'main' AND table_name = ? ORDER BY ordinal_position", [table])
        if rows:
            return [(str(n), str(t)) for n, t in rows]
    except Exception:                                                # noqa: BLE001
        pass
    rows = q(con, f"PRAGMA table_info({qi(table)})")
    return [(str(r[1]), str(r[2])) for r in rows]


def count_rows(con, table: str):
    try:
        return to_int(q(con, f"SELECT COUNT(*) FROM {qi(table)}")[0][0])
    except Exception:                                                # noqa: BLE001
        return None


def pick_date_col(cols: list):
    names = {c.lower(): c for c, _ in cols}
    for n in DATE_NAMES:
        if n in names:
            return names[n]
    for c, t in cols:
        if "DATE" in t.upper() or "TIME" in t.upper():
            return c
    return None


def pick_inst_col(cols: list):
    names = {c.lower(): c for c, _ in cols}
    for n in INST_NAMES:
        if n in names:
            return names[n]
    return None


def find_candle_tables(objects: list, columns_of) -> list:
    """The tables and views whose columns include open, high, low and close."""
    out = []
    for name, kind in objects:
        cols = columns_of(name)
        have = {c.lower() for c, _ in cols}
        if set(OPEN_COLS) <= have:
            out.append(name)
    return out


# ================================================================ facts about one candle table
def gather_candles(con, table: str, days: int = 8) -> dict:
    """Everything the verdict needs about one candle table. Every query is separate, so one that fails (a column of a type this tool did not expect) leaves the others intact: failures are listed in 'errors'."""
    cols = list_columns(con, table)
    lower = {c.lower(): c for c, _ in cols}
    f = {"name": table, "columns": [c for c, _ in cols], "errors": [], "n_rows": count_rows(con, table), "date_col": pick_date_col(cols), "inst_col": pick_inst_col(cols), "days": [], "latest_distribution": [],
         "flags": {}, "semantics": {}, "samples": {}, "max_day": None, "min_day": None, "intraday_name": bool(INTRADAY_RE.search(table))}
    if f["date_col"] is None:
        f["errors"].append("no date or timestamp column was found")
        return f
    d, inst = f["date_col"], f["inst_col"]
    close, volume = lower.get("close"), lower.get("volume")
    de = day_expr(d)
    try:
        r = q(con, f"SELECT MIN({de}), MAX({de}) FROM {qi(table)}")[0]
        f["min_day"], f["max_day"] = parse_day(r[0]), parse_day(r[1])
    except Exception as e:                                           # noqa: BLE001
        f["errors"].append(f"newest day: {type(e).__name__}: {str(e)[:80]}")
    try:
        parts = [f"{de} AS day_text", "COUNT(*) AS n_rows", f"COUNT(DISTINCT {qi(inst)}) AS n_inst" if inst else "0 AS n_inst",
                 f"SUM(CASE WHEN {qi(close)} IS NULL THEN 1 ELSE 0 END) AS null_close", f"SUM(CASE WHEN {qi(close)} = 0 THEN 1 ELSE 0 END) AS zero_close",
                 f"SUM(CASE WHEN {qi(volume)} IS NULL THEN 1 ELSE 0 END) AS null_vol" if volume else "0 AS null_vol", f"SUM(CASE WHEN {qi(volume)} = 0 THEN 1 ELSE 0 END) AS zero_vol" if volume else "0 AS zero_vol"]
        rows = q(con, f"SELECT {', '.join(parts)} FROM {qi(table)} GROUP BY 1 ORDER BY 1 DESC LIMIT {int(days)}")
        f["days"] = [{"day": parse_day(r[0]), "n_rows": to_int(r[1]), "n_inst": to_int(r[2]), "null_close": to_int(r[3]), "zero_close": to_int(r[4]), "null_vol": to_int(r[5]), "zero_vol": to_int(r[6])} for r in rows if parse_day(r[0])]
    except Exception as e:                                           # noqa: BLE001
        f["errors"].append(f"rows per day: {type(e).__name__}: {str(e)[:80]}")
    if inst:
        try:
            rows = q(con, f"SELECT latest, COUNT(*) FROM (SELECT {qi(inst)} AS i, MAX({de}) AS latest FROM {qi(table)} GROUP BY 1) AS per GROUP BY 1 ORDER BY 1 DESC LIMIT 6")
            f["latest_distribution"] = [(parse_day(a), to_int(b)) for a, b in rows if parse_day(a)]
        except Exception as e:                                       # noqa: BLE001
            f["errors"].append(f"newest day per instrument: {type(e).__name__}: {str(e)[:80]}")
    recent = [x["day"] for x in f["days"][:3]]
    for c, _ in cols:
        if FLAG_RE.search(c) and c != d and not SECRET_RE.search(c):
            f["semantics"][c] = flag_semantics(c)
            if not recent:
                continue
            try:
                ph = ", ".join("?" for _ in recent)
                rows = q(con, f"SELECT {de} AS day_text, CAST({qi(c)} AS VARCHAR) AS v, COUNT(*) AS n FROM {qi(table)} WHERE {de} IN ({ph}) GROUP BY 1, 2 ORDER BY 1 DESC, 2", [str(x) for x in recent])
                out = {}
                for a, v, n in rows:
                    out.setdefault(parse_day(a), {})[str(v)] = to_int(n)
                f["flags"][c] = out
            except Exception as e:                                   # noqa: BLE001
                f["errors"].append(f"flag column {c}: {type(e).__name__}: {str(e)[:80]}")
    sample_days = [x["day"] for x in f["days"][:2]] or ([f["max_day"]] if f["max_day"] else [])          # the sample rows do not depend on the per-day counts having worked
    for sd in sample_days:
        try:
            cur = con.execute(f"SELECT * FROM {qi(table)} WHERE {de} = ? LIMIT 3", [str(sd)])
            names = [dsc[0] for dsc in cur.description]
            f["samples"][sd] = [{n: v for n, v in zip(names, row)} for row in cur.fetchall()]
        except Exception as e:                                       # noqa: BLE001
            f["errors"].append(f"sample rows of {sd}: {type(e).__name__}: {str(e)[:80]}")
    return f


def gather_state_tables(con, objects: list, skip: set, columns_of, limit: int = 8) -> list:
    """The last rows of tables that look like a download log or state. Secret-looking columns are never read."""
    out = []
    for name, kind in objects:
        if name in skip or not STATE_RE.search(name):
            continue
        cols = columns_of(name)
        shown = [c for c, _ in cols if not SECRET_RE.search(c)]
        hidden = [c for c, _ in cols if SECRET_RE.search(c)]
        entry = {"name": name, "n_rows": count_rows(con, name), "columns": [c for c, _ in cols], "hidden": hidden, "rows": [], "error": ""}
        if shown:
            dc = pick_date_col([(c, t) for c, t in cols if c in shown])
            try:
                order = f" ORDER BY {qi(dc)} DESC" if dc else ""
                cur = con.execute(f"SELECT {', '.join(qi(c) for c in shown)} FROM {qi(name)}{order} LIMIT {int(limit)}")
                entry["rows"] = [dict(zip([dsc[0] for dsc in cur.description], row)) for row in cur.fetchall()]
            except Exception as e:                                   # noqa: BLE001
                entry["error"] = f"{type(e).__name__}: {str(e)[:80]}"
        out.append(entry)
    return out


# ================================================================ the snapshot's own dates
def read_snapshot_days(data: Path) -> list:
    """[{'label', 'prices', 'chart_max'}] for data/snapshot_scratch and data/snapshot, from meta.json and (when pandas is available) the newest candle in chart_history.parquet."""
    out = []
    for label in ("snapshot_scratch", "snapshot"):
        folder = Path(data) / label
        mp = folder / "meta.json"
        if not mp.exists():
            continue
        try:
            meta = json.loads(mp.read_text(encoding="utf-8-sig"))
            dates = meta.get("dates") if isinstance(meta, dict) else None
            prices = parse_day((dates or {}).get("prices")) if isinstance(dates, dict) else None
        except (OSError, ValueError):
            prices = None
        chart = None
        pq = folder / PRICE_FILE
        if pq.exists():
            try:
                import pandas as pd                                  # noqa: PLC0415 - optional
                chart = parse_day(str(pd.read_parquet(pq, columns=["ts"])["ts"].max()))
            except Exception:                                        # noqa: BLE001
                chart = None
        out.append({"label": label, "prices": prices, "chart_max": chart})
    return out


# ================================================================ the verdict (pure)
def verdict(cand: dict, expected: date, snapshot_day=None) -> dict:
    """{'code', 'level', 'lines'} for one candle table. Codes: ok, ahead, missing_in_db, empty, flagged, thin, snapshot_short, no_dates, intraday. Pure: no database."""
    name = cand["name"]
    lines = []
    if cand.get("intraday_name"):
        return {"code": "intraday", "level": "info", "lines": [f"{name}: looks like an intraday table (by its name); it is not what the daily snapshot reads, so no verdict is given."]}
    mx, days = cand.get("max_day"), cand.get("days") or []
    if mx is None:
        return {"code": "no_dates", "level": "fail", "lines": [f"{name}: its days could not be read ({'; '.join(cand.get('errors') or ['no rows'])})."]}
    newest = days[0] if days else None
    prior = days[1] if len(days) > 1 else None
    dist = cand.get("latest_distribution") or []
    if mx > expected:
        return {"code": "ahead", "level": "warn", "lines": [f"{name}: the newest day stored is {mx}, which is AFTER the latest finished trading day ({expected}). That is a candle for a day that has not finished (a partial candle). "
                                                            "It must not be logged as a signal: delete it or wait for the day to finish before building the snapshot."]}
    if mx < expected:
        have = next((n for d_, n in dist if d_ == expected), 0)
        lines.append(f"{name}: CAUSE A - the DATABASE has no candles for {expected}. The newest day it holds is {mx}" + (f" ({newest['n_rows']:,} rows, {newest['n_inst']} instruments)." if newest and newest["day"] == mx else "."))
        if snapshot_day is not None and snapshot_day >= mx:
            lines.append(f"The snapshot ends at {snapshot_day}, which matches what is stored: the snapshot builder is right, the gap is in the download.")
        lines.append("So download_history.py's 'already up to date' does not come from the candles stored here: look at the download log or state table in section 3 above (if the database has one) and send me this whole output.")
        return {"code": "missing_in_db", "level": "fail", "lines": lines}
    # the newest stored day is the expected day: is it a real day?
    if newest is None or newest["day"] != mx:
        return {"code": "no_dates", "level": "fail", "lines": [f"{name}: the newest day stored is {mx}, as expected, but its rows could not be examined ({'; '.join(cand.get('errors') or ['no per-day counts'])}), so nothing can be said about their quality."]}
    n = max(newest["n_rows"], 1)
    blank = max(newest["null_close"] + newest["zero_close"], 0)
    if blank / n >= BAD_SHARE:
        return {"code": "empty", "level": "fail", "lines": [f"{name}: CAUSE B - the rows for {mx} are there but {blank:,} of {newest['n_rows']:,} have a blank or zero close: a placeholder, not a real candle. "
                                                            "The snapshot would rightly leave them out. The history download needs to fetch them again once Breeze has published the day."]}
    for col, per_day in (cand.get("flags") or {}).items():
        sem = (cand.get("semantics") or {}).get(col)
        if sem is None:
            continue
        counts = per_day.get(mx, {})
        total = sum(counts.values())
        bad = sum(c for v, c in counts.items() if is_bad_value(sem, v))
        if total and bad / total >= BAD_SHARE:
            return {"code": "flagged", "level": "fail", "lines": [f"{name}: CAUSE B - {bad:,} of {total:,} rows for {mx} are flagged bad by '{col}' ({', '.join(f'{v}: {c:,}' for v, c in sorted(counts.items()))}). "
                                                                 "The snapshot leaves flagged rows out. Whatever sets that flag treats the whole day as bad: look at the sample rows below."]}
    if prior and prior["n_inst"] and newest["n_inst"] < THIN_SHARE * prior["n_inst"]:
        return {"code": "thin", "level": "warn", "lines": [f"{name}: {mx} is only partly downloaded: {newest['n_inst']} instruments, against {prior['n_inst']} on {prior['day']}. Run download_history.py again later; "
                                                          "do not build the real snapshot until the day is complete."]}
    if snapshot_day is not None and snapshot_day < mx:
        return {"code": "snapshot_short", "level": "fail", "lines": [f"{name}: CAUSE C - the database holds sound candles for {mx} ({newest['n_rows']:,} rows, {newest['n_inst']} instruments, none blank), but the snapshot stops at {snapshot_day}. "
                                                                     "The snapshot builder is cutting off the newest day. Send me this output (especially the sample rows and any flag columns) so I can find which rule does it."]}
    return {"code": "ok", "level": "ok", "lines": [f"{name}: OK - the newest day stored is {mx}, as expected, with {newest['n_rows']:,} rows and {newest['n_inst']} instruments, none blank."
                                                    + (f" The snapshot reaches {snapshot_day}." if snapshot_day else "")]}


# ================================================================ output
def render(report: dict, out=print):
    out("=" * 100 + "\n1. WHAT IS IN THE DATABASE\n" + "=" * 100)
    for name, kind, n in report["objects"]:
        out(f"  {name:40s} {kind:6s} {('{:,} rows'.format(n)) if n is not None else 'rows: ?'}")
    for c in report["candidates"]:
        out("\n" + "=" * 100 + f"\n2. CANDLES: {c['name']}  ({'{:,}'.format(c['n_rows']) if c['n_rows'] is not None else '?'} rows)\n" + "=" * 100)
        out(f"  date column: {c['date_col']} | instrument column: {c['inst_col']} | stored from {c['min_day']} to {c['max_day']}")
        for e in c["errors"]:
            out(f"  (could not read: {e})")
        if c["days"]:
            out("  newest days (rows, instruments, blank or zero close, blank or zero volume):")
            for x in c["days"]:
                out(f"    {x['day']}  rows {x['n_rows']:>7,}  instruments {x['n_inst']:>4}  null close {x['null_close']:>6,}  zero close {x['zero_close']:>6,}  null volume {x['null_vol']:>6,}  zero volume {x['zero_vol']:>6,}")
        if c["latest_distribution"]:
            out("  how many instruments END on each of the newest days: " + ", ".join(f"{d_}: {n}" for d_, n in c["latest_distribution"]))
        for col, per_day in c["flags"].items():
            sem = {GOOD_TRUE: "a true value means fine", BAD_TRUE: "a true value means bad", None: "meaning not known"}[c["semantics"].get(col)]
            out(f"  flag column '{col}' ({sem}):")
            for d_ in sorted(per_day, key=lambda z: (z is None, z), reverse=True):
                out(f"    {d_}: " + ", ".join(f"{v} x {n:,}" for v, n in sorted(per_day[d_].items())))
        for d_, rows in c["samples"].items():
            out(f"  sample rows of {d_}:")
            for r in rows:
                out("    " + " | ".join(f"{k}={show_value(k, v)}" for k, v in r.items()))
    if report["states"]:
        out("\n" + "=" * 100 + "\n3. TABLES THAT LOOK LIKE A DOWNLOAD LOG OR STATE (last rows; secret-looking columns are not read)\n" + "=" * 100)
        for s in report["states"]:
            out(f"  {s['name']} ({'{:,}'.format(s['n_rows']) if s['n_rows'] is not None else '?'} rows) columns: {', '.join(s['columns'])}" + (f"   [not read: {', '.join(s['hidden'])}]" if s["hidden"] else ""))
            if s["error"]:
                out(f"    (could not read: {s['error']})")
            for r in s["rows"]:
                out("    " + " | ".join(f"{k}={show_value(k, v)}" for k, v in r.items()))
    out("\n" + "=" * 100 + "\n4. THE SNAPSHOT'S OWN DATES\n" + "=" * 100)
    if not report["snapshots"]:
        out("  no snapshot folder with a meta.json was found under the data folder.")
    for s in report["snapshots"]:
        out(f"  {s['label']}: prices to {s['prices']}" + (f" | newest candle in chart_history.parquet: {s['chart_max']}" if s["chart_max"] else " | (candle file not read)"))
    out("\n" + "=" * 100 + f"\n5. VERDICT (latest finished trading day expected: {report['expected']})\n" + "=" * 100)
    for v in report["verdicts"]:
        tag = {"ok": "OK  ", "info": "info", "warn": "WARN", "fail": "FAIL"}[v["level"]]
        out(f"  {tag}  " + v["lines"][0])
        for line in v["lines"][1:]:
            out(f"        {line}")
    out("")


def build_report(con, data: Path, expected: date, only: str | None = None, days: int = 8) -> dict:
    cache = {}
    def columns_of(name):
        if name not in cache:
            try:
                cache[name] = list_columns(con, name)
            except Exception:                                        # noqa: BLE001
                cache[name] = []
        return cache[name]
    objects = list_objects(con)
    names = [n for n, _ in objects]
    candidates = find_candle_tables(objects, columns_of)
    if only:
        candidates = [c for c in candidates if c == only]
    cands = [gather_candles(con, c, days) for c in candidates]
    snaps = read_snapshot_days(data)
    snap_day = next((s["prices"] for s in snaps if s["label"] == "snapshot_scratch" and s["prices"]), None) or next((s["prices"] for s in snaps if s["prices"]), None)
    verdicts = [verdict(c, expected, snap_day) for c in cands]
    return {"objects": [(n, k, count_rows(con, n)) for n, k in objects], "candidates": cands, "states": gather_state_tables(con, objects, set(candidates), columns_of), "snapshots": snaps,
            "expected": expected, "verdicts": verdicts, "names": names}


def open_db(path: Path):
    try:
        import duckdb
    except ImportError:
        raise SystemExit("STOP: the duckdb package is not installed in this environment. Run:  pip install duckdb")
    if not Path(path).exists():
        raise SystemExit(f"STOP: there is no database at {path}.")
    try:
        return duckdb.connect(str(path), read_only=True)
    except Exception as e:                                           # noqa: BLE001
        busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used"))
        raise SystemExit("STOP: " + ("another program has the database open (the workspace, or another script). Close it and run this again." if busy else f"the database could not be opened read-only ({type(e).__name__}: {str(e)[:100]})."))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Why are the newest candles missing? See the top of this file.")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    ap.add_argument("--db", default=None, help="the database file (default: the project's setting, or <data>/bzw.duckdb)")
    ap.add_argument("--expect", default=None, help="the trading day you expect the newest candles to be for, YYYY-MM-DD (default: worked out from today's date and time)")
    ap.add_argument("--table", default=None, help="look at this table only")
    ap.add_argument("--days", type=int, default=8, help="how many of the newest days to show (default 8)")
    ap.add_argument("--now", default=None, help="for testing: the date and time to use, 'YYYY-MM-DD HH:MM'")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:                                            # noqa: BLE001
            pass
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    if args.db:
        db = Path(args.db)
    else:
        db = data / "bzw.duckdb"
        if not args.data:
            try:
                sys.path.insert(0, str(root))
                from core import settings                            # noqa: PLC0415
                db = Path(settings.DB_PATH)
            except Exception:                                        # noqa: BLE001
                pass
    try:
        now = datetime.strptime(args.now, "%Y-%m-%d %H:%M") if args.now else datetime.now()
        expected = parse_day(args.expect) if args.expect else expected_day(now)
    except ValueError:
        print("STOP: --now must look like 2026-12-10 12:42")
        return 1
    if expected is None:
        print("STOP: --expect must look like 2026-12-09")
        return 1
    if args.days < 1 or args.days > 60:
        print("STOP: --days must be between 1 and 60.")
        return 1
    con = open_db(db)
    try:
        report = build_report(con, data, expected, args.table, args.days)
    except Exception as e:                                           # noqa: BLE001 - a file the engine opened but can not read (damaged, or not a database at all)
        print(f"STOP: the database was opened but could not be read ({type(e).__name__}: {str(e)[:100]}). The file may be damaged: it was not changed.")
        return 1
    finally:
        try:
            con.close()
        except Exception:                                            # noqa: BLE001
            pass
    print(f"Database: {db}\nChecked at {now:%a %d %b %Y %H:%M}. Nothing was changed.\n")
    render(report)
    if not report["candidates"]:
        print("STOP: no table with open, high, low and close columns was found" + (f" named '{args.table}'" if args.table else "") + ". The tables are listed above: send me that list.")
        return 1
    return 2 if any(v["level"] in ("fail", "warn") for v in report["verdicts"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
