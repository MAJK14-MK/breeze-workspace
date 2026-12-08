"""Splits and bonuses: read NSE's corporate-action record, decide which events are
actually present in the stored prices, and adjust prices when they are READ.

Why: Breeze's daily history is adjusted for SOME splits and bonuses and not for
others (in your data, Tata Steel's 2022 split is adjusted and Bajaj Finserv's
2022 split is not). Dividing every event would adjust the adjusted ones twice. So
each event from NSE's record is tested against the prices you hold:

  unadjusted        the stored prices drop on the ex-date by about the announced
                    factor, so the history before that date must be divided
  already_adjusted  no drop on the ex-date: Breeze already did it. Leave it.
  check             in between, or the price moved the other way: a person must
                    decide (a real +15% day on a 1:4 bonus looks like this)
  not_yet           the ex-date is after the last stored candle
  no_price_data     there are no candles on one side of the ex-date

Demergers and capital reductions have no fixed factor, so they are listed with
status 'info' and are never adjusted.

Stored candles are NEVER changed. Adjusted prices are calculated when read, from
the corporate_actions table, so a wrong decision can be corrected by editing one
row (the 'override' column) and re-reading.

Factor from the announcement (never from the price move):
  Bonus A:B                  A new shares for every B held   factor (A + B) / B
  Split from Rs X to Rs Y    factor X / Y
  Consolidation Rs X -> Rs Y factor X / Y (below 1, the price rises)
  Several actions on the same ex-date are multiplied (a 2:1 split plus a 1:1
  bonus is 2 x 2 = 4).
NCRPS bonuses (preference shares) and schemes of arrangement are ignored.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

DDL = """
CREATE TABLE IF NOT EXISTS corporate_actions (
    nse_symbol  VARCHAR,
    ex_date     DATE,
    kind        VARCHAR,
    breeze_code VARCHAR,
    factor      DOUBLE,
    purpose     VARCHAR,
    status      VARCHAR,
    observed    DOUBLE,
    t_ratio     DOUBLE,
    override    VARCHAR,
    updated_at  TIMESTAMP,
    PRIMARY KEY (nse_symbol, ex_date, kind)
)
"""
COLUMNS = ["nse_symbol", "ex_date", "kind", "breeze_code", "factor", "purpose",
           "status", "observed", "t_ratio", "override", "updated_at"]

REQUIRED_COLUMNS = ("SYMBOL", "PURPOSE", "EX-DATE")
UNADJ_LOW, UNADJ_HIGH = 0.7, 1.4     # t in this range: the drop is in the data
ADJUSTED_LOW, ADJUSTED_HIGH = -0.5, 0.3   # t in this range: no drop, already adjusted
LOOK = 3                              # closes on each side of the ex-date (median)
LATE_DAYS = 5                         # how far after the ex-date the first candle may be
MISMATCH_PCT = 10.0                   # unadjusted but the drop differs from the factor by more than this: flag


class AdjustError(Exception):
    """A problem the user must see (message says what to send us)."""


# ================================================================ parsing NSE text
_BONUS = re.compile(r"^bonus[\s\-]*(\d+)\s*:\s*(\d+)\s*$", re.I)
_SPLIT = re.compile(r"from\s*r[se]\.?\s*([\d.]+)\s*/?-?.*?to\s*r[se]\.?\s*([\d.]+)", re.I)
_CONSOL = re.compile(r"consolidation.*?from\s*r[se]\.?\s*([\d.]+).*?to\s*r[se]\.?\s*([\d.]+)", re.I)


def parse_purpose(text: str):
    """Return (kind, factor). kind is 'factor', 'demerger', 'capital_reduction',
    'ignore' (NCRPS, schemes), 'unparsed' (looks like a split or bonus but could not be read)
    or None (a dividend, meeting, rights issue and so on)."""
    p = (text or "").strip()
    pl = p.lower()
    if not p:
        return None, None
    if "ncrps" in pl or "scheme of arrangement" in pl:
        return "ignore", None
    m = _BONUS.match(p)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if b == 0:
            return "unparsed", None
        return ("ignore", None) if a == 0 else ("factor", (a + b) / b)
    if "split" in pl or "sub-division" in pl or "sub division" in pl:
        m = _SPLIT.search(p)
        if m:
            x, y = float(m.group(1)), float(m.group(2))
            return ("factor", x / y) if x > 0 and y > 0 and x != y else ("unparsed", None)
        return "unparsed", None
    if "consolidation" in pl:
        m = _CONSOL.search(p)
        if m:
            x, y = float(m.group(1)), float(m.group(2))
            return ("factor", x / y) if x > 0 and y > 0 and x != y else ("unparsed", None)
        return "unparsed", None
    if "bonus" in pl:
        return "unparsed", None
    if "demerger" in pl:
        return "demerger", None
    if "capital reduction" in pl:
        return "capital_reduction", None
    return None, None


def load_nse_events(path):
    """Read NSE's corporate-actions CSV. Returns (events DataFrame, report dict).

    One row per (nse_symbol, ex_date, kind). Factors for the same symbol and ex-date
    are multiplied. Columns: nse_symbol, ex_date, kind, factor, purpose.
    """
    path = Path(path)
    if not path.exists():
        raise AdjustError(f"File not found: {path}")
    raw = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    raw.columns = [c.strip().strip('"') for c in raw.columns]
    missing = [c for c in REQUIRED_COLUMNS if c not in raw.columns]
    if missing:
        raise AdjustError(f"{path.name}: missing columns {missing}.\nHeaders found: {list(raw.columns)}\n"
                          "Paste this message into the chat so the reader can be adjusted.")
    for c in raw.columns:
        raw[c] = raw[c].astype(str).str.strip()
    ex = pd.to_datetime(raw["EX-DATE"], format="%d-%b-%Y", errors="coerce")
    bad_dates = int(ex.isna().sum())
    if bad_dates > 0.02 * max(1, len(raw)):
        samples = raw.loc[ex.isna(), "EX-DATE"].head(5).tolist()
        raise AdjustError(f"{path.name}: {bad_dates} of {len(raw)} ex-dates could not be read. "
                          f"Samples: {samples}. Expected a format like 08-Dec-2026.")
    parsed = [parse_purpose(p) for p in raw["PURPOSE"]]
    raw["kind"] = [k for k, _ in parsed]
    raw["factor"] = [f for _, f in parsed]
    raw["ex_date"] = ex
    raw = raw[ex.notna()]
    report = {"rows": len(raw) + bad_dates, "bad_dates": bad_dates,
              "unparsed": raw.loc[raw["kind"] == "unparsed", ["SYMBOL", "PURPOSE"]].head(10).values.tolist(),
              "ignored_ncrps_or_scheme": int((raw["kind"] == "ignore").sum())}
    out = []
    fac = raw[raw["kind"] == "factor"]
    for (sym, d), g in fac.groupby(["SYMBOL", "ex_date"]):
        out.append((sym, d, "factor", float(np.prod(g["factor"].to_numpy(float))),
                    " + ".join(sorted(set(g["PURPOSE"])))))
    for kind in ("demerger", "capital_reduction"):
        for (sym, d), g in raw[raw["kind"] == kind].groupby(["SYMBOL", "ex_date"]):
            out.append((sym, d, kind, None, " + ".join(sorted(set(g["PURPOSE"])))))
    ev = pd.DataFrame(out, columns=["nse_symbol", "ex_date", "kind", "factor", "purpose"])
    report["factor_events"] = int((ev["kind"] == "factor").sum()) if len(ev) else 0
    report["demergers"] = int((ev["kind"] == "demerger").sum()) if len(ev) else 0
    report["capital_reductions"] = int((ev["kind"] == "capital_reduction").sum()) if len(ev) else 0
    return ev.sort_values(["nse_symbol", "ex_date"]).reset_index(drop=True), report


# ================================================================ judging an event against prices
def judge(factor: float, before, after):
    """Compare the closes around an ex-date with the announced factor.

    before and after are lists of closes (up to LOOK each). Returns (status, observed, t):
    observed = median(before) / median(after); t = ln(observed) / ln(factor), so t is about 1 when
    the full drop is in the data and about 0 when there is no drop.
    """
    if not len(before) or not len(after):
        return "no_price_data", None, None
    b, a = float(np.median(before)), float(np.median(after))
    if b <= 0 or a <= 0 or not factor or factor <= 0 or abs(math.log(factor)) < 1e-9:
        return "no_price_data", None, None
    observed = b / a
    t = math.log(observed) / math.log(factor)
    if UNADJ_LOW <= t <= UNADJ_HIGH:
        return "unadjusted", observed, t
    if ADJUSTED_LOW <= t <= ADJUSTED_HIGH:
        return "already_adjusted", observed, t
    return "check", observed, t


def build_table(events: pd.DataFrame, candles: pd.DataFrame, instruments: pd.DataFrame):
    """Judge every event of a stock that we hold.

    events:      from load_nse_events
    candles:     columns code, ts, close (daily)
    instruments: columns nse_symbol, breeze_code
    Returns (table DataFrame in COLUMNS order without override/updated_at, dropped count of events for stocks we do not hold).
    """
    code_of = dict(zip(instruments["nse_symbol"].astype(str).str.upper(), instruments["breeze_code"]))
    c = candles[["code", "ts", "close"]].copy()
    c["ts"] = pd.to_datetime(c["ts"]).dt.normalize()
    c["close"] = pd.to_numeric(c["close"], errors="coerce")
    c = c[c["close"] > 0].sort_values(["code", "ts"])
    series = {code: (g["ts"].to_numpy("datetime64[ns]"), g["close"].to_numpy(float))
              for code, g in c.groupby("code")}
    rows, dropped = [], 0
    for _, e in events.iterrows():
        code = code_of.get(str(e["nse_symbol"]).upper())
        if code is None or code not in series:
            dropped += 1
            continue
        dates, closes = series[code]
        ex = np.datetime64(pd.Timestamp(e["ex_date"]).normalize(), "ns")
        status, observed, t = "info", None, None
        if e["kind"] == "factor":
            i = int(np.searchsorted(dates, ex, side="left"))     # first candle on or after the ex-date
            if i >= len(dates):
                status = "not_yet" if ex > dates[-1] else "no_price_data"
            elif (dates[i] - ex) > np.timedelta64(LATE_DAYS, "D"):
                status = "no_price_data"
            else:
                status, observed, t = judge(float(e["factor"]), closes[max(0, i - LOOK):i], closes[i:i + LOOK])
        rows.append((e["nse_symbol"], pd.Timestamp(e["ex_date"]).date(), e["kind"], code,
                     e["factor"] if e["kind"] == "factor" else None, e["purpose"], status, observed, t))
    t = pd.DataFrame(rows, columns=["nse_symbol", "ex_date", "kind", "breeze_code", "factor",
                                    "purpose", "status", "observed", "t_ratio"])
    return t, dropped


def mismatch_flag(row) -> bool:
    """Unadjusted, but the drop differs from the announced factor by more than MISMATCH_PCT."""
    if row["status"] != "unadjusted" or not row["factor"] or not row["observed"]:
        return False
    return abs(row["observed"] / row["factor"] - 1) * 100 > MISMATCH_PCT


# ================================================================ storing
def ensure_table(con) -> None:
    con.execute(DDL)


def store_table(con, table: pd.DataFrame) -> int:
    """Save the table, keeping any 'override' a person set on a row that still exists."""
    from datetime import datetime

    from core import db

    ensure_table(con)
    old = {(s, str(d), k): o for s, d, k, o in con.execute(
        "SELECT nse_symbol, ex_date, kind, override FROM corporate_actions").fetchall() if o}
    t = table.copy()
    t["override"] = [old.get((s, str(d), k)) for s, d, k in zip(t["nse_symbol"], t["ex_date"], t["kind"])]
    t["updated_at"] = datetime.now()
    con.execute("DELETE FROM corporate_actions")
    return db.upsert(con, "corporate_actions", t[COLUMNS])


def read_table(con) -> pd.DataFrame:
    try:
        cur = con.execute("SELECT " + ", ".join(COLUMNS) + " FROM corporate_actions ORDER BY nse_symbol, ex_date")
    except Exception as e:
        raise AdjustError("The corporate_actions table does not exist yet. Run "
                          "scripts/match_corporate_actions.py with the NSE file first.") from e
    return pd.DataFrame(cur.fetchall(), columns=COLUMNS)


def events_to_apply(table: pd.DataFrame) -> pd.DataFrame:
    """Rows whose factor will be applied: 'unadjusted' unless a person set an override."""
    if table.empty:
        return table
    f = table[table["kind"] == "factor"]
    ov = f["override"].fillna("").str.lower()
    keep = (ov == "apply") | ((ov == "") & (f["status"] == "unadjusted"))
    return f[keep & (ov != "skip")].copy()


# ================================================================ adjusting prices when read
def adjust_candles(df: pd.DataFrame, events: pd.DataFrame, code_col: str = "stock_code",
                   ts_col: str = "ts", price_cols=("open", "high", "low", "close"),
                   volume_col: str | None = "volume") -> pd.DataFrame:
    """Return a copy with prices before each applied ex-date divided by its factor and
    volume multiplied by it. The input is never changed. A column 'adj_factor' shows
    what each row was divided by (1.0 means untouched)."""
    out = df.copy()
    cum = np.ones(len(out), dtype=float)
    if len(events) and len(out):
        codes = out[code_col].to_numpy()
        dates_all = pd.to_datetime(out[ts_col]).dt.normalize().to_numpy("datetime64[ns]")
        for code, e in events.groupby("breeze_code"):
            pos = np.flatnonzero(codes == code)
            if not len(pos):
                continue
            e = e.sort_values("ex_date")
            ex = pd.to_datetime(e["ex_date"]).dt.normalize().to_numpy("datetime64[ns]")
            f = e["factor"].to_numpy(float)
            suffix = np.concatenate([np.cumprod(f[::-1])[::-1], [1.0]])   # suffix[i] = product of f[i:]
            idx = np.searchsorted(ex, dates_all[pos], side="right")        # events with ex-date <= the row's date
            cum[pos] = suffix[idx]                                         # product of events AFTER the row's date
    for c in price_cols:
        if c in out:
            out[c] = pd.to_numeric(out[c], errors="coerce").astype(float) / cum
    if volume_col and volume_col in out:
        out[volume_col] = pd.to_numeric(out[volume_col], errors="coerce").astype(float) * cum
    out["adj_factor"] = cum
    return out


def load_adjusted_daily(con, codes=None) -> pd.DataFrame:
    """Daily candles with the confirmed adjustments applied. Columns: stock_code, ts, open, high, low, close, volume, adj_factor."""
    sql = ('SELECT stock_code, ts, open, high, low, close, volume FROM candles_cash '
           'WHERE "interval" = \'1day\'')
    if codes:
        names = ",".join("'" + str(c).replace("'", "") + "'" for c in codes)
        sql += f" AND stock_code IN ({names})"
    cur = con.execute(sql + " ORDER BY stock_code, ts")
    df = pd.DataFrame(cur.fetchall(), columns=["stock_code", "ts", "open", "high", "low", "close", "volume"])
    return adjust_candles(df, events_to_apply(read_table(con)))
