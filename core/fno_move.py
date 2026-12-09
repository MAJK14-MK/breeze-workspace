"""F&O Move: what the option chain shows for one instrument - the strike ladder, the change in open interest from one snapshot day to the next, the
strikes that actually trade, the expiries side by side, and a plain-language reading. Pure functions on data frames (no database, no Streamlit),
so every rule can be tested exactly.

EVERYTHING HERE DESCRIBES THE CHAIN AS IT WAS STORED. Nothing is a forecast, and no level is a promise that price will stop there. The
expected move is what option prices imply about the spread of outcomes, not a prediction of direction.

THE CHANGE IN OPEN INTEREST (add_oi_change)
  Breeze's own 'change in open interest' field is empty after the close (zero on every stock chain in your 8 Dec data), so the change is worked out
  by comparing each strike with the SAME strike of the SAME expiry on the PREVIOUS snapshot day of that instrument. A change is given only when all of
  these hold; otherwise it is blank (never zero) and d_status says why:
    ok           the strike exists in both snapshots, both open-interest values are present, and nothing below applies
    no_prev      there is no earlier snapshot of this instrument
    gap          the earlier snapshot is more than MAX_GAP_DAYS calendar days back (a missed collection)
    event        a bonus, split, demerger or capital reduction of the stock falls between the two days: strikes and open interest are in different units
    not_in_prev  the strike was not in the earlier snapshot. Breeze returns a window of about 60 strikes around the price, so a strike that enters the
                 window is NOT a newly listed strike; its earlier open interest is unknown, not zero
    no_oi        today's open interest is missing
  An expiry that did not exist on the earlier day (a weekly index expiry listed since) has no earlier snapshot of its own and is not_in_prev.

OPEN INTEREST DOES NOT SAY WHO. It rises when contracts are opened by buyers or by writers, and falls when they are closed; the chain does not show which.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MAX_GAP_DAYS = 5
LEVEL_KINDS = ("factor", "demerger", "capital_reduction")
WINDOW_EM = 1.5            # show strikes out to this many expected moves either side of the forward ...
MIN_EACH_SIDE = 8          # ... but at least this many strikes on each side ...
MAX_EACH_SIDE = 30         # ... and at most this many
DEFAULT_BAND = 0.08        # the band to use when no expected move is known
MIN_PRICE = 0.15           # an option priced below this is not listed among the strikes that trade
PAIRS_GOOD, PAIRS_THIN = 5, 3
STALE_SHARE = 0.90
KEY = ["stock_code", "expiry_date", "opt_type", "strike_price"]
STATUS_TEXT = {
    "ok": "compared with the previous snapshot",
    "no_prev": "there is no earlier snapshot of this instrument",
    "gap": "the previous snapshot is more than 5 days back",
    "event": "a bonus, split or demerger falls between the two days, so strikes and open interest are not comparable",
    "not_in_prev": "the strike was not in the previous snapshot (Breeze returns a window of strikes around the price)",
    "no_oi": "open interest is missing",
}
DOI_COLUMNS = ["prev_date", "oi_prev", "d_oi", "d_status"]
LADDER_COLUMNS = ["strike", "call_oi", "put_oi", "call_d_oi", "put_d_oi", "call_ltp", "put_ltp", "call_iv", "put_iv", "call_delta", "put_delta", "call_volume", "put_volume",
                   "call_stale", "put_stale", "call_status", "put_status"]


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


# ================================================================ change in open interest
def _clean(strikes: pd.DataFrame) -> pd.DataFrame:
    d = strikes.copy()
    d["snapshot_date"] = pd.to_datetime(d["snapshot_date"]).dt.normalize().astype("datetime64[ns]")
    d["expiry_date"] = pd.to_datetime(d["expiry_date"]).dt.normalize().astype("datetime64[ns]")
    d["stock_code"] = d["stock_code"].astype(str)
    d["opt_type"] = d["opt_type"].astype(str).str.strip().str.upper()
    d["strike_price"] = pd.to_numeric(d["strike_price"], errors="coerce").astype(float)
    d["open_interest"] = pd.to_numeric(d["open_interest"], errors="coerce").astype(float)
    return d


def add_oi_change(strikes: pd.DataFrame, events: pd.DataFrame | None = None, max_gap_days: int = MAX_GAP_DAYS) -> pd.DataFrame:
    """Add prev_date, oi_prev, d_oi and d_status (see the module notes) to strike rows of several snapshot days. The row order is kept.
    events needs breeze_code, ex_date and kind; kinds other than factor, demerger and capital_reduction are ignored."""
    d = _clean(strikes).reset_index(drop=True)
    for c in DOI_COLUMNS:
        if c in d:
            d = d.drop(columns=c)
    if d.empty:
        return d.assign(prev_date=pd.NaT, oi_prev=np.nan, d_oi=np.nan, d_status="no_prev")
    days = d[["stock_code", "snapshot_date"]].drop_duplicates().sort_values(["stock_code", "snapshot_date"], kind="stable")
    days["prev_date"] = days.groupby("stock_code")["snapshot_date"].shift(1)
    d = d.merge(days, on=["stock_code", "snapshot_date"], how="left")
    prev = d[KEY + ["snapshot_date", "open_interest"]].drop_duplicates(KEY + ["snapshot_date"], keep="last")
    prev = prev.rename(columns={"snapshot_date": "prev_date", "open_interest": "oi_prev"}).assign(_matched=True)
    d = d.merge(prev, on=KEY + ["prev_date"], how="left")
    gap = (d["snapshot_date"] - d["prev_date"]).dt.days
    status = np.where(d["prev_date"].isna(), "no_prev", np.where(gap > max_gap_days, "gap", "?")).astype(object)
    if events is not None and len(events):
        ev = events[events["kind"].isin(LEVEL_KINDS)]
        blocked = np.zeros(len(d), dtype=bool)
        code = d["stock_code"].to_numpy()
        for e in ev.itertuples():
            ex = pd.Timestamp(e.ex_date).normalize()
            blocked |= (code == str(e.breeze_code)) & (d["prev_date"] < ex).to_numpy() & (ex <= d["snapshot_date"]).to_numpy()
        status = np.where(blocked & (status == "?"), "event", status).astype(object)
    matched = (d["_matched"].notna() & d["oi_prev"].notna()).to_numpy()
    no_oi = d["open_interest"].isna().to_numpy()
    status = np.where(status == "?", np.where(no_oi, "no_oi", np.where(matched, "ok", "not_in_prev")), status).astype(object)
    ok = status == "ok"
    d["d_oi"] = np.where(ok, d["open_interest"] - d["oi_prev"], np.nan)
    d["oi_prev"] = np.where(ok, d["oi_prev"], np.nan)
    d["d_status"] = status
    return d.drop(columns=["_matched"])


# ================================================================ the ladder
def ladder(rows: pd.DataFrame) -> pd.DataFrame:
    """One row per strike for ONE instrument, expiry and day, calls and puts side by side (LADDER_COLUMNS). rows needs opt_type, strike_price,
    open_interest and may have d_oi, d_status, ltp, iv, delta, volume and is_stale. A side with no row for a strike is blank (stale True, status 'no_row')."""
    if rows is None or len(rows) == 0:
        return pd.DataFrame(columns=LADDER_COLUMNS)
    r = rows.copy()
    r["opt_type"] = r["opt_type"].astype(str).str.strip().str.upper()
    r["strike_price"] = pd.to_numeric(r["strike_price"], errors="coerce").astype(float)
    out = pd.DataFrame({"strike": np.sort(r["strike_price"].dropna().unique())})
    for side, tag in (("CE", "call"), ("PE", "put")):
        s = r[r["opt_type"] == side].drop_duplicates("strike_price", keep="last").set_index("strike_price")
        for src, dst in (("open_interest", "oi"), ("d_oi", "d_oi"), ("ltp", "ltp"), ("iv", "iv"), ("delta", "delta"), ("volume", "volume")):
            out[f"{tag}_{dst}"] = out["strike"].map(pd.to_numeric(s[src], errors="coerce")).astype(float) if src in s else np.nan
        stale = dict(zip(s.index, s["is_stale"])) if "is_stale" in s else {}
        out[f"{tag}_stale"] = [True if (k not in stale or pd.isna(stale[k])) else bool(stale[k]) for k in out["strike"]]
        status = dict(zip(s.index, s["d_status"])) if "d_status" in s else {}
        has = set(s.index)
        out[f"{tag}_status"] = [(str(status[k]) if k in status and isinstance(status[k], str) else "no_oi") if k in has else "no_row" for k in out["strike"]]
    return out[LADDER_COLUMNS]


def choose_window(strikes, forward: float, em_pct: float) -> tuple:
    """(low, high) strike bounds for the part of the ladder worth drawing: out to WINDOW_EM expected moves from the forward (DEFAULT_BAND without an
    expected move), but at least MIN_EACH_SIDE and at most MAX_EACH_SIDE strikes on each side of the forward."""
    k = np.sort(np.unique(np.asarray(strikes, dtype=float)))
    k = k[np.isfinite(k)]
    if len(k) == 0 or not math.isfinite(forward) or forward <= 0:
        return (float("nan"), float("nan"))
    band = WINDOW_EM * em_pct if (math.isfinite(em_pct) and em_pct > 0) else DEFAULT_BAND
    below, above = k[k <= forward][::-1], k[k > forward]
    nb = int(np.clip(np.sum(below >= forward * (1 - band)), MIN_EACH_SIDE, MAX_EACH_SIDE))
    na = int(np.clip(np.sum(above <= forward * (1 + band)), MIN_EACH_SIDE, MAX_EACH_SIDE))
    lo = below[min(nb, len(below)) - 1] if len(below) else k[0]
    hi = above[min(na, len(above)) - 1] if len(above) else k[-1]
    return float(lo), float(hi)


def in_window(lad: pd.DataFrame, forward: float, em_pct: float) -> pd.DataFrame:
    lo, hi = choose_window(lad["strike"], forward, em_pct) if len(lad) else (float("nan"), float("nan"))
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return lad.copy()
    return lad[(lad["strike"] >= lo) & (lad["strike"] <= hi)].reset_index(drop=True)


def oi_totals(lad: pd.DataFrame) -> dict:
    """Total call and put open interest, the put/call ratio, the total change on each side (blank unless some strikes are comparable) and
    coverage: the share of today's open interest sitting at strikes whose change could be worked out."""
    if lad is None or len(lad) == 0:
        return {"call_oi": float("nan"), "put_oi": float("nan"), "pcr": float("nan"), "d_call": float("nan"), "d_put": float("nan"), "coverage": float("nan"),
                "d_call_pct": float("nan"), "d_put_pct": float("nan")}
    c, p = float(np.nansum(lad["call_oi"])), float(np.nansum(lad["put_oi"]))
    okc, okp = (lad["call_status"] == "ok").to_numpy(), (lad["put_status"] == "ok").to_numpy()
    dc = float(np.nansum(lad["call_d_oi"].to_numpy()[okc])) if okc.any() else float("nan")
    dp = float(np.nansum(lad["put_d_oi"].to_numpy()[okp])) if okp.any() else float("nan")
    comparable = float(np.nansum(lad["call_oi"].to_numpy()[okc])) + float(np.nansum(lad["put_oi"].to_numpy()[okp]))
    prev_c = float(np.nansum((lad["call_oi"] - lad["call_d_oi"]).to_numpy()[okc])) if okc.any() else float("nan")
    prev_p = float(np.nansum((lad["put_oi"] - lad["put_d_oi"]).to_numpy()[okp])) if okp.any() else float("nan")
    return {"call_oi": c, "put_oi": p, "pcr": p / c if c > 0 else float("nan"), "d_call": dc, "d_put": dp, "coverage": comparable / (c + p) if (c + p) > 0 else float("nan"),
            "d_call_pct": dc / prev_c if prev_c and prev_c > 0 else float("nan"), "d_put_pct": dp / prev_p if prev_p and prev_p > 0 else float("nan")}


