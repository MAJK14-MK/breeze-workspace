"""Everything the F&O Move page works out before drawing, as pure functions (no Streamlit): which instruments and expiries to offer, the context for one
instrument, day and expiry, the warnings to show, and the explanation when a change in open interest cannot be given."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core import fno_move as M
from workspace import move_charts as C

INDEX_FIRST = ("NIFTY", "CNXBAN")
QUALITY_TEXT = {"good": "reliable: 5 or more call/put pairs traded", "thin": "usable but less precise: 3 or 4 pairs traded",
                "approx": "approximate: fewer than 3 pairs traded, so the forward comes from spot and dividends are ignored",
                "stale": "unreliable: over 90% of this chain did not trade that day", "none": "no volatility could be read for this chain"}


def instrument_choices(codes, universe: pd.DataFrame | None, display_name=lambda s, n: s) -> list:
    """[(stock_code, symbol, label)] for the instruments that have chain data: NIFTY and Bank Nifty first, then the other indices, then the stocks, each A to Z."""
    names = {}
    if universe is not None and len(universe):
        for r in universe.itertuples():
            names[str(r.stock_code)] = (str(r.symbol), str(getattr(r, "name", r.symbol)), bool(getattr(r, "is_index", False)))
    out = []
    for c in sorted({str(x) for x in codes}):
        sym, nm, idx = names.get(c, (c, c, False))
        out.append((0 if sym in INDEX_FIRST else (1 if idx else 2), INDEX_FIRST.index(sym) if sym in INDEX_FIRST else 0, sym, c, f"{sym} · {display_name(sym, nm)}"))
    out.sort(key=lambda t: (t[0], t[1], t[2]))
    return [(c, sym, label) for _, _, sym, c, label in out]


def expiry_choices(day_summary: pd.DataFrame) -> list:
    """[(Timestamp, label)] soonest first, e.g. '15 Dec 2026 · 7 days'; the expiry day itself says so."""
    if day_summary is None or len(day_summary) == 0:
        return []
    s = day_summary.sort_values("expiry_date", kind="stable")
    out = []
    for e, d in zip(s["expiry_date"], s["dte"]):
        e = pd.Timestamp(e).normalize()
        d = int(d)
        out.append((e, f"{e:%d %b %Y} · " + ("expiry day" if d <= 0 else f"{d} day" + ("" if d == 1 else "s"))))
    return out


def banners(ctx: dict) -> list:
    """[(level, text)] to show above the numbers; level is 'warning' or 'info'."""
    out = []
    row = ctx["row"]
    if float(row["dte"]) <= 0:
        out.append(("warning", "This is the expiry day: option prices are settling, so volatility and the expected move are not a view."))
    q = ctx["quality"]
    if q in ("approx", "stale", "none"):
        out.append(("warning", "Implied volatility is " + QUALITY_TEXT[q] + "."))
    elif q == "thin":
        out.append(("info", "Implied volatility is " + QUALITY_TEXT[q] + "."))
    stale = float(row["stale_share"]) if pd.notna(row["stale_share"]) else float("nan")
    if math.isfinite(stale) and stale >= 0.5 and q not in ("stale",):
        out.append(("info", f"{stale * 100:.0f}% of this chain's rows did not trade that day. Their prices are not used for volatility; their open interest still counts."))
    if ctx["day"] != ctx["latest_day"]:
        out.append(("info", f"You are looking at {pd.Timestamp(ctx['day']):%d %b %Y}, not the newest stored day ({pd.Timestamp(ctx['latest_day']):%d %b %Y})."))
    return out


def change_message(status: dict, prev_date) -> tuple:
    """(level, text) explaining why no change in open interest is shown, or a coverage note when only some strikes can be compared."""
    c = status["counts"]
    ok, total = status["comparable"], status["total"]
    if ok == 0:
        reason = status["reason"] or "no_prev"
        base = M.STATUS_TEXT.get(reason, reason)
        extra = " The first comparison is possible after the next evening's collection." if reason == "no_prev" else ""
        return "info", f"No change in open interest can be shown for this day: {base}.{extra}"
    if ok < total:
        parts = [f"{v} {M.STATUS_TEXT.get(k, k)}" for k, v in sorted(c.items(), key=lambda kv: -kv[1]) if k != "ok"]
        return "caption", f"Compared with {pd.Timestamp(prev_date):%d %b}: {ok} of {total} strikes can be compared. Not compared: " + "; ".join(parts) + "."
    return "caption", f"Compared with {pd.Timestamp(prev_date):%d %b}: all {total} strikes can be compared."


def build_context(history: pd.DataFrame, strikes: pd.DataFrame, code: str, day=None, expiry=None):
    """Everything for one instrument, day and expiry. Returns None when the instrument has no stored chain. history is the whole history frame,
    strikes the strike rows of this one instrument. An unknown day or expiry falls back to the newest day and the default expiry."""
    if history is None or len(history) == 0 or strikes is None or len(strikes) == 0:
        return None
    h = history[history["stock_code"].astype(str) == str(code)].copy()
    h["snapshot_date"] = pd.to_datetime(h["snapshot_date"]).dt.normalize()
    h["expiry_date"] = pd.to_datetime(h["expiry_date"]).dt.normalize()
    s = strikes.copy()
    s["snapshot_date"] = pd.to_datetime(s["snapshot_date"]).dt.normalize()
    s["expiry_date"] = pd.to_datetime(s["expiry_date"]).dt.normalize()
    days = sorted(s["snapshot_date"].unique())
    if not days or h.empty:
        return None
    latest = pd.Timestamp(days[-1])
    d = pd.Timestamp(day).normalize() if day is not None and pd.Timestamp(day).normalize() in set(days) else latest
    day_summary = h[h["snapshot_date"] == d]
    if day_summary.empty:
        return None
    exps = set(pd.to_datetime(day_summary["expiry_date"]))
    e = pd.Timestamp(expiry).normalize() if expiry is not None and pd.Timestamp(expiry).normalize() in exps else M.default_expiry(day_summary)
    row = day_summary[day_summary["expiry_date"] == e].iloc[0]
    rows = s[(s["snapshot_date"] == d) & (s["expiry_date"] == e)]
    lad = M.ladder(rows)
    forward, spot, em = float(row["forward"]), float(row["spot"]), float(row["expected_move_pct"]) if pd.notna(row["expected_move_pct"]) else float("nan")
    win = M.in_window(lad, forward, em)
    totals = M.oi_totals(lad)
    changes = M.top_changes(lad)
    st_sum = M.status_summary(lad)
    prev = pd.to_datetime(rows["prev_date"]).dropna()
    prev_date = pd.Timestamp(prev.max()) if len(prev) else None
    quality = M.iv_quality(row["n_pairs"], row["atm_iv"], row["stale_share"])
    refs = C.reference_lines(spot, forward, row["call_wall"], row["put_wall"], row["max_pain"])
    ctx = {"code": str(code), "day": d, "latest_day": latest, "days": [pd.Timestamp(x) for x in days], "expiry": e, "row": row, "day_summary": day_summary, "term": M.term_structure(day_summary),
           "rows": rows, "lad": lad, "win": win, "totals": totals, "changes": changes, "status": st_sum, "prev_date": prev_date, "quality": quality, "refs": refs,
           "trades": M.trading_strikes(lad, forward, spot, em), "front": M.front_by_day(h, code), "spot": spot, "forward": forward, "em_pct": em}
    ctx["facts"] = M.describe({"spot": spot, "forward": forward, "expiry": e, "dte": row["dte"], "atm_iv": row["atm_iv"], "em_pct": em, "call_wall": row["call_wall"],
                               "call_wall_share": row["call_wall_share"], "put_wall": row["put_wall"], "put_wall_share": row["put_wall_share"], "max_pain": row["max_pain"],
                               "totals": totals, "changes": changes, "prev_date": prev_date if st_sum["comparable"] else None})
    return ctx


def level_table(ctx: dict) -> pd.DataFrame:
    """The levels in one table: what they are, where, how far from spot, and what each is."""
    r, spot = ctx["row"], ctx["spot"]
    em = ctx["em_pct"]
    items = [("Expected range, upper end (1 s.d.)", ctx["forward"] * (1 + em) if math.isfinite(em) else float("nan"), "Forward x (1 + expected move)"),
             ("Call wall", r["call_wall"], f"Largest call open interest at or above spot ({_pct(r['call_wall_share'])} of all call open interest)"),
             ("Max pain", r["max_pain"], "Strike where option buyers collect the least at expiry"),
             ("Spot", spot, "Last price in the chain"), ("Forward", ctx["forward"], "From put-call parity: spot plus carry, less dividends"),
             ("Put wall", r["put_wall"], f"Largest put open interest at or below spot ({_pct(r['put_wall_share'])} of all put open interest)"),
             ("Expected range, lower end (1 s.d.)", ctx["forward"] * (1 - em) if math.isfinite(em) else float("nan"), "Forward x (1 - expected move)")]
    out = pd.DataFrame(items, columns=["Level", "Price", "Meaning"])
    out["From spot %"] = [(float(p) / spot - 1) * 100 if (pd.notna(p) and spot > 0) else float("nan") for p in out["Price"]]
    return out.sort_values("Price", ascending=False, na_position="last", kind="stable").reset_index(drop=True)[["Level", "Price", "From spot %", "Meaning"]]


def _pct(x) -> str:
    return "–" if pd.isna(x) else f"{float(x) * 100:.0f}%"
