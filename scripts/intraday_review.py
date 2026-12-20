"""Step 40: the week review of the intraday collection and a PAPER replay of the Phase 4 filters. READ-ONLY: no Breeze call, no session key, nothing in the database is changed.

    python scripts/intraday_review.py week                    the last 10 weekdays: end-of-day chain stored?, intraday polls, gaps, failed chains, calls, VWAP files; and the Phase 1 exit check
    python scripts/intraday_review.py week --days 15 --to 2026-12-18
    python scripts/intraday_review.py replay                  every day with intraday data: the opening-range breakout, with and without the PCR and VWAP filters
    python scripts/intraday_review.py replay --or-minutes 30 --from 2026-12-14 --to 2026-12-18

WHAT THE REPLAY DOES (paper only; it describes what the rules WOULD have done, it is not a signal):
  Opening range   the highest and lowest spot of the polls from 09:15 for --or-minutes (default 15).
  Breakout        the first later poll whose spot is above the range (long) or below it (short). One trade per underlying per day.
  PCR filter      agrees when the put/call ratio at the breakout is higher than at the end of the range for a long (lower for a short).
  VWAP filter     agrees when the index FUTURE closed above its running VWAP at the breakout minute for a long (below for a short). Needs the day's file from scripts/vwap.py fetch; otherwise 'no data'.
  Exit            the stop is the other side of the range; otherwise the last poll of the day. Result in index points, before any costs.
It reads the nearest expiry's summary lines (spot and PCR), so it works at the 3-minute poll spacing: a real fill would differ. A handful of days proves nothing; the log is meant to grow for 4 to 8 weeks.
The report is also saved as a CSV in data/reviews/.
Exit codes: 0 done | 1 a problem that needs attention (named in the output).
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import intraday as IN                      # noqa: E402  scripts/intraday.py: the poller's own file readers, so both read the files the same way
from core import vwap as VW                # noqa: E402

OR_DEFAULT = 15
PHASE1_DAYS = 10
VWAP_ALIASES = {"CNXBAN": ("CNXBAN", "BANKNIFTY", "NIFTYBANK"), "NIFTY": ("NIFTY", "NIFTY50")}


# ================================================================ the week
def weekdays_back(to: date, n: int) -> list:
    out, d = [], to
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def eod_chain_days(db) -> tuple:
    """(set of days with an end-of-day chain, error text or None). Read-only."""
    if db is None or not Path(db).exists():
        return set(), "no database found"
    try:
        con = IN._connect(db, True, 3, 2.0, time.sleep)
    except IN.IntradayError as e:
        return set(), str(e)
    try:
        rows = con.execute("SELECT DISTINCT CAST(snapshot_date AS VARCHAR) FROM option_chain_snapshots WHERE snapshot_label = 'eod'").fetchall()
        return {d for d in (IN.parse_day(r[0]) for r in rows) if d is not None}, None
    except Exception as e:                                               # noqa: BLE001
        return set(), f"{type(e).__name__}: {str(e)[:100]}"
    finally:
        con.close()


def day_row(data, day: date, eod: set, eod_ok: bool) -> dict:
    ddir = IN.day_dir(data, day)
    ev = IN.read_events(ddir)
    _, summ = IN.load_day(data, day)
    polled = sorted(set(summ["polled_at"])) if len(summ) else []
    gaps = [e for e in ev if e.get("kind") == "gap"]
    stops = [e for e in ev if e.get("kind") == "stop"]
    bad_q = int((summ["quality"].astype(str) != "ok").sum()) if len(summ) and "quality" in summ.columns else 0
    vsyms = VW.list_symbols(data, day)
    vbars = {s: len(VW.read_bars(data, day, s)) for s in vsyms}
    return {"day": day, "eod_chain": ("yes" if day in eod else "MISSING") if eod_ok else "?", "polls": len(polled),
            "first": polled[0][11:16] if polled else "-", "last": polled[-1][11:16] if polled else "-",
            "gap_slots": sum(int(g.get("slots") or 0) for g in gaps),
            "failed": sum(1 for e in ev if e.get("kind") == "chain" and e.get("status") == "failed"),
            "calls": IN.calls_in_events(ddir), "stopped": stops[-1].get("reason") if stops else "-",
            "quality_notes": bad_q, "vwap": ", ".join(f"{s} {n}" for s, n in vbars.items()) or "none"}


def cmd_week(args, data, db, say) -> int:
    to = IN.parse_day(args.to) if args.to else date.today()
    if to is None:
        say("STOP: --to must look like 2026-12-18")
        return 1
    days = weekdays_back(to, args.days)
    eod, err = eod_chain_days(db)
    if err:
        say(f"note: the end-of-day chain dates could not be read ({err}). Close the workspace and run this again for that column.")
    rows = [day_row(data, d, eod, err is None) for d in days]
    say(f"Intraday week review (read-only), {days[0]:%a %d %b} to {days[-1]:%a %d %b %Y}")
    say(f"{'day':<12}{'EOD chain':<10}{'polls':>6}  {'first':<6}{'last':<6}{'gap slots':>10}{'failed':>8}{'calls':>7}  {'stopped':<12}{'notes':>6}  VWAP bars")
    for r in rows:
        say(f"{r['day']:%a %d %b}  {r['eod_chain']:<10}{r['polls']:>6}  {r['first']:<6}{r['last']:<6}{r['gap_slots']:>10}{r['failed']:>8}{r['calls']:>7}  {str(r['stopped']):<12}{r['quality_notes']:>6}  {r['vwap']}")
    full = IN.slot_times(days[-1], IN.DEFAULT_EVERY)
    say(f"\n(A full session at {IN.DEFAULT_EVERY}-minute spacing is {len(full)} polls; a full VWAP day is {VW.EXPECTED_BARS} bars.)")
    problems = []
    for r in rows:
        if r["polls"] and r["polls"] < len(full) and r["gap_slots"]:
            problems.append(f"{r['day']:%a %d %b}: {r['gap_slots']} poll time(s) missed")
        if r["failed"]:
            problems.append(f"{r['day']:%a %d %b}: {r['failed']} chain(s) failed")
        if r["stopped"] not in ("complete", "-"):
            problems.append(f"{r['day']:%a %d %b}: the poller stopped early ({r['stopped']})")
        if r["eod_chain"] == "MISSING":
            problems.append(f"{r['day']:%a %d %b}: no end-of-day chain (an exchange holiday, or the evening routine did not run)")
    if err is None:
        run = 0
        for d in reversed(days):
            if d in eod:
                run += 1
            else:
                break
        say(f"Phase 1 exit check: {run} trading day(s) in a row with an end-of-day chain, up to {days[-1]:%a %d %b} (the roadmap asks for {PHASE1_DAYS}). " +
            ("PASSED." if run >= PHASE1_DAYS else f"{PHASE1_DAYS - run} more to go (an exchange holiday also breaks the run here: check any MISSING day)."))
    say("\nThings to look at:" if problems else "\nNo gaps, failures or early stops in these days.")
    for p in problems:
        say("  - " + p)
    out = Path(data) / "reviews"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"intraday_week_{days[0]:%Y%m%d}_{days[-1]:%Y%m%d}.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    say(f"\nSaved: {path}")
    return 0


# ================================================================ the replay
def nearest_series(summ: pd.DataFrame, underlying: str, day: date) -> pd.DataFrame:
    """Spot and PCR by poll time for the nearest expiry on or after the day."""
    s = summ[summ["underlying"].astype(str).str.upper() == underlying.upper()].copy()
    if not len(s):
        return s
    s["exp"] = s["expiry"].map(IN.parse_expiry)
    s = s[s["exp"].notna() & (s["exp"] >= day)]
    if not len(s):
        return s
    s = s[s["exp"] == s["exp"].min()].copy()
    s["t"] = pd.to_datetime(s["polled_at"], errors="coerce")
    s["spot"] = pd.to_numeric(s["spot"], errors="coerce")
    s["pcr"] = pd.to_numeric(s["pcr"], errors="coerce")
    return s.dropna(subset=["t", "spot"]).sort_values("t").drop_duplicates("t", keep="last").reset_index(drop=True)


def vwap_symbol(data, day: date, underlying: str):
    have = {x.upper(): x for x in VW.list_symbols(data, day)}
    for name in VWAP_ALIASES.get(underlying.upper(), (underlying.upper(),)):
        if name in have:
            return have[name]
    return None


def vwap_side_at(bars: pd.DataFrame, t: pd.Timestamp):
    """'above' / 'below' / None: the future's close against its running VWAP at the last minute at or before t."""
    if bars is None or not len(bars):
        return None
    vs = VW.vwap_series(bars)
    ok = (bars["dt"] <= t) & vs["vwap"].notna()
    if not ok.any():
        return None
    i = ok[ok].index[-1]
    c, v = float(bars.loc[i, "close"]), float(vs.loc[i, "vwap"])
    return "above" if c > v else ("below" if c < v else None)


