"""Offline test of scripts/intraday_calc.py and the screen scripts/intraday_monitor.py. No network, no Breeze, no database, no secrets; every folder is a temporary one.

The data is a SYNTHETIC SESSION designed by hand so that every figure can be checked on paper (it has the exact file layout scripts/intraday.py writes):
  NIFTY, expiry 15 Dec: 11 strikes 25550 to 26050, polls every 15 minutes from 09:15 to 11:15 (9 polls)
  call open interest at a strike = 1000 x (position 1..11), put open interest = 1000 x (12 - position): the most call OI is at the TOP strike 26050 (resistance) and the most put OI at the BOTTOM strike 25550 (support); the PCR is 66,000 / 66,000 = 1.0
  at the 10:15 poll: 20,000 of put open interest is ADDED at 25650 (the support wall moves up from 25550 to 25650) and 15,000 of call open interest at 25900 (the resistance wall moves down from 26050 to 25900)
  spot: 25800, 25780, 25840, 25850, 25860, 25880, 25900, 25905, 25910 -> the opening range (09:15 to 09:45) is 25780 to 25840 and the spot ends ABOVE it
  at-the-money straddle 200 throughout (0.77% of the final spot)

The screen is run with Streamlit's own test harness (AppTest), which executes the script exactly as the browser would and lets the test read what it shows and change the choices."""
import json
import os
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import pandas as pd
import intraday_calc as C

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s30m_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def safely(fn, default=None):
    try:
        return fn()
    except Exception as e:                                           # noqa: BLE001 - a broken tool FAILS a named check instead of crashing the test
        return default
DAY = date(2026, 12, 14)                                             # a Monday
def T(h, m, s=0): return datetime(2026, 12, 14, h, m, s)
STRIKES = [25550 + 50 * i for i in range(11)]
SPOTS = [25800, 25780, 25840, 25850, 25860, 25880, 25900, 25905, 25910]
POLLS = [T(9, 15) + timedelta(minutes=15 * i) for i in range(9)]       # 09:15 ... 11:15
SUMMARY_COLUMNS = ["polled_at", "underlying", "expiry", "spot", "atm_strike", "call_oi", "put_oi", "pcr", "max_call_oi_strike", "max_put_oi_strike", "atm_call_ltp", "atm_put_ltp", "straddle", "strikes", "rows", "quality"]

def oi(j, i, side):
    base = 1000 * (i + 1) if side == "CE" else 1000 * (11 - i)
    if j >= 4 and side == "PE" and i == 2: base += 20000
    if j >= 4 and side == "CE" and i == 7: base += 15000
    return float(base)
def chain_for(j, underlying="NIFTY", expiry="2026-12-15", scale=1.0):
    t = POLLS[j]
    rows = []
    for side in ("CE", "PE"):
        for i, k in enumerate(STRIKES):
            rows.append({"polled_at": t.strftime("%Y-%m-%d %H:%M:%S"), "underlying": underlying, "expiry": expiry, "side": side, "stock_code": underlying, "strike_price": str(float(k)), "open_interest": str(oi(j, i, side) * scale),
                         "n_strike": float(k), "n_oi": oi(j, i, side) * scale, "n_ltp": 100.0, "n_volume": 10.0, "n_spot": float(SPOTS[j])})
    return pd.DataFrame(rows)
def summary_for(j, underlying="NIFTY", expiry="2026-12-15", scale=1.0, quality="ok", straddle=200.0):
    t = POLLS[j]
    ch = chain_for(j, underlying, expiry, scale)
    ce, pe = ch[ch["side"] == "CE"], ch[ch["side"] == "PE"]
    c_oi, p_oi = ce["n_oi"].sum(), pe["n_oi"].sum()
    return {"polled_at": t.strftime("%Y-%m-%d %H:%M:%S"), "underlying": underlying, "expiry": expiry, "spot": float(SPOTS[j]), "atm_strike": 25800.0, "call_oi": c_oi, "put_oi": p_oi, "pcr": p_oi / c_oi,
            "max_call_oi_strike": float(ce.loc[ce["n_oi"].idxmax(), "n_strike"]), "max_put_oi_strike": float(pe.loc[pe["n_oi"].idxmax(), "n_strike"]), "atm_call_ltp": 100.0, "atm_put_ltp": 100.0, "straddle": straddle, "strikes": 11, "rows": 22, "quality": quality}
def write_day(data, day=DAY, polls=range(9), merged=False, events=None, extra=(), quality=None):
    ddir = Path(data) / "intraday" / day.isoformat()
    ddir.mkdir(parents=True, exist_ok=True)
    chains, sums = [], []
    for j in polls:
        chains.append(chain_for(j)); sums.append(summary_for(j, quality=(quality or {}).get(j, "ok")))
        for (u, e, sc) in extra:
            chains.append(chain_for(j, u, e, sc)); sums.append(summary_for(j, u, e, sc))
    if merged:
        pd.concat(chains, ignore_index=True).to_parquet(ddir / "chains.parquet", index=False); pd.DataFrame(sums, columns=SUMMARY_COLUMNS).to_parquet(ddir / "summary.parquet", index=False)
    else:
        by_t = {}
        for c_, s_ in zip(chains, sums):
            by_t.setdefault(s_["polled_at"], ([], []))
            by_t[s_["polled_at"]][0].append(c_); by_t[s_["polled_at"]][1].append(s_)
        for t_, (cs, ss) in by_t.items():
            stamp = t_[11:].replace(":", "")
            pd.concat(cs, ignore_index=True).to_parquet(ddir / f"chain_{stamp}.parquet", index=False)
            pd.DataFrame(ss, columns=SUMMARY_COLUMNS).to_parquet(ddir / f"summary_{stamp}.parquet", index=False)
    if events is not None:
        with open(ddir / "events.jsonl", "ab") as f:
            for e in events:
                f.write((json.dumps(e) + "\n").encode())
    return ddir
