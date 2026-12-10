"""Step 25: find and repair download markers that are AHEAD of the data. Makes no Breeze calls and needs no secrets.

THE PROBLEM THIS HANDLES. Your download scripts keep a marker per instrument (history_status.checked_through, futures_status.checked_through): 'I have checked this instrument up to this day', and they
skip anything the marker says is done. The diagnostic showed every marker saying 2026-12-09 while the stored candles end on 2026-12-08. So the scripts say 'already up to date' and never fetch the
day that is missing. The likely way it happens: the script works out 'the latest finished trading day' from the clock and writes that as the marker, although the data provider had not published that day's
candle yet when it asked. A marker may only say what the stored data supports.

THE RULE. A marker is 'ahead' when it is LATER THAN THE NEWEST DAY STORED ANYWHERE IN ITS TABLE (for the daily candles, only rows with interval = 1day count). It is deliberately not compared with each
instrument's own newest candle: a contract that did not trade for a few days has an older candle and a perfectly honest marker, and lowering it would only waste calls. Markers that are later than their own
instrument's newest candle (but not later than the table's) are listed for your information and never changed.

COMMANDS (python scripts/repair_status.py <command>)
  check                       READ ONLY (the default). Compares each marker with the newest stored candle, and also looks at two things that can silently damage results:
                              intraday (5-minute) rows stored in the daily-candle table, and whether each stored option chain looks like it was taken at the close of its day.
  apply --only history        lowers the markers of the DAILY CANDLES that are ahead of the data, to the newest candle stored for that instrument. Writes to the database: see below.
  apply --only futures        the same for the futures contracts (markers keyed by instrument and expiry; contracts that have already expired are left alone).
  Add --yes to really do it; without it, apply only shows what it would change and changes nothing.

WHAT APPLY CHANGES: only the checked_through column of the rows that are ahead (set to the newest day stored in the table), and nothing else (not updated_at, not backfill_done, no candle, no marker of
another bar interval). Before writing it copies the database file to
data/backups/ (and checks the copy is the same size), makes the change in ONE transaction, reads every changed row back, and undoes the whole change if any row does not read back as intended.
To undo it later, close everything and copy that backup file over data/bzw.duckdb. Close the workspace and every other script first: the database allows one program at a time.

WHAT IT DOES NOT DO. It does not fetch anything: after a repair, run  python scripts/download_history.py  (or the futures collection) and the scripts will see what is missing. It does not fix WHY the
markers run ahead (that is in the download scripts); until that is fixed the markers can run ahead again, and this tool is the safe way to correct them. It never changes a candle.

  python scripts/repair_status.py
  python scripts/repair_status.py apply --only history          (shows the plan)
  python scripts/repair_status.py apply --only history --yes    (does it)
Exit code: 0 nothing wrong (or the change was made), 2 something found (check) or planned (apply without --yes), 1 it could not run or the change was undone.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLOSE_MATCH = 0.0005                 # a chain whose spot is within 0.05% of a close is 'the same price'
STALE_SHARE = 0.8                    # 80% of instruments at the previous close = the chain was taken before the day's close
SAMPLE = 8
RECENT_DAYS = 6

PAIRS = {
    "history": dict(label="daily candles", data="candles_cash", data_date="ts", data_filter=("interval", "1day"), keys=["stock_code"], status="history_status", status_date="checked_through",
                    status_filter=("bar_interval", "1day"), status_keys=["stock_code"]),
    "futures": dict(label="futures contracts", data="futures_daily", data_date="trade_date", data_filter=None, keys=["stock_code", "expiry_date"], status="futures_status",
                    status_date="checked_through", status_filter=None, status_keys=["stock_code", "expiry_date"]),
}


class RepairError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


# ================================================================ small helpers (self-contained)
def qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def vc(col: str) -> str:
    """The column as text. A date or timestamp column gives its first 10 characters (YYYY-MM-DD) when it is used as a day."""
    return f"CAST({qi(col)} AS VARCHAR)"


def day_of(col: str) -> str:
    return f"SUBSTR({vc(col)}, 1, 10)"


def q(con, sql: str, params=()):
    return con.execute(sql, list(params)).fetchall()


def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def list_tables(con) -> list:
    try:
        return [str(r[0]) for r in q(con, "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'")]
    except Exception:                                                # noqa: BLE001
        return [str(r[0]) for r in q(con, "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")]


def list_columns(con, table: str) -> list:
    """[(name, type)] in table order, [] for an unknown table."""
    try:
        rows = q(con, "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = 'main' AND table_name = ? ORDER BY ordinal_position", [table])
        if rows:
            return [(str(a), str(b)) for a, b in rows]
    except Exception:                                                # noqa: BLE001
        pass
    try:
        return [(str(r[1]), str(r[2])) for r in q(con, f"PRAGMA table_info({qi(table)})")]
    except Exception:                                                # noqa: BLE001
        return []


def key_text(parts) -> tuple:
    """A key as comparable text: dates and timestamps are cut to YYYY-MM-DD so that DATE, TIMESTAMP and text columns all give the same key."""
    out = []
    for p in parts:
        s = "" if p is None else str(p)
        out.append(s[:10] if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-" else s)
    return tuple(out)


def label_of(key: tuple) -> str:
    return " / ".join(key)


def prev_weekday(d: date) -> date:
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


# ================================================================ what is where
def check_layout(con, pair: dict) -> list:
    """The reasons a pair can not be examined (an empty list when every table and column it needs exists)."""
    problems = []
    tables = set(list_tables(con))
    for role, table, cols in (("data", pair["data"], pair["keys"] + [pair["data_date"]] + ([pair["data_filter"][0]] if pair["data_filter"] else [])),
                              ("status", pair["status"], pair["status_keys"] + [pair["status_date"]] + ([pair["status_filter"][0]] if pair["status_filter"] else []))):
        if table not in tables:
            problems.append(f"the {role} table '{table}' does not exist")
            continue
        have = {c.lower() for c, _ in list_columns(con, table)}
        missing = [c for c in cols if c.lower() not in have]
        if missing:
            problems.append(f"the {role} table '{table}' has no column {', '.join(missing)} (it has: {', '.join(c for c, _ in list_columns(con, table))})")
    return problems


def real_last(con, pair: dict) -> dict:
    """{key: the newest day stored for that key}. Rows of other bar intervals are ignored when the pair says so."""
    sel = ", ".join(vc(k) for k in pair["keys"])
    where, params = "", []
    if pair["data_filter"]:
        where = f" WHERE {vc(pair['data_filter'][0])} = ?"
        params = [pair["data_filter"][1]]
    rows = q(con, f"SELECT {sel}, MAX({day_of(pair['data_date'])}) FROM {qi(pair['data'])}{where} GROUP BY {', '.join(str(i + 1) for i in range(len(pair['keys'])))}", params)
    return {key_text(r[:-1]): parse_day(r[-1]) for r in rows if parse_day(r[-1])}


def marker_days(con, pair: dict) -> dict:
    """{key: the day the marker says}."""
    sel = ", ".join(vc(k) for k in pair["status_keys"])
    where, params = "", []
    if pair["status_filter"]:
        where = f" WHERE {vc(pair['status_filter'][0])} = ?"
        params = [pair["status_filter"][1]]
    rows = q(con, f"SELECT {sel}, {day_of(pair['status_date'])} FROM {qi(pair['status'])}{where}", params)
    return {key_text(r[:-1]): parse_day(r[-1]) for r in rows}


def compare_markers(real: dict, marks: dict, has_expiry: bool) -> dict:
    """Sorts every marker. cap = the newest day stored anywhere in the table. ahead: marker later than cap (the fault) - a list of (key, marker, cap, days_ahead). at_cap / behind: marker equal to / earlier than cap
    (nothing to repair). expired: a futures contract whose expiry is on or before cap (nothing later can exist for it, and the scripts skip it). own_gap: markers later than their own instrument's newest candle but not
    later than cap (information only: the instrument may simply not have traded). unreadable: a marker that is not a date. no_marker: candles with no marker at all."""
    cap = max(real.values()) if real else None
    out = {"cap": cap, "ahead": [], "at_cap": [], "behind": [], "expired": [], "own_gap": [], "unreadable": [], "no_marker": []}
    for key, m in marks.items():
        if m is None:
            out["unreadable"].append(key)
            continue
        if cap is None:
            continue
        if has_expiry:
            exp = parse_day(key[-1])
            if exp is not None and exp <= cap:
                out["expired"].append(key)
                continue
        if m > cap:
            out["ahead"].append((key, m, cap, (m - cap).days))
            continue
        out["at_cap" if m == cap else "behind"].append(key)
        own = real.get(key)
        if own is not None and m > own:
            out["own_gap"].append((key, m, own, (m - own).days))
    out["no_marker"] = sorted(k for k in real if k not in marks)
    out["ahead"].sort(key=lambda t: (-t[3], t[0]))
    out["own_gap"].sort(key=lambda t: (-t[3], t[0]))
    return out


# ================================================================ the other two checks
def interval_facts(con, table="candles_cash", interval_col="interval", date_col="ts", recent=RECENT_DAYS) -> dict | None:
    """Which bar intervals are stored in the daily-candle table: rows per interval overall, and rows per interval on the newest days. None when the table has no interval column."""
    have = {c.lower() for c, _ in list_columns(con, table)}
    if interval_col.lower() not in have or date_col.lower() not in have:
        return None
    overall = q(con, f"SELECT {vc(interval_col)}, COUNT(*), MIN({day_of(date_col)}), MAX({day_of(date_col)}) FROM {qi(table)} GROUP BY 1 ORDER BY 2 DESC")
    per_day = q(con, f"SELECT {day_of(date_col)}, {vc(interval_col)}, COUNT(*) FROM {qi(table)} GROUP BY 1, 2")
    days = sorted({parse_day(r[0]) for r in per_day if parse_day(r[0])}, reverse=True)[:recent]
    by_day = {}
    for dstr, iv, n in per_day:
        dd = parse_day(dstr)
        if dd in days:
            by_day.setdefault(dd, {})[str(iv)] = int(n)
    return {"overall": [(str(a), int(b), parse_day(c), parse_day(d)) for a, b, c, d in overall], "by_day": {d: by_day[d] for d in days},
            "other_intervals": [str(a) for a, *_ in overall if str(a) != "1day"]}


def chain_freshness(con, table="option_chain_snapshots", candles="candles_cash", recent=3) -> dict | None:
    """For each of the newest stored option-chain days: how many instruments have a chain, and whether the chain's spot price equals the PREVIOUS day's close (a chain taken before the close
    would) or the SAME day's close (an after-close chain would). None when the tables or columns are missing."""
    cc = {c.lower() for c, _ in list_columns(con, table)}
    dc = {c.lower() for c, _ in list_columns(con, candles)}
    if not ({"snapshot_date", "snapshot_label", "stock_code", "spot_price"} <= cc and {"stock_code", "ts", "close"} <= dc):
        return None
    has_iv = "interval" in dc
    iv_where = " AND CAST(\"interval\" AS VARCHAR) = '1day'" if has_iv else ""
    groups = q(con, f"SELECT {day_of('snapshot_date')}, {vc('snapshot_label')}, COUNT(*), COUNT(DISTINCT {vc('stock_code')}) FROM {qi(table)} GROUP BY 1, 2 ORDER BY 1 DESC, 2")
    out = {"groups": [(parse_day(a), str(b), int(c), int(d)) for a, b, c, d in groups if parse_day(a)], "days": []}
    done = 0
    for a, b, c, d in groups:
        day = parse_day(a)
        if day is None or str(b) != "eod":
            continue
        if done >= recent:
            break
        done += 1
        spots = {str(r[0]): r[1] for r in q(con, f"SELECT {vc('stock_code')}, MAX(\"spot_price\") FROM {qi(table)} WHERE {day_of('snapshot_date')} = ? AND {vc('snapshot_label')} = 'eod' GROUP BY 1", [str(day)])}
        prev_day = parse_day((q(con, f"SELECT MAX({day_of('ts')}) FROM {qi(candles)} WHERE {day_of('ts')} < ?{iv_where}", [str(day)])[0] or [None])[0])
        closes = lambda dd: {str(r[0]): r[1] for r in q(con, f"SELECT {vc('stock_code')}, \"close\" FROM {qi(candles)} WHERE {day_of('ts')} = ?{iv_where}", [str(dd)])} if dd else {}
        prev_close, same_close = closes(prev_day), closes(day)
        def share(ref):
            both = [(s, ref[k]) for k, s in spots.items() if k in ref and s is not None and ref[k]]
            if not both:
                return None, 0
            return sum(1 for s, c_ in both if abs(float(s) / float(c_) - 1) <= CLOSE_MATCH) / len(both), len(both)
        sp, np_ = share(prev_close)
        ss, ns_ = share(same_close)
        out["days"].append({"day": day, "instruments": len(spots), "prev_day": prev_day, "prev_share": sp, "prev_n": np_, "same_share": ss, "same_n": ns_})
    return out


