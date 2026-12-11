"""Step 29: the intraday option-chain poller (the data side of Phase 4, the Intraday OI Monitor).

WHY. Breeze only ever gives the CURRENT option chain. The end-of-day chain you already collect says nothing about HOW open interest moved during the session, and that movement can not be fetched
afterwards. This tool records it: every few minutes from 09:15 to 15:30 it takes the NIFTY and BANKNIFTY chains and stores them, so the monitor page (built next, on real data) has something to show.
Nothing here places orders; it only reads chains.

  python scripts/intraday.py plan                 what it would do today and what it would cost, no login, no calls
  python scripts/intraday.py run                  poll until 15:30 (start it before 09:15; it asks for your session key like your other scripts, then waits for the open)
  python scripts/intraday.py status               what has been collected today: polls, gaps, calls used, the latest figures per underlying. Reads files only.
  python scripts/intraday.py probe                ONE chain, right now, saved raw: shows the columns Breeze really returns. Run this once so the next step is built on facts. Costs 2 calls.
  python scripts/intraday.py consolidate          merge a day's small files into one file per kind (done automatically at the end of a run)
  python scripts/intraday.py settle               add this day's calls to the database's daily call count (done automatically at the end of a run)

WHAT IT RECORDS, in data/intraday/<day>/ (files only: NO database is held open all day, so the workspace and your scripts never wait for it)
  chain_HHMMSS.parquet     every strike of every chain taken at that time: Breeze's own columns exactly as returned (as text) plus clean numeric ones (n_strike, n_oi, n_ltp, n_volume, n_spot),
                           the time, the underlying, the expiry and the side (CE or PE)
  summary_HHMMSS.parquet   one line per underlying and expiry: spot, at-the-money strike, total call and put open interest, put/call ratio, the strikes with the most call and put open
                           interest (resistance and support), the at-the-money straddle price, and a quality note
  events.jsonl             what happened, one line each: start, every chain (ok or failed, how many calls), gaps, why it stopped. The day's call total is the sum of its 'calls'.
  chains.parquet / summary.parquet   the merged files after consolidation (the small files are deleted only after the merged file has been read back and checked)

WHAT IT PROTECTS.
  The call budget (Breeze: 100 calls a minute, 5,000 a day). Your evening chains and morning candles need about 1,700, so a run may use at most 5,000 - 1,700 - what is already used today
  (and never more than --max-calls). If that does not cover the whole session it says so first and when it will run out. NIFTY + BANKNIFTY, two expiries each, every 3 minutes costs 1,008 calls for the whole session (126 polls x 8 calls).
  Holidays and frozen data. If every chain is identical to the last one for 5 polls in a row it stops (an exchange holiday, or Breeze serving old figures) instead of spending calls on nothing.
  Gaps. A laptop that sleeps, or a late start, leaves gaps: they are recorded as such, never filled with invented data and never caught up with a burst of calls. (After a sleep the poller notices
  the time that passed and carries on with the next poll time.) A restart the same day does not repeat the poll times an earlier run already collected.
  Bad responses. A response for the wrong expiry or underlying, or with a side missing, is not stored. Anything odd that is still stored carries a note in the summary's 'quality' column.
  Your session expiring, or Breeze's daily limit: it stops cleanly and tells you; what was collected is kept. Ctrl+C: it stops at once, keeps everything, and adds the calls to the daily count.

WHICH EXPIRIES. By default the nearest two that have not passed, read from the end-of-day chains you already stored (so a NEW weekly expiry is only known after the evening chain run). To name them yourself:
  --expiries "NIFTY:2026-12-15,2026-12-22;CNXBAN:2026-12-29"
LOGIN. The login is the one your other scripts use. If this tool can not find it by itself it says so and lists what core/breeze_client.py offers; point it at the right function with
  --client-factory module:function        (a function that takes no arguments and returns the logged-in client, e.g. core.breeze_client:connect)

EXIT CODES  0 finished normally (or nothing to do today) | 1 a refusal that needs attention, or it stopped on an error (session expired, daily limit, repeated failures) | 2 it stopped early but safely
(the budget ran out, or the data was frozen) | 130 Ctrl+C.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from core.breeze_client import BreezeError, DailyLimitReached, SessionExpired
except Exception:                                                    # noqa: BLE001 - outside the project (the tests supply their own)
    class BreezeError(Exception):
        """A Breeze call failed."""

    class SessionExpired(BreezeError):
        """The session key is no longer valid."""

    class DailyLimitReached(BreezeError):
        """Breeze's daily call limit is reached."""

OPEN, CLOSE = (9, 15), (15, 30)
GRACE = timedelta(seconds=60)                  # a slot more than this far in the past is a gap, not something to catch up on
DAILY_LIMIT = 5000
RESERVE_CALLS = 1700                           # what the evening chains (about 1,000) and the morning candles and futures (about 700) need
CALLS_PER_CHAIN = 2                            # one for the call side, one for the put side
DEFAULT_UNDERLYINGS = ("NIFTY", "CNXBAN")      # Breeze's codes: NIFTY and BANKNIFTY (the Nifty Bank index is CNXBAN)
DEFAULT_N_EXPIRIES = 2
DEFAULT_EVERY = 3
FROZEN_STOP = 5
FAIL_STOP = 5
SPOT_JUMP_PCT = 2.0
EXPIRY_FORMATS = ("%d-%b-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y")
CANDIDATES = {"strike": ("strike_price", "strike"), "oi": ("open_interest", "oi"), "ltp": ("ltp", "last_traded_price", "last_price"),
              "volume": ("volume", "total_quantity_traded", "qty_traded", "traded_quantity"), "spot": ("spot_price", "underlying_price", "spot")}