def replay_day(series: pd.DataFrame, or_minutes: int, day: date, bars=None) -> dict | None:
    """One underlying, one day. None when there is no range or no breakout."""
    if len(series) < 3:
        return None
    start = pd.Timestamp(datetime.combine(day, datetime.min.time())) + pd.Timedelta(hours=IN.OPEN[0], minutes=IN.OPEN[1])
    end_or = start + pd.Timedelta(minutes=or_minutes)
    rng = series[(series["t"] >= start) & (series["t"] < end_or)]
    after = series[series["t"] >= end_or].reset_index(drop=True)
    if len(rng) < 2 or not len(after):
        return None
    hi, lo = float(rng["spot"].max()), float(rng["spot"].min())
    pcr_or = rng["pcr"].dropna()
    pcr_or = float(pcr_or.iloc[-1]) if len(pcr_or) else np.nan
    brk = after[(after["spot"] > hi) | (after["spot"] < lo)]
    if not len(brk):
        return {"breakout": "none", "or_high": hi, "or_low": lo}
    i = brk.index[0]
    row = after.loc[i]
    side = "long" if row["spot"] > hi else "short"
    entry, stop = float(row["spot"]), (lo if side == "long" else hi)
    exit_px, exit_t, how = float(after["spot"].iloc[-1]), after["t"].iloc[-1], "last poll"
    for j in range(i + 1, len(after)):
        p = float(after.loc[j, "spot"])
        if (side == "long" and p <= stop) or (side == "short" and p >= stop):
            exit_px, exit_t, how = p, after.loc[j, "t"], "stop"
            break
    pts = (exit_px - entry) if side == "long" else (entry - exit_px)
    pcr_b = row["pcr"]
    if np.isnan(pcr_or) or pd.isna(pcr_b):
        pcr_ok = "no data"
    else:
        pcr_ok = "yes" if (pcr_b > pcr_or if side == "long" else pcr_b < pcr_or) else "no"
    vs = vwap_side_at(bars, row["t"])
    vwap_ok = "no data" if vs is None else ("yes" if vs == ("above" if side == "long" else "below") else "no")
    return {"breakout": side, "or_high": hi, "or_low": lo, "entry_time": f"{row['t']:%H:%M}", "entry": entry, "stop": stop, "exit_time": f"{exit_t:%H:%M}",
            "exit": exit_px, "exit_by": how, "points": round(pts, 1), "pcr_at_or_end": None if np.isnan(pcr_or) else round(pcr_or, 3),
            "pcr_at_breakout": None if pd.isna(pcr_b) else round(float(pcr_b), 3), "pcr_agrees": pcr_ok, "vwap_agrees": vwap_ok}