# ================================================================ reports
def build_check(con, expected: date | None = None) -> dict:
    rep = {"pairs": {}, "intervals": None, "chains": None, "problems": []}
    for name, pair in PAIRS.items():
        probs = check_layout(con, pair)
        if probs:
            rep["pairs"][name] = {"layout": probs}
            continue
        real, marks = real_last(con, pair), marker_days(con, pair)
        rep["pairs"][name] = {"layout": [], "cmp": compare_markers(real, marks, "expiry_date" in pair["keys"]), "n_marks": len(marks), "n_real": len(real),
                              "newest_candle": max(real.values()) if real else None, "newest_marker": max((m for m in marks.values() if m), default=None)}
    rep["intervals"] = interval_facts(con)
    rep["chains"] = chain_freshness(con)
    return rep


def verdict_lines(rep: dict) -> list:
    """[(level, text)] in plain words. level: ok / warn / fail."""
    out = []
    for name, pair in PAIRS.items():
        r = rep["pairs"].get(name, {})
        if r.get("layout"):
            out.append(("warn", f"{pair['label']}: not examined - " + "; ".join(r["layout"]) + "."))
            continue
        c = r["cmp"]
        n = len(c["ahead"])
        if c["cap"] is None:
            out.append(("warn", f"{pair['label']}: no candle is stored, so the markers can not be compared with anything."))
        elif n:
            days = sorted({t[3] for t in c["ahead"]})
            out.append(("fail", f"{pair['label']}: {n} of {r['n_marks']} markers are AHEAD of the stored data (by {', '.join(str(x) for x in days)} day(s)): the marker says {r['newest_marker']} but the newest candle stored is {c['cap']}. "
                                f"The download scripts will say 'up to date' and skip the missing day. Repair: python scripts/repair_status.py apply --only {name}"))
        else:
            out.append(("ok", f"{pair['label']}: no marker is ahead of the stored data ({len(c['at_cap'])} at the newest day, {len(c['behind'])} behind it, {len(c['expired'])} expired contracts ignored)."))
        if c["own_gap"] and c["cap"] is not None:
            out.append(("info", f"{pair['label']}: {len(c['own_gap'])} marker(s) are later than their own newest candle but not later than the table's newest day (for example "
                                f"{label_of(c['own_gap'][0][0])}: marker {c['own_gap'][0][1]}, newest candle {c['own_gap'][0][2]}). That is normal for something that did not trade; they are not changed."))
    iv = rep["intervals"]
    if iv is None:
        out.append(("info", "intraday rows: not checked (the candle table has no 'interval' column)."))
    elif iv["other_intervals"]:
        rows = {k: v for k, v in [(a, b) for a, b, _, _ in iv["overall"]]}
        out.append(("warn", "the daily-candle table also holds rows of another bar interval: " + ", ".join(f"{k}: {rows[k]:,} rows" for k in iv["other_intervals"]) + ". Anything that reads that table without "
                                                                                                                                                                  "'interval = 1day' would treat them as daily candles. Check that the snapshot builder filters on it (the report above shows the days they are on)."))
    else:
        out.append(("ok", "the daily-candle table holds only 1day rows."))
    ch = rep["chains"]
    if ch is None:
        out.append(("info", "option chains: not checked (the tables or columns were not found)."))
    else:
        for d in ch["days"]:
            if d["prev_share"] is not None and d["prev_share"] >= STALE_SHARE and (d["same_share"] is None or d["same_share"] < STALE_SHARE):
                out.append(("fail", f"option chain of {d['day']}: for {d['prev_share'] * 100:.0f}% of {d['prev_n']} instruments its spot price EQUALS the close of {d['prev_day']} - the chain stored under {d['day']} looks like it was taken BEFORE that day's "
                                    "close (a pre-market run). Day-over-day open-interest changes that use it would be wrong. Do not rely on that day's chain until this is understood."))
            elif d["same_share"] is not None and d["same_share"] >= STALE_SHARE:
                out.append(("ok", f"option chain of {d['day']}: its spot equals the close of {d['day']} for {d['same_share'] * 100:.0f}% of {d['same_n']} instruments - an after-close chain, as it should be."))
            elif d["prev_share"] is not None:
                out.append(("ok", f"option chain of {d['day']}: its spot differs from the previous close ({d['prev_share'] * 100:.0f}% match of {d['prev_n']}) - not a pre-market chain" + ("; that day's own close is not stored yet, so it can not be compared further." if d["same_share"] is None else ".")))
            else:
                out.append(("info", f"option chain of {d['day']}: no candles to compare with."))
    return out