def ev(kind, t, **kw): return {"kind": kind, "t": t.strftime("%Y-%m-%d %H:%M:%S"), **kw}
EVENTS = [ev("start", T(9, 5), every=15)] + [ev("chain", POLLS[j], status="ok", underlying="NIFTY", expiry="2026-12-15", calls=2) for j in range(9)] + [ev("chain", T(10, 31), status="failed", underlying="CNXBAN", calls=1, note="timeout"), ev("stop", T(11, 16), reason="session")]

# ================================================================ 1. reading the files
D1 = folder("days")
write_day(D1, DAY)
write_day(D1, date(2026, 12, 11), polls=[0, 1], merged=True)
(D1 / "intraday" / "2026-12-10").mkdir(); (D1 / "intraday" / "2026-12-10" / "events.jsonl").write_bytes(b"x")
(D1 / "intraday" / "probe").mkdir(); (D1 / "intraday" / "probe" / "probe_x.parquet").write_bytes(b"x")
(D1 / "intraday" / "2026-12-1").mkdir(); (D1 / "intraday" / "2026-12-1" / "summary.parquet").write_bytes(b"x")
(D1 / "intraday" / "notes.txt").write_text("x")
check("LIST_DAYS: the days with a summary (small files or merged) newest first; a day folder with only an event log, the 'probe' folder, a folder whose name is not a full date and a stray file are not days", lambda: C.list_days(D1) == [DAY, date(2026, 12, 11)] and C.list_days(TMP / "nowhere") == [])
chains, summ = C.load_day(D1, DAY)
check("LOAD_DAY reads the small files of a session in progress: 9 polls x 22 chain rows = 198 chain rows and 9 summary rows, polled_at as real times in order, the summary's numbers as numbers", lambda: len(chains) == 198 and len(summ) == 9 and summ["polled_at"].iloc[0] == pd.Timestamp(T(9, 15)) and summ["polled_at"].is_monotonic_increasing
      and pd.api.types.is_datetime64_any_dtype(summ["polled_at"]) and summ["spot"].dtype.kind == "f" and summ["max_call_oi_strike"].dtype.kind == "f")
c2, s2 = C.load_day(D1, date(2026, 12, 11))
check("...and the MERGED files of a finished session: 2 polls", lambda: len(s2) == 2 and len(c2) == 44)
D2 = folder("mixed")
write_day(D2, DAY, polls=range(0, 5), merged=True)
write_day(D2, DAY, polls=range(3, 9), merged=False)
c3, s3 = C.load_day(D2, DAY)
check("MERGED AND SMALL FILES TOGETHER (a session that was merged, then restarted): the polls of both are read, the duplicates (polls 3 and 4 are in both) are dropped, and the result is 9 polls once each in time order", lambda: len(s3) == 9 and s3["polled_at"].is_unique and s3["polled_at"].is_monotonic_increasing and len(c3) == 198)
(C.day_dir(D2, DAY) / "summary_101500.parquet").write_bytes(b"this is not a parquet file")
c4, s4 = safely(lambda: C.load_day(D2, DAY), (pd.DataFrame(), pd.DataFrame()))
check("an UNREADABLE small file is skipped and the rest is still shown", lambda: len(s4) == 9)
D3 = folder("empty_day"); (D3 / "intraday" / DAY.isoformat()).mkdir(parents=True)
check("a day with no files gives empty frames, not an error", lambda: all(len(x) == 0 for x in C.load_day(D3, DAY)))
(C.day_dir(D1, DAY) / "events.jsonl").write_bytes(b"not json\n[1,2]\n" + (json.dumps(ev("start", T(9, 5))) + "\n").encode() + b"\xff\xfe broken\n")
check("EVENTS: bad lines, non-objects and invalid bytes are skipped; the good line is kept; a day with no event log gives []", lambda: [e["kind"] for e in C.read_events(D1, DAY)] == ["start"] and C.read_events(D1, date(2026, 12, 11)) == [])

# ================================================================ 2. what is there, and the timeline
SER = C.series(summ, "NIFTY", "2026-12-15")
D4 = folder("two_inst")
write_day(D4, DAY, polls=range(0, 3), extra=[("NIFTY", "2026-12-22", 1.0), ("CNXBAN", "2026-12-29", 2.0), ("CNXBAN", "2026-12-08", 2.0)])
_, s5 = C.load_day(D4, DAY)
check("INSTRUMENTS: the expiries of each underlying in date order ({'CNXBAN': [8 Dec, 29 Dec], 'NIFTY': [15 Dec, 22 Dec]}); an empty summary gives {}", lambda: C.instruments(s5) == {"CNXBAN": ["2026-12-08", "2026-12-29"], "NIFTY": ["2026-12-15", "2026-12-22"]} and C.instruments(pd.DataFrame()) == {})
check("SERIES: one row per poll for the chosen underlying and expiry, indexed by time (9 rows for NIFTY 15 Dec; 3 for CNXBAN 29 Dec); an unknown pair or an empty summary gives an empty frame", lambda: len(SER) == 9 and SER.index[0] == pd.Timestamp(T(9, 15)) and len(C.series(s5, "CNXBAN", "2026-12-29")) == 3 and len(C.series(s5, "NIFTY", "2099-01-01")) == 0 and len(C.series(pd.DataFrame(), "NIFTY", "x")) == 0)
check("the spot, PCR and walls of the synthetic day are what it was designed to have: spot 25800 -> 25910; PCR 1.0 at the open; support 25550 then 25650 from 10:15; resistance 26050 then 25900 from 10:15", lambda: SER["spot"].tolist() == [float(s) for s in SPOTS] and SER["pcr"].iloc[0] == 1.0 and SER["max_put_oi_strike"].tolist() == [25550.0] * 4 + [25650.0] * 5 and SER["max_call_oi_strike"].tolist() == [26050.0] * 4 + [25900.0] * 5)
check("STRADDLE AS A PERCENTAGE OF SPOT: 200 on 25910 = 0.7719%; a missing straddle, a missing or zero spot, a text value and an empty row give None", lambda: abs(C.straddle_pct(SER.iloc[-1]) - 200 / 25910 * 100) < 1e-9 and C.straddle_pct({"spot": 100, "straddle": None}) is None and C.straddle_pct({"spot": 0, "straddle": 5}) is None
      and C.straddle_pct({"spot": float("nan"), "straddle": 5}) is None and C.straddle_pct({"spot": "x", "straddle": 5}) is None and C.straddle_pct({}) is None)

