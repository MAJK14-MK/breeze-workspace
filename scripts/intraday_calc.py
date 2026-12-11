"""Step 30: the calculations behind the Intraday OI Monitor (roadmap Phase 4). Pure functions on the files scripts/intraday.py writes (data/intraday/<day>/); no screen, no database, no Breeze.

WHAT IT ANSWERS, from the chains taken every few minutes during the session:
  * the timeline per underlying and expiry: spot, put/call ratio (PCR), the at-the-money straddle, and the two strikes with the most open interest (the 'walls': most call OI = resistance, most put OI = support)
  * WALL SHIFTS: every poll at which the support or the resistance moved to another strike, and which way
  * OI SHIFT: for two chosen poll times, how much the call and put open interest of each strike changed (where money was added or removed)
  * the OPENING RANGE: the high and low of the spot over the first N minutes (default 30) and where the spot is now relative to it
  * the PCR TREND since the first poll, and the straddle as a percentage of spot (what the market is pricing for the expiry; not a forecast)
  * a plain-language list of what changed, and the health of the day's collection (polls, gaps, calls, failed chains)

WHAT IT DOES NOT DO. It does not say buy or sell. Your own roadmap (principle 3, 'rules before AI', and principle 4, 'everything tested') says a signal only influences a real trade after walk-forward testing, charges and
paper trading. These are DESCRIPTIONS of the session. Two items on the roadmap are NOT here because the data does not exist yet: VWAP (needs traded volume of the index, which the option chains do not carry) and the
IV-based stop distance (needs implied volatility, which is not stored unless Breeze returns it: the first probe will tell).

Files read (written by intraday.py): chains.parquet / summary.parquet (merged, after a session) and chain_HHMMSS.parquet / summary_HHMMSS.parquet (the small files of a session in progress), and events.jsonl.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import pandas as pd

OPEN = (9, 15)
OR_MINUTES = 30
PCR_TOL = 0.05
WALL_KEYS = (("support", "max_put_oi_strike"), ("resistance", "max_call_oi_strike"))
SUMMARY_NUMERIC = ["spot", "atm_strike", "call_oi", "put_oi", "pcr", "max_call_oi_strike", "max_put_oi_strike", "atm_call_ltp", "atm_put_ltp", "straddle", "strikes", "rows"]
KEYS = {"chain": ["polled_at", "underlying", "expiry", "side", "n_strike"], "summary": ["polled_at", "underlying", "expiry"]}


# ================================================================ reading the files
def parse_day(x):
    try:
        return datetime.strptime(str(x)[:10], "%Y-%m-%d").date() if len(str(x)) == 10 else None
    except (ValueError, TypeError):
        return None


def day_dir(data, day: date) -> Path:
    return Path(data) / "intraday" / day.isoformat()


def list_days(data) -> list:
    """The days that have collected data (newest first): a folder named YYYY-MM-DD holding a merged or a small summary file."""
    root = Path(data) / "intraday"
    out = []
    if root.is_dir():
        for p in root.iterdir():
            d = parse_day(p.name)
            if d is not None and p.is_dir() and ((p / "summary.parquet").exists() or any(p.glob("summary_*.parquet"))):
                out.append(d)
    return sorted(out, reverse=True)


def _read_many(paths) -> pd.DataFrame:
    frames = []
    for p in paths:
        try:
            frames.append(pd.read_parquet(p))
        except Exception:                                            # noqa: BLE001 - one unreadable file must not hide the rest
            continue
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def load_day(data, day: date) -> tuple:
    """(chains, summary) for a day: the merged files plus any small files not merged yet, duplicates dropped, in time order, with polled_at as a datetime and the summary's numbers as numbers."""
    ddir = day_dir(data, day)
    out = []
    for kind, merged, small in (("chain", "chains.parquet", "chain_*.parquet"), ("summary", "summary.parquet", "summary_*.parquet")):
        paths = ([ddir / merged] if (ddir / merged).exists() else []) + (sorted(ddir.glob(small)) if ddir.is_dir() else [])
        df = _read_many(paths)
        if len(df) and "polled_at" in df.columns:
            keys = [k for k in KEYS[kind] if k in df.columns]
            df = df.drop_duplicates(subset=keys)
            df["polled_at"] = pd.to_datetime(df["polled_at"], errors="coerce")
            df = df.dropna(subset=["polled_at"]).sort_values(["polled_at", "underlying"]).reset_index(drop=True)
            if kind == "summary":
                for c in SUMMARY_NUMERIC:
                    if c in df.columns:
                        df[c] = pd.to_numeric(df[c], errors="coerce")
        out.append(df)
    return out[0], out[1]


def read_events(data, day: date) -> list:
    p = day_dir(data, day) / "events.jsonl"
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


# ================================================================ what is there
def instruments(summary: pd.DataFrame) -> dict:
    """{underlying: [expiries in date order]} present in the summary."""
    if not len(summary):
        return {}
    return {u: sorted(g["expiry"].dropna().unique()) for u, g in summary.groupby("underlying")}