def render_check(rep: dict, out=print):
    out("=" * 100 + "\n1. MARKERS AGAINST THE STORED DATA\n" + "=" * 100)
    for name, pair in PAIRS.items():
        r = rep["pairs"].get(name, {})
        out(f"\n{pair['label']}: markers in {pair['status']}.{pair['status_date']}, candles in {pair['data']}.{pair['data_date']}" + (f" (only {pair['data_filter'][0]} = {pair['data_filter'][1]})" if pair["data_filter"] else ""))
        if r.get("layout"):
            out("  cannot be examined: " + "; ".join(r["layout"]))
            continue
        c = r["cmp"]
        out(f"  markers: {r['n_marks']} | newest marker {r['newest_marker']} | newest candle stored in the table {c['cap']}")
        out(f"  AHEAD of the data: {len(c['ahead'])} | at the newest day: {len(c['at_cap'])} | behind it: {len(c['behind'])} | expired contracts (ignored): {len(c['expired'])} | "
            f"later than their own newest candle (information): {len(c['own_gap'])} | candles with no marker: {len(c['no_marker'])}")
        for key, m, rl, dd in c["ahead"][:SAMPLE]:
            out(f"    {label_of(key):40s} marker {m}  newest day stored {rl}  ({dd} day(s) ahead)")
        if len(c["ahead"]) > SAMPLE:
            out(f"    ... and {len(c['ahead']) - SAMPLE} more")
    iv = rep["intervals"]
    out("\n" + "=" * 100 + "\n2. WHICH BAR INTERVALS ARE IN THE DAILY-CANDLE TABLE\n" + "=" * 100)
    if iv is None:
        out("  not checked: the table has no 'interval' column.")
    else:
        for a, b, c_, d_ in iv["overall"]:
            out(f"  interval {a:10s} {b:>9,} rows   {c_} to {d_}")
        out("  newest days (rows per interval):")
        for dd, m in iv["by_day"].items():
            out(f"    {dd}: " + ", ".join(f"{k} x {v:,}" for k, v in sorted(m.items())))
    ch = rep["chains"]
    out("\n" + "=" * 100 + "\n3. OPTION CHAINS: WERE THEY TAKEN AT THE CLOSE?\n" + "=" * 100)
    if ch is None:
        out("  not checked: option_chain_snapshots or the candle table lacks the columns needed.")
    else:
        for d, label, n, k in ch["groups"][:8]:
            out(f"  stored chain day {d} label {label}: {n:,} rows, {k} instruments")
        for d in ch["days"]:
            out(f"  {d['day']}: spot equals the PREVIOUS close ({d['prev_day']}) for " + ("n/a" if d["prev_share"] is None else f"{d['prev_share'] * 100:.0f}% of {d['prev_n']}")
                + " | equals the SAME day's close for " + ("n/a (that day's candle is not stored)" if d["same_share"] is None else f"{d['same_share'] * 100:.0f}% of {d['same_n']}"))
    out("\n" + "=" * 100 + "\n4. WHAT THIS MEANS\n" + "=" * 100)
    for lvl, text in verdict_lines(rep):
        out(f"  {({'ok': 'OK  ', 'info': 'info', 'warn': 'WARN', 'fail': 'FAIL'})[lvl]}  {text}")
    out("")