CLIENT_NAMES = ("connect", "login", "get_client", "create_client", "make_client", "new_client")
SUMMARY_COLUMNS = ["polled_at", "underlying", "expiry", "spot", "atm_strike", "call_oi", "put_oi", "pcr", "max_call_oi_strike", "max_put_oi_strike", "atm_call_ltp", "atm_put_ltp", "straddle", "strikes", "rows", "quality"]
KEY_COLUMNS = ["polled_at", "underlying", "expiry", "side", "n_strike"]


class IntradayError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


class ClientError(IntradayError):
    """The logged-in Breeze client could not be created."""


# ================================================================ time and money
def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def parse_expiry(x):
    """A date from Breeze's expiry text in any of the usual forms, an ISO timestamp, or a date. None when it can not be read."""
    if isinstance(x, datetime):
        return x.date()
    if isinstance(x, date):
        return x
    s = str(x or "").strip()
    if not s:
        return None
    for f in EXPIRY_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ]", s)
    return parse_day(m.group(1)) if m else None


def slot_times(day: date, every: int) -> list:
    """The poll times of a day: 09:15, then every `every` minutes while not after 15:30."""
    if every < 1:
        raise ValueError("the interval between polls must be at least 1 minute")
    t, end = datetime.combine(day, dtime(*OPEN)), datetime.combine(day, dtime(*CLOSE))
    out = []
    while t <= end:
        out.append(t)
        t += timedelta(minutes=every)
    return out


@dataclass
class Plan:
    per_poll: int
    allowance: int
    slots_left: int
    polls_possible: int
    covers: bool
    runs_out_at: datetime | None
    full_day_calls: int
    used: int | None


def make_plan(used, n_chains: int, every: int, day: date, now: datetime, limit: int = DAILY_LIMIT, reserve: int = RESERVE_CALLS, max_calls=None) -> Plan:
    """What this run may spend and whether that covers the rest of the session. `used` is today's total so far (None when it could not be read: then 0 is assumed and the reserve still protects the routines)."""
    per_poll = n_chains * CALLS_PER_CHAIN
    allowance = max(0, limit - reserve - (used or 0))
    if max_calls is not None:
        allowance = min(allowance, max(0, int(max_calls)))
    left = [s for s in slot_times(day, every) if s >= now - GRACE]
    possible = allowance // per_poll if per_poll else 0
    covers = possible >= len(left)
    runs_out = None if covers or not left else (left[possible - 1] if possible >= 1 else None)
    return Plan(per_poll, allowance, len(left), possible, covers, runs_out, len(slot_times(day, every)) * per_poll, used)


def fmt_t(t) -> str:
    return "unknown" if t is None else f"{t:%H:%M}"


# ================================================================ reading a chain
def to_num(series):
    """Numbers from Breeze's text. The usual case is one call; only when some non-empty text did not read is the thousands comma removed and the read repeated."""
    out = pd.to_numeric(series, errors="coerce")
    unread = out.isna() & series.notna() & (series.astype(str).str.strip() != "")
    if unread.any():
        out = pd.to_numeric(series.astype(str).str.replace(",", "", regex=False).str.strip(), errors="coerce")
    return out


def find_columns(raw: pd.DataFrame) -> dict:
    """{'strike': 'strike_price' or None, ...}: which of Breeze's columns holds each fact we need."""
    return {k: next((n for n in names if n in raw.columns), None) for k, names in CANDIDATES.items()}


def build_chain(raws: dict, code: str, expiry: date, polled_at: datetime):
    """Turn the two raw responses (CE and PE) into one stored frame. Returns (frame or None, notes, hard_reason). A hard reason means the chain must NOT be stored: a side is missing, or the response is for
    another expiry or underlying. Notes are soft: the chain is stored and the note goes into the summary's quality column."""
    notes, parts = [], []
    for side in ("CE", "PE"):
        raw = raws.get(side)
        if raw is None or len(raw) == 0:
            return None, [], f"no {side} rows (an incomplete chain is not stored)"
        if "expiry_date" in raw.columns:
            got = {parse_expiry(v) for v in raw["expiry_date"].dropna().unique()}
            known = {g for g in got if g is not None}
            if known and known != {expiry}:
                return None, [], f"asked for expiry {expiry}, the {side} response was for {sorted(str(g) for g in known)}"
            if not known:
                notes.append("expiry format not recognised: expiry not checked")
        else:
            notes.append("no expiry column: expiry not checked")
        if "stock_code" in raw.columns:
            vals = {str(v).strip().upper() for v in raw["stock_code"].dropna().unique()}
            if vals and vals != {code.upper()}:
                return None, [], f"asked for {code}, the {side} response was for {sorted(vals)[:3]}"
        cols = find_columns(raw)
        n = len(raw)
        meta = pd.DataFrame({"polled_at": [polled_at.strftime("%Y-%m-%d %H:%M:%S")] * n, "underlying": [code] * n, "expiry": [expiry.isoformat()] * n, "side": [side] * n})
        nums = pd.DataFrame({"n_" + k: (to_num(raw[c]).astype("float64").to_numpy() if c else np.full(n, np.nan)) for k, c in cols.items()})      # always float, so every file of every day has the same types
        frame = pd.concat([meta, raw.astype(str).reset_index(drop=True), nums], axis=1)          # Breeze's own columns exactly as returned, as text, between the time columns and the numeric ones
        missing = [k for k in ("strike", "oi", "spot") if cols[k] is None]
        if missing:
            notes.append(f"{side}: no column for {', '.join(missing)}")
        parts.append(frame)
    chain = pd.concat(parts, ignore_index=True)
    if chain["n_oi"].notna().any() and not (chain["n_oi"].fillna(0) > 0).any():
        notes.append("open interest is zero everywhere")
    spots = chain["n_spot"].dropna()
    if not (spots > 0).any():
        notes.append("no spot price")
    return chain, sorted(set(notes)), None


