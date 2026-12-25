"""Step 42: which days the exchange is open. ONE place for it, read by every job (launcher, poller, routines, day check, week review).

Open = a weekday (Monday to Friday) that is NOT listed in config/nse_holidays.txt. The file is plain text, one line per holiday:
    2026-12-25  Christmas
Lines starting with # and blank lines are ignored. A line that can not be read is reported (see problems()) and otherwise ignored, so one typo never
stops a job. If the file is missing every weekday counts as open: exactly the behaviour before Step 42.
Each December add the next year's dates from NSE's circular ('Trading holidays for the calendar year ...').
Nothing here calls Breeze, opens the database or writes a file.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path

HOLIDAYS_REL = "config/nse_holidays.txt"
_LINE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s*(.*?)\s*$")


def holidays_path(root) -> Path:
    return Path(root) / HOLIDAYS_REL


def read_holidays(root) -> tuple:
    """({date: name}, [problem lines]). Never raises: a missing or unreadable file gives ({}, [why])."""
    p = holidays_path(root)
    if not p.exists():
        return {}, [f"{HOLIDAYS_REL} was not found: exchange holidays are not known, only weekends count as closed."]
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError as e:
        return {}, [f"{HOLIDAYS_REL} could not be read ({type(e).__name__}): only weekends count as closed."]
    out, bad = {}, []
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = _LINE.match(s)
        d = None
        if m:
            try:
                d = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            except ValueError:
                d = None
        if d is None:
            bad.append(f"{HOLIDAYS_REL} line {n} was ignored (not a date like 2026-12-25): {s[:60]}")
            continue
        out[d] = m.group(2) or "exchange holiday"
    return out, bad


def load(root) -> dict:
    """{date: name} of the listed holidays (empty when the file is missing)."""
    return read_holidays(root)[0]


def as_day(x) -> date:
    return x.date() if isinstance(x, datetime) else x


def is_trading_day(x, holidays=None) -> bool:
    d = as_day(x)
    return d.weekday() < 5 and d not in (holidays or {})


def closed_reason(x, holidays=None):
    """None on a trading day; otherwise 'Saturday', 'Sunday' or the holiday's name ('Christmas')."""
    d = as_day(x)
    if d.weekday() >= 5:
        return f"{d:%A}"
    hol = holidays or {}
    if d in hol:
        return hol[d] if isinstance(hol, dict) else "exchange holiday"
    return None


def next_trading_day(x, holidays=None) -> date:
    d = as_day(x) + timedelta(days=1)
    while not is_trading_day(d, holidays):
        d += timedelta(days=1)
    return d


def prev_trading_day(x, holidays=None) -> date:
    d = as_day(x) - timedelta(days=1)
    while not is_trading_day(d, holidays):
        d -= timedelta(days=1)
    return d


def closed_text(x, holidays=None) -> str:
    """'Fri 25 Dec 2026 is an exchange holiday (Christmas): the market is closed. The next trading day is Mon 28 Dec.' ('' on a trading day)."""
    d = as_day(x)
    why = closed_reason(d, holidays)
    if why is None:
        return ""
    what = f"a {why}" if d.weekday() >= 5 else f"an exchange holiday ({why})"
    return f"{d:%a %d %b %Y} is {what}: the market is closed. The next trading day is {next_trading_day(d, holidays):%a %d %b}."