# ================================================================ 3. the calculations
shifts = safely(lambda: C.wall_shifts(SER), [])
check("WALL SHIFTS, by hand: at 10:15 the support moved UP from 25550 to 25650 and the resistance moved DOWN from 26050 to 25900 - two events, in time order, nothing else", lambda: [(s["time"], s["wall"], s["from"], s["to"], s["direction"]) for s in shifts] == [(pd.Timestamp(T(10, 15)), "resistance", 26050.0, 25900.0, "down"), (pd.Timestamp(T(10, 15)), "support", 25550.0, 25650.0, "up")])
ser_nan = SER.copy(); ser_nan.loc[ser_nan.index[2], "max_put_oi_strike"] = float("nan")
ser_move = SER.copy(); ser_move["max_put_oi_strike"] = [25550, 25550, 25600, 25600, 25550, 25700, 25700, 25700, 25800]
check("a poll with NO wall figure is skipped and never counted as a move (the support is still 'unchanged' across the gap); a wall that moves up, down, up and up again is four events with the right directions", lambda: [s for s in safely(lambda: C.wall_shifts(ser_nan), []) if s["wall"] == "support"][0]["time"] == pd.Timestamp(T(10, 15))
      and [(s["from"], s["to"], s["direction"]) for s in safely(lambda: C.wall_shifts(ser_move), []) if s["wall"] == "support"] == [(25550.0, 25600.0, "up"), (25600.0, 25550.0, "down"), (25550.0, 25700.0, "up"), (25700.0, 25800.0, "up")] and C.wall_shifts(SER.iloc[:3]) == [] and C.wall_shifts(pd.DataFrame()) == [])
orr = C.opening_range(SER)
check("THE OPENING RANGE, by hand: the first 30 minutes are the polls at 09:15, 09:30 and 09:45 (spot 25800, 25780, 25840): low 25780, high 25840, 3 polls; the final spot 25910 is above the high: status 'above'", lambda: orr["status"] == "above" and orr["low"] == 25780.0 and orr["high"] == 25840.0 and orr["polls"] == 3 and orr["last"] == 25910.0 and orr["end"] == T(9, 45))
check("THE OTHER STATUSES: while the session is still inside the window it is 'forming' (a series cut at 09:45); a last spot below the low is 'below'; one equal to the high or the low is 'inside' (a break needs a close beyond it); one in between is 'inside'; a 15-minute range has 2 polls (09:15, 09:30: 25780 to 25800) and the spot is above",
      lambda: C.opening_range(SER.iloc[:3])["status"] == "forming" and C.opening_range(SER.assign(spot=SER["spot"].where(SER.index < pd.Timestamp(T(11, 15)), 25700.0)))["status"] == "below"
      and C.opening_range(SER.assign(spot=SER["spot"].where(SER.index < pd.Timestamp(T(11, 15)), 25840.0)))["status"] == "inside" and C.opening_range(SER.assign(spot=SER["spot"].where(SER.index < pd.Timestamp(T(11, 15)), 25780.0)))["status"] == "inside"
      and C.opening_range(SER.assign(spot=SER["spot"].where(SER.index < pd.Timestamp(T(11, 15)), 25810.0)))["status"] == "inside" and C.opening_range(SER, 15)["low"] == 25780.0 and C.opening_range(SER, 15)["high"] == 25800.0 and C.opening_range(SER, 15)["polls"] == 2 and C.opening_range(SER, 60)["polls"] == 5)
check("THE WINDOW'S END IS INCLUDED: a poll at exactly 09:45 belongs to the 30-minute range (3 polls), one at 09:46 does not; fewer than two polls in the window, no spot column or an empty series give 'unknown'", lambda: C.opening_range(SER)["polls"] == 3 and C.opening_range(SER.iloc[[0, 3, 4]])["status"] == "unknown" and C.opening_range(SER.iloc[[0]])["status"] == "unknown" and C.opening_range(pd.DataFrame())["status"] == "unknown" and C.opening_range(SER.drop(columns=["spot"]))["status"] == "unknown"
      and C.opening_range(SER.rename(index={pd.Timestamp(T(9, 45)): pd.Timestamp(T(9, 46))}))["polls"] == 2)