# ================================================================ the repair
def plan_repair(con, name: str) -> dict:
    pair = PAIRS[name]
    probs = check_layout(con, pair)
    if probs:
        raise RepairError(f"the {pair['label']} can not be repaired: " + "; ".join(probs) + ".")
    c = compare_markers(real_last(con, pair), marker_days(con, pair), "expiry_date" in pair["keys"])
    return {"pair": pair, "ahead": c["ahead"], "cap": c["cap"], "untouched": {k: len(v) for k, v in c.items() if k not in ("ahead", "cap")}}


def backup_database(db: Path, backups: Path, now: datetime) -> Path:
    """A copy of the database file (and its write-ahead log if there is one), checked to be the same size. Raises RepairError when it can not be made."""
    db = Path(db)
    size = db.stat().st_size
    backups.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(backups).free
    if free < size * 2 + (50 << 20):
        raise RepairError(f"there is not enough free disk space for a backup copy of the database ({size / 1e6:,.0f} MB needed, {free / 1e6:,.0f} MB free). Nothing was changed.")
    dest = backups / f"{db.stem}_before_repair_{now:%Y%m%d_%H%M%S}{db.suffix}"
    shutil.copy2(db, dest)
    wal = db.with_name(db.name + ".wal")
    if wal.exists():
        shutil.copy2(wal, dest.with_name(dest.name + ".wal"))
    if dest.stat().st_size != size:
        dest.unlink(missing_ok=True)
        raise RepairError("the backup copy is not the same size as the database, so it was thrown away. Nothing was changed.")
    return dest


