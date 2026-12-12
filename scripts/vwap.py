"""Step 35: the VWAP of the index futures, fetched once after the close and saved (roadmap Phase 4: 'VWAP'). Why a future: an index has no volume and neither do the option chains, so the near-month future is
used (see core/vwap.py). This script is SEPARATE from the intraday poller: it never touches it, and it runs after the close, so it can not disturb a live session.

  python scripts/vwap.py fetch            fetch today's 1-minute bars of the near-month NIFTY and Bank Nifty (CNXBAN) futures and save them to data/vwap/<day>/<SYMBOL>.parquet. Run it after 15:40.
                                          Costs ONE request per symbol plus the login (3 calls in all, against Breeze's 100 a minute and 5,000 a day). The first line prints the columns Breeze returned: paste it
                                          to the chat if anything looks wrong.
  python scripts/vwap.py show             the saved days in numbers: bars, VWAP, close against it, how often the close crossed it (--day YYYY-MM-DD for one day)
  python scripts/vwap.py status           which days and symbols are saved

Options: --day YYYY-MM-DD (default: today) | --symbols NIFTY,CNXBAN | --expiry YYYY-MM-DD (instead of looking it up in your futures table) | --dry-run (fetch: show what would be requested, send nothing) |
--force (fetch: allow it before 15:40) | --data FOLDER | --db FILE.
THE NEAR-MONTH EXPIRY is read from your own futures_daily table (read-only): the earliest expiry on or after the day among the newest rows stored for that symbol. If it can not be found the script stops BEFORE logging
in and says to give --expiry.
It uses the session key from .streamlit/secrets.toml through scripts/breeze_factory.py, like the other scripts, and places no order. A day already saved is replaced only by a fuller fetch.
Exit codes: 0 fine | 1 a problem the user must see (a weekend, too early, no expiry, no session key, Breeze refused or returned nothing, unusable columns).
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from core import vwap as V

SYMBOLS = ("NIFTY", "CNXBAN")
READY_AFTER = (15, 40)
LOOKBACK_DAYS = 70


def resolve(args) -> tuple:
    data = Path(args.data) if args.data else ROOT / "data"
    db = Path(args.db) if args.db else data / "bzw.duckdb"
    if not args.db and not args.data:
        try:
            from core import settings                                # noqa: PLC0415
            db = Path(settings.DB_PATH)
        except Exception:                                            # noqa: BLE001
            pass
    return data, db


def near_month_expiry(db, symbol: str, day) -> date | None:
    """The near-month expiry of `symbol` as the futures table shows it: among the newest rows on or before `day`, the earliest expiry on or after `day`. None when the table has no such row. Raises
    core.fno_data.DataError (with a plain message) when the database can not be read."""
    from core import fno_data as FD
    day = pd.Timestamp(day).normalize()
    con = FD.open_ro(db)
    try:
        fut, _ = FD.load_futures(con, since=(day - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d"))
    finally:
        con.close()
    rows = fut[(fut["symbol"] == symbol) & (fut["date"] <= day)]
    if not len(rows):
        return None
    newest = rows[rows["date"] == rows["date"].max()]
    ahead = newest[newest["expiry"] >= day]["expiry"]
    return pd.Timestamp(ahead.min()).date() if len(ahead) else None


def _default_factory():
    import breeze_factory
    return breeze_factory.make()


def _safe_text(e: Exception) -> str:
    """core.breeze_client's own errors carry a message that never holds a secret; any other error is named by its type only."""
    return str(e) if type(e).__module__ == "core.breeze_client" else type(e).__name__


def describe(symbol: str, expiry, s: dict, cumulative: bool, notes: list) -> str:
    where = "?" if s["position"] == "unknown" else {"above": "above", "below": "below", "at": "at"}[s["position"]]
    pct = "" if s["position"] == "unknown" else f" ({s['close_vs_vwap_pct']:+.2f}%)"
    text = (f"{symbol} (expiry {pd.Timestamp(expiry):%d %b %Y}): {s['bars']} bars, VWAP {s['vwap']:,.2f}, close {s['close']:,.2f} {where} it{pct}, closed above the running VWAP {s['above_share'] * 100:.0f}% of the minutes, "
            f"crossed it {s['crosses']} time(s), volume {s['volume']:,.0f}.")
    if cumulative:
        text += " (Breeze's volume looked like a running total and was turned into per-minute volume.)"
    return text + ("" if not notes else " Note: " + " ".join(notes))