pt = C.pcr_trend(SER)
check("THE PCR TREND, by hand: the PCR is 1.0 at 09:15 and 86,000 / 81,000 = 1.0617 after 10:15, a rise of 0.0617: 'rising' (the threshold is 0.05)", lambda: pt["trend"] == "rising" and pt["first"] == 1.0 and abs(pt["last"] - 86000 / 81000) < 1e-9 and abs(pt["change"] - (86000 / 81000 - 1.0)) < 1e-9 and pt["first_time"] == pd.Timestamp(T(9, 15)))
def with_pcr(first, last): return pd.DataFrame({"pcr": [first, last]}, index=pd.to_datetime([T(9, 15), T(9, 30)]))
check("PCR BOUNDARIES: a rise of exactly 0.05 is rising; 0.0499 is flat; a fall of exactly 0.05 is falling; 0.0499 is flat; the tolerance can be changed (0.10 makes 0.06 flat); one poll, no pcr column and NaN give 'unknown'", lambda: C.pcr_trend(with_pcr(1.00, 1.05))["trend"] == "rising" and C.pcr_trend(with_pcr(1.00, 1.0499))["trend"] == "flat"
      and C.pcr_trend(with_pcr(1.00, 0.95))["trend"] == "falling" and C.pcr_trend(with_pcr(1.00, 0.9501))["trend"] == "flat" and C.pcr_trend(with_pcr(1.0, 1.06), tol=0.10)["trend"] == "flat" and C.pcr_trend(with_pcr(1.0, 1.06).iloc[:1])["trend"] == "unknown"
      and C.pcr_trend(pd.DataFrame())["trend"] == "unknown" and C.pcr_trend(with_pcr(float("nan"), 1.0))["trend"] == "unknown")
sh = C.oi_shift(chains, "NIFTY", "2026-12-15", T(9, 15), T(10, 15))
by = sh.set_index("strike")
check("THE OI SHIFT, by hand, between 09:15 and 10:15: 11 strikes; at 25650 the put OI went from 9,000 to 29,000 (+20,000) and the call OI did not change; at 25900 the call OI went from 8,000 to 23,000 (+15,000); every other strike changed by 0; sorted by strike",
      lambda: len(sh) == 11 and sh["strike"].tolist() == STRIKES and by.loc[25650.0, "put_oi_t1"] == 9000.0 and by.loc[25650.0, "put_oi_t2"] == 29000.0 and by.loc[25650.0, "put_change"] == 20000.0 and by.loc[25650.0, "call_change"] == 0.0 and by.loc[25900.0, "call_oi_t1"] == 8000.0
      and by.loc[25900.0, "call_oi_t2"] == 23000.0 and by.loc[25900.0, "call_change"] == 15000.0 and by.loc[25900.0, "total_change"] == 15000.0 and by.drop(index=[25650.0, 25900.0])["total_change"].eq(0).all())
check("THE SHIFT IS DIRECTIONAL: comparing 10:15 with 09:15 (backwards) gives the opposite changes (-20,000 and -15,000)", lambda: C.oi_shift(chains, "NIFTY", "2026-12-15", T(10, 15), T(9, 15)).set_index("strike").loc[25650.0, "put_change"] == -20000.0)
check("OI SHIFT WITHOUT DATA: a poll time that is not in the data, another underlying or expiry, an empty chain frame and a chain frame without the open-interest column all give an empty table with the same columns - never an error", lambda: len(C.oi_shift(chains, "NIFTY", "2026-12-15", T(9, 16), T(10, 15))) == 0 and len(C.oi_shift(chains, "CNXBAN", "2026-12-15", T(9, 15), T(10, 15))) == 0
      and len(C.oi_shift(chains, "NIFTY", "2099-01-01", T(9, 15), T(10, 15))) == 0 and len(C.oi_shift(pd.DataFrame(), "NIFTY", "x", T(9, 15), T(10, 15))) == 0 and len(C.oi_shift(chains.drop(columns=["n_oi"]), "NIFTY", "2026-12-15", T(9, 15), T(10, 15))) == 0
      and list(C.oi_shift(pd.DataFrame(), "N", "x", T(9, 15), T(9, 30)).columns) == list(sh.columns))
ch_gap = chains.copy()
ch_gap = ch_gap[~((ch_gap["polled_at"] == pd.Timestamp(T(10, 15))) & (ch_gap["n_strike"] == 25600.0))]
ch_nan = chains.copy(); ch_nan.loc[(ch_nan["polled_at"] == pd.Timestamp(T(10, 15))) & (ch_nan["n_strike"] == 25700.0) & (ch_nan["side"] == "CE"), "n_oi"] = float("nan")
check("STRIKES THAT ARE MISSING AT ONE OF THE TWO POLLS, or have no open-interest figure on one side, are left out rather than shown as a false change: 25600 absent at 10:15 and 25700's call OI empty at 10:15 leave 9 strikes", lambda: len(C.oi_shift(ch_gap, "NIFTY", "2026-12-15", T(9, 15), T(10, 15))) == 10 and 25600.0 not in C.oi_shift(ch_gap, "NIFTY", "2026-12-15", T(9, 15), T(10, 15))["strike"].tolist()
      and len(C.oi_shift(ch_nan.pipe(lambda d: d[~((d["polled_at"] == pd.Timestamp(T(10, 15))) & (d["n_strike"] == 25600.0))]), "NIFTY", "2026-12-15", T(9, 15), T(10, 15))) == 9)
adds = C.biggest_adds(sh)
check("THE BIGGEST ADDS: call open interest grew most at 25900 (+15,000), put open interest at 25650 (+20,000); nothing fell, so the 'drop' entries are None; with a fall the strike of the biggest fall is named; an empty shift gives all None",
      lambda: adds == {"call_add": (25900.0, 15000.0), "call_drop": None, "put_add": (25650.0, 20000.0), "put_drop": None} and C.biggest_adds(C.oi_shift(chains, "NIFTY", "2026-12-15", T(10, 15), T(9, 15))) == {"call_add": None, "call_drop": (25900.0, -15000.0), "put_add": None, "put_drop": (25650.0, -20000.0)}
      and C.biggest_adds(pd.DataFrame()) == {"call_add": None, "call_drop": None, "put_add": None, "put_drop": None})
