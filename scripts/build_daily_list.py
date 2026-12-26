"""Step 45: choose which stocks get a NEW daily candle every morning (option A: liquid stocks daily, the rest weekly).

Writes config/daily_symbols.txt: every F&O stock and index, plus the most actively traded other NSE stocks (median daily turnover over the
last 20 sessions at or above --min-cr crore, at most --max-extra of them). The morning routine's candle step (download_history.py --scope daily)
reads this file; every other stock is brought up to date by the Saturday run (download_history.py --scope all).

READ-ONLY on the database and makes no Breeze calls. Run it once after the first full history download, then about once a month
(turnover changes). Close the workspace first (the database allows one program at a time).

  python scripts/build_daily_list.py                  # default: at least Rs 5 cr a day, at most 1,300 extra stocks
  python scripts/build_daily_list.py --min-cr 10      # stricter
  python scripts/build_daily_list.py --dry-run        # show the counts, write nothing
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "config" / "daily_symbols.txt"
SESSIONS = 20


def qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def columns(con, table: str) -> list:
    return [str(r[0]).lower() for r in con.execute(f"SELECT * FROM {table} LIMIT 0").description]


def pick(cols, *names):
    for n in names:
        if n in cols:
            return n
    return None


def turnover_table(con, since: str):
    """{stock_code: (median turnover in crore over the newest SESSIONS sessions, sessions seen, newest day)} from the daily candles."""
    import pandas as pd
    cols = columns(con, "candles_cash")
    c_close, c_vol = pick(cols, "close", "close_price", "ltp"), pick(cols, "volume", "vol", "total_volume")
    if not c_close or not c_vol:
        raise SystemExit(f"STOP: candles_cash has no close/volume column I recognise (columns: {', '.join(cols)}). Paste this line into the chat.")
    rows = con.execute(f"SELECT CAST(stock_code AS VARCHAR), SUBSTR(CAST(ts AS VARCHAR), 1, 10), {qi(c_close)}, {qi(c_vol)} FROM candles_cash "
                       f"WHERE CAST({qi('interval')} AS VARCHAR) = '1day' AND SUBSTR(CAST(ts AS VARCHAR), 1, 10) >= ?", [since]).fetchall()
    df = pd.DataFrame(rows, columns=["code", "day", "close", "volume"])
    if df.empty:
        return {}
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
    df = df.dropna().sort_values(["code", "day"])
    df = df.groupby("code").tail(SESSIONS)
    df["cr"] = df["close"] * df["volume"] / 1e7
    g = df.groupby("code")
    return {c: (float(m), int(n), str(d)) for c, m, n, d in zip(g["cr"].median().index, g["cr"].median().values, g["cr"].size().values, g["day"].max().values)}


def main(argv=None, con=None, today: date | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--min-cr", type=float, default=5.0, help="minimum median daily turnover in Rs crore (default 5)")
    ap.add_argument("--max-extra", type=int, default=1300, help="at most this many non-F&O stocks (default 1300)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    own = con is None
    if own:
        from core import settings
        import duckdb
        try:
            con = duckdb.connect(str(settings.DB_PATH), read_only=True)
        except Exception as e:                                       # noqa: BLE001
            busy = any(w in str(e).lower() for w in ("lock", "busy", "conflicting", "being used"))
            raise SystemExit("STOP: " + ("another program has the database open (the workspace or a collector). Close it and run this again."
                                         if busy else f"the database could not be opened ({type(e).__name__}: {str(e)[:150]})."))
    try:
        today = today or datetime.now().date()
        since = (today - timedelta(days=45)).isoformat()                # ~30 sessions back, so 20 are always inside
        inst = con.execute("SELECT nse_symbol, CAST(breeze_code AS VARCHAR), CAST(has_fno AS INTEGER), CAST(is_index AS INTEGER) FROM instruments "
                           "WHERE mapping_status IN ('unverified', 'verified')").fetchall()
        turn = turnover_table(con, since)
    finally:
        if own:
            con.close()
    core_rows = [(s, c) for s, c, f, i in inst if f or i]
    others = [(s, c, turn[c][0]) for s, c, f, i in inst if not (f or i) and c in turn]
    no_recent = sum(1 for s, c, f, i in inst if not (f or i) and c not in turn)
    liquid = sorted([o for o in others if o[2] >= args.min_cr], key=lambda o: -o[2])
    extra = liquid[: max(args.max_extra, 0)]
    names = sorted({s for s, _ in core_rows} | {s for s, _, _ in extra})
    print(f"Instruments: {len(inst)} | F&O stocks + indices: {len(core_rows)} | other stocks with candles in the last {SESSIONS} sessions: {len(others)} "
          f"| without recent candles: {no_recent}")
    print(f"Other stocks at or above Rs {args.min_cr:g} cr/day: {len(liquid)} | taken: {len(extra)} (limit {args.max_extra})")
    if extra:
        print(f"  the smallest one taken trades about Rs {extra[-1][2]:,.1f} cr/day ({extra[-1][0]})")
    print(f"Daily list: {len(names)} symbols -> about {len(names):,} Breeze calls each morning for candles (plus about 447 for futures).")
    if no_recent > 0.5 * max(len(inst) - len(core_rows), 1):
        print("WARNING: most stocks have no recent candles yet: finish the first full history download (--scope all) before relying on this list.")
    if len(names) + 447 + 1008 + 930 > 4500:
        print("WARNING: with the intraday poll and the evening chains this passes about 4,500 calls a day. Use a higher --min-cr or a lower --max-extra.")
    if args.dry_run:
        print("Dry run: nothing written.")
        return 0
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    head = [f"# Step 45 daily candle list, built {datetime.now():%Y-%m-%d %H:%M} by scripts/build_daily_list.py",
            f"# F&O stocks + indices ({len(core_rows)}) + other stocks with median turnover >= Rs {args.min_cr:g} cr/day ({len(extra)}). One symbol per line.",
            "# Every other stock is updated by the Saturday run: python scripts/download_history.py --scope all --max-calls 4500"]
    out.write_text("\n".join(head + names) + "\n", encoding="utf-8")
    print(f"Written: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