def summarise(chain: pd.DataFrame, notes: list) -> dict:
    """One line for a stored chain: spot, ATM strike, totals, put/call ratio, the strikes with the most open interest, the ATM straddle."""
    side = chain["side"].to_numpy()
    strike, oi, ltp, spots = (chain[c].to_numpy(dtype="float64") for c in ("n_strike", "n_oi", "n_ltp", "n_spot"))
    ce, pe = side == "CE", side == "PE"
    good_spot = spots[~np.isnan(spots) & (spots > 0)]
    spot = float(np.median(good_spot)) if len(good_spot) else None
    ce_strikes, pe_strikes = set(strike[ce & ~np.isnan(strike)].tolist()), set(strike[pe & ~np.isnan(strike)].tolist())
    common = ce_strikes & pe_strikes
    atm = min(common, key=lambda k: (abs(k - spot), k)) if (common and spot is not None) else None

    def total(mask):
        v = oi[mask & ~np.isnan(oi)]
        return float(v.sum()) if len(v) else None

    def top(mask):
        ok = mask & ~np.isnan(oi) & ~np.isnan(strike) & (oi > 0)
        return float(strike[ok][np.argmax(oi[ok])]) if ok.any() else None

    def at_atm(mask):
        if atm is None:
            return None
        v = ltp[mask & (strike == atm) & ~np.isnan(ltp)]
        return float(v[0]) if len(v) else None
    c_oi, p_oi, cl, pl = total(ce), total(pe), at_atm(ce), at_atm(pe)
    return {"polled_at": chain["polled_at"].iloc[0], "underlying": chain["underlying"].iloc[0], "expiry": chain["expiry"].iloc[0], "spot": spot, "atm_strike": atm, "call_oi": c_oi, "put_oi": p_oi,
            "pcr": (p_oi / c_oi) if (c_oi and p_oi is not None) else None, "max_call_oi_strike": top(ce), "max_put_oi_strike": top(pe), "atm_call_ltp": cl, "atm_put_ltp": pl,
            "straddle": (cl + pl) if (cl is not None and pl is not None) else None, "strikes": int(len(common)), "rows": int(len(chain)), "quality": "; ".join(notes) if notes else "ok"}


def fingerprint(chain: pd.DataFrame) -> str:
    """Identical figures give an identical fingerprint: the open interest of every strike and the spot, whatever the row order."""
    side = (chain["side"].to_numpy() == "PE").astype("float64")
    strike, oi, spots = (chain[c].to_numpy(dtype="float64") for c in ("n_strike", "n_oi", "n_spot"))
    order = np.lexsort((np.nan_to_num(strike, nan=-1.0), side))
    good = spots[~np.isnan(spots)]
    spot = round(float(np.median(good)), 4) if len(good) else -1.0
    block = np.round(np.nan_to_num(np.column_stack([side[order], strike[order], oi[order]]), nan=-1.0), 4)
    return hashlib.md5(block.tobytes() + np.array([spot]).tobytes()).hexdigest()


# ================================================================ files
def day_dir(data, day: date) -> Path:
    return Path(data) / "intraday" / day.isoformat()


def atomic_parquet(df: pd.DataFrame, path: Path):
    tmp = Path(path).with_name(Path(path).name + ".tmp")
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def log_event(ddir: Path, **kw):
    """One line of JSON appended as raw bytes with a plain newline (no Windows CR LF doubling)."""
    Path(ddir).mkdir(parents=True, exist_ok=True)
    kw = {"t": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **kw}
    with open(Path(ddir) / "events.jsonl", "ab") as f:
        f.write((json.dumps(kw, default=str) + "\n").encode("utf-8"))


def read_events(ddir: Path) -> list:
    p = Path(ddir) / "events.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_bytes().decode("utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def calls_in_events(ddir: Path) -> int:
    """The day's call total: the sum over every recorded chain attempt (this is the source of truth; no separate counter can drift)."""
    return sum(int(e.get("calls") or 0) for e in read_events(ddir) if e.get("kind") in ("chain", "probe"))


def read_settled(ddir: Path) -> int:
    try:
        return max(0, int((Path(ddir) / "settled.txt").read_text().strip()))
    except (OSError, ValueError):
        return 0                                                        # unreadable: assume nothing was settled (the next settle may over-count, which is the safe side for a budget)


def spool_files(ddir: Path, kind: str) -> list:
    return sorted(Path(ddir).glob(f"{kind}_*.parquet")) if Path(ddir).is_dir() else []


def _read_many(paths) -> tuple:
    """(the files read joined into one frame, the list of files that could be read). One unreadable file does not hide the others, and it is never counted as merged."""
    frames, ok = [], []
    for p in paths:
        try:
            frames.append(pd.read_parquet(p))
            ok.append(p)
        except Exception:                                               # noqa: BLE001
            continue
    return (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()), ok


def load_day(data, day: date) -> tuple:
    """(chains, summary) for a day: the merged files plus any small files not merged yet, duplicates dropped."""
    ddir = day_dir(data, day)
    out = []
    for kind, merged, keys in (("chain", "chains.parquet", KEY_COLUMNS), ("summary", "summary.parquet", ["polled_at", "underlying", "expiry"])):
        paths = ([ddir / merged] if (ddir / merged).exists() else []) + spool_files(ddir, kind)
        df, _ = _read_many(paths)
        if len(df):
            df = df.drop_duplicates(subset=[k for k in keys if k in df.columns]).sort_values([k for k in keys if k in df.columns][:2]).reset_index(drop=True)
        out.append(df)
    return out[0], out[1]