def top_changes(lad: pd.DataFrame, n: int = 3) -> pd.DataFrame:
    """The n largest additions and the n largest reductions of open interest on each side, among comparable strikes."""
    cols = ["side", "kind", "strike", "d_oi", "oi", "pct"]
    rows = []
    for side, tag in (("Call", "call"), ("Put", "put")):
        ok = lad[lad[f"{tag}_status"] == "ok"]
        ok = ok[ok[f"{tag}_d_oi"].fillna(0) != 0]
        for kind, part in (("added", ok[ok[f"{tag}_d_oi"] > 0].nlargest(n, f"{tag}_d_oi")), ("removed", ok[ok[f"{tag}_d_oi"] < 0].nsmallest(n, f"{tag}_d_oi"))):
            for r in part.itertuples():
                d, oi = getattr(r, f"{tag}_d_oi"), getattr(r, f"{tag}_oi")
                prev = oi - d
                rows.append((side, kind, r.strike, d, oi, d / prev if prev > 0 else float("nan")))
    return pd.DataFrame(rows, columns=cols)


def status_summary(lad: pd.DataFrame) -> dict:
    """{'ok': n, 'no_prev': n, ...} over both sides, and the dominant reason when nothing is comparable."""
    s = pd.concat([lad["call_status"], lad["put_status"]]).value_counts().to_dict() if len(lad) else {}
    s = {k: int(v) for k, v in s.items() if k != "no_row"}
    bad = {k: v for k, v in s.items() if k != "ok"}
    return {"counts": s, "comparable": int(s.get("ok", 0)), "total": int(sum(s.values())), "reason": (max(bad, key=bad.get) if bad and not s.get("ok") else None)}


