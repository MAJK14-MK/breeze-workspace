"""Offline test of core/quality.py. No network, no secrets, in-memory database: your real data is
never touched. The one-day moves around each spike and the demerger dates are the real ones from
your check_adjusted.txt and your match_corporate_actions output; the rest of each series is made up."""
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# A pandas warning raised from THIS project's code (or from this test) is a failure. Warnings that come from
# inside other libraries (DuckDB, pyarrow) are left alone, so they cannot fail the test by accident.
warnings.filterwarnings("error", module=r"core\.")
warnings.filterwarnings("error", module=r"__main__")

import duckdb
import numpy as np
import pandas as pd
from core import adjust as A, quality as Q

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

D = pd.bdate_range("2021-12-09", periods=1239)

def steady(level, n):
    """n days within about +-0.4% of a level: no move anywhere near 19%."""
    return level * (1 + 0.004 * np.sin(np.arange(n) * 1.3))

def around(before, mults_or_levels, after, n_before=30, n_after=30, as_mult=False):
    pre = steady(before, n_before)
    moves = [pre[-1] * m for m in mults_or_levels] if as_mult else list(mults_or_levels)
    return np.concatenate([pre, np.array(moves, float), steady(after, n_after)])

def frame(code, closes, dates=None):
    closes = np.asarray(closes, float)
    dates = D[:len(closes)] if dates is None else dates
    return pd.DataFrame({"stock_code": code, "ts": dates, "open": closes * 0.99, "high": closes * 1.01,
                         "low": closes * 0.98, "close": closes, "volume": 1000.0, "adj_factor": 1.0})

def flags_for(*frames, actions=None):
    adj = pd.concat(frames, ignore_index=True)
    return adj, Q.build_flags(adj, actions)

def row(df, code, i_or_date):
    g = df[df.stock_code == code].reset_index(drop=True)
    return g.iloc[i_or_date] if isinstance(i_or_date, int) else g[g.ts == pd.Timestamp(i_or_date)].iloc[0]

def actions_table(rows):
    return pd.DataFrame(rows, columns=["nse_symbol", "ex_date", "kind", "breeze_code", "purpose"]).assign(
        factor=np.nan, status="info", observed=np.nan, t_ratio=np.nan, override=None, updated_at=pd.NaT)

# ================================================================ quiet data and empty input
quiet = pd.concat([frame(f"Q{i}", steady(500 + i, 1239) ) for i in range(30)], ignore_index=True)
fl = Q.build_flags(quiet, None)
check("30 quiet stocks x 1239 days give no flags", fl.empty and list(fl.columns) == Q.FLAG_COLUMNS)
ap = Q.apply_flags(quiet, fl)
check("quiet data: every candle is price_ok and return_ok", ap["price_ok"].all() and ap["return_ok"].all() and (ap["dq_flags"] == "").all())
check("empty input: build_flags, apply_flags and add_returns all return empty frames with the right columns",
      Q.build_flags(quiet.iloc[:0], None).empty and len(Q.apply_flags(quiet.iloc[:0], Q.build_flags(quiet.iloc[:0], None))) == 0
      and {"dq_flags", "price_ok", "return_ok"} <= set(Q.apply_flags(quiet.iloc[:0], Q.build_flags(quiet.iloc[:0], None)).columns)
      and "ret" in Q.add_returns(Q.apply_flags(quiet.iloc[:0], Q.build_flags(quiet.iloc[:0], None))).columns)

# ================================================================ the eight real spikes
spikes = {"AUBANK": (609.5, 1215.65, 605.0, 623.5), "TORNT_MAR": (1360.0, 2809.9, 1416.0, 1395.95),
          "TATA_MAR": (133.93, 1334.65, 130.62, 130.75), "JUBLFOOD": (526.4, 2629.65, 523.0, 527.2),
          "TATA_JUN": (99.5, 996.15, 96.13, 90.7), "TORNT_JUN": (1410.65, 2815.15, 1405.68, 1400.0),
          "BRIT_NOV": (4285.35, 28.57, 4401.25, 4403.35), "BRIT_DEC": (4409.7, 28.78, 4444.7, 4509.05)}