def consolidate(ddir: Path, say=print) -> dict:
    """Merge the small files into chains.parquet and summary.parquet. Each merged file is written, read back and counted BEFORE any small file is deleted; on any doubt the small files stay."""
    ddir = Path(ddir)
    result = {"merged": 0, "deleted": 0}
    for kind, merged in (("chain", "chains.parquet"), ("summary", "summary.parquet")):
        small = spool_files(ddir, kind)
        if not small:
            continue
        keys = KEY_COLUMNS if kind == "chain" else ["polled_at", "underlying", "expiry"]
        existing = pd.read_parquet(ddir / merged) if (ddir / merged).exists() else pd.DataFrame()
        new, readable = _read_many(small)
        if len(new) == 0:
            say(f"  {kind}: none of the {len(small)} small file(s) could be read; nothing was merged and nothing was deleted.")
            continue
        if len(readable) < len(small):
            say(f"  {kind}: {len(small) - len(readable)} small file(s) could not be read and were left where they are.")
        df = pd.concat([existing, new], ignore_index=True).drop_duplicates(subset=[k for k in keys if k in new.columns])
        df = df.sort_values(["polled_at", "underlying"]).reset_index(drop=True)
        target = ddir / merged
        tmp = target.with_name(target.name + ".tmp")
        try:
            df.to_parquet(tmp, index=False)
            back = pd.read_parquet(tmp)
            if len(back) != len(df) or set(back["polled_at"]) != set(df["polled_at"]):
                say(f"  {kind}: the merged file did not read back correctly; the small files were kept.")
                continue
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()
        for p in readable:
            try:
                p.unlink()
                result["deleted"] += 1
            except OSError:
                pass
        result["merged"] += len(readable)
    return result


# ================================================================ the database (the only place it is touched)
def _connect(db, read_only, retries, wait, sleep):
    try:
        import duckdb
    except ImportError:
        raise IntradayError("the duckdb package is not installed in this environment. Run:  pip install duckdb")
    last = None
    for i in range(max(1, retries)):
        try:
            return duckdb.connect(str(db), read_only=read_only)
        except Exception as e:                                          # noqa: BLE001
            last = e
            if any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used")) and i + 1 < retries:
                sleep(wait)
                continue
            break
    busy = any(w in str(last).lower() for w in ("lock", "busy", "conflicting", "being used"))
    raise IntradayError("another program has the database open (the workspace, or another script)." if busy else f"the database could not be opened ({type(last).__name__}: {str(last)[:100]}).")


def read_used(db, day: date, retries: int = 3, wait: float = 2.0, sleep=time.sleep):
    """Today's call total from api_calls_daily (read only), or None when it can not be read."""
    if db is None or not Path(db).exists():
        return None
    try:
        con = _connect(db, True, retries, wait, sleep)
    except IntradayError:
        return None
    try:
        rows = con.execute("SELECT calls FROM api_calls_daily WHERE CAST(day AS VARCHAR) = ?", [day.isoformat()]).fetchall()
        return int(rows[0][0]) if rows else 0
    except Exception:                                                   # noqa: BLE001
        return None
    finally:
        con.close()


def settle(db, ddir: Path, day: date, retries: int = 3, wait: float = 2.0, sleep=time.sleep) -> tuple:
    """Add the calls this tool made today and has not yet reported to api_calls_daily, in ONE transaction. Returns (calls added, message). If the database is busy nothing is lost: run it again later."""
    total, done = calls_in_events(ddir), read_settled(ddir)
    pending = total - done
    if pending <= 0:
        return 0, "nothing to add: every call is already in the database's daily count."
    if db is None or not Path(db).exists():
        return 0, f"{pending} call(s) not added: there is no database to add them to."
    try:
        con = _connect(db, False, retries, wait, sleep)
    except IntradayError as e:
        return 0, f"{pending} call(s) NOT added yet ({e} Close it and run:  python scripts/intraday.py settle)."
    try:
        con.execute("BEGIN TRANSACTION")
        rows = con.execute("SELECT calls FROM api_calls_daily WHERE CAST(day AS VARCHAR) = ?", [day.isoformat()]).fetchall()
        if rows:
            con.execute("UPDATE api_calls_daily SET calls = ? WHERE CAST(day AS VARCHAR) = ?", [int(rows[0][0]) + pending, day.isoformat()])
        else:
            con.execute("INSERT INTO api_calls_daily VALUES (?, ?)", [day, pending])
        con.execute("COMMIT")
    except Exception as e:                                              # noqa: BLE001
        try:
            con.execute("ROLLBACK")
        except Exception:                                               # noqa: BLE001
            pass
        return 0, f"{pending} call(s) NOT added ({type(e).__name__}: {str(e)[:80]}); the database was not changed."
    finally:
        con.close()
    (Path(ddir) / "settled.txt").write_text(str(total), encoding="utf-8")
    return pending, f"{pending} call(s) added to today's total in the database."


def expiries_from_db(db, codes, day: date, n: int, retries: int = 3, wait: float = 2.0, sleep=time.sleep) -> dict:
    """{code: [the nearest n expiries on or after `day`]} from the newest end-of-day chain stored."""
    if db is None or not Path(db).exists():
        raise IntradayError("there is no database to read the expiries from. Give them with --expiries \"NIFTY:2026-12-15,2026-12-22;CNXBAN:2026-12-29\".")
    con = _connect(db, True, retries, wait, sleep)
    try:
        rows = con.execute("SELECT stock_code, CAST(expiry_date AS VARCHAR) FROM option_chain_snapshots WHERE snapshot_label = 'eod' AND CAST(snapshot_date AS VARCHAR) = "
                           "(SELECT MAX(CAST(snapshot_date AS VARCHAR)) FROM option_chain_snapshots WHERE snapshot_label = 'eod') GROUP BY 1, 2").fetchall()
    except Exception as e:                                              # noqa: BLE001
        raise IntradayError(f"the expiries could not be read from option_chain_snapshots ({type(e).__name__}: {str(e)[:80]}). Give them with --expiries \"NIFTY:2026-12-15,2026-12-22;CNXBAN:2026-12-29\".")
    finally:
        con.close()
    found = {}
    for code, txt in rows:
        d = parse_expiry(txt)
        if d is not None and d >= day:
            found.setdefault(str(code).upper(), set()).add(d)
    return {c.upper(): sorted(found.get(c.upper(), []))[:n] for c in codes}