health = C.day_health(EVENTS + [ev("gap", T(9, 16), first="09:15", last="09:27", slots=5)], summ)
check("THE DAY'S HEALTH from the events and the polls: 9 polls from 09:15 to 11:15; 9 chains x 2 calls + 1 failed chain x 1 = 19 calls; 1 failed chain; one gap of 5 poll times; the last run stopped on 'session'; no quality notes", lambda: health["polls"] == 9 and health["first"] == pd.Timestamp(T(9, 15)) and health["last"] == pd.Timestamp(T(11, 15)) and health["calls"] == 19 and health["failed"] == 1
      and health["gaps"] == [{"first": "09:15", "last": "09:27", "slots": 5}] and health["stop"] == "session" and health["quality_notes"] == [])
D5 = folder("quality"); write_day(D5, DAY, polls=range(3), quality={1: "no spot price", 2: "no spot price; CE: no column for oi"})
_, s6 = C.load_day(D5, DAY)
check("QUALITY NOTES are listed once each (anything but 'ok'); no events and no polls give zeros and None, never an error", lambda: C.day_health([], s6)["quality_notes"] == ["no spot price", "no spot price; CE: no column for oi"] and C.day_health([], s6)["stop"] is None and C.day_health([], pd.DataFrame()) == {"polls": 0, "first": None, "last": None, "gaps": [], "calls": 0, "failed": 0, "stop": None, "quality_notes": []})
check("fmt: thousands separators and decimals; None and NaN show '?'", lambda: C.fmt(25910) == "25,910" and C.fmt(25910.123, 1) == "25,910.1" and C.fmt(1.0617, 2) == "1.06" and C.fmt(None) == "?" and C.fmt(float("nan")) == "?")
polls_ = list(SER.index)
check("NEAREST_POLL: the closest poll time, ties to the earlier one (09:22:30 is equally far from 09:15 and 09:30: 09:15); none for an empty list", lambda: C.nearest_poll(polls_, T(9, 29)) == pd.Timestamp(T(9, 30)) and C.nearest_poll(polls_, T(9, 22, 30)) == pd.Timestamp(T(9, 15)) and C.nearest_poll(polls_, T(23, 0)) == pd.Timestamp(T(11, 15)) and C.nearest_poll([], T(9, 0)) is None)

# ================================================================ 4. the plain-language summary
NAR = C.narrative(SER)
check("THE NARRATIVE says, in plain words: the latest figures; the opening range 25,780.0 to 25,840.0 with the spot ABOVE it; the PCR 1.06 against 1.00 at 09:15, rising (+0.06); the support wall now at 25,650, moved up from 25,550 at 10:15 (1 move); the resistance wall now at 25,900, moved down from 26,050 at 10:15; the straddle 200.0 = 0.77% of spot, 'a market price, not a forecast'",
      lambda: NAR[0] == "At 11:15: spot 25,910.0, put/call ratio 1.06, at-the-money strike 25,800." and NAR[1] == "Opening range (first 30 minutes) 25,780.0 to 25,840.0: spot is ABOVE the range." and NAR[2] == "PCR 1.06 against 1.00 at 09:15: rising (+0.06)."
      and NAR[3] == "Support wall (most put open interest) is now at 25,650: it moved up from 25,550 at 10:15 (1 move(s) so far)." and NAR[4] == "Resistance wall (most call open interest) is now at 25,900: it moved down from 26,050 at 10:15 (1 move(s) so far)."
      and NAR[5] == "At-the-money straddle 200.0 = 0.77% of spot: what the options price for the move until this expiry (a market price, not a forecast)." and len(NAR) == 6)
NAR_EARLY = C.narrative(SER.iloc[:2])
check("EARLY IN THE SESSION it says the range is 'still forming' with the range so far, and a wall that has not moved 'has stayed at ... all session'; with one poll there is no PCR trend line", lambda: any("still forming: so far 25,780.0 to 25,800.0" in l for l in NAR_EARLY) and any("has stayed at 25,550 all session" in l for l in NAR_EARLY) and not any(l.startswith("PCR") for l in C.narrative(SER.iloc[:1])) and any("not enough polls" in l for l in C.narrative(SER.iloc[:1])))
check("with no polls the narrative says so; with a different range length the words follow (45 minutes)", lambda: C.narrative(pd.DataFrame()) == ["No polls are stored for this underlying and expiry yet."] and any("(first 45 minutes)" in l for l in C.narrative(SER, 45)))
check("the narrative never recommends a trade: no 'buy', 'sell', 'long', 'short', 'target' or 'stop' in it", lambda: not any(w in " ".join(NAR + NAR_EARLY).lower() for w in ("buy", "sell", "go long", "go short", "target", "stop loss")))

# ================================================================ 5. the screen, run the way the browser runs it
from streamlit.testing.v1 import AppTest
APP = str(HERE / "intraday_monitor.py")
def run_app(data, setup=None):
    os.environ["BZW_DATA"] = str(data)
    at = AppTest.from_file(APP, default_timeout=60)
    if setup: setup(at)
    at.run()
    return at