def series(summary: pd.DataFrame, underlying: str, expiry: str) -> pd.DataFrame:
    """The timeline of one underlying and expiry, one row per poll, indexed by time."""
    if not len(summary):
        return pd.DataFrame()
    s = summary[(summary["underlying"] == underlying) & (summary["expiry"] == expiry)].sort_values("polled_at")
    return s.set_index("polled_at")


def straddle_pct(row) -> float | None:
    """The at-the-money straddle as a percentage of spot: what the options price for the move until expiry (a market price, not a forecast)."""
    try:
        sp, st = float(row["spot"]), float(row["straddle"])
    except (TypeError, ValueError, KeyError):
        return None
    if pd.isna(sp) or pd.isna(st) or sp <= 0:
        return None
    return st / sp * 100


# ================================================================ the calculations
def wall_shifts(ser: pd.DataFrame) -> list:
    """Every poll at which a wall moved: [{'time', 'wall' ('support' or 'resistance'), 'from', 'to', 'direction' ('up' or 'down')}], in time order. A poll with no wall figure is skipped (never counted as a move)."""
    out = []
    for wall, col in WALL_KEYS:
        if col not in ser.columns:
            continue
        prev = None
        for t, v in ser[col].items():
            if pd.isna(v):
                continue
            if prev is not None and v != prev:
                out.append({"time": t, "wall": wall, "from": float(prev), "to": float(v), "direction": "up" if v > prev else "down"})
            prev = v
    return sorted(out, key=lambda e: (e["time"], e["wall"]))


def opening_range(ser: pd.DataFrame, minutes: int = OR_MINUTES) -> dict:
    """The high and low of the spot over the first `minutes` minutes of the session (09:15 to 09:15 + minutes, both ends included) and where the latest spot is: 'forming' while the range is still being built,
    'above', 'below' or 'inside' afterwards, 'unknown' when there are fewer than two polls in the window or no spot."""
    if not len(ser) or "spot" not in ser.columns:
        return {"status": "unknown"}
    day = ser.index[0].date()
    start, end = datetime.combine(day, dtime(*OPEN)), datetime.combine(day, dtime(*OPEN)) + timedelta(minutes=minutes)
    win = ser[(ser.index >= start) & (ser.index <= end)]["spot"].dropna()
    if len(win) < 2:
        return {"status": "unknown", "polls": int(len(win))}
    last_t, last = ser["spot"].dropna().index[-1], float(ser["spot"].dropna().iloc[-1])
    hi, lo = float(win.max()), float(win.min())
    if last_t <= end:
        status = "forming"
    else:
        status = "above" if last > hi else ("below" if last < lo else "inside")
    return {"status": status, "high": hi, "low": lo, "end": end, "polls": int(len(win)), "last": last, "last_time": last_t}


def pcr_trend(ser: pd.DataFrame, tol: float = PCR_TOL) -> dict:
    """The put/call ratio now against the first poll of the day: 'rising' when it is at least `tol` higher, 'falling' when at least `tol` lower, otherwise 'flat'."""
    if not len(ser) or "pcr" not in ser.columns:
        return {"trend": "unknown"}
    p = ser["pcr"].dropna()
    if len(p) < 2:
        return {"trend": "unknown"}
    first, last = float(p.iloc[0]), float(p.iloc[-1])
    d = last - first
    return {"trend": "rising" if d >= tol else ("falling" if d <= -tol else "flat"), "first": first, "last": last, "change": d, "first_time": p.index[0], "last_time": p.index[-1]}


def oi_shift(chains: pd.DataFrame, underlying: str, expiry: str, t1, t2) -> pd.DataFrame:
    """For each strike present at BOTH polls: the call and put open interest at t1 and t2 and the change, sorted by strike. Empty when either poll is missing or the data has no open-interest figures."""
    cols = ["strike", "call_oi_t1", "call_oi_t2", "call_change", "put_oi_t1", "put_oi_t2", "put_change", "total_change"]
    if not len(chains) or not {"n_strike", "n_oi", "side"} <= set(chains.columns):
        return pd.DataFrame(columns=cols)
    c = chains[(chains["underlying"] == underlying) & (chains["expiry"] == expiry)]
    def at(t, side):
        x = c[(c["polled_at"] == pd.Timestamp(t)) & (c["side"] == side)].dropna(subset=["n_strike"])
        return x.groupby("n_strike")["n_oi"].sum(min_count=1)
    out = pd.DataFrame({"call_oi_t1": at(t1, "CE"), "call_oi_t2": at(t2, "CE"), "put_oi_t1": at(t1, "PE"), "put_oi_t2": at(t2, "PE")}).dropna(how="all")
    out = out.dropna(subset=["call_oi_t1", "call_oi_t2", "put_oi_t1", "put_oi_t2"])
    if not len(out):
        return pd.DataFrame(columns=cols)
    out["call_change"], out["put_change"] = out["call_oi_t2"] - out["call_oi_t1"], out["put_oi_t2"] - out["put_oi_t1"]
    out["total_change"] = out["call_change"] + out["put_change"]
    out.index.name = "strike"
    return out.reset_index().sort_values("strike").reset_index(drop=True)[cols]


