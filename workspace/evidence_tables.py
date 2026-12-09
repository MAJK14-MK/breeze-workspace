"""Everything the Evidence page works out before drawing, as pure functions (no Streamlit): the verdict wording, the tables, the consistency counts and the plain-language
list of assumptions. The wording is deliberately cautious: a result is 'better than its baseline', 'worse', or 'can not be told apart', never 'works'."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MIN_RESULT = 30
DIRECTION_NAMES = {1: "Long", -1: "Short"}
SCHEME_NAMES = {"t1": "Exit at target 1", "t2": "Exit at target 2"}
REASON_NAMES = {"target": "Target", "target_gap": "Target (gap)", "stop": "Stop", "stop_gap": "Stop (gap)", "time": "Time limit"}
STATUS_NAMES = {"closed": "Finished", "open": "Still running", "pending": "No candle yet", "skip_zone": "Not entered: opened above the zone", "skip_stop": "Not entered: opened at the stop",
                "skip_target": "Not entered: opened at the target", "no_prices": "No candles", "restart": "Restarted at a demerger", "bad": "Bad levels", "bad_log": "Bad log row", "dropped": "Dropped"}
READ_FIRST = ["A result here is a measurement of what the rules did, not a promise of what they will do.",
              "Many comparisons are made (8 setups x 3 holding periods x 2 exit rules), so a few will look better than their baseline by luck alone. Trust only a pattern that appears in several of them.",
              "The history tests the price-based setups only, on today's F&O stocks over a rising market. The F&O verdict can only be measured by the live log, which needs weeks."]


def num(x) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def verdict(row) -> str:
    """The setup's result against its baseline, in plain words."""
    fin = num(row.get("finished"))
    if not (fin >= MIN_RESULT):                         # also true when the count is missing (NaN)
        return "Too few trades to say"
    lo, hi = num(row.get("edge_lo")), num(row.get("edge_hi"))
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return "No baseline to compare with"
    if lo > 0:
        return "Better than its baseline"
    if hi < 0:
        return "Worse than its baseline"
    return "Cannot be told apart from its baseline"


def fmt_r(x, signed=True) -> str:
    v = num(x)
    return "–" if not math.isfinite(v) else (f"{v:+.2f}" if signed else f"{v:.2f}")


def fmt_range(lo, hi) -> str:
    return "–" if not (math.isfinite(num(lo)) and math.isfinite(num(hi))) else f"{num(lo):+.2f} to {num(hi):+.2f}"


def history_table(summary: pd.DataFrame, hold: int, scheme: str, direction: int | None = None) -> pd.DataFrame:
    """The table shown for one holding period and exit rule: each setup, the all-setups row, then the two baselines. direction None means both. Columns are display-ready text
    except the numbers the charts use (kept as extra hidden columns: _avg, _lo, _hi, _base)."""
    cols = ["Setup", "Direction", "Finished trades", "Win rate", "Average R (net)", "95% range", "Baseline R", "Edge over baseline", "Edge 95% range", "Reading"]
    if summary is None or len(summary) == 0:
        return pd.DataFrame(columns=cols + ["_avg", "_lo", "_hi", "_base", "_kind"])
    s = summary[(summary["hold"] == hold) & (summary["scheme"] == scheme)]
    if direction in (1, -1):
        s = s[s["direction"] == direction]
    order = {"setup": 0, "all": 1, "base_trend": 2, "base_all": 3}
    s = s.assign(_o=s["kind"].map(order)).sort_values(["_o", "direction", "setup"], ascending=[True, False, True], kind="stable")
    rows = []
    for r in s.to_dict("records"):
        is_setup = r["kind"] in ("setup", "all")
        rows.append({"Setup": r["setup_label"], "Direction": DIRECTION_NAMES.get(int(r["direction"]), ""), "Finished trades": int(r["finished"]) if num(r["finished"]) == num(r["finished"]) else 0,
                     "Win rate": "–" if not math.isfinite(num(r["win_rate"])) else f"{num(r['win_rate']) * 100:.0f}%", "Average R (net)": fmt_r(r["avg_r_net"]), "95% range": fmt_range(r["net_lo"], r["net_hi"]),
                     "Baseline R": fmt_r(r["base_net"]) if is_setup else "", "Edge over baseline": fmt_r(r["edge"]) if is_setup else "", "Edge 95% range": fmt_range(r["edge_lo"], r["edge_hi"]) if is_setup else "",
                     "Reading": verdict(r) if is_setup else "Baseline: same trade mechanics, no setup condition", "_avg": num(r["avg_r_net"]), "_lo": num(r["net_lo"]), "_hi": num(r["net_hi"]),
                     "_base": num(r["base_net"]), "_kind": r["kind"]})
    return pd.DataFrame(rows, columns=cols + ["_avg", "_lo", "_hi", "_base", "_kind"])