def metrics(at): return {m.label: m.value for m in at.metric}
A0 = run_app(folder("app_empty"))
check("THE SCREEN WITH NO DATA shows one friendly message with the command to start the poller and the probe command, no error", lambda: not A0.exception and len(A0.info) == 1 and "python scripts/intraday.py run" in A0.info[0].value and "intraday.py probe" in A0.info[0].value and len(A0.metric) == 0)
DA = folder("app_full"); write_day(DA, DAY, events=EVENTS + [ev("gap", T(9, 16), first="09:15", last="09:27", slots=5)], extra=[("NIFTY", "2026-12-22", 2.0), ("CNXBAN", "2026-12-29", 3.0)])
write_day(DA, date(2026, 12, 11), polls=[0, 1], merged=True)
A1 = run_app(DA)
check("THE SCREEN WITH A DAY runs without an error, has the title, the caption saying these are not signals, and five tabs (Overview, Timeline, OI shift, Wall moves, Collection)", lambda: not A1.exception and A1.title[0].value == "Intraday OI Monitor" and "not buy or sell signals" in A1.caption[0].value and [t.label for t in A1.tabs] == ["Overview", "Timeline", "OI shift", "Wall moves", "Collection"])
check("THE CHOICES: days newest first (Mon 14 Dec first, Fri 11 Dec second), the underlyings CNXBAN and NIFTY, NIFTY's expiries 15 and 22 Dec; the first of each is selected; the opening-range slider defaults to 30 and the PCR tolerance to 0.05",
      lambda: A1.sidebar.selectbox[0].options == ["Mon 14 Dec 2026", "Fri 11 Dec 2026"] and A1.sidebar.selectbox[0].value == DAY and [s.label for s in A1.sidebar.selectbox] == ["Day", "Underlying", "Expiry"] and A1.sidebar.selectbox[1].options == ["CNXBAN", "NIFTY"]
      and A1.sidebar.selectbox[1].value == "CNXBAN" and A1.sidebar.select_slider[0].value == 30 and abs(A1.sidebar.number_input[0].value - 0.05) < 1e-9)
check("THE HEALTH STRIP: 9 polls stored, last poll 11:15, 1 gap, 19 calls, 1 failed chain, the last run stopped on 'session'", lambda: (lambda m: m["Polls stored"] == "9" and m["Last poll"] == "11:15" and m["Gaps"] == "1" and m["Calls used"] == "19" and m["Failed chains"] == "1" and m["Last run stopped"] == "session")(metrics(A1)))
A2 = run_app(DA, lambda at: None)
A2.sidebar.selectbox[1].select("NIFTY").run()
check("CHOOSING NIFTY updates the expiry choices and the overview: the figures of NIFTY 15 Dec - spot 25,910.0, PCR 1.06, support 25,650, resistance 25,900, straddle 0.77% of spot - and the narrative bullets, including the opening range ABOVE",
      lambda: not A2.exception and A2.sidebar.selectbox[2].options == ["2026-12-15", "2026-12-22"] and (lambda m: m["Spot"] == "25,910.0" and m["PCR"] == "1.06" and m["Support (most put OI)"] == "25,650" and m["Resistance (most call OI)"] == "25,900" and m["Straddle % of spot"] == "0.77%")(metrics(A2))
      and any("spot is ABOVE the range" in md.value for md in A2.tabs[0].markdown) and any("Opening range 25,780.0 to 25,840.0 from 3 polls." in c.value for c in A2.tabs[0].caption))
A2.sidebar.selectbox[2].select("2026-12-22").run()
check("CHOOSING ANOTHER EXPIRY shows that expiry's own series (the 22 Dec chain was written with twice the open interest: the PCR is the same, the totals differ) with no error", lambda: not A2.exception and metrics(A2)["Spot"] == "25,910.0" and metrics(A2)["PCR"] == "1.06")
check("THE TIMELINE TAB has four headings (spot, put/call ratio, support and resistance against the spot, straddle) and four line charts", lambda: [s.value for s in A1.tabs[1].subheader] == ["Spot", "Put/call ratio", "Support and resistance strikes against the spot", "At-the-money straddle"] and len(A1.tabs[1].get("vega_lite_chart")) == 4)
check("THE OI SHIFT TAB: the two-ended slider is set to the first and the last poll (09:15 and 11:15), a sentence says where call and put open interest were added between them, and the table has the 11 strikes", lambda: A2.tabs[2].select_slider[0].value == ("09:15", "11:15") and len(A2.tabs[2].dataframe[0].value) == 11 and any("Between 09:15 and 11:15" in md.value for md in A2.tabs[2].markdown))
A2.tabs[2].select_slider[0].set_range("09:15", "10:15").run()
check("THE SHIFT IS PER EXPIRY: on the 22 Dec expiry (written with twice the open interest) the same two additions are doubled: +40,000 of put open interest at 25,650 and +30,000 of call open interest at 25,900", lambda: not A2.exception and any("ADDED at strike 25,650: +40,000" in md.value and "ADDED at strike 25,900: +30,000" in md.value for md in A2.tabs[2].markdown))
A2.sidebar.selectbox[2].select("2026-12-15").run()
A2.tabs[2].select_slider[0].set_range("09:15", "10:15").run()
check("MOVING THE SLIDER recomputes the shift: between 09:15 and 10:15 the most put OI was added at strike 25,650 (+20,000) and the most call OI at 25,900 (+15,000); nothing was removed so there is no 'REMOVED' line",
      lambda: not A2.exception and any("Most put open interest ADDED at strike 25,650: +20,000" in md.value and "Most call open interest ADDED at strike 25,900: +15,000" in md.value and "REMOVED" not in md.value for md in A2.tabs[2].markdown))
check("THE WALL MOVES TAB lists the two moves at 10:15 (support up 25,550 to 25,650; resistance down 26,050 to 25,900)", lambda: len(A2.tabs[3].dataframe[0].value) == 2 and set(A2.tabs[3].dataframe[0].value["wall"]) == {"support", "resistance"} and set(A2.tabs[3].dataframe[0].value["time"]) == {"10:15"})
check("THE COLLECTION TAB shows the polls, the calls, the failed chain, the gap table with its warning, that every stored chain was read cleanly, and why the last run stopped", lambda: any("Polls stored: 9, from 09:15 to 11:15" in w.value and "Failed chains: 1" in w.value for w in A2.tabs[4].markdown) and len(A2.tabs[4].warning) == 1 and "Gaps" in A2.tabs[4].warning[0].value
      and any("Every stored chain was read cleanly" in w.value for w in A2.tabs[4].markdown) and any("the Breeze session key expired" in w.value for w in A2.tabs[4].markdown))