def parse_expiries_arg(text: str) -> dict:
    """'NIFTY:2026-12-15,2026-12-22;CNXBAN:2026-12-29' -> {'NIFTY': [dates], 'CNXBAN': [dates]}."""
    out = {}
    for part in [p for p in str(text or "").split(";") if p.strip()]:
        if ":" not in part:
            raise IntradayError(f"--expiries: '{part}' needs the form CODE:date,date (for example NIFTY:2026-12-15,2026-12-22).")
        code, dates = part.split(":", 1)
        ds = []
        for t in [x for x in dates.split(",") if x.strip()]:
            d = parse_day(t.strip())
            if d is None or not re.match(r"^\d{4}-\d{2}-\d{2}$", t.strip()):
                raise IntradayError(f"--expiries: '{t.strip()}' is not a date like 2026-12-15.")
            ds.append(d)
        if not ds:
            raise IntradayError(f"--expiries: no dates for {code.strip().upper()}.")
        out[code.strip().upper()] = sorted(set(ds))
    return out


# ================================================================ the polling loop
class Clock:
    def now(self) -> datetime:
        return datetime.now()

    def sleep(self, seconds: float):
        time.sleep(max(0.0, seconds))


@dataclass
class Config:
    data: Path
    day: date
    underlyings: list
    expiries: dict
    every: int = DEFAULT_EVERY
    allowance: int = 0
    frozen_stop: int = FROZEN_STOP
    fail_stop: int = FAIL_STOP


@dataclass
class RunResult:
    reason: str = "complete"
    polls: int = 0
    stored: int = 0
    failed: int = 0
    calls: int = 0
    gaps: int = 0
    last_poll: datetime | None = None
    notes: list = field(default_factory=list)


class Poller:
    def __init__(self, client, cfg: Config, clock, say=print):
        self.client, self.cfg, self.clock, self.say = client, cfg, clock, say
        self.ddir = day_dir(cfg.data, cfg.day)
        self.res = RunResult()
        self.prev_fp, self.prev_spot = {}, {}
        self.frozen_polls = self.failed_polls = 0

    def chains(self):
        return [(c, e) for c in self.cfg.underlyings for e in self.cfg.expiries[c]]

    def poll(self, slot: datetime):
        """One poll. Returns a stop reason or None."""
        cfg, res = self.cfg, self.res
        at = self.clock.now()
        stamp, stored, sums, fps, stop = at.strftime("%H%M%S"), [], [], {}, None
        for code, exp in self.chains():
            if res.calls + CALLS_PER_CHAIN > cfg.allowance:
                stop = "budget"
                break
            before, raws = res.calls, {}
            try:
                for side, right in (("CE", "call"), ("PE", "put")):
                    res.calls += 1
                    raws[side] = self.client.option_chain(stock_code=code, expiry_date=exp, right=right)
            except SessionExpired:
                log_event(self.ddir, kind="chain", status="failed", underlying=code, expiry=exp.isoformat(), calls=res.calls - before, note="session expired")
                stop = "session"
                break
            except DailyLimitReached:
                log_event(self.ddir, kind="chain", status="failed", underlying=code, expiry=exp.isoformat(), calls=res.calls - before, note="daily limit reached")
                stop = "daily_limit"
                break
            except BreezeError as e:
                res.failed += 1
                log_event(self.ddir, kind="chain", status="failed", underlying=code, expiry=exp.isoformat(), calls=res.calls - before, note=str(e)[:120])
                continue
            chain, notes, hard = build_chain(raws, code, exp, at)
            if chain is None:
                res.failed += 1
                log_event(self.ddir, kind="chain", status="failed", underlying=code, expiry=exp.isoformat(), calls=res.calls - before, note=hard)
                continue
            summ = summarise(chain, notes + self._jump_note(code, exp, chain))
            stored.append(chain)
            sums.append(summ)
            fps[(code, exp)] = fingerprint(chain)
            res.stored += 1
            log_event(self.ddir, kind="chain", status="ok", underlying=code, expiry=exp.isoformat(), calls=res.calls - before, rows=len(chain), quality=summ["quality"])
        if stored:
            self.ddir.mkdir(parents=True, exist_ok=True)
            atomic_parquet(pd.concat(stored, ignore_index=True), self.ddir / f"chain_{stamp}.parquet")
            atomic_parquet(pd.DataFrame(sums, columns=SUMMARY_COLUMNS), self.ddir / f"summary_{stamp}.parquet")
            res.polls += 1
            res.last_poll = at
            self.failed_polls = 0
            log_event(self.ddir, kind="poll", slot=slot.strftime("%H:%M"), stored=len(stored), spots={s["underlying"]: s["spot"] for s in sums})
            self.say("  " + at.strftime("%H:%M") + "  " + "   ".join(self._brief(s) for s in sums) + f"   | calls {res.calls}/{cfg.allowance}")
            all_frozen = all(k in self.prev_fp and self.prev_fp[k] == v for k, v in fps.items())
            self.frozen_polls = self.frozen_polls + 1 if all_frozen else 0
            self.prev_fp.update(fps)
            if stop is None and self.frozen_polls >= cfg.frozen_stop:
                stop = "frozen"
        elif stop is None:
            self.failed_polls += 1
            self.say(f"  {at:%H:%M}  no chain could be stored this time ({self.failed_polls} in a row)")
            if self.failed_polls >= cfg.fail_stop:
                stop = "errors"
        return stop

    def _jump_note(self, code, exp, chain) -> list:
        spots = chain["n_spot"].dropna()
        spots = spots[spots > 0]
        if not len(spots):
            return []
        spot, prev, note = float(spots.median()), self.prev_spot.get(code), []
        if prev and abs(spot / prev - 1) * 100 > SPOT_JUMP_PCT:
            note.append(f"spot moved {abs(spot / prev - 1) * 100:.1f}% since the last poll")
        self.prev_spot[code] = spot
        return note

    @staticmethod
    def _brief(s) -> str:
        spot = "?" if s["spot"] is None else f"{s['spot']:,.0f}"
        pcr = "?" if s["pcr"] is None else f"{s['pcr']:.2f}"
        return f"{s['underlying']} {s['expiry'][5:]} {spot} PCR {pcr}"

    def run(self) -> RunResult:
        cfg, res, clock = self.cfg, self.res, self.clock
        self.ddir.mkdir(parents=True, exist_ok=True)
        log_event(self.ddir, kind="start", every=cfg.every, underlyings=cfg.underlyings, expiries={c: [d.isoformat() for d in v] for c, v in cfg.expiries.items()}, allowance=cfg.allowance)
        taken = {e.get("slot") for e in read_events(self.ddir) if e.get("kind") == "poll"}          # slots an earlier run today already collected: a restart does not repeat them and does not call them gaps
        pending = [t for t in slot_times(cfg.day, cfg.every) if t.strftime("%H:%M") not in taken]
        try:
            while pending:
                now = clock.now()
                late = [s for s in pending if s < now - GRACE]
                if late:
                    res.gaps += len(late)
                    pending = pending[len(late):]
                    log_event(self.ddir, kind="gap", first=late[0].strftime("%H:%M"), last=late[-1].strftime("%H:%M"), slots=len(late))
                    self.say(f"  gap: {len(late)} poll time(s) from {late[0]:%H:%M} to {late[-1]:%H:%M} were missed (late start, or the laptop slept) and are not filled in")
                    if not pending:
                        break
                wait = (pending[0] - clock.now()).total_seconds()
                if wait > 0:
                    clock.sleep(wait)
                slot = pending.pop(0)
                stop = self.poll(slot)
                if stop:
                    res.reason = stop
                    break
        except KeyboardInterrupt:
            res.reason = "interrupted"
        log_event(self.ddir, kind="stop", reason=res.reason, polls=res.polls, calls=res.calls)
        return res