def trading_strikes(lad: pd.DataFrame, forward: float, spot: float, em_pct: float, n: int = 5, min_price: float = MIN_PRICE) -> pd.DataFrame:
    """Out-of-the-money strikes that traded today, nearest the money: calls at or above the forward, puts at or below it, within one expected move (at least 2%),
    priced at least min_price, not stale, with volume. Ranked by volume. A list of what trades, not a list of what to buy."""
    cols = ["Type", "Strike", "LTP", "IV %", "Delta", "OI", "Change in OI", "Volume", "From spot %"]
    if lad is None or len(lad) == 0 or not math.isfinite(forward):
        return pd.DataFrame(columns=cols)
    band = max(em_pct if math.isfinite(em_pct) else 0.0, 0.02)
    rows = []
    for typ, tag, sel in (("Call", "call", (lad["strike"] >= forward) & (lad["strike"] <= forward * (1 + band))),
                          ("Put", "put", (lad["strike"] <= forward) & (lad["strike"] >= forward * (1 - band)))):
        s = lad[sel & ~lad[f"{tag}_stale"] & (lad[f"{tag}_ltp"] >= min_price) & (lad[f"{tag}_volume"] > 0)]
        for r in s.sort_values([f"{tag}_volume", "strike"], ascending=[False, True]).head(n).itertuples():
            rows.append((typ, r.strike, getattr(r, f"{tag}_ltp"), getattr(r, f"{tag}_iv") * 100, getattr(r, f"{tag}_delta"), getattr(r, f"{tag}_oi"),
                         getattr(r, f"{tag}_d_oi") if getattr(r, f"{tag}_status") == "ok" else float("nan"), getattr(r, f"{tag}_volume"),
                         (r.strike / spot - 1) * 100 if spot > 0 else float("nan")))
    return pd.DataFrame(rows, columns=cols)


