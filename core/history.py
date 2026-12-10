"""Daily candle history for NSE cash stocks and indices.

Download once, then add the newest candles each day.

How it works for each instrument:
  1. Newest first. If nothing is stored, fetch the latest chunk. Otherwise
     fetch from the last stored day to the latest finished trading day.
  2. Then go backwards, one chunk at a time, until the requested number of
     years is covered. Each chunk is saved before the next is requested, so
     the stored range is always one unbroken block and a stopped run simply
     resumes where it left off.
  3. A small table (history_status) remembers "backfill finished" and "checked
     up to this date", so holidays and weekends never cause repeated calls.

Only FINISHED daily candles are stored. Before 4:00 PM on your laptop's clock,
today's candle is treated as unfinished and is not requested.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

import pandas as pd

from core import db, transform
from core.breeze_client import BreezeError, DailyLimitReached, SessionExpired

BAR = "1day"
TOLERANCE_DAYS = 10     # a first candle this close to the target start counts as "reached"
CAP_WARN_ROWS = 900     # a response this large may have been cut off by Breeze
LISTED_GAP_DAYS = 30    # data starting this long after the chunk start = listed later
MARKET_CLOSE = time(16, 0)

HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS history_status (
    stock_code      VARCHAR,
    bar_interval    VARCHAR,
    backfill_done   BOOLEAN DEFAULT FALSE,
    checked_through DATE,
    updated_at      TIMESTAMP,
    PRIMARY KEY (stock_code, bar_interval)
)
"""


class RunCap(Exception):
    """The per-run call limit (--max-calls) was reached. Progress is saved."""


# ---------------------------------------------------------------- dates
def prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_complete(now: datetime) -> date:
    """The latest trading day whose daily candle should be finished."""
    d = now.date()
    if d.weekday() >= 5:
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d
    return d if now.time() >= MARKET_CLOSE else prev_weekday(d)


def target_start(today: date, years: float) -> date:
    return today - timedelta(days=int(365.25 * years))


def _to_date(x):
    if x is None:
        return None
    t = pd.Timestamp(x)
    return None if pd.isna(t) else t.date()


# ---------------------------------------------------------------- tables
def ensure_tables(con) -> None:
    con.execute(HISTORY_DDL)


def get_range(con, code: str):
    r = con.execute(
        'SELECT min(ts), max(ts), count(*) FROM candles_cash '
        'WHERE stock_code = ? AND "interval" = ?', [code, BAR]).fetchall()[0]
    return _to_date(r[0]), _to_date(r[1]), int(r[2])


def get_status(con, code: str):
    rows = con.execute(
        "SELECT backfill_done, checked_through FROM history_status "
        "WHERE stock_code = ? AND bar_interval = ?", [code, BAR]).fetchall()
    if not rows:
        return False, None
    return bool(rows[0][0]), _to_date(rows[0][1])


def supported_marker(con, code: str, checked):
    """The 'checked up to' marker a run may record: never later than the newest 1day candle actually stored for this instrument.

    The data provider can lag: the newest finished day may not be published yet. A marker that claims that day anyway makes every later run
    say 'already up to date' and skip it for good. The price of this rule is small: while a day is still unpublished each run asks again
    (one call per instrument), and on a market holiday those calls find nothing."""
    if checked is None:
        return None
    _, newest, _ = get_range(con, code)
    return checked if newest is None or checked <= newest else newest


def update_status(con, code: str, done=None, checked=None) -> None:
    cur_done, cur_checked = get_status(con, code)
    done = cur_done if done is None else done
    checked = cur_checked if checked is None else checked
    checked = supported_marker(con, code, checked)           # never claim more than the stored candles show
    con.execute(
        "INSERT OR REPLACE INTO history_status "
        "(stock_code, bar_interval, backfill_done, checked_through, updated_at) "
        "VALUES (?, ?, ?, ?, ?)", [code, BAR, bool(done), checked, datetime.now()])


# ---------------------------------------------------------------- planning
def plan_calls(con, code: str, exp: date, target: date, chunk_days: int) -> int:
    """Upper-bound estimate of the calls this instrument needs."""
    mn, mx, _ = get_range(con, code)
    done, checked = get_status(con, code)
    calls = 0
    if mx is None:
        start = max(target, exp - timedelta(days=chunk_days - 1))
        calls += 1
        span = (start - target).days
        if span > TOLERANCE_DAYS:
            calls += math.ceil(span / chunk_days)
    else:
        if checked is None or checked < exp or checked > mx:
            calls += 1
        if not done:
            span = (mn - target).days
            if span > TOLERANCE_DAYS:
                calls += math.ceil(span / chunk_days)
    return calls