# ================================================================ the client
def make_client(spec=None):
    """The logged-in Breeze client. With --client-factory module:function that function is called with no arguments; otherwise the usual entry points of core.breeze_client are tried."""
    if spec:
        if ":" not in spec:
            raise ClientError("--client-factory must look like module:function, for example core.breeze_client:connect")
        mod, fn = spec.split(":", 1)
        try:
            fn_obj = getattr(importlib.import_module(mod), fn)
        except (ImportError, AttributeError) as e:
            raise ClientError(f"--client-factory {spec} could not be loaded ({type(e).__name__}: {str(e)[:100]}).")
    else:
        try:
            bc = importlib.import_module("core.breeze_client")
        except ImportError as e:
            raise ClientError(f"core/breeze_client.py could not be imported ({e}). Run this from the project, in the environment your other scripts use.")
        fn_obj = next((getattr(bc, n) for n in CLIENT_NAMES if callable(getattr(bc, n, None))), None)
        if fn_obj is None:
            names = ", ".join(n for n in dir(bc) if not n.startswith("_")) or "(nothing)"
            raise ClientError("this tool could not find your login in core/breeze_client.py. It offers: " + names + ". Run it again with  --client-factory core.breeze_client:<the function that logs in and returns the client>")
    try:
        client = fn_obj()
    except TypeError as e:
        sig = ""
        try:
            sig = " (it is " + fn_obj.__name__ + str(inspect.signature(fn_obj)) + ")"
        except (TypeError, ValueError):
            pass
        raise ClientError(f"the login function needs arguments this tool does not know{sig}: {str(e)[:100]}. Point --client-factory at a function that takes none.")
    if not hasattr(client, "option_chain"):
        raise ClientError(f"what the login returned ({type(client).__name__}) has no option_chain method, so it is not the Breeze client. Use --client-factory.")
    return client


# ================================================================ commands
def describe_plan(plan: Plan, cfg_every: int, n_chains: int, say):
    used = "could not be read (0 is assumed; the reserve still protects your routines)" if plan.used is None else f"{plan.used:,}"
    say(f"Budget: calls used today so far {used}; {RESERVE_CALLS:,} are kept for the evening and morning routines; this run may use {plan.allowance:,}.")
    say(f"Cost: {n_chains} chain(s) x {CALLS_PER_CHAIN} calls = {plan.per_poll} calls a poll, every {cfg_every} minutes; a whole session would be {plan.full_day_calls:,} calls.")
    if plan.covers:
        say(f"That covers the {plan.slots_left} poll(s) left today.")
    else:
        when = f" and run out at about {fmt_t(plan.runs_out_at)}" if plan.runs_out_at else ""
        say(f"WARNING: that covers only {plan.polls_possible} of the {plan.slots_left} poll(s) left today{when}. Use a longer --every, fewer expiries or fewer underlyings to cover the whole session.")


def resolve_expiries(args, cfg_codes, day, db, say) -> dict:
    if args.expiries:
        given = parse_expiries_arg(args.expiries)
        missing = [c for c in cfg_codes if c not in given]
        if missing:
            raise IntradayError(f"--expiries has no dates for {', '.join(missing)}.")
        return {c: given[c] for c in cfg_codes}
    found = expiries_from_db(db, cfg_codes, day, args.n_expiries)
    for c in cfg_codes:
        if not found[c]:
            raise IntradayError(f"no expiry on or after {day} is known for {c} (the stored end-of-day chain has none). Give them with --expiries \"{c}:2026-12-15,2026-12-22\".")
        if len(found[c]) < args.n_expiries:
            say(f"note: only {len(found[c])} expiry date(s) are known for {c} from the stored chain (a newer one appears after the next evening chain run); use --expiries to add it.")
    return found