# ================================================================ expiries, history
def iv_quality(n_pairs, atm_iv, stale_share) -> str:
    """good (5+ call/put pairs traded), thin (3 or 4), approx (fewer: the forward comes from spot), stale (over 90% of rows did not trade), none (no volatility)."""
    if not math.isfinite(_num(atm_iv)):
        return "none"
    if _num(stale_share) > STALE_SHARE:
        return "stale"
    p = _num(n_pairs)
    return "good" if p >= PAIRS_GOOD else ("thin" if p >= PAIRS_THIN else "approx")


def term_structure(day_summary: pd.DataFrame) -> pd.DataFrame:
    """The expiries of ONE instrument on ONE day side by side, soonest first, with the one-standard-deviation range."""
    cols = ["expiry", "dte", "forward", "atm_iv", "em_pct", "low", "high", "pairs", "quality", "pcr_oi", "call_wall", "put_wall", "max_pain", "note"]
    if day_summary is None or len(day_summary) == 0:
        return pd.DataFrame(columns=cols)
    s = day_summary.sort_values("expiry_date", kind="stable")
    em = s["expected_move_pct"].to_numpy(float)
    fwd = s["forward"].to_numpy(float)
    return pd.DataFrame({"expiry": pd.to_datetime(s["expiry_date"]).to_numpy(), "dte": s["dte"].to_numpy(float), "forward": fwd, "atm_iv": s["atm_iv"].to_numpy(float), "em_pct": em,
                         "low": fwd * (1 - em), "high": fwd * (1 + em), "pairs": s["n_pairs"].to_numpy(float),
                         "quality": [iv_quality(p, a, st) for p, a, st in zip(s["n_pairs"], s["atm_iv"], s["stale_share"])], "pcr_oi": s["pcr_oi"].to_numpy(float),
                         "call_wall": s["call_wall"].to_numpy(float), "put_wall": s["put_wall"].to_numpy(float), "max_pain": s["max_pain"].to_numpy(float),
                         "note": s["note"].fillna("").astype(str).to_numpy()}, columns=cols).reset_index(drop=True)


def front_by_day(hist: pd.DataFrame, code: str, min_dte: int = 3) -> pd.DataFrame:
    """For each stored day, the first expiry of the instrument with at least min_dte days to run: one row per day, oldest first."""
    if hist is None or len(hist) == 0:
        return hist.iloc[:0] if hist is not None else pd.DataFrame()
    s = hist[(hist["stock_code"].astype(str) == str(code)) & (hist["dte"] >= min_dte)].copy()
    s["snapshot_date"] = pd.to_datetime(s["snapshot_date"]).dt.normalize()
    s["expiry_date"] = pd.to_datetime(s["expiry_date"]).dt.normalize()
    s = s.sort_values(["snapshot_date", "expiry_date"], kind="stable")
    return s.drop_duplicates("snapshot_date", keep="first").reset_index(drop=True)