for code, (before, spike, back, later) in spikes.items():
    closes = around(before, [spike, back], later)
    adj, fl = flags_for(frame(code, closes))
    ap = Q.add_returns(Q.apply_flags(adj, fl))
    s_idx = 30
    ok = (len(fl) == 1 and fl.iloc[0].flag == "bad_candle" and fl.iloc[0].trade_date == D[s_idx])
    check(f"{code}: exactly one bad_candle, on the spike day (factor {max(spike / before, before / spike):.2f})", ok)
    r = [row(ap, code, i) for i in (s_idx - 1, s_idx, s_idx + 1, s_idx + 2)]
    check(f"{code}: price_ok False only on the spike; return_ok False on the spike and the day after, True either side",
          [x.price_ok for x in r] == [True, False, True, True] and [x.return_ok for x in r] == [True, False, False, True])
    check(f"{code}: ret is NaN on the spike and the day after, a normal return on the next day",
          np.isnan(r[1].ret) and np.isnan(r[2].ret) and abs(r[3].ret) < 0.10 and abs(r[0].ret) < 0.05)

# AUBANK's factor is 1.9945, below 2: it must still be a bad_candle (threshold is 1.5, not 2)
adj, fl = flags_for(frame("A", around(609.5, [1215.65, 605.0], 623.5)))
check("AUBANK-style factor of 1.99 is flagged (the threshold is 1.5x, not a clean split factor)", fl.iloc[0].flag == "bad_candle")
check("the flag detail names the direction, factor and old level", "jump x1.99 from 609.50" in fl.iloc[0].detail and "after 1 session" in fl.iloc[0].detail)

# ================================================================ threshold: 1.5x
for mult, expect in ((1.50, "bad_candle"), (1.49, "suspect_spike"), (1.22, "suspect_spike"), (3.0, "bad_candle")):
    adj, fl = flags_for(frame("T", around(100, [mult, 1.0], 100, as_mult=True)))
    check(f"a reverting one-day spike of x{mult} is {expect}", len(fl) == 1 and fl.iloc[0].flag == expect)
adj, fl = flags_for(frame("T", around(100, [1 / 1.6, 1.0], 100, as_mult=True)))
check("a reverting drop to 1/1.6 of the price is a bad_candle (drops count like rises)", fl.iloc[0].flag == "bad_candle")
adj, fl = flags_for(frame("S", around(1814.2, [2215.05, 1860.0], 1850.0)))
check("ADANIENT 2023-02-08 style (x1.22 and back) is only a suspect_spike", list(fl.flag) == ["suspect_spike"])
ap = Q.add_returns(Q.apply_flags(adj, fl))
check("a suspect_spike leaves the candle fully usable (price_ok and return_ok True, ret present)",
      ap.price_ok.all() and ap.return_ok.all() and not np.isnan(ap.iloc[30].ret) and "suspect_spike" in ap.iloc[30].dq_flags)

# ================================================================ two-day spike, spike that stays, real events
closes = np.concatenate([steady(1500, 30), [15.0, 15.2], steady(1500, 30)])
adj, fl = flags_for(frame("TWO", closes))
ap = Q.apply_flags(adj, fl)
check("a two-day spike flags both candles", list(fl.flag) == ["bad_candle"] * 2 and list(fl.trade_date) == [D[30], D[31]])
ap = Q.add_returns(ap)
check("two-day spike: the first good candle after it has no return, the one after that has", np.isnan(ap.iloc[32].ret) and not np.isnan(ap.iloc[33].ret))
adj, fl = flags_for(frame("STAY", around(100, [20.0], 20.0)))
check("a 5x fall that STAYS (a real split or crash) is not flagged", fl.empty)
adj, fl = flags_for(frame("SPLIT", around(27150, [2665.5], 2595.0)))
check("an unadjusted 10:1 split that stays is not a quality flag (the adjustment deals with it)", fl.empty)
adj, fl = flags_for(frame("CRASH", around(800, [400.0], 380.0)))
check("a real 50% crash is not flagged", fl.empty)
adj, fl = flags_for(frame("RISE", around(100, [160.0], 165.0)))
check("a rise that stays is not flagged", fl.empty)
adj, fl = flags_for(frame("SLOW", np.concatenate([steady(100, 30), [150.0] * 12, steady(100, 20)])))
check("a spike that lasts longer than the window (12 sessions) is not treated as a spike", fl.empty)

# ================================================================ level_break
dem = [("GMRAIRPORT", "2022-01-11"), ("MOTHERSON", "2022-01-14"), ("NMDC", "2022-10-27"), ("RELIANCE", "2023-07-20"),
       ("ITC", "2025-01-06"), ("SIEMENS", "2025-04-07"), ("TMPV", "2025-10-14"), ("HINDUNILVR", "2025-12-05"), ("VEDL", "2026-04-30")]