def cmd_run(args, data: Path, db, clock, say, client_factory=None, dry=False) -> int:
    now = clock.now()
    day = now.date()
    codes = [c.strip().upper() for c in args.underlyings.split(",") if c.strip()]
    if not codes:
        say("STOP: --underlyings is empty.")
        return 1
    if now.weekday() >= 5 and not args.force:
        say(f"Today is {now:%A}: the market is closed, so there is nothing to poll. Nothing was run (add --force to run anyway).")
        return 0
    if not any(s >= now - GRACE for s in slot_times(day, args.every)):
        say(f"It is {now:%H:%M}: the session ended at {CLOSE[0]}:{CLOSE[1]}. Nothing was run.")
        return 0
    try:
        expiries = resolve_expiries(args, codes, day, db, say)
    except IntradayError as e:
        say(f"STOP: {e}")
        return 1
    used = read_used(db, day)
    unsettled = max(0, calls_in_events(day_dir(data, day)) - read_settled(day_dir(data, day)))
    plan = make_plan(None if used is None else used + unsettled, sum(len(expiries[c]) for c in codes), args.every, day, now, max_calls=args.max_calls)
    say(f"Intraday poll, {now:%a %d %b %Y %H:%M}: " + "; ".join(f"{c} expiries {', '.join(d.isoformat() for d in expiries[c])}" for c in codes))
    describe_plan(plan, args.every, sum(len(expiries[c]) for c in codes), say)
    if plan.allowance < plan.per_poll:
        say("STOP: the budget does not allow even one poll today. Nothing was run. (--max-calls and the 5,000-a-day limit with the routines' reserve decide this.)")
        return 1
    if dry:
        say("\nNothing was run (plan only).")
        return 0
    try:
        client = (client_factory or (lambda: make_client(args.client_factory)))()
    except ClientError as e:
        say(f"STOP: {e}")
        return 1
    except Exception as e:                                              # noqa: BLE001 - a login that failed (wrong key, no network)
        say(f"STOP: the login failed ({type(e).__name__}: {str(e)[:120]}). Nothing was collected.")
        return 1
    cfg = Config(data=data, day=day, underlyings=codes, expiries=expiries, every=args.every, allowance=plan.allowance, frozen_stop=args.frozen_polls, fail_stop=FAIL_STOP)
    say(f"\nLogged in. {'Waiting for the open at 09:15' if now < datetime.combine(day, dtime(*OPEN)) else 'Polling'}. Press Ctrl+C to stop; what is collected is kept.\n")
    res = Poller(client, cfg, clock, say).run()
    ddir = day_dir(data, day)
    if res.reason != "interrupted":
        say("\nMerging the day's files ...")
        consolidate(ddir, say)
    added, msg = settle(db, ddir, day)
    say(f"\nStopped: {STOP_TEXT.get(res.reason, res.reason)}. Polls stored: {res.polls}; chains stored {res.stored}, failed {res.failed}; calls this run {res.calls}; gaps {res.gaps}.\n{msg}")
    return EXIT_CODES.get(res.reason, 1)


STOP_TEXT = {"complete": "the session is over (15:30)", "budget": "the call budget for this run is used up", "frozen": "every chain was identical for several polls in a row: an exchange holiday, or Breeze is serving old figures",
             "session": "your Breeze session key is no longer valid: log in again and start this again (what was collected is kept)", "daily_limit": "Breeze's daily call limit was reached",
             "errors": "no chain could be stored for several polls in a row", "interrupted": "Ctrl+C"}
EXIT_CODES = {"complete": 0, "budget": 2, "frozen": 2, "session": 1, "daily_limit": 1, "errors": 1, "interrupted": 130}


def cmd_status(args, data: Path, day: date, say) -> int:
    ddir = day_dir(data, day)
    ev = read_events(ddir)
    chains, summ = load_day(data, day)
    if not ev and not len(summ):
        say(f"Nothing is recorded for {day:%a %d %b %Y} in {ddir}.")
        return 0
    polled = sorted(set(summ["polled_at"])) if len(summ) else []
    say(f"Intraday data for {day:%a %d %b %Y} ({ddir}):")
    say(f"  polls stored: {len(polled)}" + (f", first {polled[0][11:16]}, last {polled[-1][11:16]}" if polled else ""))
    gaps = [e for e in ev if e.get("kind") == "gap"]
    for g in gaps:
        say(f"  gap: {g.get('slots')} poll time(s) {g.get('first')} to {g.get('last')} were missed")
    stops = [e for e in ev if e.get("kind") == "stop"]
    if stops:
        say(f"  last run stopped: {STOP_TEXT.get(stops[-1].get('reason'), stops[-1].get('reason'))} (at {str(stops[-1].get('t'))[11:16]})")
    failed = sum(1 for e in ev if e.get("kind") == "chain" and e.get("status") == "failed")
    total, done = calls_in_events(ddir), read_settled(ddir)
    say(f"  chains stored {sum(1 for e in ev if e.get('kind') == 'chain' and e.get('status') == 'ok')}, failed {failed}; calls used {total:,} ({total - done:,} not yet added to the database's daily count)")
    say(f"  files: {len(spool_files(ddir, 'chain'))} small + " + ("merged file present" if (ddir / "chains.parquet").exists() else "no merged file yet"))
    if len(summ):
        last = summ[summ["polled_at"] == polled[-1]]
        say("  latest figures:")
        for _, r in last.iterrows():
            f = lambda v, fmt: "?" if v is None or pd.isna(v) else format(v, fmt)
            say(f"    {r['underlying']} exp {r['expiry']}: spot {f(r['spot'], ',.1f')} | PCR {f(r['pcr'], '.2f')} | resistance (most call OI) {f(r['max_call_oi_strike'], ',.0f')} | support (most put OI) {f(r['max_put_oi_strike'], ',.0f')} | ATM straddle {f(r['straddle'], ',.1f')} | quality: {r['quality']}")
    return 0