def cmd_fetch(args, data: Path, db: Path, out, client_factory=None, now=None, expiry_lookup=None) -> int:
    now = now or datetime.now()
    today = now.date()
    day = date.fromisoformat(args.day) if args.day else today
    if day.weekday() >= 5:
        out(f"STOP: {day:%a %d %b %Y} is a weekend: there was no session.")
        return 1
    if day > today:
        out(f"STOP: {day:%a %d %b %Y} is in the future.")
        return 1
    if day == today and (now.hour, now.minute) < READY_AFTER and not args.force:
        out(f"STOP: the session is not over (it is {now:%H:%M}). Run this after {READY_AFTER[0]}:{READY_AFTER[1]:02d} (or add --force to save what is there so far).")
        return 1
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        out("STOP: no symbols were given.")
        return 1
    lookup = expiry_lookup or near_month_expiry
    plan = {}
    for sym in symbols:
        if args.expiry:
            plan[sym] = date.fromisoformat(args.expiry)
            continue
        try:
            exp = lookup(db, sym, day)
        except Exception as e:                                       # noqa: BLE001 - DataError carries a plain message; anything else is named by its type
            out(f"STOP: the near-month expiry of {sym} could not be read from your futures table ({str(e) if type(e).__name__ == 'DataError' else type(e).__name__}). Give it with --expiry YYYY-MM-DD.")
            return 1
        if exp is None:
            out(f"STOP: no future of {sym} is stored on or before {day:%d %b %Y} with an expiry on or after it, so the near-month contract is unknown. Give it with --expiry YYYY-MM-DD.")
            return 1
        plan[sym] = exp
    for sym, exp in plan.items():
        out(f"{sym}: near-month future, expiry {exp:%a %d %b %Y}, bars of {day:%a %d %b %Y}.")
    if args.dry_run:
        out(f"Dry run: {len(plan)} request(s) would be sent (plus the login). Nothing was fetched and nothing was saved.")
        return 0
    try:
        client = (client_factory or _default_factory)()
    except Exception as e:                                           # noqa: BLE001
        out(f"STOP: {_safe_text(e)}")
        return 1
    problems, first = 0, True
    for sym, exp in plan.items():
        try:
            raw = client.historical(interval="1minute", from_date=datetime(day.year, day.month, day.day), to_date=datetime(day.year, day.month, day.day) + timedelta(days=1), stock_code=sym,
                                    exchange_code="NFO", product_type="futures", expiry_date=datetime.combine(exp, time()))
        except Exception as e:                                       # noqa: BLE001
            out(f"{sym}: the bars could not be fetched ({_safe_text(e)}).")
            problems += 1
            if type(e).__name__ == "SessionExpired":
                break
            continue
        if raw is None or not len(raw):
            out(f"{sym}: Breeze returned no rows for {day:%d %b %Y}. If the market was open, the future may not be offered under this code or expiry. Nothing was saved.")
            problems += 1
            continue
        if first:
            out("Breeze's columns: " + ", ".join(map(str, raw.columns)))
            first = False
        try:
            bars = V.session_bars(V.parse_minute_rows(raw), day)
        except V.VwapError as e:
            out(f"{sym}: {e} Nothing was saved.")
            problems += 1
            continue
        if not len(bars):
            out(f"{sym}: none of the {len(raw)} rows Breeze returned falls inside the 09:15 to 15:30 session of {day:%d %b %Y}. Nothing was saved.")
            problems += 1
            continue
        bars, cumulative = V.fix_cumulative_volume(bars)
        notes = V.quality(bars)
        s = V.summarize(bars)
        if s["vwap"] != s["vwap"]:
            out(f"{sym}: {s['bars']} bars but no volume in any of them, so there is no VWAP. Nothing was saved.")
            problems += 1
            continue
        status, path = V.write_bars(data, day, sym, bars)
        out(describe(sym, exp, s, cumulative, notes) + (f" Saved to {path}." if status == "written" else f" A fuller fetch of that day is already saved at {path}, so it was kept."))
    if hasattr(client, "summary"):
        out(client.summary())
    return 1 if problems else 0


def cmd_show(args, data: Path, out) -> int:
    days = V.list_days(data)
    if args.day:
        days = [d for d in days if d == pd.Timestamp(args.day)]
    if not days:
        out("No VWAP days are saved" + (f" for {args.day}" if args.day else "") + ". Run (after 15:40):  python scripts/vwap.py fetch")
        return 0
    for d in days[:10]:
        for sym in V.list_symbols(data, d):
            bars = V.read_bars(data, d, sym)
            if not len(bars):
                out(f"{d:%a %d %b %Y} {sym}: the file could not be read.")
                continue
            s = V.summarize(bars)
            out(f"{d:%a %d %b %Y} {sym}: {s['bars']} bars, VWAP {s['vwap']:,.2f}, close {s['close']:,.2f} ({s['close_vs_vwap_pct']:+.2f}% {s['position']} it), crossed {s['crosses']} time(s), above {s['above_share'] * 100:.0f}% of the minutes.")
    return 0


def cmd_status(data: Path, out) -> int:
    days = V.list_days(data)
    if not days:
        out("Nothing saved yet. Run (after 15:40):  python scripts/vwap.py fetch")
        return 0
    out(f"{len(days)} day(s) saved, newest {days[0]:%a %d %b %Y}.")
    for d in days[:10]:
        out(f"  {d:%a %d %b %Y}: " + ", ".join(f"{s} ({len(V.read_bars(data, d, s))} bars)" for s in V.list_symbols(data, d)))
    return 0


def main(argv=None, out=print, client_factory=None, now=None, expiry_lookup=None) -> int:
    ap = argparse.ArgumentParser(description="VWAP of the index futures. See the top of this file.")
    ap.add_argument("command", choices=["fetch", "show", "status"])
    ap.add_argument("--day", default=None)
    ap.add_argument("--symbols", default=",".join(SYMBOLS))
    ap.add_argument("--expiry", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    args = ap.parse_args(argv)
    for name in ("day", "expiry"):
        v = getattr(args, name)
        if v:
            try:
                date.fromisoformat(v)
            except ValueError:
                out(f"STOP: --{name} must look like 2026-12-14 (year-month-day).")
                return 1
    data, db = resolve(args)
    if args.command == "fetch":
        return cmd_fetch(args, data, db, out, client_factory, now, expiry_lookup)
    if args.command == "show":
        return cmd_show(args, data, out)
    return cmd_status(data, out)


if __name__ == "__main__":
    raise SystemExit(main())