def intraday_days(data) -> list:
    root = Path(data) / "intraday"
    out = []
    for p in root.iterdir() if root.is_dir() else []:
        d = IN.parse_day(p.name)
        if p.is_dir() and d is not None:
            out.append(d)
    return sorted(out)


def group_line(name, df) -> str:
    if not len(df):
        return f"  {name:<34} trades 0"
    wins = int((df["points"] > 0).sum())
    return f"  {name:<34} trades {len(df):>3}   winners {wins:>3} ({wins / len(df) * 100:4.0f}%)   avg {df['points'].mean():+8.1f} pts   total {df['points'].sum():+9.1f} pts"


def cmd_replay(args, data, say) -> int:
    days = intraday_days(data)
    f, t = (IN.parse_day(args.from_) if args.from_ else None), (IN.parse_day(args.to) if args.to else None)
    days = [d for d in days if (f is None or d >= f) and (t is None or d <= t)]
    if not days:
        say(f"No intraday days found in {Path(data) / 'intraday'} for that range.")
        return 1
    codes = [c.strip().upper() for c in args.underlyings.split(",") if c.strip()]
    rows = []
    for d in days:
        _, summ = IN.load_day(data, d)
        if not len(summ):
            continue
        for code in codes:
            ser = nearest_series(summ, code, d)
            sym = vwap_symbol(data, d, code)
            bars = VW.read_bars(data, d, sym) if sym else None
            r = replay_day(ser, args.or_minutes, d, bars)
            if r is None:
                continue
            rows.append({"day": d.isoformat(), "underlying": code, "vwap_file": sym or "-", **r})
    if not rows:
        say("No day had enough polls for an opening range.")
        return 1
    df = pd.DataFrame(rows)
    say(f"Paper replay of the opening-range breakout ({args.or_minutes}-minute range), {days[0]:%d %b} to {days[-1]:%d %b %Y}. Index points, before costs. Not a signal.\n")
    show = df[df["breakout"] != "none"]
    for _, r in df.iterrows():
        if r["breakout"] == "none":
            say(f"  {r['day']} {r['underlying']:<7} no breakout of {r['or_low']:,.1f} - {r['or_high']:,.1f}")
        else:
            say(f"  {r['day']} {r['underlying']:<7} {r['breakout']:<5} {r['entry_time']} at {r['entry']:,.1f} -> {r['exit_by']} {r['exit_time']} at {r['exit']:,.1f}: "
                f"{r['points']:+.1f} pts | PCR agrees: {r['pcr_agrees']} | VWAP agrees: {r['vwap_agrees']}")
    say("\nSummary")
    say(group_line("Every breakout", show))
    say(group_line("PCR agrees", show[show["pcr_agrees"] == "yes"]))
    say(group_line("PCR disagrees", show[show["pcr_agrees"] == "no"]))
    both = show[(show["pcr_agrees"] == "yes") & (show["vwap_agrees"] == "yes")]
    say(group_line("PCR and VWAP agree", both))
    nov = int((show["vwap_agrees"] == "no data").sum())
    if nov:
        say(f"\n{nov} trade(s) had no VWAP file for the day (run python scripts/vwap.py fetch after 15:40, or the launcher's day plan does it).")
    say("\nWhat this tells you: the filters help only if 'PCR agrees' (and 'PCR and VWAP agree') keep the winners and drop the losers compared with 'Every breakout'. "
        f"{len(show)} trade(s) is far too few to decide; keep collecting for 4 to 8 weeks before trusting it.")
    out = Path(data) / "reviews"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"intraday_replay_{days[0]:%Y%m%d}_{days[-1]:%Y%m%d}_or{args.or_minutes}.csv"
    df.to_csv(path, index=False)
    say(f"Saved: {path}")
    return 0