frames = [frame(sym[:5], steady(100 + i, 1239)) for i, (sym, _) in enumerate(dem)]
act = actions_table([(sym, pd.Timestamp(d).date(), "demerger", sym[:5], "Demerger") for sym, d in dem])
adj, fl = flags_for(*frames, actions=act)
check("the nine real demergers each get one level_break on their ex-date", len(fl) == 9 and set(fl.flag) == {"level_break"}
      and sorted(pd.to_datetime(fl.trade_date).dt.strftime("%Y-%m-%d")) == sorted(d for _, d in dem))
check("these nine series have no price jump at all, so every flag came from the corporate-action table, not from the prices",
      all(f.close.pct_change().abs().max() < 0.05 for f in frames))
ap = Q.add_returns(Q.apply_flags(adj, fl))
r = [row(ap, "VEDL"[:5], pd.Timestamp("2026-04-29")), row(ap, "VEDL"[:5], pd.Timestamp("2026-04-30")), row(ap, "VEDL"[:5], pd.Timestamp("2026-05-04"))]
check("level_break: price_ok True and a valid return the day before and after, return_ok False only on the ex-date",
      [x.price_ok for x in r] == [True, True, True] and [x.return_ok for x in r] == [True, False, True] and np.isnan(r[1].ret) and not np.isnan(r[2].ret))
check("level_break detail carries the NSE wording", "demerger: Demerger" in fl.iloc[0].detail)
sat = actions_table([("X", pd.Timestamp("2024-03-09").date(), "demerger", "SATX", "Demerger")])
adj, fl = flags_for(frame("SATX", steady(100, 60), dates=pd.bdate_range("2024-02-01", periods=60)), actions=sat)
check("an ex-date on a Saturday flags the next trading day (Monday 2024-03-11)", len(fl) == 1 and fl.iloc[0].trade_date == pd.Timestamp("2024-03-11"))
adj, fl = flags_for(frame("SATX", steady(100, 40)), actions=actions_table([("X", pd.Timestamp("2030-01-01").date(), "demerger", "SATX", "D")]))
check("an ex-date after the last candle is ignored", fl.empty)
holed = frame("HOLE", steady(100, 100)); holed = holed[(holed.ts < D[40]) | (holed.ts > D[60])]
adj, fl = flags_for(holed, actions=actions_table([("X", D[45].date(), "demerger", "HOLE", "D")]))
check("an ex-date inside a hole in the data (next candle more than 5 days later) is ignored", fl[fl.flag == "level_break"].empty)
adj, fl = flags_for(frame("CR", steady(100, 100)), actions=actions_table([("X", D[50].date(), "capital_reduction", "CR", "Capital Reduction")]))
check("a capital reduction is flagged as a level_break too", list(fl.flag) == ["level_break"] and "capital_reduction" in fl.iloc[0].detail)
fac = actions_table([("X", D[50].date(), "factor", "FAC", "Bonus 1:1")])
adj, fl = flags_for(frame("FAC", steady(100, 100)), actions=fac)
check("a bonus or split row is never a quality flag", fl.empty)
adj, fl = flags_for(frame("A1", steady(100, 100)), actions=actions_table([("X", D[50].date(), "demerger", "OTHER", "D")]))
check("an action for a stock that has no candles is ignored", fl.empty)
check("actions=None and an empty actions table both work",
      Q.build_flags(frame("A1", steady(100, 50)), None).empty and Q.build_flags(frame("A1", steady(100, 50)), actions_table([]).iloc[:0]).empty)

# ================================================================ gaps
force = frame("FORCE", steady(300, 1239)); force = force[(force.ts < "2023-10-25") | (force.ts > "2024-02-14")]
adj, fl = flags_for(force)
g = fl[fl.flag == "gap"]
check("a 112-day hole is flagged once, on the first candle after it", len(g) == 1 and g.iloc[0].trade_date == pd.Timestamp("2024-02-15") and "days without candles" in g.iloc[0].detail)
ap = Q.add_returns(Q.apply_flags(adj, fl))
check("the return across the gap is NaN, the days around it are normal",
      np.isnan(row(ap, "FORCE", pd.Timestamp("2024-02-15")).ret) and not np.isnan(row(ap, "FORCE", pd.Timestamp("2024-02-16")).ret))
def with_gap(days):
    d0 = pd.Timestamp("2024-03-01"); dates = list(pd.bdate_range(d0, periods=10)) + list(pd.bdate_range(d0 + pd.Timedelta(days=days + 14), periods=10))
    return frame("GAPX", steady(100, 20), dates=pd.DatetimeIndex(dates))