def open_rw(db: Path):
    try:
        import duckdb
    except ImportError:
        raise RepairError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    try:
        return duckdb.connect(str(db))
    except Exception as e:                                           # noqa: BLE001
        busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used"))
        raise RepairError("another program has the database open (the workspace, or another script). Close it and run this again. Nothing was changed." if busy
                          else f"the database could not be opened for writing ({type(e).__name__}: {str(e)[:100]}). Nothing was changed.")


def apply_repair(con, name: str, log=print) -> dict:
    """Lower the ahead markers inside ONE transaction, read them back, and undo everything if any row is not as intended. Returns {'changed': n}. Raises RepairError (after undoing) on a mismatch."""
    plan = plan_repair(con, name)
    pair, ahead = plan["pair"], plan["ahead"]
    if not ahead:
        return {"changed": 0}
    where = " AND ".join(f"{day_of(k) if k.lower().endswith('date') else vc(k)} = ?" for k in pair["status_keys"])
    if pair["status_filter"]:
        where += f" AND {vc(pair['status_filter'][0])} = ?"
    sql = f"UPDATE {qi(pair['status'])} SET {qi(pair['status_date'])} = ? WHERE {where}"
    coltype = dict(list_columns(con, pair["status"])).get(pair["status_date"], "")
    as_date = any(w in coltype.upper() for w in ("DATE", "TIMESTAMP"))              # a DATE or TIMESTAMP column is given a date; a text column is given text
    rows = [[(rl if as_date else str(rl))] + list(key) + ([pair["status_filter"][1]] if pair["status_filter"] else []) for key, m, rl, dd in ahead]
    con.execute("BEGIN TRANSACTION")
    try:
        con.executemany(sql, rows)
        after = marker_days(con, pair)
        wrong = [(k, after.get(k), rl) for k, m, rl, dd in ahead if after.get(k) != rl]
        if wrong:
            raise RepairError(f"{len(wrong)} of {len(ahead)} markers did not read back as intended (for example {label_of(wrong[0][0])}: {wrong[0][1]} instead of {wrong[0][2]}).")
        rest = compare_markers(real_last(con, pair), after, "expiry_date" in pair["keys"])
        if rest["ahead"]:
            raise RepairError(f"{len(rest['ahead'])} markers are still ahead of the data after the change.")
        con.execute("COMMIT")
    except Exception as e:                                           # noqa: BLE001
        try:
            con.execute("ROLLBACK")
        except Exception:                                            # noqa: BLE001
            pass
        if isinstance(e, RepairError):
            raise RepairError(str(e) + " The whole change was undone: nothing was modified.")
        raise RepairError(f"the update failed ({type(e).__name__}: {str(e)[:100]}). The whole change was undone: nothing was modified.")
    return {"changed": len(ahead)}


