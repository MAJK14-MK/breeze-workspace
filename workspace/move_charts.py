"""Altair charts for the F&O Move page: the open-interest ladder, the change in open interest, the volatility smile, the expiries side by side, the
history lines and the futures panels. Pure functions (data frame in, chart out, no Streamlit), so they can be checked as specifications and rendered
to images in tests.

All price axes are quantitative (not one slot per strike) so that reference lines can sit at any price - the spot, the forward, the walls and max pain -
and every bar is drawn between explicit strike bounds so its thickness is exact.
"""
from __future__ import annotations

import math

import altair as alt
import numpy as np
import pandas as pd

CALL, PUT = "#1a73e8", "#f29900"
GREEN, RED, GREY = "#0f9d58", "#d93025", "#8a8f98"
SPOT_C, FWD_C, MAXPAIN_C = "#202124", "#5f6368", "#8e24aa"
BUILDUP_COLOURS = {"long_buildup": GREEN, "short_covering": "#7ccba2", "short_buildup": RED, "long_unwinding": "#ee9a94", "none": GREY}
Y_EXTENT = 56
ABS_LABEL = "format(abs(datum.value), '~s')"


def _step(strikes) -> float:
    k = np.sort(np.unique(np.asarray(strikes, dtype=float)))
    k = k[np.isfinite(k)]
    if len(k) > 1:
        d = np.diff(k)
        d = d[d > 0]
        if len(d):
            return float(np.median(d))
    return float(max(k[0] * 0.005, 0.5)) if len(k) else 1.0


def _empty(text: str, height: int = 120):
    return alt.Chart(pd.DataFrame({"x": [0]})).mark_text(text=text, size=13, color=GREY).properties(height=height)