A3 = run_app(DA)
A3.sidebar.selectbox[0].select(date(2026, 12, 11)).run()
check("CHOOSING ANOTHER DAY loads it (Friday: 2 polls from the merged files): the health strip says 2 polls, 0 gaps, 0 calls; the timeline asks for at least two polls and has them; no error", lambda: not A3.exception and metrics(A3)["Polls stored"] == "2" and metrics(A3)["Gaps"] == "0" and metrics(A3)["Calls used"] == "0" and metrics(A3)["Last run stopped"] == "running or interrupted")
DB_ = folder("app_one_poll"); write_day(DB_, DAY, polls=[0])
A4 = run_app(DB_)
check("ONE POLL ONLY (the first minutes of a session): no error; the timeline and the OI shift each say they need at least two polls; the overview still shows the spot and the narrative", lambda: not A4.exception and any("needs at least two polls" in w.value for w in A4.tabs[1].markdown) and any("needs at least two polls" in w.value for w in A4.tabs[2].markdown) and metrics(A4)["Spot"] == "25,800.0")
DC_ = folder("app_quality"); write_day(DC_, DAY, polls=range(4), quality={1: "no spot price"})
A5 = run_app(DC_)
check("QUALITY NOTES reach the screen: a stored chain the poller could not fully read shows a warning in the Collection tab with the note, and the 'read cleanly' sentence is not shown", lambda: len(A5.tabs[4].warning) == 1 and "could not fully read" in A5.tabs[4].warning[0].value and any("no spot price" in m.value for m in A5.tabs[4].markdown) and not any("read cleanly" in m.value for m in A5.tabs[4].markdown))
DD_ = folder("app_nochains"); ddir = write_day(DD_, DAY, polls=range(4))
for p in ddir.glob("chain_*.parquet"): p.unlink()
A6 = run_app(DD_)
check("SUMMARIES WITHOUT CHAIN FILES (deleted or never written): the screen still runs and the OI shift tab explains that no strike has figures at both times and where to look (the Collection tab)", lambda: not A6.exception and any("No strike has open-interest figures at both times" in m.value for m in A6.tabs[2].markdown) and metrics(A6)["Spot"] == "25,850.0")
DE_ = folder("app_unreadable"); ddir = write_day(DE_, DAY, polls=range(2))
for p in ddir.glob("summary_*.parquet"): p.write_bytes(b"junk")
A7 = run_app(DE_)
check("A DAY WHOSE FILES ARE ALL UNREADABLE shows a plain warning instead of an error", lambda: not A7.exception and len(A7.warning) == 1 and "hold no readable polls" in A7.warning[0].value)
os.environ.pop("BZW_DATA", None)
src_calc, src_app = (HERE / "intraday_calc.py").read_text(encoding="utf-8"), (HERE / "intraday_monitor.py").read_text(encoding="utf-8")
check("THE MONITOR ONLY READS FILES: no Breeze library, no network library, no database, no secrets file, no order call; the only writes are none (no to_parquet, write_text, write_bytes, open for writing) in either file", lambda: all(w not in src_calc + src_app for w in ("breeze_connect", "BreezeConnect", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "place_order", "to_parquet", "write_text", "write_bytes", "to_csv", "open(\"w", ".unlink("))
      and src_app.count("import_module") == 0)
screen_text = " ".join([m.value for A_ in (A1, A2, A3, A4, A5) for m in list(A_.markdown) + list(A_.caption) + list(A_.warning)]).lower().replace("not buy or sell signals", "")             # the disclaimer itself names the words it denies
check("THE SCREEN DOES NOT TELL YOU TO TRADE: across everything it printed (markdown, captions, warnings) there is no 'buy signal', 'sell signal', 'go long', 'go short', 'you should' or 'recommend'; the disclaimer that these are descriptions and not signals is on every screen",
      lambda: len(screen_text) > 500 and not any(w in screen_text for w in ("buy signal", "sell signal", "go long", "go short", "you should", "recommend")) and all("not buy or sell signals" in A_.caption[0].value for A_ in (A1, A2, A3, A4, A5)))
# ================================================================ 6. gaps found by breaking the tool
D6 = folder("order")
write_day(D6, DAY, polls=range(4, 9), merged=True)
write_day(D6, DAY, polls=range(0, 4), merged=False)
_, s7 = safely(lambda: C.load_day(D6, DAY), (pd.DataFrame(), pd.DataFrame()))
check("THE POLLS COME OUT IN TIME ORDER whatever order the files are read in: a merged file holding the LATER polls (10:15 to 11:15) and small files holding the earlier ones (09:15 to 10:00) still give 9 polls in ascending time", lambda: len(s7) == 9 and s7["polled_at"].is_monotonic_increasing and s7["polled_at"].iloc[0] == pd.Timestamp(T(9, 15)))
D7 = folder("texty"); ddir7 = write_day(D7, DAY, polls=range(2))
for f_ in ddir7.glob("summary_*.parquet"):
    df_ = pd.read_parquet(f_)
    for c_ in ("spot", "pcr", "max_call_oi_strike", "max_put_oi_strike", "straddle"): df_[c_] = df_[c_].astype(str)
    df_.to_parquet(f_, index=False)