# ---------------------------------------------------------------- cleaning
def clean_candles(df: pd.DataFrame):
    """Drop rows that cannot be real candles. Returns (clean DataFrame, dropped count)."""
    if df.empty:
        return df, 0
    bad = (df[["open", "high", "low", "close"]].isna().any(axis=1)
           | df["ts"].isna() | (df["close"] <= 0) | (df["high"] < df["low"]))
    return df[~bad], int(bad.sum())


# ---------------------------------------------------------------- one instrument
def sync_instrument(client, con, code: str, exp: date, target: date,
                    chunk_days: int, max_calls: int | None = None) -> dict:
    """Bring one instrument up to date. Returns a small result dictionary."""
    calls0 = client.calls_this_run
    out = {"status": "up_to_date", "rows": 0, "bad": 0, "notes": []}

    def note(text):
        if text not in out["notes"]:
            out["notes"].append(text)

    def fetch(start: date, end: date):
        if max_calls is not None and client.calls_this_run >= max_calls:
            raise RunCap()
        raw = client.historical(interval=BAR, from_date=start, to_date=end,
                                stock_code=code, exchange_code="NSE", product_type="cash")
        out["status"] = "ok"
        if raw.empty:
            return 0, None, 0
        if len(raw) >= CAP_WARN_ROWS:
            note("possible row cap")
        raw = raw.copy()
        raw["stock_code"] = code
        df, bad = clean_candles(transform.cash_candles(raw, BAR))
        out["bad"] += bad
        if df.empty:
            return 0, None, len(raw)
        out["rows"] += db.upsert(con, "candles_cash", df)
        return len(df), df["ts"].min().date(), len(raw)

    mn, mx, _ = get_range(con, code)
    done, checked = get_status(con, code)

    if mx is None:                                  # first time: newest chunk
        start = max(target, exp - timedelta(days=chunk_days - 1))
        n, first, raw_len = fetch(start, exp)
        if n == 0:
            out.update(status="failed", calls=client.calls_this_run - calls0)
            note("no candles returned")
            return out
        update_status(con, code, checked=exp)
        if start <= target:
            done = True
        elif raw_len < CAP_WARN_ROWS and first > start + timedelta(days=LISTED_GAP_DAYS):
            done = True
            note("listed later than the requested start")
        update_status(con, code, done=done)
    elif checked is None or checked < exp or checked > mx:          # update to the latest finished day
        if mx <= exp:
            fetch(mx, exp)
        update_status(con, code, checked=exp)

    if not done:                                    # go backwards in chunks
        while True:
            mn, mx, _ = get_range(con, code)
            if mn is None or (mn - target).days <= TOLERANCE_DAYS:
                done = True
                break
            end = mn - timedelta(days=1)
            start = max(target, end - timedelta(days=chunk_days - 1))
            n, first, raw_len = fetch(start, end)
            if n == 0 or first >= mn:
                done = True
                note("listed later than the requested start")
                break
            if start <= target:
                done = True
                break
            if raw_len < CAP_WARN_ROWS and first > start + timedelta(days=LISTED_GAP_DAYS):
                done = True
                note("listed later than the requested start")
                break
        update_status(con, code, done=done)

    mn, mx, n_rows = get_range(con, code)
    out.update(first=mn, last=mx, total=n_rows, calls=client.calls_this_run - calls0)
    return out


# ---------------------------------------------------------------- a whole run
def run_sync(client, con, instruments, now: datetime, years: float = 5,
             chunk_days: int = 700, max_calls: int | None = None, progress=None) -> dict:
    """Sync a list of instruments: dicts with 'symbol' and 'code'.

    Stops cleanly (progress is always saved) when the session expires, a call
    budget is reached, or 5 instruments in a row fail with errors.
    """
    exp = expected_complete(now)
    target = target_start(now.date(), years)
    results, stopped, consecutive = [], None, 0
    for i, inst in enumerate(instruments, 1):
        try:
            res = sync_instrument(client, con, inst["code"], exp, target, chunk_days, max_calls)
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
            res = {"status": "error", "rows": 0, "bad": 0, "calls": 0,
                   "notes": [str(e)[:160]]}
            if consecutive >= 5:
                res.update(symbol=inst["symbol"], code=inst["code"])
                results.append(res)
                stopped = "errors"
                break
        res.update(symbol=inst["symbol"], code=inst["code"])
        results.append(res)
        if progress:
            progress(i, len(instruments), res)
    return {"results": results, "stopped": stopped, "exp": exp, "target": target}