for gap_days in (4, 5):
    adj, fl = flags_for(with_gap(gap_days))
check("an ordinary long weekend or holiday is not a gap", fl.empty)
dates8 = pd.DatetimeIndex(list(pd.bdate_range("2024-03-01", periods=5)) + list(pd.bdate_range("2024-03-12", periods=5)))   # 2024-03-07 -> 2024-03-12 is 5 days
dates9 = pd.DatetimeIndex([pd.Timestamp("2024-03-01"), pd.Timestamp("2024-03-04"), pd.Timestamp("2024-03-12"), pd.Timestamp("2024-03-13"), pd.Timestamp("2024-03-14")])  # 8 days between 03-04 and 03-12
check("exactly 7 days between candles is not a gap, 8 days is", Q.build_flags(frame("G7", steady(100, 5), dates=pd.DatetimeIndex(["2024-03-01", "2024-03-04", "2024-03-11", "2024-03-12", "2024-03-13"])), None).empty
      and list(Q.build_flags(frame("G8", steady(100, 5), dates=dates9), None).flag) == ["gap"])

# ================================================================ several flags on one day
both = frame("BOTH", steady(100, 120), dates=pd.DatetimeIndex(list(pd.bdate_range("2024-01-01", periods=60)) + list(pd.bdate_range("2024-06-03", periods=60))))
ex = both.iloc[60].ts.date()
adj, fl = flags_for(both, actions=actions_table([("X", ex, "demerger", "BOTH", "Demerger")]))
ap = Q.apply_flags(adj, fl)
check("a gap and a level_break on the same candle give 'gap;level_break' (sorted, joined with ;)", row(ap, "BOTH", 60).dq_flags == "gap;level_break")
check("dq_flags is empty text, not NaN, on candles without a flag", (ap.dq_flags.iloc[:60] == "").all() and ap.dq_flags.map(type).eq(str).all())

# ================================================================ returns
two = pd.concat([frame("AAA", steady(100, 50)), frame("BBB", steady(500, 50))], ignore_index=True)
ap = Q.add_returns(Q.apply_flags(two, Q.build_flags(two, None)))
a, b = ap[ap.stock_code == "AAA"], ap[ap.stock_code == "BBB"]
check("the first candle of every stock has no return (nothing leaks from the previous stock)", np.isnan(a.iloc[0].ret) and np.isnan(b.iloc[0].ret))
check("returns equal close/previous close - 1", np.allclose(a.ret.iloc[1:], a.close.pct_change(fill_method=None).iloc[1:]) and np.allclose(b.ret.iloc[1:], b.close.pct_change(fill_method=None).iloc[1:]))
shuffled = two.sample(frac=1.0, random_state=3).reset_index(drop=True)
ap2 = Q.add_returns(Q.apply_flags(shuffled, Q.build_flags(shuffled, None)))
check("unsorted input gives the same result as sorted input", np.allclose(ap2.ret.to_numpy(), ap.ret.to_numpy(), equal_nan=True) and (ap2.stock_code.to_numpy() == ap.stock_code.to_numpy()).all())
spk = pd.concat([frame("TATA_MAR", around(133.93, [1334.65, 130.62], 130.75)), frame("BBB", steady(500, 91))], ignore_index=True)
f_spk = Q.build_flags(spk, None)
sorted_out = Q.apply_flags(spk, f_spk)
shuf_out = Q.apply_flags(spk.sample(frac=1.0, random_state=11).reset_index(drop=True), f_spk)
check("a shuffled frame WITH a spike gets the same flags and the same invalid returns as the sorted frame (apply_flags sorts first)",
      shuf_out[["stock_code", "ts", "dq_flags", "price_ok", "return_ok"]].equals(sorted_out[["stock_code", "ts", "dq_flags", "price_ok", "return_ok"]])
      and int((~sorted_out.return_ok).sum()) == 2 and int((~sorted_out.price_ok).sum()) == 1)