def default_expiry(day_summary: pd.DataFrame, min_dte: int = 3):
    """The expiry to open by default: the first with at least min_dte days to run, otherwise the first there is. None without any."""
    if day_summary is None or len(day_summary) == 0:
        return None
    s = day_summary.sort_values("expiry_date", kind="stable")
    ok = s[s["dte"] >= min_dte]
    return pd.Timestamp((ok if len(ok) else s)["expiry_date"].iloc[0]).normalize()


# ================================================================ words
def fmt_level(x) -> str:
    v = _num(x)
    if not math.isfinite(v):
        return "–"
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.2f}"


def _signed(x, pct=False) -> str:
    v = _num(x)
    if not math.isfinite(v):
        return "–"
    return f"{v * 100:+.1f}%" if pct else f"{v:+,.0f}"


def describe(ctx: dict) -> list:
    """Plain-language lines about what the chain shows. ctx keys (all optional): spot, forward, expiry, dte, atm_iv, quality, em_pct, call_wall,
    call_wall_share, put_wall, put_wall_share, max_pain, pcr, totals (oi_totals), changes (top_changes), prev_date. Only facts the data supports are written."""
    g = ctx.get
    out = []
    spot, fwd, dte = _num(g("spot")), _num(g("forward")), _num(g("dte"))
    if math.isfinite(spot) and math.isfinite(fwd) and g("expiry") is not None:
        out.append(f"Spot {fmt_level(spot)}; the forward for the {pd.Timestamp(g('expiry')):%d %b} expiry ({int(dte)} day(s) away) is {fmt_level(fwd)} ({(fwd / spot - 1) * 100:+.2f}% from spot).")
    em = _num(g("em_pct"))
    if math.isfinite(em) and math.isfinite(fwd) and math.isfinite(_num(g("atm_iv"))):
        out.append(f"At-the-money volatility is {_num(g('atm_iv')) * 100:.1f}%. Option prices imply a one-standard-deviation move of about ±{em * 100:.1f}% by expiry: "
                   f"{fmt_level(fwd * (1 - em))} to {fmt_level(fwd * (1 + em))}. That is a spread of outcomes, not a direction: if the options are priced fairly, the move ends up larger than that about one time in three.")
    cw, pw = _num(g("call_wall")), _num(g("put_wall"))
    if math.isfinite(cw) and math.isfinite(spot):
        out.append(f"The largest call open interest above spot is at {fmt_level(cw)} ({(cw / spot - 1) * 100:+.1f}% from spot, {_num(g('call_wall_share')) * 100:.0f}% of all call open interest).")
    if math.isfinite(pw) and math.isfinite(spot):
        out.append(f"The largest put open interest below spot is at {fmt_level(pw)} ({(pw / spot - 1) * 100:+.1f}% from spot, {_num(g('put_wall_share')) * 100:.0f}% of all put open interest).")
    mp = _num(g("max_pain"))
    if math.isfinite(mp) and math.isfinite(spot):
        out.append(f"Max pain (the strike where option buyers would collect the least at expiry) is {fmt_level(mp)}, {(mp / spot - 1) * 100:+.1f}% from spot.")
    t = g("totals") or {}
    if math.isfinite(_num(t.get("pcr"))):
        out.append(f"Put/call open-interest ratio {t['pcr']:.2f} ({t['put_oi']:,.0f} puts to {t['call_oi']:,.0f} calls).")
    if math.isfinite(_num(t.get("d_call"))) and math.isfinite(_num(t.get("d_put"))) and g("prev_date") is not None:
        out.append(f"Since {pd.Timestamp(g('prev_date')):%d %b}: call open interest {_signed(t['d_call'])} ({_signed(t.get('d_call_pct'), True)}), put open interest {_signed(t['d_put'])} "
                   f"({_signed(t.get('d_put_pct'), True)}), measured on strikes that hold {_num(t.get('coverage')) * 100:.0f}% of today's open interest.")
        ch = g("changes")
        if ch is not None and len(ch):
            for side in ("Call", "Put"):
                a = ch[(ch["side"] == side) & (ch["kind"] == "added")]
                if len(a):
                    r = a.iloc[0]
                    out.append(f"The biggest {side.lower()} addition was at {fmt_level(r['strike'])}: {_signed(r['d_oi'])}" + ("" if not math.isfinite(_num(r["pct"])) else f" ({_signed(r['pct'], True)})") + ".")
        out.append("Open interest rises when contracts are opened by buyers or by writers, and the chain does not show which. Read the changes as where positions are building, not who is right.")
    return out
