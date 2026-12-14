"""Step 33: the F&O tools (roadmap Phases 2 and 3) on the command line. Read-only on your database; the only thing written is the verdict log. No Breeze call, no order.

  python scripts/fno_tools.py describe          what your option-chain, futures and candle tables contain, how each column was matched, and what is missing. RUN THIS FIRST: it shows the columns the
                                                pages are reading, which nobody had seen when they were built.
  python scripts/fno_tools.py overview          the F&O overview for the newest chain day (or --day YYYY-MM-DD): buildup, streak, walls, PCR, IV, basis, ... sorted by streak. --top N rows (default 25).
  python scripts/fno_tools.py log               write the swing F&O verdict of the newest not-yet-logged signal day to data/fno_checks/ (once per day; --all for every unlogged day, --force to rewrite).
                                                It is run automatically at the end of  python scripts/backup_workspace.py  after the Step 33 patch (so after every morning routine).
  python scripts/fno_tools.py report            the record so far: each verdict's signals, outcomes, hit rate and mean R, from the candles that came after (--horizon N days, default 5).

Options: --db FILE | --data FOLDER | --root FOLDER | --day YYYY-MM-DD | --top N | --all | --force | --horizon N | --history N (calendar days of chains to read, default 60).
Exit codes: 0 fine (including 'nothing to log') | 1 a problem the user must see (database unreadable, the tables lack what is needed, the signal log lacks a column).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import fno_data as FD
from core import fno_metrics as E
from core import swing_log as SL

HISTORY_DAYS = 60
SHOW = ["symbol", "buildup", "streak", "price_chg_pct", "oi_chg_pct", "pcr", "support", "resistance", "max_pain", "floor", "ceiling", "atm_iv", "iv_rank", "basis_pct", "basis_trend", "em_pct"]


def resolve(args) -> tuple:
    root = Path(args.root) if args.root else ROOT
    data = Path(args.data) if args.data else root / "data"
    db = Path(args.db) if args.db else data / "bzw.duckdb"
    if not args.db and not args.data:
        try:
            sys.path.insert(0, str(root))
            from core import settings                                # noqa: PLC0415
            db = Path(settings.DB_PATH)
        except Exception:                                            # noqa: BLE001
            pass
    return data, db


def load(db, history: int, out):
    """The tables, or None after printing the reason."""
    d = FD.load_all(db, history_days=history)
    if d["error"]:
        out(f"STOP: {d['error']}")
        return None
    return d


def cmd_describe(db, history, out) -> int:
    d = load(db, history, out)
    if d is None:
        return 1
    out(f"Database: {db}")
    for line in FD.describe(d["report"]):
        out(line)
    bad = [k for k in ("chains", "futures") if d["report"][k]["missing_required"]]
    if bad:
        out("\nThe F&O pages need the columns listed as MISSING above. Paste this output to the chat.")
        return 1
    out(f"\nDays of chains: {d['chains']['date'].nunique()}; symbols with a chain: {d['chains']['symbol'].nunique()}; days of futures: {d['futures']['date'].nunique()}.")
    return 0


def cmd_overview(db, history, day, top, out) -> int:
    d = load(db, history, out)
    if d is None:
        return 1
    if not len(d["chains"]):
        out("STOP: there are no option chains to work from. Run  python scripts/fno_tools.py describe  to see why.")
        return 1
    df, notes = E.build_overview(d["chains"], d["futures"], asof=day, history_days=history)
    if not len(df):
        out("STOP: " + " ".join(notes))
        return 1
    show = df.sort_values(["streak", "symbol"], ascending=[False, True]).head(top)[SHOW].copy()
    for c in ("price_chg_pct", "oi_chg_pct", "em_pct"):
        show[c] = show[c].round(2)
    for c in ("pcr", "atm_iv", "iv_rank", "basis_pct"):
        show[c] = show[c].round(4 if c in ("atm_iv", "basis_pct") else 2)
    out(f"F&O overview for {df.iloc[0]['date']:%a %d %b %Y}: {len(df)} symbols, the {len(show)} with the longest buildup run first.\n")
    out(show.to_string(index=False))
    for n in notes:
        out("note: " + n)
    return 0


def log_days(data: Path, db: Path, out, day=None, every=False, force=False, history=HISTORY_DAYS) -> int:
    signals = SL.read_signals(data)
    if signals.empty:
        out("Swing log: no signals are logged yet, nothing to check.")
        return 0
    have = SL.logged_days(data)
    days = sorted(signals["date"].dt.normalize().unique())
    if day is not None:
        todo = [pd.Timestamp(day)]
    else:
        todo = [pd.Timestamp(x) for x in days if pd.Timestamp(x) not in have]
        todo = todo if every else todo[-1:]
    if not todo:
        out(f"Swing log: every signal day is already logged (newest {pd.Timestamp(days[-1]):%a %d %b %Y}).")
        return 0
    d = load(db, history, out)
    if d is None:
        return 1
    if d["report"]["chains"]["missing_required"]:
        out("STOP: the option-chain table lacks " + ", ".join(d["report"]["chains"]["missing_required"]) + ". Run  python scripts/fno_tools.py describe.")
        return 1
    chain_days = set(pd.to_datetime(d["chains"]["date"].unique()))
    wrote = 0
    for D in todo:
        sig_day = signals[signals["date"].dt.normalize() == D]
        if not len(sig_day):
            out(f"Swing log: no signals on {D:%a %d %b %Y}.")
            continue
        if D not in chain_days:
            out(f"Swing log: {D:%a %d %b %Y} NOT logged: the option chain of that day is not stored, and a verdict must use what was known at that day's close.")
            continue
        try:
            prepared, unmatched = SL.prepare_signals(sig_day, set(d["chains"]["symbol"]), d["symbols"])
        except SL.SwingLogError as e:
            out(f"STOP: {e}")
            return 1
        ov, _ = E.build_overview(d["chains"], d["futures"], asof=D, history_days=history)
        checks = SL.build_checks(prepared, ov, D)
        path = SL.save_checks(data, D, checks, overwrite=force)
        if path is None:
            out(f"Swing log: {D:%a %d %b %Y} is already logged (use --force to rewrite it).")
            continue
        wrote += 1
        counts = checks["swing_verdict"].value_counts().to_dict()
        out(f"Swing log: {D:%a %d %b %Y}: {len(checks)} signals checked - " + ", ".join(f"{counts.get(v, 0)} {v.replace('_', ' ')}" for v in E.VERDICTS if counts.get(v, 0)) + f". Saved to {path}." + (f" {unmatched} symbol(s) matched no chain." if unmatched else ""))
    return 0


def cmd_report(data: Path, db: Path, horizon: int, out) -> int:
    checks = SL.load_checks(data)
    if not len(checks):
        out("The record is empty: no verdicts have been logged yet. They are logged after each morning routine (or run: python scripts/fno_tools.py log).")
        return 0
    try:
        con = FD.open_ro(db)
    except FD.DataError as e:
        out(f"STOP: {e}")
        return 1
    try:
        candles, _ = FD.load_candles(con)
    finally:
        con.close()
    rep = E.verdict_report(SL.label_checks(checks, candles, horizon))
    show = rep.copy()
    show["hit_rate"] = (show["hit_rate"] * 100).round(1)
    show["mean_r_after_cost"] = show["mean_r_after_cost"].round(3)
    out(f"The record: {checks['date'].nunique()} signal day(s), {len(checks)} signals; outcomes within {horizon} trading days.\n")
    out(show.rename(columns={"hit_rate": "hit_%"}).to_string(index=False))
    out("\nRead this only where 'enough' is True (at least 30 outcomes in the row): below that the figures are noise. The roadmap asks for 4 weeks of this next to your Pick Tracker before the verdict influences a trade.")
    return 0


def main(argv=None, out=print) -> int:
    ap = argparse.ArgumentParser(description="The F&O tools. See the top of this file.")
    ap.add_argument("command", choices=["describe", "overview", "log", "report"])
    ap.add_argument("--root", default=None)
    ap.add_argument("--data", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--day", default=None)
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--horizon", type=int, default=5)
    ap.add_argument("--history", type=int, default=HISTORY_DAYS)
    args = ap.parse_args(argv)
    if args.top < 1 or args.horizon < 1 or args.history < 1:
        out("STOP: --top, --horizon and --history must be at least 1.")
        return 1
    data, db = resolve(args)
    if args.command == "describe":
        return cmd_describe(db, args.history, out)
    if args.command == "overview":
        return cmd_overview(db, args.history, args.day, args.top, out)
    if args.command == "log":
        return log_days(data, db, out, args.day, args.all, args.force, args.history)
    return cmd_report(data, db, args.horizon, out)


if __name__ == "__main__":
    raise SystemExit(main())