def main(argv=None, out=None) -> int:
    ap = argparse.ArgumentParser(description="Week review and paper replay of the intraday data. See the top of this file.")
    ap.add_argument("command", choices=["week", "replay"])
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--days", type=int, default=PHASE1_DAYS)
    ap.add_argument("--to", default=None)
    ap.add_argument("--from", dest="from_", default=None)
    ap.add_argument("--or-minutes", type=int, default=OR_DEFAULT)
    ap.add_argument("--underlyings", default=",".join(IN.DEFAULT_UNDERLYINGS))
    args = ap.parse_args(argv)
    say = (lambda s="": print(s, flush=True)) if out is None else (lambda s="": out(s + "\n"))
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:                                                # noqa: BLE001
            pass
    if args.days < 1 or args.or_minutes < 3:
        say("STOP: --days must be at least 1 and --or-minutes at least 3.")
        return 1
    data = Path(args.root) / "data"
    db = data / "bzw.duckdb"
    try:
        from core import settings                                        # noqa: PLC0415
        db = Path(settings.DB_PATH)
    except Exception:                                                    # noqa: BLE001
        pass
    if args.command == "week":
        return cmd_week(args, data, db, say)
    return cmd_replay(args, data, say)


if __name__ == "__main__":
    raise SystemExit(main())
