"""The one-click launcher's logic (Step 36): what is due now, the chain of jobs, the waits, the session key. Pure logic plus injectable input/output: the clock, sleeping, printing, the subprocess runner, the browser
and the key prompt are all passed in (see Context), so everything here is tested without a console, a browser or Breeze. scripts/go.py supplies the real ones.

THE DAY, as the earlier steps established it (all times local):
  morning routine   Tuesday to Friday, from 08:35 (Breeze publishes the previous day's candles overnight; on Monday the weekend run has already done Friday's). 'NOT READY' means the candles are not out yet:
                    it waits 30 minutes and tries again, up to 2 more times.
  intraday poller   starts at 09:00 (not before) and must be started before 15:30; it ends itself at 15:30.
  VWAP fetch        after 15:40, once.
  evening routine   after 16:30.
  backup            after the evening routine (it also uploads to the private dataset).
A SESSION KEY LASTS UNTIL MIDNIGHT (or 24 hours), so it is asked for ONCE in the morning and used for every Breeze step of the day. If a step says the key has expired, the launcher asks for a new one and carries on.

PLANS: day (everything that is left today, from now), evening, morning, poller, workspace, key. 'day' on a Saturday or Sunday is refused (there is no session); the weekend plan is 'morning'.
STEP 42: exchange holidays (config/nse_holidays.txt, read by core/market_calendar.py) count as closed days exactly like a weekend: 'day', 'poller' and 'evening' are refused with the
holiday's name and the next trading day, and 'morning' is the recommended plan (it fetches the last trading day's candle). Pass holidays=... (a {date: name} dict); without it only
weekends are closed, as before.
Nothing here places an order, reads or prints a secret value, or touches the database.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from core import market_calendar as MC
from core import secrets_file as SF

SESSION_KEY_NAME, API_KEY_NAME, API_SECRET_NAME = "BZW_BREEZE_SESSION", "BZW_BREEZE_API_KEY", "BZW_BREEZE_API_SECRET"
LOGIN_URL = "https://api.icicidirect.com/apiuser/login?api_key="
WORKSPACE_URL = "http://localhost:8502"
SECRETS_REL, BACKUP_REL, STATE_REL, LOG_REL = ".streamlit/secrets.toml", "data/backups/secrets/secrets.toml.prev", "data/launcher/state.json", "data/launcher/launcher.log"
MORNING_AFTER, POLLER_AT, POLLER_LAST_START, VWAP_AFTER, EVENING_AFTER = (8, 35), (9, 0), (15, 30), (15, 40), (16, 30)
NOT_READY_WAIT_MIN, NOT_READY_RETRIES = 30, 2
PLANS = ("day", "evening", "morning", "poller", "workspace", "key")
SESSION_RE = re.compile(r"session\s*key[^.\n]{0,40}(expired|invalid)|SessionExpired", re.I)
NOT_READY_RE = re.compile(r"NOT READY")
TOKEN_RE = re.compile(r"^[A-Za-z0-9]{4,200}$")
TOKEN_PARAMS = ("api_session", "apisession", "session_token", "sessiontoken")


class LauncherError(Exception):
    """The launcher can not go on. The message says why and what to do; it never contains a secret."""


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    argv: tuple
    needs_key: bool = False
    not_before: tuple | None = None          # wait until this time of day
    start_before: tuple | None = None        # skip when it is already past this time of day
    retry_not_ready: int = 0
    optional: bool = False                   # a failure does not stop the chain (every real step is optional: they are independent jobs, and a failure is reported in the summary and the exit code)
    retry_on_session: bool = True            # on an expired key: ask for a new one and run this step again
    detached: bool = False                   # started in its own window; the launcher does not wait for it


STEPS = {
    "morning": Step("morning", "Morning routine", ("scripts/routine.py", "morning"), needs_key=True, not_before=MORNING_AFTER, retry_not_ready=NOT_READY_RETRIES, optional=True),
    "poller": Step("poller", "Intraday poller (runs until 15:30)", ("scripts/intraday.py", "run"), needs_key=True, not_before=POLLER_AT, start_before=POLLER_LAST_START, optional=True, retry_on_session=False),
    "vwap": Step("vwap", "VWAP of the index futures", ("scripts/vwap.py", "fetch"), needs_key=True, not_before=VWAP_AFTER, optional=True),
    "evening": Step("evening", "Evening routine", ("scripts/routine.py", "evening"), needs_key=True, not_before=EVENING_AFTER, optional=True),
    "backup": Step("backup", "Backup and upload", ("scripts/backup_workspace.py", "--hf"), optional=True),
    "workspace": Step("workspace", "Workspace", ("scripts/run_workspace.py",), detached=True),
}


@dataclass
class Result:
    key: str
    label: str
    status: str                  # ok | failed | skipped | interrupted
    seconds: float = 0.0
    note: str = ""


@dataclass
class Context:
    root: Path
    python: str = sys.executable
    now: callable = datetime.now
    sleep: callable = None
    say: callable = print
    run: callable = None                     # run(step, ctx) -> (returncode, tail_lines)
    spawn: callable = None                   # spawn(step, ctx) -> None (detached)
    open_browser: callable = None            # open_browser(url) -> None
    ask_secret: callable = None              # ask_secret(prompt) -> str
    ask_yes: callable = None                 # ask_yes(prompt, default) -> bool
    interactive: bool = True
    log: callable = None


# ================================================================ what is due
def at(now: datetime, hm: tuple) -> datetime:
    return now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def is_trading_weekday(now: datetime, holidays=None) -> bool:
    """A trading day: a weekday that is not a listed exchange holiday."""
    return MC.is_trading_day(now, holidays)


def recommend(now: datetime, holidays=None) -> tuple:
    """(plan name, reason) for this moment."""
    if not is_trading_weekday(now, holidays):
        if now.weekday() < 5:
            return "morning", (MC.closed_text(now, holidays) + " There is no session today, so nothing is polled or collected. The only job is the morning routine (the candle of "
                               f"{MC.prev_trading_day(now, holidays):%a %d %b}), if it has not run yet.")
        return "morning", "It is the weekend: there is no session. Friday's data is published overnight, so the morning routine is the job to run."
    if now < at(now, POLLER_AT):
        return "day", "A trading day is about to start: the whole day's jobs, from now."
    if now < at(now, POLLER_LAST_START):
        return "day", "The market is open: the poller starts now, then the rest of the day's jobs."
    return "day", "The session is over: what is left of the day's jobs."


def default_morning(now: datetime, holidays=None) -> bool:
    """Include the morning routine in the day plan? Only when the previous trading day was YESTERDAY and it is before 09:00 (normally Tuesday to Friday). Monday, or the day after an
    exchange holiday: no (the weekend or holiday run already fetched it). Later than 09:00: no (it would delay the poller)."""
    if not is_trading_weekday(now, holidays) or now >= at(now, POLLER_AT):
        return False
    return MC.prev_trading_day(now, holidays) == now.date() - timedelta(days=1)


def build_plan(name: str, now: datetime, with_workspace: bool = False, morning: bool | None = None, holidays=None) -> list:
    """The steps of a plan, in order. Raises LauncherError for an unknown plan, or for a day, poller or evening plan on a closed day (weekend or exchange holiday)."""
    if name not in PLANS:
        raise LauncherError(f"unknown plan '{name}' (use one of: {', '.join(PLANS)}).")
    S = STEPS
    if name == "key":
        return []
    if name == "workspace":
        return [S["workspace"]]
    if name == "morning":
        return [S["morning"]]
    closed = not is_trading_weekday(now, holidays)
    if closed and name in ("day", "poller", "evening") and now.weekday() < 5:
        raise LauncherError(MC.closed_text(now, holidays) + " Nothing was run: there is no session to poll and no new option chain to collect. "
                            "If the morning routine has not run today, use it (python scripts/go.py morning).")
    if name == "poller":
        return [S["poller"]]
    if name == "evening":
        return [S["vwap"], S["evening"], S["backup"]]
    if closed:
        raise LauncherError("the day plan needs a weekday: there is no session on a weekend. Use the morning routine instead (python scripts/go.py morning).")
    steps = [S["workspace"]] if with_workspace else []
    if morning if morning is not None else default_morning(now, holidays):
        steps.append(S["morning"])
    return steps + [S["poller"], S["vwap"], S["evening"], S["backup"]]


def describe(steps: list, now: datetime) -> list:
    """Lines saying what would run, with the time each step waits for."""
    out = []
    for i, s in enumerate(steps, 1):
        when = ""
        if s.not_before:
            t = at(now, s.not_before)
            when = f" (waits until {t:%H:%M})" if now < t else " (now)"
        if s.start_before and now >= at(now, s.start_before):
            when = f" (skipped: it must start before {s.start_before[0]:02d}:{s.start_before[1]:02d})"
        out.append(f"  {i}. {s.label}{when}" + ("   [needs the session key]" if s.needs_key else ""))
    return out


# ================================================================ the session key
def extract_token(text: str):
    """The session key from what the user pasted: the bare key, or the whole address after login (the key is its API_Session / apisession part, in the query or after a #). None when nothing usable is there."""
    t = (text or "").strip().strip("\"'")
    if not t:
        return None
    if "://" in t or "=" in t:
        try:
            u = urlparse(t if "://" in t else "http://x/?" + t)
            for part in (u.query, u.fragment):
                q = {k.lower(): v for k, v in parse_qs(part).items()}
                for name in TOKEN_PARAMS:
                    if name in q and q[name] and TOKEN_RE.match(q[name][0].strip()):
                        return q[name][0].strip()
        except ValueError:
            return None
        return None
    return t if TOKEN_RE.match(t) else None


def secrets_path(root) -> Path:
    return Path(root) / SECRETS_REL


def state_path(root) -> Path:
    return Path(root) / STATE_REL


def read_state(root) -> dict:
    try:
        v = json.loads(state_path(root).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(root, state: dict):
    p = state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()


def key_entered_today(root, now: datetime):
    """When today's session key was entered (a datetime), or None: not today, never, or an unreadable state."""
    try:
        t = datetime.fromisoformat(read_state(root).get("session_entered_at", ""))
    except (TypeError, ValueError):
        return None
    return t if t.date() == now.date() and t <= now else None


def preflight(steps: list, ctx: Context, need_key_prep: bool = False):
    """Everything that can be checked before starting: the scripts exist, and the secrets file has the Breeze API key and secret (names only are looked at). Raises LauncherError listing what is missing."""
    missing = [s.argv[0] for s in steps if not (ctx.root / s.argv[0]).exists()]
    if missing:
        raise LauncherError("these scripts were not found: " + ", ".join(sorted(set(missing))) + ". Run this from the project folder (Breeze.bat does).")
    if need_key_prep or any(s.needs_key for s in steps):
        sp = secrets_path(ctx.root)
        try:
            have = SF.names(sp)
        except SF.SecretsError as e:
            raise LauncherError(f"the secrets file can not be used: {e}")
        lack = [n for n in (API_KEY_NAME, API_SECRET_NAME) if n not in {h.split('.')[-1] for h in have}]
        if lack:
            raise LauncherError(f"{sp.name} has no entry for: {', '.join(lack)}.")


def acquire_session_key(ctx: Context, force: bool = False) -> str:
    """Make sure today's session key is in the secrets file. Returns 'reused' (entered earlier today and the user kept it) or 'entered'. Asks for the key at most 3 times; raises LauncherError if it never gets a usable one."""
    entered = key_entered_today(ctx.root, ctx.now())
    if entered and not force and ctx.ask_yes(f"A session key was entered today at {entered:%H:%M}. Use it?", True):
        return "reused"
    if not ctx.interactive:
        raise LauncherError("a session key is needed and this run can not ask for one.")
    api_key = None
    try:
        api_key = SF.get_value(secrets_path(ctx.root), API_KEY_NAME)
    except SF.SecretsError:
        pass
    if api_key and ctx.ask_yes("Open the Breeze login page in your browser?", True):
        ctx.open_browser(LOGIN_URL + quote(api_key, safe=""))
        ctx.say("Log in there. Then copy the session key - or the whole address in the browser after login - and paste it below (nothing you paste is shown).")
    for attempt in range(3):
        token = extract_token(ctx.ask_secret("Session key: "))
        if token:
            try:
                SF.set_value(secrets_path(ctx.root), SESSION_KEY_NAME, token, backup_path=ctx.root / BACKUP_REL)
            except SF.SecretsError as e:
                raise LauncherError(f"the session key could not be saved: {e}")
            st = read_state(ctx.root)
            st["session_entered_at"] = ctx.now().isoformat(timespec="seconds")
            write_state(ctx.root, st)
            ctx.say("Session key saved. It is valid until midnight.")
            return "entered"
        ctx.say("That did not look like a session key (letters and digits only, 4 or more). Paste the key itself, or the whole address from the browser after login." + ("" if attempt < 2 else " Giving up."))
    raise LauncherError("no usable session key was entered.")


# ================================================================ waiting and running
def wait_until(target: datetime, ctx: Context, label: str):
    now = ctx.now()
    if now >= target:
        return
    ctx.say(f"Waiting until {target:%H:%M} for {label} (about {int((target - now).total_seconds() // 60) + 1} min). Press Ctrl+C to stop.")
    while ctx.now() < target:
        ctx.sleep(min(30.0, max((target - ctx.now()).total_seconds(), 0.0)))


def _log(ctx: Context, text: str):
    if ctx.log:
        ctx.log(text)


def run_step(step: Step, ctx: Context) -> Result:
    """One step with its waits and retries. Returns a Result; raises LauncherError only for problems with the session key."""
    now = ctx.now()
    if step.start_before and now >= at(now, step.start_before):
        ctx.say(f"Skipping {step.label}: it is already past {step.start_before[0]:02d}:{step.start_before[1]:02d}.")
        return Result(step.key, step.label, "skipped", 0.0, "too late today")
    if step.not_before:
        wait_until(at(now, step.not_before), ctx, step.label)
    ctx.say(f"\n=== {step.label} ===")
    started = ctx.now()
    if step.detached:
        ctx.spawn(step, ctx)
        if step.key == "workspace":
            ctx.sleep(4.0)
            ctx.open_browser(WORKSPACE_URL)
            ctx.say(f"The workspace is starting in its own window. Opening {WORKSPACE_URL}.")
        return Result(step.key, step.label, "ok", 0.0, "started in its own window")
    not_ready_left, session_retried = step.retry_not_ready, False
    while True:
        rc, tail = ctx.run(step, ctx)
        text = "\n".join(tail)
        if rc == 0:
            return Result(step.key, step.label, "ok", (ctx.now() - started).total_seconds())
        if SESSION_RE.search(text) and ctx.interactive:
            ctx.say(f"{step.label}: the session key has expired.")
            acquire_session_key(ctx, force=True)
            if step.retry_on_session and not session_retried:
                session_retried = True
                ctx.say(f"Running {step.label} again with the new key.")
                continue
            return Result(step.key, step.label, "failed", (ctx.now() - started).total_seconds(), "the key had expired; a new one was saved for the next steps")
        if NOT_READY_RE.search(text) and not_ready_left > 0:
            not_ready_left -= 1
            wait_until(ctx.now() + timedelta(minutes=NOT_READY_WAIT_MIN), ctx, f"{step.label} (Breeze has not published the data yet)")
            continue
        return Result(step.key, step.label, "failed", (ctx.now() - started).total_seconds(), f"exit code {rc}")


def execute(steps: list, ctx: Context) -> list:
    """Run the steps in order. A failed step stops the chain unless it is optional. Ctrl+C stops cleanly. Returns the Results (steps never reached are not listed)."""
    results = []
    try:
        for step in steps:
            r = run_step(step, ctx)
            results.append(r)
            _log(ctx, f"{step.key} | {r.status} | {r.seconds:.0f}s | {r.note}")
            if r.status == "failed" and not step.optional:
                ctx.say(f"\n{step.label} failed ({r.note}). Stopping here: the steps after it depend on it. Fix the problem above, then run this again.")
                break
    except KeyboardInterrupt:
        results.append(Result("-", "(stopped with Ctrl+C)", "interrupted"))
        _log(ctx, "- | interrupted | 0s |")
    return results


def summary(results: list) -> list:
    icon = {"ok": "done   ", "failed": "FAILED ", "skipped": "skipped", "interrupted": "stopped"}
    return [f"  {icon.get(r.status, r.status):8s} {r.label}" + (f"  ({r.seconds / 60:.0f} min)" if r.seconds >= 60 else "") + (f"  - {r.note}" if r.note else "") for r in results]


def exit_code(results: list) -> int:
    if any(r.status == "interrupted" for r in results):
        return 130
    return 1 if any(r.status == "failed" for r in results) else 0