def consistency(summary: pd.DataFrame) -> pd.DataFrame:
    """For every setup and direction: in how many of the hold x exit-rule combinations is the edge clearly positive, clearly negative, or undecided? 'Of' is the number of
    combinations that have enough trades to say."""
    cols = ["Setup", "Direction", "Better", "Worse", "Undecided", "Of"]
    if summary is None or len(summary) == 0:
        return pd.DataFrame(columns=cols)
    s = summary[summary["kind"].isin(["setup"]) & (summary["finished"] >= MIN_RESULT) & summary["edge_lo"].notna()]
    rows = []
    for (label, dr), g in s.groupby(["setup_label", "direction"], sort=True):
        better, worse = int((g["edge_lo"] > 0).sum()), int((g["edge_hi"] < 0).sum())
        rows.append({"Setup": label, "Direction": DIRECTION_NAMES.get(int(dr), ""), "Better": better, "Worse": worse, "Undecided": int(len(g) - better - worse), "Of": int(len(g))})
    return pd.DataFrame(rows, columns=cols)


def luck_note(summary: pd.DataFrame) -> str:
    """How many of the setup comparisons look 'significant', against how many would by chance alone (5%)."""
    if summary is None or len(summary) == 0:
        return ""
    s = summary[(summary["kind"] == "setup") & (summary["finished"] >= MIN_RESULT) & summary["edge_lo"].notna()]
    n = len(s)
    if n == 0:
        return ""
    sig = int(((s["edge_lo"] > 0) | (s["edge_hi"] < 0)).sum())
    return f"{sig} of {n} setup comparisons have an interval that excludes zero. With no real effect at all, about {n * 0.05:.0f} would be expected by luck. Several come from the same trades, so they are not independent."


def year_table(by_year: pd.DataFrame, direction: int) -> pd.DataFrame:
    """Average net R by year: one row per setup (and the two baselines), one column per year, for one direction."""
    if by_year is None or len(by_year) == 0:
        return pd.DataFrame()
    d = by_year[by_year["direction"] == direction]
    if d.empty:
        return pd.DataFrame()
    t = d.pivot_table(index="label", columns="year", values="avg_r_net", aggfunc="first")
    n = d.pivot_table(index="label", columns="year", values="finished", aggfunc="first")
    names = {"base_trend": "Baseline: days in a trend", "base_all": "Baseline: all days"}
    from core import screener
    names.update({k: s.label for k, s in screener.SETUPS.items()})
    t.index = [names.get(i, i) for i in t.index]
    n.index = t.index
    out = t.copy()
    for c in t.columns:
        out[c] = [("–" if not math.isfinite(num(v)) else f"{num(v):+.2f} ({int(num(n.loc[i, c]))})") for i, v in zip(t.index, t[c])]
    out.columns = [str(c) for c in out.columns]
    return out.reset_index().rename(columns={"index": "Setup"})


def votes_table(by_votes: pd.DataFrame) -> pd.DataFrame:
    if by_votes is None or len(by_votes) == 0:
        return pd.DataFrame(columns=["Direction", "Technical votes in the trade's direction", "Finished trades", "Average R (net)"])
    order = {"1 or less": 0, "2": 1, "3": 2, "4 or more": 3}
    v = by_votes.assign(_o=by_votes["votes"].map(order)).sort_values(["direction", "_o"], ascending=[False, True])
    return pd.DataFrame({"Direction": v["direction"].map(DIRECTION_NAMES), "Technical votes in the trade's direction": v["votes"], "Finished trades": v["finished"].astype(int), "Average R (net)": v["avg_r_net"].map(fmt_r)})


def assumption_lines(meta: dict) -> list:
    """The assumptions behind a backtest, in plain words, from its meta."""
    p = meta.get("params", {})
    seg = meta.get("long_segment", "delivery")
    return [f"Period tested: {meta.get('first_day')} to {meta.get('last_day')}, {meta.get('stocks')} stocks ({meta.get('stock_days', 0):,} stock-days). Rules version {meta.get('rules_version')}.",
            f"Entry at the next session's open, only inside the plan's entry zone; stop 1.5 ATR; target 1 or 2 from the plan; time limit of 5, 10 or 20 sessions. If a session touched both stop and target, the stop is assumed.",
            f"Costs: statutory charges as of {p.get('rates_as_of')} (STT, exchange, SEBI, stamp duty, GST); brokerage Rs {num(p.get('brokerage_flat_delivery')):g} per delivery order and Rs {num(p.get('brokerage_flat_futures')):g} per futures order; "
            f"slippage {num(p.get('slippage_pct')) * 100:.2f}% on each side. Longs are costed as {seg}, shorts as futures. These are assumptions: replace them with your own in the run command.",
            f"Sizing: capital Rs {num(p.get('capital')):,.0f}, {num(p.get('risk_pct')):g}% of capital risked per trade; one R is the money risked between entry and stop.",
            f"Setup signals are thinned: after a signal the same stock and setup are ignored for {meta.get('cooldown')} sessions. The baseline uses every {meta.get('stride')}th session of every stock.",
            f"Intervals resample whole calendar months ({meta.get('bootstrap_draws')} draws), because trades in the same month share one market."]


