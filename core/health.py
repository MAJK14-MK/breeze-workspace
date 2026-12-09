"""Data health: what is stored, how fresh it is, and what to run next. READ-ONLY.

Two steps, kept apart so each can be tested:
  collect_health(con)   asks the database a few quick questions and returns plain facts (a dictionary that can be saved as JSON)
  evaluate_health(raw)  turns the facts into checks (ok / warn / fail), plain-language messages and the commands to run

The database is opened read-only and only for the duration of the questions. If another script holds it (the collector, say),
the workspace falls back to the facts saved by the last snapshot build (health.json) and says so.

DATES AND HOLIDAYS. The expected newest session is worked out from the clock alone: the latest weekday whose daily candle should
be finished (after 16:00 on a weekday it is today, before that the previous weekday, at a weekend Friday). Market holidays are not
known, so a holiday shows up as a lag of one session and is reported as a warning, never as a failure.

WHAT THE LEVELS MEAN
  ok    nothing to do
  warn  look at it; the next normal run usually fixes it (a one-session lag, an old corporate-action file, a busy budget)
  fail  something needs doing now (several sessions missing; a missed option-chain day, which can never be recovered)
  info  context only; never changes the overall level
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np

HEALTH_FILE = "health.json"
API_CAP = 4800                  # Breeze's daily limit is 5,000; the collector stops at 4,800
BUDGET_WARN, BUDGET_FAIL = 0.70, 0.95
CANDLE_CLOSE = time(16, 0)
STRAGGLER_SESSIONS = 3          # an instrument this many sessions behind the newest candle is listed
CORP_STALE_DAYS = 21            # the NSE corporate-action file is older than this: new bonuses and splits are not adjusted
JOB_STALE_SESSIONS = 3          # a collection job that has not run for this many sessions
IV_RANK_DAYS = 20               # days of option-chain history before an IV rank exists
LEVELS = {"fail": 3, "warn": 2, "ok": 1, "info": 0}

CMD_PRICES = "python scripts/download_history.py"
CMD_COLLECT = "python scripts/collect_fno.py all --chain-scope all --max-calls 2500"
CMD_CHAINS = "python scripts/collect_fno.py chains --chain-scope all --max-calls 2500"
CMD_SYNC = "python scripts/sync_to_hf.py"
CMD_SNAPSHOT = "python scripts/build_snapshot.py"
CMD_CORP = 'python scripts/match_corporate_actions.py "data\\nse\\<the NSE file you downloaded>.csv" --no-write'


# ================================================================ dates
def expected_last_session(now: datetime) -> date:
    """The latest weekday whose daily candle should be finished at `now` (same rule as core.history.expected_complete)."""
    d = now.date()
    if d.weekday() >= 5:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d
    if now.time() >= CANDLE_CLOSE:
        return d
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def weekday_lag(newer: date, older: date) -> int:
    """How many weekdays after `older` up to and including `newer`. 0 when older is the same day or later."""
    if older >= newer:
        return 0
    return int(np.busday_count(older + timedelta(days=1), newer + timedelta(days=1)))


def _d(x):
    """A date from a date, a datetime, an ISO text or None."""
    if x is None:
        return None
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    s = str(x).strip()
    if not s or s.lower() in ("none", "nan", "nat"):
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _iso(x):
    d = _d(x)
    return None if d is None else d.isoformat()


def _stamp(x):
    """'2026-12-08 17:42' from a datetime or text, or None."""
    if x is None:
        return None
    if isinstance(x, datetime):
        return x.strftime("%Y-%m-%d %H:%M")
    s = str(x).strip()
    return s[:16].replace("T", " ") if s else None


# ================================================================ collecting facts
def _all(con, sql, params=None):
    return con.execute(sql, params or []).fetchall()


def _section(fn, *args):
    """Run one section; a failure (a missing table, say) becomes {'error': ...} and never stops the others."""
    try:
        return fn(*args)
    except Exception as e:                         # noqa: BLE001 - the page must still render
        return {"error": f"{type(e).__name__}: {str(e)[:160]}"}


def _prices(con):
    n_rows, n_instr, newest, oldest = _all(con, 'SELECT count(*), count(DISTINCT stock_code), CAST(max(ts) AS VARCHAR), CAST(min(ts) AS VARCHAR) '
                                                'FROM candles_cash WHERE "interval" = \'1day\'')[0]
    last = {c: _d(t) for c, t in _all(con, 'SELECT stock_code, CAST(max(ts) AS VARCHAR) FROM candles_cash WHERE "interval" = \'1day\' GROUP BY stock_code')}
    return {"rows": int(n_rows or 0), "instruments": int(n_instr or 0), "newest": _iso(newest), "oldest": _iso(oldest),
            "last_by_instrument": {c: _iso(d) for c, d in last.items() if d}}


def _futures(con):
    n_rows, n_contracts, n_under, newest = _all(con, "SELECT count(*), count(DISTINCT stock_code || '|' || CAST(expiry_date AS VARCHAR)), "
                                                     "count(DISTINCT stock_code), CAST(max(trade_date) AS VARCHAR) FROM futures_daily")[0]
    rows = _all(con, "SELECT stock_code, CAST(expiry_date AS VARCHAR), CAST(max(trade_date) AS VARCHAR) FROM futures_daily GROUP BY stock_code, expiry_date")
    return {"rows": int(n_rows or 0), "contracts": int(n_contracts or 0), "underlyings": int(n_under or 0), "newest": _iso(newest),
            "contract_last": [[c, _iso(e), _iso(t)] for c, e, t in rows]}


def _chains(con):
    rows = _all(con, "SELECT CAST(snapshot_date AS VARCHAR), snapshot_label, count(DISTINCT stock_code), "
                     "count(DISTINCT stock_code || '|' || CAST(expiry_date AS VARCHAR)), count(*) "
                     "FROM option_chain_snapshots GROUP BY 1, 2 ORDER BY 1, 2")
    return {"days": [{"date": _iso(d), "label": lab, "underlyings": int(u), "chains": int(ch), "rows": int(r)} for d, lab, u, ch, r in rows]}


def _runs(con):
    rows = _all(con, "SELECT job, CAST(started_at AS VARCHAR), status, rows_written, calls_used, message FROM collection_log ORDER BY started_at DESC LIMIT 40")
    return {"recent": [{"job": j, "started_at": _stamp(s), "status": st, "rows": int(r or 0), "calls": int(c or 0), "message": m or ""}
                       for j, s, st, r, c, m in rows]}


def _calls(con):
    rows = _all(con, "SELECT CAST(day AS VARCHAR), calls FROM api_calls_daily ORDER BY day DESC LIMIT 14")
    return {"days": [{"day": _iso(d), "calls": int(c or 0)} for d, c in rows]}


def _corporate(con):
    n, newest_update = _all(con, "SELECT count(*), CAST(max(updated_at) AS VARCHAR) FROM corporate_actions")[0]
    status = {s: int(c) for s, c in _all(con, "SELECT status, count(*) FROM corporate_actions GROUP BY status")}
    n_factor, newest_ex = _all(con, "SELECT count(*), CAST(max(ex_date) AS VARCHAR) FROM corporate_actions WHERE kind = 'factor'")[0]
    return {"rows": int(n or 0), "updated_at": _stamp(newest_update), "status": status, "factor_events": int(n_factor or 0), "newest_ex_date": _iso(newest_ex)}


def _instruments(con):
    n, n_idx, n_fno = _all(con, "SELECT count(*), sum(CASE WHEN is_index THEN 1 ELSE 0 END), sum(CASE WHEN has_fno THEN 1 ELSE 0 END) FROM instruments")[0]
    mapping = {s: int(c) for s, c in _all(con, "SELECT mapping_status, count(*) FROM instruments GROUP BY mapping_status")}
    return {"total": int(n or 0), "indices": int(n_idx or 0), "with_fno": int(n_fno or 0), "mapping": mapping}


def collect_health(con, now: datetime | None = None, db_path=None) -> dict:
    """Quick read-only questions about the database. The result is plain data (JSON-safe)."""
    now = now or datetime.now()
    out = {"generated_at": now.strftime("%Y-%m-%d %H:%M:%S"), "db": None}
    if db_path is not None and Path(db_path).exists():
        st = Path(db_path).stat()
        out["db"] = {"path": str(db_path), "size_mb": round(st.st_size / 1e6, 1), "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")}
    for key, fn in (("prices", _prices), ("futures", _futures), ("chains", _chains), ("runs", _runs), ("calls", _calls), ("corporate", _corporate), ("instruments", _instruments)):
        out[key] = _section(fn, con)
    return out


def save_health(folder, raw: dict) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / HEALTH_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_health(folder):
    """The saved facts, or None when the file is missing or unreadable."""
    p = Path(folder) / HEALTH_FILE
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) and "generated_at" in raw else None
    except (OSError, ValueError):
        return None


# ================================================================ judging the facts
def _ok(raw, key):
    s = raw.get(key)
    return s if isinstance(s, dict) and "error" not in s else None


def _check(key, title, status, headline, details=None, actions=None):
    return {"key": key, "title": title, "status": status, "headline": headline, "details": list(details or []), "actions": list(actions or [])}


def _lag_check(key, title, newest, expected, behind, lag_msgs, cmd, n_label):
    """Shared logic for daily prices and futures: compare the newest date with the expected session."""
    if newest is None:
        return _check(key, title, "fail", "Nothing stored yet", actions=[cmd])
    lag = weekday_lag(expected, newest)
    details = [f"Newest {n_label}: {newest}. Expected newest session: {expected}."]
    actions = []
    if lag == 0:
        status, head = "ok", f"Up to date ({newest})"
    elif lag == 1:
        status, head = "warn", f"One session behind ({newest})"
        details.append(lag_msgs)
        actions.append(cmd)
    else:
        status, head = "fail", f"{lag} sessions behind ({newest})"
        details.append("Several sessions are missing. Run the command below; it fills every missing day.")
        actions.append(cmd)
    if behind:
        details.append(f"{len(behind)} instrument(s) are {STRAGGLER_SESSIONS}+ sessions behind the newest date: " + ", ".join(behind[:12]) + (" ..." if len(behind) > 12 else ""))
        if status == "ok":
            status, head = "warn", head + f"; {len(behind)} instrument(s) behind"
            actions.append(cmd)
    return _check(key, title, status, head, details, actions)


def check_prices(raw, expected):
    p = _ok(raw, "prices")
    if p is None:
        return _check("prices", "Daily prices", "warn", "Could not read", [str((raw.get("prices") or {}).get("error", "no data"))])
    newest = _d(p.get("newest"))
    behind = []
    if newest:
        behind = sorted(c for c, t in p["last_by_instrument"].items() if _d(t) and weekday_lag(newest, _d(t)) >= STRAGGLER_SESSIONS)
    c = _lag_check("prices", "Daily prices", newest, expected, behind,
                   "A market holiday, or Breeze has not published the day's candle yet. The next run picks it up.", CMD_PRICES, "candle")
    c["details"].append(f"{p['instruments']} instruments, {p['rows']:,} daily candles, from {p.get('oldest')}.")
    return c


def check_futures(raw, expected):
    f = _ok(raw, "futures")
    if f is None:
        return _check("futures", "Futures", "warn", "Could not read", [str((raw.get("futures") or {}).get("error", "no data"))])
    newest = _d(f.get("newest"))
    behind = []
    if newest:
        behind = sorted({c for c, e, t in f["contract_last"] if _d(e) and _d(e) >= expected and _d(t) and weekday_lag(newest, _d(t)) >= STRAGGLER_SESSIONS})
    c = _lag_check("futures", "Futures", newest, expected, behind,
                   "Breeze has published the futures candle a day late before. The next collection picks it up.", CMD_COLLECT, "futures candle")
    c["details"].append(f"{f['contracts']} contracts for {f['underlyings']} underlyings, {f['rows']:,} candles.")
    return c


def check_chains(raw, expected):
    ch = _ok(raw, "chains")
    if ch is None:
        return _check("chains", "Option chains", "warn", "Could not read", [str((raw.get("chains") or {}).get("error", "no data"))])
    eod = [d for d in ch["days"] if d["label"] == "eod"]
    if not eod:
        return _check("chains", "Option chains", "fail", "No end-of-day snapshot stored", ["Chain snapshots cannot be recovered later, so start today."], [CMD_CHAINS])
    latest = max(eod, key=lambda d: d["date"])
    ld = _d(latest["date"])
    lag = weekday_lag(expected, ld)
    days = sorted({d["date"] for d in eod})
    details = [f"Newest end-of-day snapshot: {latest['date']} with {latest['chains']} chains from {latest['underlyings']} instruments ({latest['rows']:,} rows)."]
    actions, status = [], "ok"
    head = f"Up to date ({latest['date']})"
    if lag >= 1:
        status = "fail"
        head = f"Missing since {latest['date']}"
        details.append("A missed day is gone for good: Breeze only serves the current chain. Run the collection after 16:15 on the next trading day, and never skip it.")
        actions.append(CMD_COLLECT)
    n_fno = (_ok(raw, "instruments") or {}).get("with_fno") or 0
    if n_fno and latest["underlyings"] < 0.5 * n_fno:
        details.append(f"Only {latest['underlyings']} of {n_fno} F&O instruments have a chain. The default scope is the indices plus config/chain_symbols.txt; "
                       "add --chain-scope all to cover the whole universe.")
        if status == "ok":
            status, head = "warn", head + "; partial universe"
        actions.append(CMD_CHAINS)
    prev = [d["chains"] for d in eod if d["date"] != latest["date"]]
    if prev and latest["chains"] < 0.5 * float(np.median(prev)):
        details.append(f"Only {latest['chains']} chains against a usual {int(np.median(prev))}: the last collection was cut short.")
        if status != "fail":
            status, head = "warn", head + "; partial collection"
        actions.append(CMD_CHAINS)
    gaps = []
    d0, d1 = _d(days[0]), _d(days[-1])
    cur = d0
    have = set(days)
    while cur < d1:
        cur += timedelta(days=1)
        if cur.weekday() < 5 and cur.isoformat() not in have:
            gaps.append(cur.isoformat())
    if gaps:
        details.append(f"Weekdays with no snapshot between the first and the newest ({len(gaps)}): " + ", ".join(gaps[:10]) + (" ..." if len(gaps) > 10 else "") + ". Each is a market holiday or a missed day.")
    details.append(f"{len(days)} snapshot day(s) stored. An IV rank needs {IV_RANK_DAYS}; day-to-day option changes need two consecutive days.")
    return _check("chains", "Option chains", status, head, details, actions)


def check_runs(raw, expected):
    r = _ok(raw, "runs")
    if r is None:
        return _check("runs", "Collection runs", "warn", "Could not read", [str((raw.get("runs") or {}).get("error", "no data"))])
    recent = r["recent"]
    if not recent:
        return _check("runs", "Collection runs", "warn", "No run recorded yet", actions=[CMD_COLLECT])
    bad = [x for x in recent if x["status"] != "ok"]
    details, status, actions = [], "ok", []
    last = {}
    for x in recent:                                   # recent is newest first
        last.setdefault(x["job"], x)
    stale = []
    for job in ("collect_chains", "collect_futures", "download_history"):
        x = last.get(job)
        if x is None:
            stale.append(f"{job} (never)")
        elif weekday_lag(expected, _d(x["started_at"])) >= JOB_STALE_SESSIONS:
            stale.append(f"{job} (last {x['started_at']})")
    for job, x in sorted(last.items()):
        details.append(f"{job}: last run {x['started_at']}, {x['status']}, {x['rows']:,} rows, {x['calls']} calls.")
    if bad:
        status = "warn"
        details.append(f"{len(bad)} of the last {len(recent)} runs did not finish normally: " + "; ".join(f"{x['job']} {x['started_at']} {x['status']}" for x in bad[:4]))
        actions.append(CMD_COLLECT)
    if stale:
        status = "warn"
        details.append("Not run for " + str(JOB_STALE_SESSIONS) + "+ sessions: " + ", ".join(stale))
        actions.append(CMD_COLLECT)
    head = "All recent runs finished" if status == "ok" else ("Some runs did not finish" if bad else "A job has not run lately")
    return _check("runs", "Collection runs", status, head, details, actions)


def check_budget(raw, expected, now):
    c = _ok(raw, "calls")
    if c is None:
        return _check("budget", "Breeze call budget", "warn", "Could not read", [str((raw.get("calls") or {}).get("error", "no data"))])
    today = now.date().isoformat()
    by_day = {d["day"]: d["calls"] for d in c["days"]}
    used = by_day.get(today, 0)
    peak = max(by_day.values()) if by_day else 0
    share = used / API_CAP
    details = [f"Today: {used:,} of {API_CAP:,} calls ({share:.0%}). Highest day in the last two weeks: {peak:,}."]
    if share >= BUDGET_FAIL:
        return _check("budget", "Breeze call budget", "fail", f"{used:,} of {API_CAP:,} used today", details + ["The collector will stop at the cap. Wait for tomorrow."])
    if share >= BUDGET_WARN:
        return _check("budget", "Breeze call budget", "warn", f"{used:,} of {API_CAP:,} used today", details)
    return _check("budget", "Breeze call budget", "ok", f"{used:,} of {API_CAP:,} used today", details)


def check_corporate(raw, now):
    c = _ok(raw, "corporate")
    if c is None or not c.get("rows"):
        return _check("corporate", "Corporate actions", "warn", "No corporate-action table yet",
                      ["Without it, splits and bonuses are not adjusted in prices or futures."], [CMD_CORP])
    upd = _d(c.get("updated_at"))
    age = (now.date() - upd).days if upd else None
    details = [f"{c['factor_events']} bonus/split events, newest ex-date {c.get('newest_ex_date')}. Table saved {c.get('updated_at')}."]
    st = c.get("status", {})
    details.append("Status: " + ", ".join(f"{k} {v}" for k, v in sorted(st.items())) + ".")
    n_ev = c["factor_events"]
    ev_txt = f"{n_ev} event" + ("" if n_ev == 1 else "s")
    status, head, actions = "ok", f"{ev_txt}, saved {age} day(s) ago" if age is not None else ev_txt, []
    if age is not None and age > CORP_STALE_DAYS:
        status, head = "warn", f"File is {age} days old"
        details.append("A bonus or split after the file's last date is not adjusted yet. Download NSE's corporate-actions file again (1 Jan 2022 to today) and run the matcher with --no-write first.")
        actions.append(CMD_CORP)
    if st.get("check", 0) > 0:
        status = "warn" if status == "ok" else status
        details.append(f"{st['check']} event(s) are marked 'check': the data neither clearly shows nor clearly lacks the adjustment. Decide them with the override column.")
    return _check("corporate", "Corporate actions", status, head, details, actions)


def check_instruments(raw):
    i = _ok(raw, "instruments")
    if i is None:
        return _check("instruments", "Instruments", "warn", "Could not read", [str((raw.get("instruments") or {}).get("error", "no data"))])
    failed = i["mapping"].get("failed", 0)
    details = [f"{i['total']} instruments ({i['indices']} indices, {i['with_fno']} with F&O). Symbol mapping: " + ", ".join(f"{k} {v}" for k, v in sorted(i["mapping"].items())) + "."]
    if failed:
        return _check("instruments", "Instruments", "warn", f"{failed} symbol(s) failed verification", details + ["These are skipped by the collectors."])
    return _check("instruments", "Instruments", "ok", f"{i['total']} instruments", details)


def check_snapshot(snap):
    """snap is the dictionary returned by core.snapshot.snapshot_status (or None when not asked)."""
    if snap is None:
        return _check("snapshot", "Workspace snapshot", "info", "Not checked")
    state = snap.get("state")
    if state == "fresh":
        return _check("snapshot", "Workspace snapshot", "ok", f"Built {snap.get('built_at')}", [snap.get("message", "")])
    msg = {"stale": "Older than the data", "missing": "Not built yet", "corrupt": "Unreadable", "incompatible": "Built by another version"}.get(state, "Unknown")
    return _check("snapshot", "Workspace snapshot", "warn" if state == "stale" else "fail", msg, [snap.get("message", "")], [CMD_SNAPSHOT])


def evaluate_health(raw: dict, now: datetime | None = None, snapshot: dict | None = None) -> dict:
    """Turn the facts into checks. Returns {'expected_session', 'overall', 'checks', 'actions', 'generated_at'}."""
    now = now or datetime.now()
    expected = expected_last_session(now)
    checks = [check_prices(raw, expected), check_futures(raw, expected), check_chains(raw, expected), check_runs(raw, expected),
              check_budget(raw, expected, now), check_corporate(raw, now), check_instruments(raw), check_snapshot(snapshot)]
    overall = max((c["status"] for c in checks if c["status"] != "info"), key=lambda s: LEVELS[s], default="ok")
    ordered = sorted((c for c in checks if c["actions"]), key=lambda c: -LEVELS[c["status"]])
    actions, seen = [], set()
    snap_level = None
    for c in ordered:
        for a in c["actions"]:
            if a == CMD_SNAPSHOT:
                snap_level = c["status"]
            elif a not in seen:
                seen.add(a)
                actions.append({"command": a, "because": c["title"], "level": c["status"]})
    collected = any(a["command"] in (CMD_COLLECT, CMD_CHAINS, CMD_PRICES) for a in actions)
    if collected:                                       # what was just collected should be backed up, then shown in the workspace
        actions.append({"command": CMD_SYNC, "because": "Back up what was collected", "level": "info"})
    if collected or snap_level:
        actions.append({"command": CMD_SNAPSHOT, "because": "Workspace snapshot" if snap_level else "Refresh the workspace", "level": snap_level or "info"})
    return {"expected_session": expected.isoformat(), "overall": overall, "checks": checks, "actions": actions, "generated_at": raw.get("generated_at")}