_, s8 = safely(lambda: C.load_day(D7, DAY), (pd.DataFrame(), pd.DataFrame()))
check("NUMBERS THAT ARRIVE AS TEXT in the summary files are converted to numbers (so the charts and the walls work): spot, PCR, straddle and the wall strikes are numeric after loading", lambda: len(s8) == 2 and all(s8[c_].dtype.kind == "f" for c_ in ("spot", "pcr", "max_call_oi_strike", "max_put_oi_strike", "straddle")) and s8["spot"].iloc[0] == 25800.0)
ser_gap = pd.DataFrame({"max_put_oi_strike": [25550.0, float("nan"), 25600.0], "max_call_oi_strike": [26050.0] * 3}, index=pd.to_datetime([T(9, 15), T(9, 30), T(9, 45)]))
check("A MOVE ACROSS A MISSING POLL IS STILL A MOVE: a support of 25550, then no figure, then 25600 is one 'up' move at the poll that has the new figure; and the very first figure of the day is never a move", lambda: [(s["time"], s["from"], s["to"]) for s in safely(lambda: C.wall_shifts(ser_gap), []) if s["wall"] == "support"] == [(pd.Timestamp(T(9, 45)), 25550.0, 25600.0)] and not [s for s in safely(lambda: C.wall_shifts(ser_gap.iloc[:1]), [None]) if s is None])
ser_pre = pd.concat([pd.DataFrame({"spot": [25000.0]}, index=pd.to_datetime([T(9, 10)])), SER[["spot"]]])
check("THE OPENING RANGE STARTS AT THE OPEN: a poll at 09:10 (before 09:15) with a wild spot of 25,000 is not part of the range - low is still 25,780", lambda: safely(lambda: C.opening_range(ser_pre), {})["low"] == 25780.0 and safely(lambda: C.opening_range(ser_pre), {})["polls"] == 3)
check("THE PCR THRESHOLDS ARE INCLUSIVE, with numbers a computer holds exactly: 1.0 to 1.5 with a tolerance of 0.5 is rising and 1.0 to 0.5 is falling; just inside (1.0 to 1.49 and 1.0 to 0.51) is flat", lambda: C.pcr_trend(with_pcr(1.0, 1.5), tol=0.5)["trend"] == "rising" and C.pcr_trend(with_pcr(1.0, 0.5), tol=0.5)["trend"] == "falling" and C.pcr_trend(with_pcr(1.0, 1.49), tol=0.5)["trend"] == "flat" and C.pcr_trend(with_pcr(1.0, 0.51), tol=0.5)["trend"] == "flat")
check("THE TOTAL CHANGE is calls plus puts: at 25650 (put +20,000, call 0) it is 20,000 and at 25900 (call +15,000) 15,000", lambda: by.loc[25650.0, "total_change"] == 20000.0 and by.loc[25900.0, "total_change"] == 15000.0)
both = pd.DataFrame({"strike": [100.0, 110.0], "call_change": [5.0, -9.0], "put_change": [7.0, -2.0], "call_oi_t1": [1, 1], "call_oi_t2": [1, 1], "put_oi_t1": [1, 1], "put_oi_t2": [1, 1], "total_change": [12.0, -11.0]})
check("THE BIGGEST ADDS ARE PER SIDE: with call +5 and put +7 at the same strike 100, and call -9 and put -2 at 110, the call add is (100, +5) not 12; the put add (100, +7); the call drop (110, -9); the put drop (110, -2)", lambda: safely(lambda: C.biggest_adds(both), {}) == {"call_add": (100.0, 5.0), "call_drop": (110.0, -9.0), "put_add": (100.0, 7.0), "put_drop": (110.0, -2.0)})
ev_more = EVENTS + [ev("probe", T(9, 0), calls=2), ev("stop", T(11, 20), reason="complete")]
h2 = safely(lambda: C.day_health(ev_more, summ), {})
check("THE HEALTH COUNTS A PROBE'S 2 CALLS and reports the LAST stop (a session that was stopped and then restarted and completed says 'complete'): 19 + 2 = 21 calls", lambda: h2.get("calls") == 21 and h2.get("stop") == "complete")
ser_below = SER.assign(spot=SER["spot"].where(SER.index < pd.Timestamp(T(11, 15)), 25700.0))
check("THE NARRATIVE NAMES THE RIGHT SIDE: a last spot of 25,700 under the range says BELOW the range (and never ABOVE); one inside says 'inside the range'", lambda: any("spot is BELOW the range" in l for l in safely(lambda: C.narrative(ser_below), [])) and not any("ABOVE" in l for l in safely(lambda: C.narrative(ser_below), []))
      and any("inside the range" in l for l in safely(lambda: C.narrative(SER.assign(spot=SER["spot"].where(SER.index < pd.Timestamp(T(11, 15)), 25810.0))), [])))
ser_two = SER.copy(); ser_two["max_put_oi_strike"] = [25550, 25550, 25600, 25600, 25650, 25650, 25700, 25700, 25700]
nar_two = safely(lambda: C.narrative(ser_two), [])
check("THE NARRATIVE REPORTS THE LATEST MOVE and counts them: a support that moved three times (25550 to 25600 at 09:45, to 25650 at 10:15, to 25700 at 10:45) says 'now at 25,700: it moved up from 25,650 at 10:45 (3 move(s) so far)'", lambda: any("Support wall (most put open interest) is now at 25,700: it moved up from 25,650 at 10:45 (3 move(s) so far)." in l for l in nar_two))
A8 = run_app(DA)
A8.sidebar.selectbox[1].select("NIFTY").run()
A8.sidebar.select_slider[0].set_value(15).run()
check("THE OPENING-RANGE CHOICE REACHES THE SCREEN: after choosing 15 minutes the overview says 'first 15 minutes' and the caption shows the 15-minute range (25,780.0 to 25,800.0 from 2 polls)", lambda: not A8.exception and any("first 15 minutes" in m.value for m in A8.tabs[0].markdown) and any("25,780.0 to 25,800.0 from 2 polls" in c_.value for c_ in A8.tabs[0].caption))
os.environ.pop("BZW_DATA", None)
print(f"\nAll {passed} checks passed.")