check("the result is sorted by stock_code and ts with a clean index", list(ap.index) == list(range(len(ap))) and ap.equals(ap.sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)))
snap = two.copy()
Q.add_returns(Q.apply_flags(two, Q.build_flags(two, None)))
check("the input frame is never changed", two.equals(snap))
zero = frame("ZERO", steady(100, 30)); zero.loc[10, "close"] = 0.0
ap = Q.add_returns(Q.apply_flags(zero, Q.build_flags(zero, None)))
check("a zero close gives NaN returns (never inf)", np.isfinite(ap.ret.dropna()).all() and np.isnan(ap.iloc[10].ret) and np.isnan(ap.iloc[11].ret))
check("a stock with a single candle works", len(Q.add_returns(Q.apply_flags(frame("ONE", [100.0]), Q.build_flags(frame("ONE", [100.0]), None)))) == 1)
orphan = pd.DataFrame({"stock_code": ["NOPE"], "trade_date": [pd.Timestamp("2024-01-02")], "flag": ["bad_candle"], "detail": ["x"]})
ap = Q.apply_flags(two, orphan)
check("a flag for a stock or day that has no candle is ignored", ap.price_ok.all() and ap.return_ok.all())
f1, f2 = Q.build_flags(two, None), Q.build_flags(two, None)
check("building flags twice gives identical results", f1.equals(f2))

# ================================================================ every datetime resolution
adj0, fl0 = flags_for(frame("U", around(133.93, [1334.65, 130.62], 130.75)), actions=actions_table([("X", D[10].date(), "demerger", "U", "Demerger")]))
base = Q.add_returns(Q.apply_flags(adj0, fl0))
for unit in ("s", "ms", "us", "ns"):
    cu = adj0.copy(); cu["ts"] = cu["ts"].astype(f"datetime64[{unit}]")
    f_u = Q.build_flags(cu, actions_table([("X", D[10].date(), "demerger", "U", "Demerger")]))
    got = Q.add_returns(Q.apply_flags(cu, f_u))
    check(f"datetime64[{unit}] timestamps give identical flags and returns", f_u[["stock_code", "flag"]].equals(fl0[["stock_code", "flag"]]) and np.allclose(got.ret.to_numpy(), base.ret.to_numpy(), equal_nan=True) and (got.dq_flags == base.dq_flags).all())

# ================================================================ end to end through a database
def load(con, frames):
    allc = pd.concat(frames, ignore_index=True)
    c = allc.assign(interval="1day")[["stock_code", "interval", "ts", "open", "high", "low", "close", "volume"]]
    c["volume"] = c["volume"].astype("int64")
    con.register("_c", c)
    con.execute('INSERT INTO candles_cash SELECT stock_code, "interval", ts, open, high, low, close, volume FROM _c')
    con.unregister("_c")

def ex_idx(s): return int(np.flatnonzero(D == pd.Timestamp(s))[0])
def drop_series(level, factor, ex):
    i = ex_idx(ex); return np.concatenate([steady(level, i), steady(level / factor, len(D) - i)])
tata = steady(130, len(D)); tata[ex_idx("2022-03-29")] = 1334.65; tata[ex_idx("2022-06-14")] = 996.15   # two spike candles
brit = steady(4400, len(D)); brit[ex_idx("2022-11-30")] = 28.57; brit[ex_idx("2022-12-15")] = 28.78
force = frame("FORCE", steady(300, len(D))); force = force[(force.ts < "2023-10-25") | (force.ts > "2024-02-14")]
frames = [frame("NESIND", drop_series(27150, 10, "2024-01-05")), frame("TATSTE", tata), frame("BRIIND", brit),
          frame("VEDLIM", drop_series(773.6, 2.85, "2026-04-30")), frame("RELIND", steady(2900, len(D))), force, frame("QUIET", steady(300, len(D)))]
inst = pd.DataFrame({"nse_symbol": ["NESTLEIND", "TATASTEEL", "BRITANNIA", "VEDL", "RELIANCE", "FORCEMOT", "QUIETCO"],
                     "breeze_code": ["NESIND", "TATSTE", "BRIIND", "VEDLIM", "RELIND", "FORCE", "QUIET"]})
events = pd.DataFrame({"nse_symbol": ["NESTLEIND", "TATASTEEL", "VEDL", "RELIANCE"],
                       "ex_date": pd.to_datetime(["2024-01-05", "2022-07-28", "2026-04-30", "2023-07-20"]),
                       "kind": ["factor", "factor", "demerger", "demerger"], "factor": [10.0, 10.0, np.nan, np.nan],
                       "purpose": ["Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", "Demerger", "Demerger"]})
con = duckdb.connect(":memory:")
con.execute("CREATE TABLE candles_cash (stock_code VARCHAR, interval VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT)")
load(con, frames)
try:
    Q.load_clean_daily(con); check("reading before the corporate_actions table exists gives the clear adjustment error", False)
except A.AdjustError:
    check("reading before the corporate_actions table exists gives the clear adjustment error", True)
