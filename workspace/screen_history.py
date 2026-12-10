"""What the five-year history says about each Screener setup, shown next to the setup, as pure functions plus one small drawing function.

WHY. The backtest (scripts/run_backtest.py, shown on the Evidence page) found no setup that did clearly better than ordinary trending days, and no sign that more agreeing technical votes
meant better trades. A screener that lists setups ranked by 'evidence' without saying that would imply more than the data supports. So the Screener now
  - shows a banner that states, from the backtest files themselves, what the history found (or that no history check has been run, or that it is out of date);
  - lists stocks A to Z instead of by 'evidence', because the evidence score did not rank anything;
  - adds a 'History' column giving each setup's reading: better than baseline, worse, no edge shown, or too few trades, with the edge in R and the number of trades.
Nothing here changes a signal, a plan or the signal log: the screener's rules and its numbers are exactly what they were.

THE WORDS ARE CAUTIOUS ON PURPOSE. 'No edge shown' means the 95% range of the setup's result minus the baseline's includes zero. It does not mean the setup is useless or that it works.
A reading is for 10 sessions with the exit at target 1 (the same view the Evidence page opens on); other holds and exit rules are on that page.

THE FILES (data/backtests/): meta.json (format, rules version, period, file sizes), summary.parquet (one row per setup x hold x exit rule), by_votes.parquet. Results for another rules version
are not shown as current.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

FORMAT_VERSION = 1
HOLD, SCHEME = 10, "t1"
MIN_FINISHED = 30
DIRECTION_NAME = {1: "long", -1: "short"}
WORDS = {"better": "Better than baseline", "worse": "Worse than baseline", "none": "No edge shown", "few": "Too few trades", "nobase": "No baseline to compare with"}
VOTE_ORDER = {"1 or less": 0, "2": 1, "3": 2, "4 or more": 3}
HISTORY_COLUMN = "History"


@dataclass
class Reading:
    key: str                  # better | worse | none | few | nobase
    label: str                # the setup's name
    direction: str            # long | short
    edge: float
    lo: float
    hi: float
    finished: int


@dataclass
class History:
    state: str                # ok | missing | corrupt | incompatible | stale_rules
    message: str = ""
    meta: dict = field(default_factory=dict)
    readings: dict = field(default_factory=dict)      # (setup, 'long'|'short') -> Reading
    votes: pd.DataFrame | None = None


def _num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def classify(finished, edge_lo, edge_hi) -> str:
    """better / worse / none (the range includes zero) / few (under 30 finished trades) / nobase (no baseline range). Boundaries: a range that only touches zero is 'none'."""
    if not (_num(finished) >= MIN_FINISHED):
        return "few"
    lo, hi = _num(edge_lo), _num(edge_hi)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return "nobase"
    if lo > 0:
        return "better"
    if hi < 0:
        return "worse"
    return "none"


def build_readings(summary: pd.DataFrame, hold: int = HOLD, scheme: str = SCHEME) -> dict:
    """{(setup key, 'long'|'short'): Reading} from the setup rows of the summary at one holding limit and exit rule."""
    out = {}
    if summary is None or len(summary) == 0:
        return out
    s = summary[(summary["kind"] == "setup") & (summary["hold"] == hold) & (summary["scheme"] == scheme)]
    for r in s.to_dict("records"):
        d = DIRECTION_NAME.get(int(r["direction"]))
        if d is None:
            continue
        fin = int(_num(r["finished"])) if math.isfinite(_num(r["finished"])) else 0
        out[(str(r["setup"]), d)] = Reading(classify(fin, r["edge_lo"], r["edge_hi"]), str(r["setup_label"]), d, _num(r["edge"]), _num(r["edge_lo"]), _num(r["edge_hi"]), fin)
    return out


def load(folder, rules_version) -> History:
    """Read the backtest files. Never raises. Anything but a complete, current set is reported as its own state, and no reading is given for it."""
    folder = Path(folder)
    mp = folder / "meta.json"
    if not mp.exists():
        return History("missing", "The history check has not been run.")
    try:
        meta = json.loads(mp.read_text(encoding="utf-8"))
        meta["built_at"], meta["rules_version"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        return History("corrupt", f"The history files can not be read ({type(e).__name__}).")
    if meta.get("version") != FORMAT_VERSION:
        return History("incompatible", f"The history files use format {meta.get('version')}, this page reads format {FORMAT_VERSION}.", meta)
    for name, size in (meta.get("files") or {}).items():
        p = folder / name
        if not p.exists() or p.stat().st_size != size:
            return History("corrupt", f"{name} is missing or changed since the run.", meta)
    if meta.get("rules_version") != rules_version:
        return History("stale_rules", f"The history is for rules version {meta.get('rules_version')}; the screener is now at version {rules_version}.", meta)
    try:
        summary = pd.read_parquet(folder / "summary.parquet")
        try:
            votes = pd.read_parquet(folder / "by_votes.parquet")
        except Exception:                                           # noqa: BLE001 - the votes table is optional
            votes = None
        readings = build_readings(summary)
    except Exception as e:                                          # noqa: BLE001
        return History("corrupt", f"The history files can not be read ({type(e).__name__}).", meta)
    return History("ok", "", meta, readings, votes)


# ================================================================ the words
def reading_text(r: Reading | None) -> str:
    if r is None:
        return "Not tested"
    if r.key == "few":
        return f"{WORDS['few']} ({r.finished:,})"
    if r.key == "nobase":
        return f"{WORDS['nobase']} ({r.finished:,} trades)"
    return f"{WORDS[r.key]} ({r.edge:+.2f} R, {r.finished:,} trades)"


def vote_line(votes: pd.DataFrame | None) -> str:
    """The average net R by number of agreeing technical votes, as numbers only. '' when there is no table."""
    if votes is None or len(votes) == 0:
        return ""
    parts = []
    for d, name in ((1, "Long"), (-1, "Short")):
        g = votes[votes["direction"] == d].copy()
        if g.empty:
            continue
        g["_o"] = g["votes"].map(VOTE_ORDER)
        g = g.sort_values("_o")
        parts.append(f"{name}: " + ", ".join(f"{b} {_num(v):+.2f}" for b, v in zip(g["votes"], g["avg_r_net"])))
    if not parts:
        return ""
    return ("Average result per trade in R, after costs, by how many technical votes agreed with the trade (10 sessions, exit at target 1) - " + "; ".join(parts)
            + ". No range is computed for this table, so small differences between the numbers are within noise.")


def _names(items) -> str:
    return ", ".join(f"{r.label} ({r.direction})" for r in items)


def banner(hist: History) -> tuple:
    """(level, [lines]). level is 'info' or 'warning'. The first line is the headline."""
    if hist.state == "missing":
        return "info", ["No history check has been run, so nothing is known about whether these setups did better than ordinary trending days. Treat them as unvalidated.",
                        "Run  python scripts/run_backtest.py  to check them (a few minutes)."]
    if hist.state == "stale_rules":
        return "warning", [hist.message + " Those results do not describe today's rules, so they are not shown here.", "Run  python scripts/run_backtest.py  again."]
    if hist.state != "ok":
        return "warning", [hist.message + " No history is shown.", "Run  python scripts/run_backtest.py  again."]
    meta = hist.meta
    rs = list(hist.readings.values())
    better = [r for r in rs if r.key == "better"]
    worse = [r for r in rs if r.key == "worse"]
    tested = [r for r in rs if r.key in ("better", "worse", "none", "nobase")]
    period = f"{meta.get('first_day')} to {meta.get('last_day')}"
    if not tested:
        head = f"The history ({period}) has too few trades for any of these setups to say anything."
        level = "warning"
    elif not better:
        head = (f"In the {period} history (rules version {meta.get('rules_version')}, after costs) none of the {len(tested)} setups did clearly better than ordinary days in a trend."
                + (f" {len(worse)} did clearly worse: {_names(worse)}." if worse else ""))
        level = "warning"
    else:
        head = (f"In the {period} history (rules version {meta.get('rules_version')}, after costs) {len(better)} of {len(tested)} setups did clearly better than ordinary days in a trend: {_names(better)}."
                f" With {len(tested)} setups compared, some look better by luck: the Evidence page shows whether it held across holding periods and years."
                + (f" {len(worse)} did clearly worse: {_names(worse)}." if worse else ""))
        level = "info"
    lines = [head, "The list below is sorted A to Z by symbol, not by quality. 'Evidence' counts how many indicators agree; it is not a measured edge."]
    v = vote_line(hist.votes)
    if v:
        lines.append(v)
    return level, lines


def render_banner(hist: History):
    """Draw the banner at the top of the Screener, and a button to the Evidence page when that page exists."""
    import streamlit as st
    from workspace import nav
    level, lines = banner(hist)
    getattr(st, level)("**Read this first.** " + lines[0] + "".join("\n\n" + x for x in lines[1:]))
    nav.open_button("evidence", "See the evidence", "sc_open_evidence")


# ================================================================ the table
def neutral_order(df: pd.DataFrame) -> pd.DataFrame:
    """The signals sorted A to Z by symbol (then by setup), with a fresh row number. The screener's own order is by 'evidence', which the history does not support as a ranking."""
    if df is None or len(df) == 0 or "symbol" not in df.columns:
        return df
    cols = ["symbol"] + (["setup"] if "setup" in df.columns else [])
    return df.sort_values(cols, kind="stable").reset_index(drop=True)


def with_history(display: pd.DataFrame, signals: pd.DataFrame, hist: History) -> pd.DataFrame:
    """The display table with a 'History' column after 'Setup', row for row with the signals it was built from. Returns the table unchanged when there is no current history, no rows, or
    the two do not line up."""
    if hist is None or hist.state != "ok" or display is None or len(display) == 0 or signals is None or len(signals) != len(display):
        return display
    if not {"setup", "direction"} <= set(signals.columns):
        return display
    texts = [reading_text(hist.readings.get((str(s), str(d)))) for s, d in zip(signals["setup"], signals["direction"])]
    out = display.copy()
    pos = list(out.columns).index("Setup") + 1 if "Setup" in out.columns else len(out.columns)
    out.insert(pos, HISTORY_COLUMN, texts)
    return out