def open_ro(db: Path):
    try:
        import duckdb
    except ImportError:
        raise RepairError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    if not Path(db).exists():
        raise RepairError(f"there is no database at {db}.")
    try:
        return duckdb.connect(str(db), read_only=True)
    except Exception as e:                                           # noqa: BLE001
        busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used"))
        raise RepairError("another program has the database open (the workspace, or another script). Close it and run this again." if busy else f"the database could not be opened read-only ({type(e).__name__}: {str(e)[:100]}).")


def main(argv=None, out=print, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description="Find and repair download markers that are ahead of the data. See the top of this file.")
    ap.add_argument("command", nargs="?", default="check", choices=["check", "apply"])
    ap.add_argument("--only", choices=sorted(PAIRS), default=None, help="apply: which markers to repair (history = daily candles, futures = futures contracts)")
    ap.add_argument("--yes", action="store_true", help="apply: really make the change (without it only the plan is shown)")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    ap.add_argument("--db", default=None, help="the database file (default: the project's setting, or <data>/bzw.duckdb)")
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
    now = now or datetime.now()
    try:
        if args.command == "apply" and not args.only:
            raise RepairError("say which markers to repair: --only history (daily candles) or --only futures (futures contracts).")
        con = open_ro(db)
        try:
            if args.command == "check":
                rep = build_check(con)
                out(f"Database: {db}\nChecked at {now:%a %d %b %Y %H:%M}. Nothing was changed.\n")
                render_check(rep, out)
                return 2 if any(l in ("fail", "warn") for l, _ in verdict_lines(rep)) else 0
            plan = plan_repair(con, args.only)
        finally:
            con.close()
        pair, ahead = plan["pair"], plan["ahead"]
        out(f"Database: {db}\nPlan for the {pair['label']} (markers in {pair['status']}.{pair['status_date']}):")
        if not ahead:
            out("  No marker is ahead of the stored data: nothing to repair.")
            return 0
        for key, m, rl, dd in ahead[:SAMPLE]:
            out(f"  {label_of(key):40s} marker {m}  ->  {rl}   ({dd} day(s) ahead)")
        if len(ahead) > SAMPLE:
            out(f"  ... and {len(ahead) - SAMPLE} more")
        rest = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in plan["untouched"].items() if v)
        out(f"  {len(ahead)} marker(s) would be lowered to the newest day stored in the table ({plan['cap']}); left as they are: " + (rest or "none"))
        if not args.yes:
            out("\nNothing was changed. Add --yes to do it (a copy of the database is made first).")
            return 2
        backups = data / "backups"
        copy = backup_database(db, backups, now)
        out(f"\nBackup of the database: {copy} ({copy.stat().st_size / 1e6:,.1f} MB).")
        con = open_rw(db)
        try:
            res = apply_repair(con, args.only, out)
        finally:
            con.close()
        out(f"Done: {res['changed']} marker(s) lowered and read back correctly; nothing else was changed.")
        nxt = {"history": "python scripts/download_history.py", "futures": "the futures collection (see collect_fno.py --help: do NOT run the chains part during market hours)"}[args.only]
        out(f"Next: {nxt}. To undo this repair: close everything, then copy {copy.name} over {db.name}.")
        return 0
    except RepairError as e:
        out(f"STOP: {e}")
        return 1
    except Exception as e:                                           # noqa: BLE001 - a file the engine opened but can not read
        out(f"STOP: the database was opened but could not be read ({type(e).__name__}: {str(e)[:100]}). It was not changed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