def cmd_probe(args, data: Path, db, clock, say, client_factory=None) -> int:
    now = clock.now()
    day = now.date()
    codes = [c.strip().upper() for c in args.underlyings.split(",") if c.strip()]
    try:
        expiries = resolve_expiries(args, codes[:1], day, db, say)
        client = (client_factory or (lambda: make_client(args.client_factory)))()
    except (IntradayError, ClientError) as e:
        say(f"STOP: {e}")
        return 1
    except Exception as e:                                              # noqa: BLE001
        say(f"STOP: the login failed ({type(e).__name__}: {str(e)[:120]}). Nothing was collected.")
        return 1
    code, exp = codes[0], expiries[codes[0]][0]
    ddir = day_dir(data, day)
    calls, raws = 0, {}
    try:
        for side, right in (("CE", "call"), ("PE", "put")):
            calls += 1
            raws[side] = client.option_chain(stock_code=code, expiry_date=exp, right=right)
    except Exception as e:                                              # noqa: BLE001
        log_event(ddir, kind="probe", calls=calls, note=f"failed: {type(e).__name__}")
        say(f"STOP: the chain could not be fetched ({type(e).__name__}: {str(e)[:120]}).")
        return 1
    log_event(ddir, kind="probe", calls=calls, underlying=code, expiry=exp.isoformat())
    out_dir = Path(data) / "intraday" / "probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    say(f"Probe: {code} expiry {exp} ({calls} calls). Breeze returned:")
    for side in ("CE", "PE"):
        raw = raws[side]
        say(f"\n  {side} side: {len(raw)} rows, {len(raw.columns)} columns")
        if len(raw):
            say("  columns: " + ", ".join(f"{c} ({raw[c].dtype})" for c in raw.columns))
            cols = find_columns(raw)
            say("  recognised as: " + ", ".join(f"{k} = {v or 'NOT FOUND'}" for k, v in cols.items()))
            say("  first row: " + json.dumps({k: (None if pd.isna(v) else str(v)) for k, v in raw.iloc[0].items()}, default=str)[:900])
            atomic_parquet(raw.astype(str), out_dir / f"probe_{now:%Y%m%d_%H%M%S}_{side}.parquet")
    chain, notes, hard = build_chain(raws, code, exp, now)
    if chain is None:
        say(f"\n  This chain would NOT be stored: {hard}")
    else:
        s = summarise(chain, notes)
        say("\n  This chain would be stored. Its summary line: " + json.dumps({k: (None if v is None or (isinstance(v, float) and pd.isna(v)) else v) for k, v in s.items()}, default=str))
    say(f"\nRaw copies saved in {out_dir}. Please send me the 'columns', 'recognised as' and 'first row' lines above (they are market data, not secrets).")
    return 0


def main(argv=None, out=None, clock=None, client_factory=None) -> int:
    ap = argparse.ArgumentParser(description="The intraday option-chain poller. See the top of this file.")
    ap.add_argument("command", choices=["run", "plan", "status", "probe", "consolidate", "settle"])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--day", default=None, help="status, consolidate, settle: the day, YYYY-MM-DD (default today)")
    ap.add_argument("--underlyings", default=",".join(DEFAULT_UNDERLYINGS))
    ap.add_argument("--expiries", default=None)
    ap.add_argument("--n-expiries", type=int, default=DEFAULT_N_EXPIRIES)
    ap.add_argument("--every", type=int, default=DEFAULT_EVERY, help="minutes between polls (default 3)")
    ap.add_argument("--max-calls", type=int, default=None)
    ap.add_argument("--frozen-polls", type=int, default=FROZEN_STOP)
    ap.add_argument("--client-factory", default=None)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    say = (lambda s="": (sys.stdout.write(s + "\n"), sys.stdout.flush())) if out is None else (lambda s="": out(s + "\n"))
    if out is None:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except Exception:                                            # noqa: BLE001
                pass
    clock = clock or Clock()
    if args.every < 1 or args.n_expiries < 1 or args.frozen_polls < 1 or (args.max_calls is not None and args.max_calls < 1):
        say("STOP: --every, --n-expiries, --frozen-polls and --max-calls must be at least 1.")
        return 1
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    db = Path(args.db) if args.db else None
    if db is None:
        db = data / "bzw.duckdb"
        if not args.data:
            try:
                from core import settings                                # noqa: PLC0415
                db = Path(settings.DB_PATH)
            except Exception:                                            # noqa: BLE001
                pass
    day = parse_day(args.day) if args.day else clock.now().date()
    if day is None:
        say("STOP: --day must look like 2026-12-11")
        return 1
    if args.command in ("run", "plan"):
        return cmd_run(args, data, db, clock, say, client_factory, dry=(args.command == "plan"))
    if args.command == "status":
        return cmd_status(args, data, day, say)
    if args.command == "probe":
        return cmd_probe(args, data, db, clock, say, client_factory)
    ddir = day_dir(data, day)
    if args.command == "consolidate":
        r = consolidate(ddir, say)
        say(f"Merged {r['merged']} small file(s); deleted {r['deleted']} after checking the merged files." if r["merged"] else "Nothing to merge.")
        return 0
    added, msg = settle(db, ddir, day)
    say(msg)
    return 0 if (added or "NOT added" not in msg) else 1


if __name__ == "__main__":
    raise SystemExit(main())
