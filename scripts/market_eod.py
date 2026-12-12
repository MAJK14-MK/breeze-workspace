"""Step 33: India VIX and the market_eod table (roadmap: NIFTY trend, India VIX, breadth), kept in two small files that the F&O pages and the Strategy Desk read.

  python scripts/market_eod.py vix       fetch India VIX's daily history from Breeze (stock code INDVIX) and save it to data/market/indiavix.parquet. ONE request to Breeze for the login's session plus
                                         one for the history; it uses the session key from .streamlit/secrets.toml like your other scripts. Run it once (it fetches 2 years), then it only tops up.
  python scripts/market_eod.py build     work out data/market/market_eod.parquet from the daily candles in your database (read-only) and the saved VIX. Makes no Breeze call.
  python scripts/market_eod.py status    what is saved and how fresh it is. Reads files only.

Options: --years N (vix: how far back, default 2, at most 3) | --data FOLDER | --db FILE | --dry-run (vix: show what would be fetched and saved, fetch nothing).
Nothing here places an order. The VIX request goes through scripts/breeze_factory.py (BreezeClient.from_secrets().connect()), without a database connection, so no database is held open.
Exit codes: 0 fine | 1 a problem the user must see (no session key, Breeze refused, nothing could be read).
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from core import market_eod as M

VIX_CODE, MAX_YEARS = "INDVIX", 3


def atomic_parquet(df: pd.DataFrame, path: Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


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


def cmd_vix(args, data: Path, out, client_factory=None, now=None) -> int:
    now = now or datetime.now()
    years = min(max(args.years, 1), MAX_YEARS)
    have = M.read_vix(data)
    start = now - timedelta(days=365 * years)
    if len(have):
        start = max(start, have["date"].max().to_pydatetime() - timedelta(days=7))      # top up: a week of overlap so a corrected day is replaced
    out(f"India VIX ({VIX_CODE}): {'saved up to ' + have['date'].max().strftime('%d %b %Y') + ', ' if len(have) else 'nothing saved yet, '}will fetch {start:%d %b %Y} to {now:%d %b %Y}.")
    if args.dry_run:
        out("Dry run: nothing was fetched and nothing was saved.")
        return 0
    try:
        client = (client_factory or _default_factory)()
    except Exception as e:                                           # noqa: BLE001 - core.breeze_client's own errors carry a safe message; anything else is named by type only
        text = str(e) if type(e).__module__ == "core.breeze_client" else type(e).__name__
        out(f"STOP: {text}")
        return 1
    try:
        raw = client.historical(interval="1day", from_date=start, to_date=now, stock_code=VIX_CODE, exchange_code="NSE", product_type="cash")
    except Exception as e:                                           # noqa: BLE001
        text = str(e) if type(e).__module__ == "core.breeze_client" else type(e).__name__
        out(f"STOP: the history could not be fetched ({text}).")
        return 1
    if raw is None or not len(raw):
        out(f"STOP: Breeze returned no rows for {VIX_CODE}. India VIX may not be offered under this code for your account; nothing was saved.")
        return 1
    try:
        new = M.parse_vix_rows(raw)
    except M.MarketError as e:
        out(f"STOP: {e} Nothing was saved.")
        return 1
    if not len(new):
        out("STOP: none of Breeze's rows could be read as a date and a close above zero. Nothing was saved.")
        return 1
    merged = M.merge_vix(have if len(have) else None, new)
    atomic_parquet(merged, data / M.VIX_FILE)
    last = merged.iloc[-1]
    out(f"Saved {len(merged):,} days of India VIX to {data / M.VIX_FILE} ({len(new):,} fetched). Latest: {last['close']:.2f} on {last['date']:%a %d %b %Y}.")
    return 0


def _default_factory():
    import breeze_factory
    return breeze_factory.make()


def cmd_build(args, data: Path, db: Path, out) -> int:
    from core import fno_data as FD
    try:
        con = FD.open_ro(db)
    except FD.DataError as e:
        out(f"STOP: {e}")
        return 1
    try:
        candles, rep = FD.load_candles(con)
    except Exception as e:                                           # noqa: BLE001
        out(f"STOP: the candles could not be read ({type(e).__name__}: {str(e)[:100]}).")
        return 1
    finally:
        con.close()
    if not len(candles):
        out("STOP: there are no daily candles in the database. Nothing was built.")
        return 1
    table = M.build_market_eod(candles, M.read_vix(data))
    if not len(table):
        out("STOP: the database has no daily candles for NIFTY, so the market table can not be built.")
        return 1
    atomic_parquet(table, data / M.EOD_FILE)
    last = table.iloc[-1]
    vix = "no VIX saved yet (run: python scripts/market_eod.py vix)" if pd.isna(last["vix"]) else f"India VIX {last['vix']:.2f}"
    br = "?" if pd.isna(last["breadth"]) else f"{last['breadth'] * 100:.0f}%"
    out(f"Built {len(table):,} days to {data / M.EOD_FILE}. Latest {last['date']:%a %d %b %Y}: NIFTY {last['nifty_close']:,.1f}, regime {str(last['regime']).replace('_', ' ')}, breadth {br}, {vix}.")
    return 0


def cmd_status(args, data: Path, out) -> int:
    v = M.read_vix(data)
    out("India VIX:   " + (f"{len(v):,} days, {v['date'].min():%d %b %Y} to {v['date'].max():%d %b %Y}, latest {v.iloc[-1]['close']:.2f}" if len(v) else "nothing saved (run: python scripts/market_eod.py vix)"))
    try:
        e = pd.read_parquet(data / M.EOD_FILE)
        out(f"market_eod:  {len(e):,} days, newest {pd.to_datetime(e['date']).max():%d %b %Y}")
    except Exception:                                                # noqa: BLE001
        out("market_eod:  not built yet (run: python scripts/market_eod.py build)")
    return 0


def main(argv=None, out=print, client_factory=None, now=None) -> int:
    ap = argparse.ArgumentParser(description="India VIX and the market_eod table. See the top of this file.")
    ap.add_argument("command", choices=["vix", "build", "status"])
    ap.add_argument("--years", type=int, default=2)
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    data, db = resolve(args)
    if args.command == "vix":
        return cmd_vix(args, data, out, client_factory, now)
    if args.command == "build":
        return cmd_build(args, data, db, out)
    return cmd_status(args, data, out)


if __name__ == "__main__":
    raise SystemExit(main())