def _yaxis(strikes, title=None):
    k = np.sort(np.unique(np.asarray(strikes, dtype=float)))
    every = max(1, len(k) // 12)
    return alt.Axis(title=title, values=[float(x) for x in k[::every]], minExtent=Y_EXTENT, maxExtent=Y_EXTENT, grid=True, gridOpacity=0.2, format=",.0f" if k.max() >= 1000 else ",.2f")


def reference_lines(spot, forward, call_wall, put_wall, max_pain) -> list:
    """(label, price, colour, dash) for every reference line that has a price, in drawing order. The forward is left out when it sits on the spot."""
    out = []
    for label, p, c, dash in (("Spot", spot, SPOT_C, []), ("Forward", forward, FWD_C, [2, 3]), ("Call wall", call_wall, CALL, [6, 4]),
                              ("Put wall", put_wall, PUT, [6, 4]), ("Max pain", max_pain, MAXPAIN_C, [1, 2])):
        if p is not None and math.isfinite(float(p)):
            out.append((label, float(p), c, dash))
    if len(out) > 1 and out[1][0] == "Forward" and out[0][0] == "Spot" and abs(out[1][1] - out[0][1]) <= 1e-9 * max(1.0, abs(out[0][1])):
        out.pop(1)
    return out


def _label(n, p) -> str:
    return f"{n} {p:,.0f}" if abs(p) >= 1000 else f"{n} {p:,.2f}"


def label_plan(refs, ydomain, step) -> list:
    """Where each reference line is drawn: a list of dicts with label, price, y (where the text sits), colour, dash, inside (draw the line), baseline.
    Lines inside the price axis get a line and a label; lines outside it get only an edge label with an arrow ('▲ Call wall 27,550'). Labels that would
    sit within 1.5 strike steps of the one above them are put below their line instead of above."""
    lo, hi = ydomain
    out = []
    for n, p, c, d in sorted(refs, key=lambda r: -r[1]):
        if lo <= p <= hi:
            out.append({"label": _label(n, p), "price": p, "y": p, "colour": c, "dash": d, "inside": True, "baseline": "bottom"})
        elif p > hi:
            out.append({"label": "▲ " + _label(n, p), "price": p, "y": hi - 0.9 * step, "colour": c, "dash": d, "inside": False, "baseline": "bottom"})
        else:
            out.append({"label": "▼ " + _label(n, p), "price": p, "y": lo + 0.9 * step, "colour": c, "dash": d, "inside": False, "baseline": "top"})
    prev_y = None
    for o in out:
        if o["inside"] and prev_y is not None and prev_y - o["y"] < 1.5 * step:
            o["baseline"] = "top"
        if o["inside"] and o["baseline"] == "bottom":
            prev_y = o["y"]
        elif o["inside"]:
            prev_y = o["y"] - 1.5 * step               # a label below its line takes the space under it
    return out


def _lines_layers(refs, ydomain, xdomain, step):
    plan = label_plan(refs, ydomain, step)
    if not plan:
        return []
    yscale = alt.Scale(domain=list(ydomain), nice=False, zero=False)
    xscale = alt.Scale(domain=list(xdomain), nice=False)
    layers = []
    for o in plan:
        if o["inside"]:
            layers.append(alt.Chart(pd.DataFrame({"price": [o["price"]]})).mark_rule(color=o["colour"], strokeWidth=1.3, strokeDash=o["dash"]).encode(y=alt.Y("price:Q", scale=yscale)))
    for baseline in ("bottom", "top"):
        rows = [o for o in plan if o["baseline"] == baseline]
        if rows:
            df = pd.DataFrame({"label": [o["label"] for o in rows], "y": [o["y"] for o in rows], "colour": [o["colour"] for o in rows], "x": xdomain[1]})
            layers.append(alt.Chart(df).mark_text(align="right", baseline=baseline, dx=-3, dy=-2 if baseline == "bottom" else 3, fontSize=10, fontWeight="bold").encode(
                x=alt.X("x:Q", scale=xscale), y=alt.Y("y:Q", scale=yscale), text="label:N", color=alt.Color("colour:N", scale=None)))
    return layers


def oi_ladder_chart(lad: pd.DataFrame, refs=(), height: int = 460):
    """Calls to the right, puts to the left, one bar per strike, with the reference lines. lad is the (windowed) ladder."""
    if lad is None or len(lad) == 0 or not (np.nansum(lad["call_oi"]) + np.nansum(lad["put_oi"]) > 0):
        return _empty("No open interest stored for this expiry", height)
    half = _step(lad["strike"]) * 0.42
    c = lad[lad["call_oi"] > 0]
    p = lad[lad["put_oi"] > 0]
    calls = pd.DataFrame({"lo": c["strike"] - half, "hi": c["strike"] + half, "x0": 0.0, "x1": c["call_oi"], "Side": "Calls", "Strike": c["strike"], "OI": c["call_oi"],
                          "Change": c["call_d_oi"]})
    puts = pd.DataFrame({"lo": p["strike"] - half, "hi": p["strike"] + half, "x0": -p["put_oi"], "x1": 0.0, "Side": "Puts", "Strike": p["strike"], "OI": p["put_oi"], "Change": p["put_d_oi"]})
    bars = pd.concat([calls, puts], ignore_index=True)
    xm = float(max(np.nanmax(lad["call_oi"]), np.nanmax(lad["put_oi"]))) * 1.08
    ylo, yhi = float(lad["strike"].min() - 2 * half), float(lad["strike"].max() + 2 * half)
    yscale = alt.Scale(domain=[ylo, yhi], nice=False, zero=False)
    xscale = alt.Scale(domain=[-xm, xm], nice=False)
    tip = [alt.Tooltip("Side:N"), alt.Tooltip("Strike:Q", format=",.2f"), alt.Tooltip("OI:Q", format=",.0f", title="Open interest"), alt.Tooltip("Change:Q", format="+,.0f", title="Change since the previous snapshot")]
    layer = alt.Chart(bars).mark_bar(opacity=0.82).encode(
        y=alt.Y("lo:Q", scale=yscale, axis=_yaxis(lad["strike"])), y2="hi:Q", x=alt.X("x0:Q", scale=xscale, axis=alt.Axis(title="Open interest: puts left, calls right", labelExpr=ABS_LABEL, grid=True, gridOpacity=0.2)),
        x2="x1:Q", color=alt.Color("Side:N", scale=alt.Scale(domain=["Calls", "Puts"], range=[CALL, PUT]), legend=alt.Legend(title=None, orient="top-left", direction="horizontal")), tooltip=tip)
    return alt.layer(layer, *_lines_layers(list(refs), (ylo, yhi), (-xm, xm), half / 0.42)).properties(height=height)


def doi_chart(lad: pd.DataFrame, refs=(), height: int = 460):
    """The change in open interest by strike: calls in the upper half of each strike's band, puts in the lower half, rising to the right and falling to the left.
    Only comparable strikes are drawn."""
    if lad is None or len(lad) == 0:
        return _empty("No data", height)
    oc, op = lad[lad["call_status"] == "ok"], lad[lad["put_status"] == "ok"]
    if len(oc) + len(op) == 0:
        return _empty("No strike can be compared with a previous snapshot", height)
    half = _step(lad["strike"]) * 0.42
    calls = pd.DataFrame({"lo": oc["strike"], "hi": oc["strike"] + half, "d": oc["call_d_oi"], "Side": "Calls", "Strike": oc["strike"], "OI": oc["call_oi"]})
    puts = pd.DataFrame({"lo": op["strike"] - half, "hi": op["strike"], "d": op["put_d_oi"], "Side": "Puts", "Strike": op["strike"], "OI": op["put_oi"]})
    bars = pd.concat([calls, puts], ignore_index=True)
    bars["x0"] = 0.0
    xm = float(np.nanmax(np.abs(bars["d"]))) * 1.1 or 1.0
    ylo, yhi = float(lad["strike"].min() - 2 * half), float(lad["strike"].max() + 2 * half)
    yscale, xscale = alt.Scale(domain=[ylo, yhi], nice=False, zero=False), alt.Scale(domain=[-xm, xm], nice=False)
    tip = [alt.Tooltip("Side:N"), alt.Tooltip("Strike:Q", format=",.2f"), alt.Tooltip("d:Q", format="+,.0f", title="Change"), alt.Tooltip("OI:Q", format=",.0f", title="Open interest now")]
    layer = alt.Chart(bars).mark_bar(opacity=0.85).encode(
        y=alt.Y("lo:Q", scale=yscale, axis=_yaxis(lad["strike"])), y2="hi:Q", x=alt.X("x0:Q", scale=xscale, axis=alt.Axis(title="Change in open interest (as stored)", labelExpr="datum.value > 0 ? '+' + format(datum.value, '~s') : format(datum.value, '~s')", grid=True, gridOpacity=0.2)),
        x2="d:Q", color=alt.Color("Side:N", scale=alt.Scale(domain=["Calls", "Puts"], range=[CALL, PUT]), legend=alt.Legend(title=None, orient="top-left", direction="horizontal")), tooltip=tip)
    zero = alt.Chart(pd.DataFrame({"x": [0.0]})).mark_rule(color=GREY, strokeWidth=1).encode(x=alt.X("x:Q", scale=xscale))
    return alt.layer(layer, zero, *_lines_layers([r for r in refs if r[0] in ("Spot",)], (ylo, yhi), (-xm, xm), half / 0.42)).properties(height=height)


def smile_chart(rows: pd.DataFrame, forward: float = float("nan"), height: int = 300):
    """Implied volatility against strike for the strikes with a usable volatility (calls above the forward, puts below it)."""
    r = rows[rows["iv"].notna()] if rows is not None and len(rows) else None
    if r is None or r.empty:
        return _empty("No strike has a usable implied volatility", height)
    d = pd.DataFrame({"Strike": r["strike_price"], "IV %": r["iv"] * 100, "Side": np.where(r["opt_type"].astype(str).str.upper() == "CE", "Calls", "Puts"), "Delta": r["delta"]}).sort_values("Strike")
    base = alt.Chart(d).encode(x=alt.X("Strike:Q", scale=alt.Scale(zero=False, nice=False), axis=alt.Axis(title="Strike", format=",.0f" if d["Strike"].max() >= 1000 else ",.2f")),
                               y=alt.Y("IV %:Q", scale=alt.Scale(zero=False), axis=alt.Axis(title="Implied volatility (%)", minExtent=Y_EXTENT)),
                               color=alt.Color("Side:N", scale=alt.Scale(domain=["Calls", "Puts"], range=[CALL, PUT]), legend=alt.Legend(title=None, orient="top-right", direction="horizontal")),
                               tooltip=[alt.Tooltip("Side:N"), alt.Tooltip("Strike:Q", format=",.2f"), alt.Tooltip("IV %:Q", format=".1f"), alt.Tooltip("Delta:Q", format=".2f")])
    layers = [base.mark_line(strokeWidth=1.4), base.mark_point(filled=True, size=34)]
    if forward is not None and math.isfinite(float(forward)):
        layers.append(alt.Chart(pd.DataFrame({"f": [float(forward)]})).mark_rule(color=FWD_C, strokeDash=[2, 3]).encode(x="f:Q"))
    return alt.layer(*layers).properties(height=height)


def term_chart(term: pd.DataFrame, height: int = 170):
    """One bar per expiry from the lower to the upper end of the one-standard-deviation range, with a tick at the forward."""
    t = term.dropna(subset=["low", "high"]) if term is not None and len(term) else None
    if t is None or t.empty:
        return _empty("No expiry has an expected move", height)
    d = pd.DataFrame({"Expiry": [f"{pd.Timestamp(e):%d %b} · {int(n)}d" for e, n in zip(t["expiry"], t["dte"])], "low": t["low"], "high": t["high"], "forward": t["forward"],
                      "IV %": t["atm_iv"] * 100, "Quality": t["quality"], "opacity": np.where(t["quality"].isin(["good", "thin"]), 0.75, 0.35)})
    order = list(d["Expiry"])
    ylab = alt.Y("Expiry:N", sort=order, axis=alt.Axis(title=None, minExtent=70))
    lo, hi = float(min(d["low"].min(), d["forward"].min())), float(max(d["high"].max(), d["forward"].max()))
    pad = (hi - lo) * 0.03 or hi * 0.01
    xscale = alt.Scale(domain=[lo - pad, hi + pad], zero=False, nice=False)
    bars = alt.Chart(d).mark_bar(height=16, color=CALL).encode(y=ylab, x=alt.X("low:Q", scale=xscale, axis=alt.Axis(title="Spot range implied by option prices (±1 standard deviation)", format=",.0f")),
                                                              x2="high:Q", opacity=alt.Opacity("opacity:Q", scale=None), tooltip=[alt.Tooltip("Expiry:N"), alt.Tooltip("low:Q", format=",.2f"), alt.Tooltip("high:Q", format=",.2f"),
                                                                                                                              alt.Tooltip("IV %:Q", format=".1f"), alt.Tooltip("Quality:N")])
    ticks = alt.Chart(d).mark_tick(color=SPOT_C, thickness=2, height=22).encode(y=ylab, x=alt.X("forward:Q", scale=xscale))
    return alt.layer(bars, ticks).properties(height=max(height, 34 * len(d) + 50))


def history_chart(df: pd.DataFrame, field: str, title: str, fmt: str = ".1f", scale: float = 1.0, height: int = 170):
    """A line with points over the stored days. df needs snapshot_date and the field."""
    if df is None or len(df) == 0 or df[field].notna().sum() == 0:
        return _empty("Not enough days stored yet", height)
    d = pd.DataFrame({"Date": pd.to_datetime(df["snapshot_date"]), title: df[field].astype(float) * scale}).dropna()
    base = alt.Chart(d).encode(x=alt.X("Date:T", axis=alt.Axis(title=None, format="%d %b")), y=alt.Y(f"{title}:Q", scale=alt.Scale(zero=False), axis=alt.Axis(title=title, minExtent=Y_EXTENT)),
                               tooltip=[alt.Tooltip("Date:T", format="%d %b %Y"), alt.Tooltip(f"{title}:Q", format=fmt)])
    return (base.mark_line(color=CALL, strokeWidth=1.5) + base.mark_point(color=CALL, filled=True, size=40)).properties(height=height)


def futures_charts(fut: pd.DataFrame, height: int = 150) -> list:
    """(name, chart) for the near-month futures: the price line and the open-interest bars coloured by that day's buildup type."""
    if fut is None or len(fut) == 0:
        return []
    d = fut.copy()
    d["Date"] = pd.to_datetime(d["trade_date"])
    price = alt.Chart(d).mark_line(color=SPOT_C, strokeWidth=1.4).encode(x=alt.X("Date:T", axis=alt.Axis(title=None, format="%d %b")),
                                                                         y=alt.Y("close:Q", scale=alt.Scale(zero=False), axis=alt.Axis(title="Futures close", minExtent=Y_EXTENT, format=",.0f" if d["close"].max() >= 1000 else ",.2f")),
                                                                         tooltip=[alt.Tooltip("Date:T", format="%d %b %Y"), alt.Tooltip("close:Q", format=",.2f")]).properties(height=height)
    out = [("Price", price)]
    if d["oi"].notna().any():
        b = d.assign(buildup=d["buildup"].fillna("none").astype(str))
        oi = alt.Chart(b).mark_bar().encode(x=alt.X("Date:T", axis=alt.Axis(title=None, format="%d %b")), y=alt.Y("oi:Q", axis=alt.Axis(title="Open interest (near + next)", format="~s", minExtent=Y_EXTENT)),
                                            color=alt.Color("buildup:N", scale=alt.Scale(domain=list(BUILDUP_COLOURS), range=list(BUILDUP_COLOURS.values())), legend=alt.Legend(title="That day's buildup", orient="top", direction="horizontal")),
                                            tooltip=[alt.Tooltip("Date:T", format="%d %b %Y"), alt.Tooltip("oi:Q", format=",.0f"), alt.Tooltip("buildup:N")]).properties(height=height)
        out.append(("Open interest", oi))
    return out