def biggest_adds(shift: pd.DataFrame, n: int = 3) -> dict:
    """The strikes where call and put open interest grew the most, and fell the most, between the two polls: {'call_add': (strike, change) or None, 'call_drop': ..., 'put_add': ..., 'put_drop': ...}."""
    out = {"call_add": None, "call_drop": None, "put_add": None, "put_drop": None}
    if not len(shift):
        return out
    for side in ("call", "put"):
        col = f"{side}_change"
        top, bot = shift.loc[shift[col].idxmax()], shift.loc[shift[col].idxmin()]
        out[f"{side}_add"] = (float(top["strike"]), float(top[col])) if top[col] > 0 else None
        out[f"{side}_drop"] = (float(bot["strike"]), float(bot[col])) if bot[col] < 0 else None
    return out


def day_health(events: list, summary: pd.DataFrame) -> dict:
    """How the day's collection went: polls stored, first and last poll, the gaps, the calls used, failed chains, why the last run stopped, and the distinct quality notes (anything other than 'ok')."""
    polls = sorted(summary["polled_at"].unique()) if len(summary) else []
    gaps = [{"first": e.get("first"), "last": e.get("last"), "slots": e.get("slots")} for e in events if e.get("kind") == "gap"]
    stops = [e for e in events if e.get("kind") == "stop"]
    notes = sorted({str(q) for q in summary["quality"].dropna().unique() if str(q) != "ok"}) if len(summary) and "quality" in summary.columns else []
    return {"polls": len(polls), "first": pd.Timestamp(polls[0]) if polls else None, "last": pd.Timestamp(polls[-1]) if polls else None, "gaps": gaps,
            "calls": sum(int(e.get("calls") or 0) for e in events if e.get("kind") in ("chain", "probe")), "failed": sum(1 for e in events if e.get("kind") == "chain" and e.get("status") == "failed"),
            "stop": stops[-1].get("reason") if stops else None, "quality_notes": notes}


def fmt(v, nd=0) -> str:
    return "?" if v is None or (isinstance(v, float) and pd.isna(v)) else f"{v:,.{nd}f}"


def narrative(ser: pd.DataFrame, minutes: int = OR_MINUTES) -> list:
    """What changed, in plain sentences (descriptions of the session, not signals)."""
    if not len(ser):
        return ["No polls are stored for this underlying and expiry yet."]
    last = ser.iloc[-1]
    t = ser.index[-1]
    lines = [f"At {t:%H:%M}: spot {fmt(last.get('spot'), 1)}, put/call ratio {fmt(last.get('pcr'), 2)}, at-the-money strike {fmt(last.get('atm_strike'))}."]
    orr = opening_range(ser, minutes)
    if orr["status"] == "unknown":
        lines.append(f"Opening range ({minutes} minutes): not enough polls in the first {minutes} minutes to form it.")
    elif orr["status"] == "forming":
        lines.append(f"Opening range ({minutes} minutes) is still forming: so far {fmt(orr['low'], 1)} to {fmt(orr['high'], 1)}.")
    else:
        word = {"above": "ABOVE the range", "below": "BELOW the range", "inside": "inside the range"}[orr["status"]]
        lines.append(f"Opening range (first {minutes} minutes) {fmt(orr['low'], 1)} to {fmt(orr['high'], 1)}: spot is {word}.")
    pt = pcr_trend(ser)
    if pt["trend"] != "unknown":
        lines.append(f"PCR {fmt(pt['last'], 2)} against {fmt(pt['first'], 2)} at {pt['first_time']:%H:%M}: {pt['trend']} ({pt['change']:+.2f}).")
    shifts = wall_shifts(ser)
    for wall, label in (("support", "Support wall (most put open interest)"), ("resistance", "Resistance wall (most call open interest)")):
        mine = [s for s in shifts if s["wall"] == wall]
        cur = last.get(dict(WALL_KEYS)[wall])
        if mine:
            m = mine[-1]
            lines.append(f"{label} is now at {fmt(cur)}: it moved {m['direction']} from {fmt(m['from'])} at {m['time']:%H:%M} ({len(mine)} move(s) so far).")
        else:
            lines.append(f"{label} has stayed at {fmt(cur)} all session.")
    sp = straddle_pct(last)
    if sp is not None:
        lines.append(f"At-the-money straddle {fmt(last.get('straddle'), 1)} = {sp:.2f}% of spot: what the options price for the move until this expiry (a market price, not a forecast).")
    return lines


def nearest_poll(polls: list, t):
    """The poll time closest to t (ties to the earlier), or None."""
    if not polls:
        return None
    t = pd.Timestamp(t)
    return min(polls, key=lambda p: (abs((pd.Timestamp(p) - t).total_seconds()), pd.Timestamp(p)))