table, _ = A.build_table(events, pd.concat(frames).rename(columns={"stock_code": "code"}), inst)
A.store_table(con, table)
out = Q.load_clean_daily(con)
check("the reader returns the documented columns", list(out.columns) == ["stock_code", "ts", "open", "high", "low", "close", "volume", "adj_factor", "dq_flags", "price_ok", "return_ok", "ret"])
check("sorted by stock_code and ts, one row per candle", len(out) == sum(len(f) for f in frames) and out.equals(out.sort_values(["stock_code", "ts"], kind="stable").reset_index(drop=True)))
ns = out[out.stock_code == "NESIND"].reset_index(drop=True)
i = int(np.flatnonzero(ns.ts == pd.Timestamp("2024-01-05"))[0])
check("the split is adjusted and carries no flag: the return across the ex-date is a normal return", ns.dq_flags.eq("").all() and abs(ns.ret[i]) < 0.02 and ns.return_ok.all() and ns.close.iloc[0] < 3000)
tt = out[out.stock_code == "TATSTE"].reset_index(drop=True)
check("Tata Steel: both spike candles flagged, the already-adjusted 2022-07-28 split left alone (adj_factor 1.0)", (tt.dq_flags == "bad_candle").sum() == 2 and (tt.adj_factor == 1.0).all())
check("Tata Steel: four returns are NaN because of the spikes (each spike and the day after it)", int((~tt.return_ok).sum()) == 4 and int(tt.ret.isna().sum()) == 5)
br = out[out.stock_code == "BRIIND"]
check("Britannia: two bad candles near Rs 28 flagged", (br.dq_flags == "bad_candle").sum() == 2 and br[br.dq_flags == "bad_candle"].close.max() < 30)
vv = out[out.stock_code == "VEDLIM"]; rr = out[out.stock_code == "RELIND"]
check("Vedanta's demerger day is flagged and its return is NaN", vv[vv.dq_flags == "level_break"].ts.dt.strftime("%Y-%m-%d").tolist() == ["2026-04-30"] and vv[vv.ts == pd.Timestamp("2026-04-30")].ret.isna().all())
check("Reliance's demerger is flagged even though its price shows nothing", rr[rr.dq_flags == "level_break"].ts.dt.strftime("%Y-%m-%d").tolist() == ["2023-07-20"])
fc = out[out.stock_code == "FORCE"]
check("FORCEMOT's gap is flagged", fc[fc.dq_flags == "gap"].ts.dt.strftime("%Y-%m-%d").tolist() == ["2024-02-15"])
qq = out[out.stock_code == "QUIET"]
check("the quiet stock is untouched", qq.dq_flags.eq("").all() and qq.price_ok.all() and qq.return_ok.all())
raw_moves = int((out.groupby("stock_code").close.pct_change(fill_method=None).abs() >= 0.40).sum())
check(f"BEFORE cleaning there are {raw_moves} one-day moves of 40% or more; AFTER cleaning there are none", raw_moves >= 8 and int((out.ret.abs() >= 0.40).sum()) == 0)
only = Q.load_clean_daily(con, ["TATSTE"])
check("a subset of codes gives the same flags for those codes", set(only.stock_code) == {"TATSTE"} and only.dq_flags.equals(tt.dq_flags) and np.allclose(only.ret.to_numpy(), tt.ret.to_numpy(), equal_nan=True))
dropped = Q.load_clean_daily(con, drop_bad_candles=True)
d_t = dropped[dropped.stock_code == "TATSTE"]
check("drop_bad_candles removes the bad candles, and the returns next to them stay NaN", len(dropped) == len(out) - 4 - 0 and (d_t.dq_flags != "bad_candle").all()
      and d_t.ret.isna().sum() >= 3)
check("reading never writes: the candles table is unchanged", con.execute("SELECT count(*) FROM candles_cash").fetchall()[0][0] == len(out))
check("and the corporate_actions table is unchanged", con.execute("SELECT count(*) FROM corporate_actions").fetchall()[0][0] == len(table))
con.execute("UPDATE corporate_actions SET override = 'skip' WHERE nse_symbol = 'NESTLEIND'")
sk = Q.load_clean_daily(con, ["NESIND"])
check("an override 'skip' (the split is not applied) leaves the raw drop, and it is NOT hidden by a quality flag", sk.close.iloc[0] > 20000 and sk.dq_flags.eq("").all() and abs(sk[sk.ts == pd.Timestamp("2024-01-05")].ret.iloc[0]) > 0.8)

print(f"\nAll {passed} checks passed.")