def live_counts(outcomes: pd.DataFrame) -> dict:
    """{'signals', 'days', 'finished', 'open', 'not_entered', 'unusable'} for the live outcome table."""
    if outcomes is None or len(outcomes) == 0:
        return {"signals": 0, "days": 0, "finished": 0, "open": 0, "not_entered": 0, "unusable": 0}
    st = outcomes["status"].astype(str)
    return {"signals": int(len(outcomes)), "days": int(outcomes["signal_date"].nunique()), "finished": int((st == "closed").sum()), "open": int(st.isin(["open"]).sum()),
            "not_entered": int(st.str.startswith("skip").sum() + (st == "pending").sum()), "unusable": int(st.isin(["no_prices", "restart", "bad", "bad_log"]).sum())}


def finished_table(outcomes: pd.DataFrame) -> pd.DataFrame:
    cols = ["Signal date", "Symbol", "Setup", "Direction", "F&O verdict", "Entry date", "Exit date", "Exit", "Sessions", "R (gross)", "R (net)"]
    if outcomes is None or len(outcomes) == 0:
        return pd.DataFrame(columns=cols)
    f = outcomes[outcomes["status"] == "closed"].sort_values(["signal_date", "symbol"], ascending=[False, True], kind="stable")
    return pd.DataFrame({"Signal date": f["signal_date"].astype(str), "Symbol": f["symbol"], "Setup": f["setup_label"], "Direction": f["direction"].str.capitalize(), "F&O verdict": f["fo_verdict"],
                         "Entry date": pd.to_datetime(f["entry_date"]).dt.strftime("%Y-%m-%d"), "Exit date": pd.to_datetime(f["exit_date"]).dt.strftime("%Y-%m-%d"), "Exit": f["reason"].map(REASON_NAMES).fillna(f["reason"]),
                         "Sessions": f["held"].astype(int), "R (gross)": f["r_gross"], "R (net)": f["r_net"]})[cols].reset_index(drop=True)


def open_table(outcomes: pd.DataFrame) -> pd.DataFrame:
    cols = ["Signal date", "Symbol", "Setup", "Direction", "Entry date", "Entry", "Stop", "Target 1", "Sessions so far", "R so far", "Status"]
    if outcomes is None or len(outcomes) == 0:
        return pd.DataFrame(columns=cols)
    o = outcomes[outcomes["status"].isin(["open", "pending", "skip_zone", "skip_stop", "skip_target"])].sort_values(["signal_date", "symbol"], ascending=[False, True], kind="stable")
    return pd.DataFrame({"Signal date": o["signal_date"].astype(str), "Symbol": o["symbol"], "Setup": o["setup_label"], "Direction": o["direction"].str.capitalize(),
                         "Entry date": pd.to_datetime(o["entry_date"]).dt.strftime("%Y-%m-%d").fillna(""), "Entry": o["entry"], "Stop": o["stop"], "Target 1": o["t1"], "Sessions so far": o["held"].astype(int),
                         "R so far": o["r_mark"], "Status": o["status"].map(STATUS_NAMES)})[cols].reset_index(drop=True)


def live_scorecard(card: pd.DataFrame) -> pd.DataFrame:
    """The scorecard in display form."""
    cols = ["Setup", "Direction", "Signals", "Entered", "Finished", "Still running", "Win rate", "Average R (net)", "How much to trust it"]
    if card is None or len(card) == 0:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame({"Setup": card.iloc[:, 0].astype(str), "Direction": card.iloc[:, 1].astype(str).str.capitalize(), "Signals": card["signals"].astype(int), "Entered": card["taken"].astype(int),
                         "Finished": card["finished"].astype(int), "Still running": card["open"].astype(int), "Win rate": card["win_rate"].map(lambda x: "–" if not math.isfinite(num(x)) else f"{num(x) * 100:.0f}%"),
                         "Average R (net)": card["avg_r_net"].map(fmt_r), "How much to trust it": card["sample"].map({"enough to look at": "Enough to look at (still one market)", "too few": "Too few: a handful of trades says nothing", "none finished": "None finished yet"})})[cols]
