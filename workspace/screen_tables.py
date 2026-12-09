"""Filters and table building for the Screener page. Pure functions (no Streamlit), so they can be tested on their own."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core import screener

GREEN, RED, AMBER = "#0f9d58", "#d93025", "#b7791f"
CRORE = 1.0e7
DIRECTIONS = ["All", "Long", "Short"]
VERDICTS = ["Supports", "Neutral", "Against", "n/a"]
RR_CHOICES = {"Any": 0.0, "1.0 or more": 1.0, "1.5 or more": 1.5, "2.0 or more": 2.0}
SETUP_LABELS = {k: s.label for k, s in screener.SETUPS.items()}
LABEL_TO_KEY = {v: k for k, v in SETUP_LABELS.items()}
DEFAULT_FILTERS = {"direction": "All", "setups": [], "verdicts": [], "min_evidence": -99.0, "min_rr": 0.0, "min_turnover_cr": 0.0, "fno_only": True, "best_only": True, "search": ""}
COLUMNS = ["Symbol", "Setup", "Dir", "Evidence", "F&O", "Price", "Entry", "Stop", "Target 1", "R:R", "Risk %", "Room", "Flags"]


def apply_filters(signals: pd.DataFrame, f: dict | None = None) -> pd.DataFrame:
    """The signals that pass every filter. 'One row per stock' is applied last, so it picks the best of what is left."""
    f = {**DEFAULT_FILTERS, **(f or {})}
    if signals is None or len(signals) == 0:
        return signals.iloc[:0] if signals is not None else pd.DataFrame(columns=screener.SIGNAL_COLUMNS)
    d = signals
    keep = pd.Series(True, index=d.index)
    if f["direction"] in ("Long", "Short"):
        keep &= d["direction"] == f["direction"].lower()
    if f["setups"]:
        keys = [LABEL_TO_KEY.get(x, x) for x in f["setups"]]
        keep &= d["setup"].isin(keys)
    if f["verdicts"]:
        keep &= d["fo_verdict"].isin(f["verdicts"])
    keep &= d["evidence"] >= float(f["min_evidence"])
    if float(f["min_rr"]) > 0:
        keep &= d["rr_t1"] >= float(f["min_rr"])
    if float(f["min_turnover_cr"]) > 0:
        keep &= d["turnover_20"] >= float(f["min_turnover_cr"]) * CRORE
    if f["fno_only"]:
        keep &= d["has_fno"].astype(bool)
    q = str(f["search"] or "").strip().lower()
    if q:
        keep &= d["symbol"].str.lower().str.contains(q, regex=False) | d["name"].str.lower().str.contains(q, regex=False)
    out = d[keep].reset_index(drop=True)
    return screener.best_per_stock(out) if f["best_only"] else out


def _fmt_range(lo, hi) -> str:
    return "–" if not (math.isfinite(lo) and math.isfinite(hi)) else f"{lo:,.2f} – {hi:,.2f}"


def build_display(signals: pd.DataFrame) -> pd.DataFrame:
    """The table the user sees, one row per signal, in the order given. Percent columns are in percent (3.0 means 3.0%)."""
    s = signals
    return pd.DataFrame({
        "Symbol": s["symbol"].astype(str).tolist(),
        "Setup": s["setup_label"].astype(str).tolist(),
        "Dir": ["▲ Long" if d == "long" else "▼ Short" for d in s["direction"]],
        "Evidence": s["evidence"].astype(float).tolist(),
        "F&O": s["fo_verdict"].astype(str).tolist(),
        "Price": s["close"].astype(float).tolist(),
        "Entry": [_fmt_range(a, b) for a, b in zip(s["entry_low"].astype(float), s["entry_high"].astype(float))],
        "Stop": s["stop"].astype(float).tolist(),
        "Target 1": s["t1"].astype(float).tolist(),
        "R:R": s["rr_t1"].astype(float).tolist(),
        "Risk %": (s["risk_pct"].astype(float) * 100).tolist(),
        "Room": s["room"].astype(str).tolist(),
        "Flags": [0 if not x else len([y for y in str(x).split("; ") if y]) for x in s["flags"]],
    }, columns=COLUMNS)


def column_formats() -> dict:
    return {"Evidence": "%+.1f", "Price": "%.2f", "Stop": "%.2f", "Target 1": "%.2f", "R:R": "%.1f", "Risk %": "%.1f%%", "Flags": "%d"}


def _tone_verdict(v):
    return f"color: {GREEN}; font-weight: 600" if v == "Supports" else (f"color: {RED}; font-weight: 600" if v == "Against" else "")


def _tone_dir(v):
    return f"color: {GREEN}" if isinstance(v, str) and v.startswith("▲") else (f"color: {RED}" if isinstance(v, str) and v.startswith("▼") else "")


def _tone_room(v):
    return f"color: {GREEN}" if v == "Good room" else (f"color: {RED}" if v == "Poor room" else (f"color: {AMBER}" if v == "Thin room" else ""))


def style_display(table: pd.DataFrame):
    sty = table.style
    for col, fn in (("F&O", _tone_verdict), ("Dir", _tone_dir), ("Room", _tone_room)):
        if col in table.columns:
            sty = sty.map(fn, subset=[col])
    return sty


def row_from_selection(selection, order) -> tuple | None:
    """The (symbol, setup) of the clicked row. `selection` is Streamlit's dataframe state; `order` the list of keys in the displayed order."""
    try:
        rows = list(selection["selection"]["rows"]) if selection else []
    except (KeyError, TypeError):
        return None
    if rows and isinstance(rows[0], int) and 0 <= rows[0] < len(order):
        return order[rows[0]]
    return None


def summary_text(all_signals: pd.DataFrame, shown: pd.DataFrame) -> str:
    n_all, n_shown = len(all_signals), len(shown)
    stocks = shown["symbol"].nunique() if n_shown else 0
    long_n = int((shown["direction"] == "long").sum()) if n_shown else 0
    return f"{n_shown} setup(s) on {stocks} stock(s) shown ({long_n} long, {n_shown - long_n} short) of {n_all} found today."


def why_lines(row) -> list:
    """The bullet points for the detail panel: the setup rule and the reasons, from the signal's 'why' text."""
    txt = row["why"] if "why" in row else ""
    return [x.strip() for x in str(txt).split(" | ") if x.strip()]


def flag_lines(row) -> list:
    txt = row["flags"] if "flags" in row else ""
    return [x.strip() for x in str(txt).split("; ") if x.strip()]
