"""Offline test of scripts/intraday.py. No network, no Breeze, no secrets, and your real database and data folder are never touched: every folder is a temporary one.

A SIMULATED MARKET answers through a FAKE Breeze client, and a FAKE CLOCK stands in for time, so a whole session from 09:15 to 15:30 (126 polls) runs in about a second. The fake market can freeze
(an exchange holiday), skip a day's start, lose a side of a chain, answer for the wrong expiry, raise your session-expired or daily-limit errors, or make the laptop 'sleep' for 40 minutes, so what is
checked is how the poller behaves in each case: what it stores, what it counts, when it stops and what it says.

The databases are created with the real `duckdb` package when it is installed (on your machine); otherwise a SQLite stand-in is used and the first line of output says so. Every check runs on both,
none is skipped, so the count is the same everywhere.

NOT tested here: your real Breeze login and the real columns Breeze returns for an option chain (the fake uses the column names your core/fno.py reads). That is what `intraday.py probe` is for."""
import json
import os
import shutil
import sys
import tempfile
import types
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

try:
    import duckdb
    ENGINE = "duckdb" if getattr(duckdb, "__version__", "") != "shim" else "sqlite stand-in"
except ImportError:
    raise SystemExit("STOP: neither the duckdb package nor a stand-in is available. Run:  pip install duckdb")
print(f"Database engine used by this test: {ENGINE}" + ("" if ENGINE == "duckdb" else "  (the DuckDB dialect itself is NOT checked)"))
if ENGINE != "duckdb":
    import sqlite3
    sqlite3.register_adapter(date, lambda d_: d_.isoformat())
    sqlite3.register_adapter(datetime, lambda d_: d_.isoformat(" "))

import pandas as pd
import intraday as I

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s29_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def D(n): return date(2026, 12, n)
def T(n, hh=0, mm=0, ss=0): return datetime(2026, 12, n, hh, mm, ss)
MON, SAT = D(14), D(12)                       # 14 Dec 2026 is a Monday, 12 Dec a Saturday
def exc(cls, msg="simulated"):
    try:
        return cls(msg)
    except TypeError:
        return cls()


# ================================================================ the simulated world
class FakeClock:
    def __init__(self, start): self.t = start; self.sleeps = []; self.hook = None
    def now(self): return self.t
    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if self.hook: self.hook(self)
        self.t += timedelta(seconds=seconds)
    def advance(self, seconds): self.t += timedelta(seconds=seconds)
BASE = {"NIFTY": (25800.0, 50.0), "CNXBAN": (64000.0, 100.0)}
class Market:
    """Strikes k = -5..5 around a base. Call open interest grows with the strike (the most at the top: resistance), put open interest falls with it (the most at the bottom: support)."""
    def __init__(self, clock, frozen=False, frozen_until=None, jump_at=None, no_spot=False, alt_names=False, frozen_windows=()):
        self.clock, self.frozen, self.frozen_until, self.jump_at, self.no_spot, self.alt, self.windows = clock, frozen, frozen_until, jump_at, no_spot, alt_names, frozen_windows
    def minute(self):
        now = self.clock.now()
        if self.frozen or (self.frozen_until and now < self.frozen_until): return 0
        for a, b in self.windows:
            if a <= now < b: now = a                                 # inside a window the market stands still at the figures of its first moment
        return int((now - now.replace(hour=9, minute=15, second=0)).total_seconds() // 60)
    def spot(self, code):
        base, step = BASE[code]
        s = base + (self.minute() % 23) * step * 0.02
        if self.jump_at and self.clock.now() >= self.jump_at: s *= 1.05
        return s
    def chain(self, code, expiry, right):
        base, step = BASE[code]
        m, spot, rows = self.minute(), self.spot(code), []
        for k in range(-5, 6):
            strike = base + k * step
            oi = (100000 + 5000 * (k + 5) if right == "call" else 100000 + 5000 * (5 - k)) + m * 37
            ltp = max(spot - strike, 0) + 20 if right == "call" else max(strike - spot, 0) + 20
            if self.alt:
                rows.append({"stock_code": code, "expiry_date": expiry.strftime("%d-%b-%Y"), "right": right.capitalize(), "strike": f"{strike:,.2f}", "oi": f"{oi:,}", "last_traded_price": str(ltp),
                             "total_quantity_traded": "500", "underlying_price": "" if self.no_spot else f"{spot:,.2f}"})
            else:
                rows.append({"stock_code": code, "expiry_date": expiry.strftime("%d-%b-%Y"), "right": right.capitalize(), "strike_price": str(strike), "ltp": str(ltp), "open_interest": str(oi),
                             "volume": "500", "spot_price": "" if self.no_spot else str(spot), "ltp_percent_change": "1.5"})
        return pd.DataFrame(rows)
class FakeClient:
    def __init__(self, market, clock, latency=1, intercept=None):
        self.m, self.clock, self.latency, self.intercept, self.calls = market, clock, latency, intercept, 0
    def option_chain(self, stock_code, expiry_date, right):
        self.calls += 1
        self.clock.advance(self.latency)
        if self.intercept:
            r = self.intercept(self, stock_code, expiry_date, right)
            if r is not None: return r
        return self.m.chain(stock_code, expiry_date, right)
EXPIRIES = {"NIFTY": [D(15), D(22)], "CNXBAN": [D(29), date(2027, 1, 26)]}
def make_cfg(data, every=3, allowance=100000, expiries=None, frozen_stop=5, fail_stop=5, day=MON):
    ex = expiries or EXPIRIES
    return I.Config(data=Path(data), day=day, underlyings=list(ex), expiries=ex, every=every, allowance=allowance, frozen_stop=frozen_stop, fail_stop=fail_stop)
def simulate(name, start=T(14, 9, 0), cfg_kw=None, market_kw=None, intercept=None, latency=1, hook=None, expiries=None):
    data = folder(name)
    clock = FakeClock(start)
    market = Market(clock, **(market_kw or {}))
    client = FakeClient(market, clock, latency, intercept)
    clock.hook = hook
    lines = []
    cfg = make_cfg(data, expiries=expiries, **(cfg_kw or {}))
    try:
        res = I.Poller(client, cfg, clock, lines.append).run()
    except BaseException as e:                                       # noqa: BLE001 - a broken poller must FAIL a named check, not crash the test
        res = I.RunResult(reason=f"(crashed: {type(e).__name__}: {str(e)[:60]})")
    return {"data": data, "ddir": I.day_dir(data, cfg.day), "res": res, "clock": clock, "client": client, "lines": lines, "cfg": cfg}
def summary_of(sim):
    c, s = I.load_day(sim["data"], sim["cfg"].day)
    return s
def is_text(series): return pd.api.types.is_string_dtype(series) and not pd.api.types.is_numeric_dtype(series)
def md5(p):
    import hashlib
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


# ================================================================ 1. time, slots and the budget
check("parse_expiry reads every form Breeze may use - '11-Dec-2026', '2026-12-11', '11/12/2026', '11-12-2026', an ISO timestamp with a T or a space, a date, a datetime - and gives None for rubbish, blanks and None",
      lambda: all(I.parse_expiry(x) == D(11) for x in ("11-Dec-2026", "2026-12-11", "11/12/2026", "11-12-2026", "2026-12-11T06:00:00.000Z", "2026-12-11 00:00:00", D(11), T(11, 5, 30), " 11-Dec-2026 "))
      and all(I.parse_expiry(x) is None for x in ("", None, "soon", "32-Dec-2026", "2026-13-40", 5)))
sl3, sl5, sl4, sl1 = (I.slot_times(MON, n) for n in (3, 5, 4, 1))
check("SLOTS: every 3 minutes gives 126 poll times from 09:15 to 15:30 inclusive; every 5 gives 76; every 1 gives 376; every 4 stops at 15:27 (94 times); an interval longer than the session gives just 09:15",
      lambda: len(sl3) == 126 and sl3[0] == T(14, 9, 15) and sl3[-1] == T(14, 15, 30) and len(sl5) == 76 and len(sl1) == 376 and len(sl4) == 94 and sl4[-1] == T(14, 15, 27) and I.slot_times(MON, 400) == [T(14, 9, 15)])
p0 = I.make_plan(0, 4, 3, MON, T(14, 8, 55))
check("THE PLAN with nothing used: 2 underlyings x 2 expiries = 4 chains = 8 calls a poll; the run may use 5,000 - 1,700 = 3,300; 412 polls are possible, which covers all 126; a whole session is 1,008 calls",
      lambda: p0.per_poll == 8 and p0.allowance == 3300 and p0.slots_left == 126 and p0.polls_possible == 412 and p0.covers and p0.runs_out_at is None and p0.full_day_calls == 1008 and p0.used == 0)
p1 = I.make_plan(3000, 4, 3, MON, T(14, 8, 55))
check("with 3,000 calls already used only 300 are left for this run: 37 polls, which does NOT cover the day, and it says when it runs out: the 37th poll, 11:03", lambda: p1.allowance == 300 and p1.polls_possible == 37 and not p1.covers and p1.runs_out_at == T(14, 11, 3))
pe_ok, pe_no = I.make_plan(2292, 4, 3, MON, T(14, 8, 55)), I.make_plan(2293, 4, 3, MON, T(14, 8, 55))
check("BOUNDARY: exactly 1,008 calls left covers the whole session; one call fewer (1,007) does not, and then it runs out at 15:27, the 125th poll", lambda: pe_ok.allowance == 1008 and pe_ok.covers and pe_no.allowance == 1007 and not pe_no.covers and pe_no.runs_out_at == T(14, 15, 27))
check("--max-calls caps the allowance (100); with nothing left (4,000 used) the allowance is 0 and not negative (4,500 used too); an unreadable total (None) is treated as 0 and remembered as None", lambda: I.make_plan(0, 4, 3, MON, T(14, 8, 55), max_calls=100).allowance == 100
      and I.make_plan(4000, 4, 3, MON, T(14, 8, 55)).allowance == 0 and I.make_plan(4500, 4, 3, MON, T(14, 8, 55)).allowance == 0 and I.make_plan(None, 4, 3, MON, T(14, 8, 55)).allowance == 3300 and I.make_plan(None, 4, 3, MON, T(14, 8, 55)).used is None)
p_late = I.make_plan(0, 4, 3, MON, T(14, 12, 0))
check("started at 12:00 only the slots from 12:00 on count: 71 polls left, not 126; at 15:32 none are left (at 15:30:50 the 15:30 slot still counts); a poll time less than a minute in the past still counts (12:00:50 -> the 12:00 slot)", lambda: p_late.slots_left == 71 and I.make_plan(0, 4, 3, MON, T(14, 15, 32)).slots_left == 0 and I.make_plan(0, 4, 3, MON, T(14, 15, 30, 50)).slots_left == 1 and I.make_plan(0, 4, 3, MON, T(14, 12, 0, 50)).slots_left == 71)
def slot_error(n):
    try:
        I.slot_times(MON, n)
    except ValueError as e:
        return str(e)
check("an interval below one minute is refused (it would never advance): 0 and -3 raise a plain error instead of looping forever", lambda: "at least 1 minute" in (slot_error(0) or "") and "at least 1 minute" in (slot_error(-3) or ""))
check("fmt_t: a time as HH:MM, None as 'unknown'", lambda: I.fmt_t(T(14, 9, 5)) == "09:05" and I.fmt_t(None) == "unknown")

# ================================================================ 2. reading a chain
def raw_side(right, code="NIFTY", expiry=D(15), strikes=(100.0, 110.0, 120.0), oi=(10, 20, 30), ltp=(5.0, 6.0, 7.0), spot="108.0", extra=None):
    rows = [{"stock_code": code, "expiry_date": expiry.strftime("%d-%b-%Y"), "right": right, "strike_price": str(k), "ltp": str(p), "open_interest": str(o), "volume": "9", "spot_price": spot} for k, o, p in zip(strikes, oi, ltp)]
    if extra:
        for r in rows: r.update(extra)
    return pd.DataFrame(rows)
AT = T(14, 9, 30, 12)
def bc(*a):
    """build_chain, but a crash becomes a refused chain with a 'crashed' reason, so the check using it FAILS by name instead of the whole test crashing."""
    try:
        return I.build_chain(*a)
    except Exception as e:                                           # noqa: BLE001
        return None, [], f"(crashed: {type(e).__name__})"
ch, notes, hard = I.build_chain({"CE": raw_side("Call", oi=(10, 20, 30), ltp=(11.0, 8.0, 4.0)), "PE": raw_side("Put", oi=(30, 20, 10), ltp=(1.0, 3.0, 9.0))}, "NIFTY", D(15), AT)
check("A CHAIN IS STORED with Breeze's own columns exactly as text, the clean numeric ones (n_strike, n_oi, n_ltp, n_volume, n_spot), and the time, underlying, expiry and side in front; 6 rows (3 strikes x 2 sides), no notes, no hard reason",
      lambda: hard is None and notes == [] and len(ch) == 6 and list(ch.columns[:4]) == ["polled_at", "underlying", "expiry", "side"] and ch["polled_at"].iloc[0] == "2026-12-14 09:30:12" and set(ch["side"]) == {"CE", "PE"} and set(ch["underlying"]) == {"NIFTY"} and set(ch["expiry"]) == {"2026-12-15"}
      and ch["strike_price"].tolist()[:3] == ["100.0", "110.0", "120.0"] and is_text(ch["open_interest"]) and ch["n_oi"].tolist() == [10, 20, 30, 30, 20, 10] and all(ch[c].dtype.kind == "f" for c in ("n_strike", "n_oi", "n_ltp", "n_volume", "n_spot")) and ch["n_spot"].iloc[0] == 108.0 and ch["n_volume"].iloc[0] == 9)
s = I.summarise(ch, notes)
check("THE SUMMARY LINE, worked by hand: spot 108; the ATM strike is 110 (2 away; 100 is 8 and 120 is 12); call OI 60, put OI 60, put/call ratio 1.0; most call OI at 120 (resistance), most put OI at 100 (support); ATM call 8 + ATM put 3 = straddle 11; 3 strikes, 6 rows, quality 'ok'",
      lambda: s["spot"] == 108.0 and s["atm_strike"] == 110.0 and s["call_oi"] == 60 and s["put_oi"] == 60 and s["pcr"] == 1.0 and s["max_call_oi_strike"] == 120.0 and s["max_put_oi_strike"] == 100.0 and s["atm_call_ltp"] == 8.0 and s["atm_put_ltp"] == 3.0 and s["straddle"] == 11.0
      and s["strikes"] == 3 and s["rows"] == 6 and s["quality"] == "ok" and s["underlying"] == "NIFTY" and s["expiry"] == "2026-12-15" and set(s) == set(I.SUMMARY_COLUMNS))
ch_t, _, _ = I.build_chain({"CE": raw_side("Call", spot="115.0"), "PE": raw_side("Put", spot="115.0")}, "NIFTY", D(15), AT)
check("an ATM TIE goes to the LOWER strike (spot 115 is 5 from 110 and 5 from 120: 110); a strike that exists on only one side is not a candidate (spot 119 but the put side has no 120 strike: 110)", lambda: I.summarise(ch_t, [])["atm_strike"] == 110.0
      and I.summarise(I.build_chain({"CE": raw_side("Call", spot="119.0"), "PE": raw_side("Put", strikes=(100.0, 110.0), oi=(1, 2), ltp=(1.0, 2.0), spot="119.0")}, "NIFTY", D(15), AT)[0], [])["atm_strike"] == 110.0)
alt = pd.DataFrame([{"stock_code": "NIFTY", "expiry_date": "2026-12-15", "strike": "1,200.50", "oi": "1,234", "last_traded_price": "10.5", "total_quantity_traded": "77", "underlying_price": "1,201.25"}])
ch_a, n_a, h_a = I.build_chain({"CE": alt, "PE": alt}, "NIFTY", D(15), AT)
check("OTHER COLUMN NAMES are recognised (strike, oi, last_traded_price, total_quantity_traded, underlying_price) and numbers with thousands commas are read: 1,234 becomes 1234, 1,201.25 becomes 1201.25", lambda: h_a is None and n_a == [] and ch_a["n_oi"].iloc[0] == 1234 and ch_a["n_strike"].iloc[0] == 1200.5 and ch_a["n_ltp"].iloc[0] == 10.5 and ch_a["n_volume"].iloc[0] == 77 and ch_a["n_spot"].iloc[0] == 1201.25
      and I.find_columns(alt) == {"strike": "strike", "oi": "oi", "ltp": "last_traded_price", "volume": "total_quantity_traded", "spot": "underlying_price"})
odd = pd.DataFrame([{"stock_code": "NIFTY", "expiry_date": "2026-12-15", "price_of_strike": "100", "something": "1"}])
ch_o, n_o, h_o = I.build_chain({"CE": odd, "PE": odd}, "NIFTY", D(15), AT)
check("COLUMNS THAT CAN NOT BE RECOGNISED do not lose the chain: it is stored with Breeze's columns as they are, the numeric columns empty, and notes saying which facts have no column (strike, oi, spot) for each side", lambda: h_o is None and ch_o is not None and len(ch_o) == 2 and ch_o["n_oi"].isna().all() and "price_of_strike" in ch_o.columns
      and any("CE: no column for strike, oi, spot" in n for n in n_o) and any("PE: no column for strike, oi, spot" in n for n in n_o) and I.summarise(ch_o, n_o)["pcr"] is None and I.summarise(ch_o, n_o)["quality"] != "ok")
bad_ce = bc({"CE": raw_side("Call").iloc[0:0], "PE": raw_side("Put")}, "NIFTY", D(15), AT)
bad_none = bc({"CE": None, "PE": raw_side("Put")}, "NIFTY", D(15), AT)
bad_pe = bc({"CE": raw_side("Call"), "PE": raw_side("Put").iloc[0:0]}, "NIFTY", D(15), AT)
check("A SIDE MISSING means the chain is NOT stored (an incomplete chain would distort every ratio): an empty or missing call side, and an empty put side, each give no frame and a reason naming the side", lambda: bad_ce[0] is None and "no CE rows" in bad_ce[2] and bad_none[0] is None and "no CE rows" in bad_none[2] and bad_pe[0] is None and "no PE rows" in bad_pe[2])
w_exp = bc({"CE": raw_side("Call", expiry=D(22)), "PE": raw_side("Put")}, "NIFTY", D(15), AT)
w_code = bc({"CE": raw_side("Call"), "PE": raw_side("Put", code="CNXBAN")}, "NIFTY", D(15), AT)
check("A RESPONSE FOR ANOTHER EXPIRY OR UNDERLYING is NOT stored, with the two expiries or the codes in the reason (exactly what core/fno.py's validate_chain refuses)", lambda: w_exp[0] is None and "asked for expiry 2026-12-15" in w_exp[2] and "2026-12-22" in w_exp[2] and w_code[0] is None and "asked for NIFTY" in w_code[2] and "CNXBAN" in w_code[2])
unk = bc({"CE": raw_side("Call", extra={"expiry_date": "garbled"}), "PE": raw_side("Put", extra={"expiry_date": "garbled"})}, "NIFTY", D(15), AT)
noexp = bc({"CE": raw_side("Call").drop(columns=["expiry_date"]), "PE": raw_side("Put").drop(columns=["expiry_date"])}, "NIFTY", D(15), AT)
check("an expiry text this tool can not read (or no expiry column at all) is NOT a reason to refuse the chain - that would store nothing at all if Breeze's format were unusual - it is stored with a note saying the expiry was not checked",
      lambda: unk[0] is not None and any("expiry format not recognised" in n for n in unk[1]) and noexp[0] is not None and any("no expiry column" in n for n in noexp[1]))
zero = bc({"CE": raw_side("Call", oi=(0, 0, 0)), "PE": raw_side("Put", oi=(0, 0, 0))}, "NIFTY", D(15), AT)
nospot = bc({"CE": raw_side("Call", spot=""), "PE": raw_side("Put", spot="")}, "NIFTY", D(15), AT)
check("odd but storable chains carry a note: open interest zero everywhere; no spot price (spot, ATM strike and straddle are then empty, nothing is invented)", lambda: any("open interest is zero everywhere" in n for n in zero[1]) and any("no spot price" in n for n in nospot[1])
      and (lambda s_: s_["spot"] is None and s_["atm_strike"] is None and s_["straddle"] is None and "no spot price" in s_["quality"])(I.summarise(nospot[0], nospot[1])))
no_c = bc({"CE": raw_side("Call", oi=(0, 0, 0)), "PE": raw_side("Put", oi=(5, 5, 5))}, "NIFTY", D(15), AT)[0]
check("a put/call ratio needs call open interest: with none it is empty, not a division by zero; and with no open interest anywhere the support and resistance strikes are empty", lambda: I.summarise(no_c, [])["pcr"] is None and I.summarise(zero[0], [])["max_call_oi_strike"] is None and I.summarise(zero[0], [])["max_put_oi_strike"] is None)
num_raw = pd.DataFrame({"stock_code": ["NIFTY", "NIFTY"], "expiry_date": ["15-Dec-2026", "15-Dec-2026"], "strike_price": [25550.0, 25600.0], "open_interest": [1500, 2500], "ltp": [10.5, 7.25], "spot_price": [25800.5, 25800.5]})
ch_n, n_n, h_n = bc({"CE": num_raw, "PE": num_raw}, "NIFTY", D(15), AT)
check("NUMBERS THAT ARRIVE AS NUMBERS (not text) are still stored as the exact text Breeze sent ('25550.0', '1500', '7.25') in its own columns, and as clean floats in the n_ ones - so every column of every day has the same type", lambda: h_n is None and ch_n["strike_price"].tolist()[:2] == ["25550.0", "25600.0"] and ch_n["open_interest"].tolist()[:2] == ["1500", "2500"] and ch_n["ltp"].tolist()[:2] == ["10.5", "7.25"] and is_text(ch_n["open_interest"]) and ch_n["n_oi"].tolist()[:2] == [1500.0, 2500.0])
low = bc({"CE": raw_side("Call", code="nifty"), "PE": raw_side("Put", code="Nifty")}, "NIFTY", D(15), AT)
check("the underlying in the response may be written in any case ('nifty', 'Nifty' for NIFTY): it is the same underlying, the chain is stored", lambda: low[0] is not None and low[2] is None)
mixed = raw_side("Call"); mixed["spot_price"] = ["100", "100", "1000"]; mixed_p = raw_side("Put"); mixed_p["spot_price"] = ["100", "100", "1000"]
check("THE SPOT is the MEDIAN of the spot column, not the mean (one stray row with 1000 among 100s does not move it): 100", lambda: I.summarise(bc({"CE": mixed, "PE": mixed_p}, "NIFTY", D(15), AT)[0], [])["spot"] == 100.0)
f1 = I.fingerprint(ch)
shuffled = ch.sample(frac=1.0, random_state=3).reset_index(drop=True)
ch_oi = ch.copy(); ch_oi.loc[0, "n_oi"] += 1
ch_sp = ch.copy(); ch_sp["n_spot"] = 108.5
check("THE FINGERPRINT (how a frozen market is recognised): identical figures give the same fingerprint even in another row order; one open-interest figure changed, or the spot changed, gives a different one", lambda: I.fingerprint(shuffled) == f1 and I.fingerprint(ch_oi) != f1 and I.fingerprint(ch_sp) != f1 and I.fingerprint(ch.copy()) == f1)

# ================================================================ 3. files
P = folder("files")
df_small = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
I.atomic_parquet(df_small, P / "t.parquet")
check("an atomic write leaves the finished file and no .tmp file, and reads back identical", lambda: pd.read_parquet(P / "t.parquet").equals(df_small) and not list(P.glob("*.tmp")))
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        I.atomic_parquet(df_small, P / "t2.parquet"); err = None
    except OSError as e:
        err = str(e)
finally:
    os.replace = real_replace
check("a write that fails at the last step raises, leaves NO target file and NO .tmp file (a half-written file must never be mistaken for a poll)", lambda: err == "disk full" and not (P / "t2.parquet").exists() and not list(P.glob("*.tmp")))
EV = folder("events")
I.log_event(EV, kind="start", every=3); I.log_event(EV, kind="chain", status="ok", calls=2); I.log_event(EV, kind="chain", status="failed", calls=1); I.log_event(EV, kind="probe", calls=2); I.log_event(EV, kind="poll", calls=999)
raw_ev = (EV / "events.jsonl").read_bytes()
with open(EV / "events.jsonl", "ab") as f: f.write(b"this line is not json\n[1, 2, 3]\n")
check("THE EVENT LOG is one JSON line per event ending in a plain LF (never CR LF, which Windows text mode would add - checked on the file's exact bytes), has a time on every line, and bad lines and non-objects are skipped when reading",
      lambda: raw_ev.count(b"\n") == 5 and b"\r" not in raw_ev and all(json.loads(l)["t"] for l in raw_ev.decode().splitlines()) and len(I.read_events(EV)) == 5 and I.read_events(folder("noevents")) == [])
check("THE DAY'S CALL TOTAL is the sum of the 'calls' of chain attempts and probes only (2 + 1 + 2 = 5; the 999 on a poll line and the start line do not count), and an empty folder is 0", lambda: I.calls_in_events(EV) == 5 and I.calls_in_events(folder("none")) == 0)
SD = folder("settled")
check("the settled counter: missing is 0, garbage is 0 (the safe side: a later settle may over-count, never under-count), '7' is 7, a negative number is 0", lambda: I.read_settled(SD) == 0 and ((SD / "settled.txt").write_text("xx"), I.read_settled(SD))[1] == 0 and ((SD / "settled.txt").write_text("7"), I.read_settled(SD))[1] == 7 and ((SD / "settled.txt").write_text("-4"), I.read_settled(SD))[1] == 0)
def make_spool(ddir, stamps, underlying="NIFTY", spot=100.0):
    Path(ddir).mkdir(parents=True, exist_ok=True)
    for i, st in enumerate(stamps):
        at = datetime.strptime("2026-12-14 " + st, "%Y-%m-%d %H:%M:%S")
        chain, notes, _ = I.build_chain({"CE": raw_side("Call", spot=str(spot + i)), "PE": raw_side("Put", spot=str(spot + i))}, underlying, D(15), at)
        I.atomic_parquet(chain, Path(ddir) / f"chain_{st.replace(':', '')}.parquet")
        I.atomic_parquet(pd.DataFrame([I.summarise(chain, notes)], columns=I.SUMMARY_COLUMNS), Path(ddir) / f"summary_{st.replace(':', '')}.parquet")
CD = folder("consol") / "d"
make_spool(CD, ["09:15:00", "09:18:00", "09:21:00"])
msgs = []
r = I.consolidate(CD, msgs.append)
check("CONSOLIDATION merges the small files into chains.parquet (18 rows) and summary.parquet (3 rows), deletes the 6 small files only after the merged files were read back, and reports it", lambda: r == {"merged": 6, "deleted": 6} and len(pd.read_parquet(CD / "chains.parquet")) == 18 and len(pd.read_parquet(CD / "summary.parquet")) == 3 and not I.spool_files(CD, "chain") and not I.spool_files(CD, "summary") and not list(CD.glob("*.tmp")))
snap_c = md5(CD / "chains.parquet")
r2 = I.consolidate(CD, msgs.append)
check("running it again does nothing and changes nothing (the merged file is byte for byte the same)", lambda: r2 == {"merged": 0, "deleted": 0} and md5(CD / "chains.parquet") == snap_c)
make_spool(CD, ["09:21:00", "09:24:00"], spot=200.0)
r3 = I.consolidate(CD, msgs.append)
merged3 = pd.read_parquet(CD / "chains.parquet")
check("A RESUMED DAY merges into the existing file and drops duplicates: the 09:21 poll existed already and arrived again, so 09:15, 09:18, 09:21, 09:24 are there once each (4 polls, 24 rows)", lambda: r3["merged"] == 4 and merged3["polled_at"].nunique() == 4 and len(merged3) == 24 and len(pd.read_parquet(CD / "summary.parquet")) == 4)
CU = folder("consol_bad") / "d"
make_spool(CU, ["09:15:00", "09:18:00", "09:21:00"])
(CU / "chain_091800.parquet").write_bytes(b"this is not a parquet file")
msgs_u = []
r_u = I.consolidate(CU, msgs_u.append)
check("AN UNREADABLE SMALL FILE IS NEVER DELETED: of three chain files one is corrupt; the two good ones are merged (12 rows) and removed, the corrupt one stays exactly where it is and the message says so", lambda: r_u["deleted"] == 5 and (CU / "chain_091800.parquet").read_bytes() == b"this is not a parquet file"
      and len(pd.read_parquet(CU / "chains.parquet")) == 12 and any("1 small file(s) could not be read and were left" in m for m in msgs_u))
CZ = folder("consol_allbad") / "d"; CZ.mkdir()
(CZ / "chain_091500.parquet").write_bytes(b"junk"); m_z = []
r_z = I.consolidate(CZ, m_z.append)
check("when NOTHING can be read, nothing is merged, nothing is deleted and no merged file is created", lambda: r_z["deleted"] == 0 and (CZ / "chain_091500.parquet").exists() and not (CZ / "chains.parquet").exists() and any("none of the 1 small file(s) could be read" in m for m in m_z))
CR = folder("consol_readback") / "d"
make_spool(CR, ["09:15:00", "09:18:00"])
real_read = pd.read_parquet
def short_read(path, *a, **k):
    df_ = real_read(path, *a, **k)
    return df_.iloc[:-1] if str(path).endswith(".tmp") else df_
pd.read_parquet = short_read
try:
    m_r = []; r_r = I.consolidate(CR, m_r.append)
finally:
    pd.read_parquet = real_read
check("A MERGED FILE THAT DOES NOT READ BACK CORRECTLY STOPS EVERYTHING: the small files all stay, no merged file replaces anything, no .tmp is left, and the message says so", lambda: r_r["deleted"] == 0 and len(I.spool_files(CR, "chain")) == 2 and not (CR / "chains.parquet").exists() and not list(CR.glob("*.tmp")) and any("did not read back correctly" in m for m in m_r))
LD = folder("loadday")
make_spool(I.day_dir(LD, MON), ["09:15:00", "09:18:00"]); I.consolidate(I.day_dir(LD, MON)); make_spool(I.day_dir(LD, MON), ["09:18:00", "09:21:00"], spot=300.0)
c_l, s_l = I.load_day(LD, MON)
check("LOADING A DAY reads the merged file AND the small files not merged yet, drops the duplicate (09:18 is in both), and returns the polls in time order; a day with nothing gives empty frames", lambda: sorted(set(s_l["polled_at"])) == ["2026-12-14 09:15:00", "2026-12-14 09:18:00", "2026-12-14 09:21:00"] and c_l["polled_at"].is_monotonic_increasing
      and len(c_l) == 18 and all(len(x) == 0 for x in I.load_day(LD, D(15))))

# ================================================================ 4. the database
def make_db(path, used=None, day=MON, chains=True, with_calls=True):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if Path(path).exists(): Path(path).unlink()
    con = duckdb.connect(str(path))
    if with_calls:
        con.execute("CREATE TABLE api_calls_daily (day DATE, calls INTEGER)")
        if used is not None: con.execute("INSERT INTO api_calls_daily VALUES (?, ?)", [day, used])
    if chains:
        con.execute("CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, opt_type VARCHAR, strike_price DOUBLE, spot_price DOUBLE)")
        rows = []
        for sd, lab, code, exps in (("2026-12-11", "eod", "NIFTY", ["2026-12-15", "2026-12-22"]), ("2026-12-11", "eod", "CNXBAN", ["2026-12-29", "2027-01-26"]), ("2026-12-10", "eod", "NIFTY", ["2026-12-08", "2026-12-15"]),
                                    ("2026-12-11", "intraday_1015", "NIFTY", ["2026-12-30"]), ("2026-12-11", "eod", "TCS", ["2026-12-29"])):
            for e in exps: rows.append((sd, lab, code, e, "CE", 100.0, 100.0))
        con.executemany("INSERT INTO option_chain_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    con.close()
    return Path(path)
slept = []
RU = make_db(folder("db_used") / "bzw.duckdb", used=1234)
check("TODAY'S CALL TOTAL is read from api_calls_daily (1,234); a day with no row is 0; no database, or one without that table, gives None - never an error", lambda: I.read_used(RU, MON) == 1234 and I.read_used(RU, D(15)) == 0 and I.read_used(TMP / "nowhere.duckdb", MON) is None and I.read_used(None, MON) is None
      and I.read_used(make_db(folder("db_nocalls") / "bzw.duckdb", with_calls=False), MON) is None)
os.environ["SHIM_LOCKED"] = "1" if ENGINE != "duckdb" else ""
if ENGINE == "duckdb":
    real_connect_ = duckdb.connect
    duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("IO Error: Could not set lock on file X: Conflicting lock is held in python.exe (PID 1)"))
try:
    u_locked = I.read_used(RU, MON, retries=3, wait=2.0, sleep=slept.append)
finally:
    os.environ.pop("SHIM_LOCKED", None)
    if ENGINE == "duckdb": duckdb.connect = real_connect_
check("A LOCKED DATABASE (the workspace or another script has it) gives None after retrying 3 times with a wait between (two waits of 2 seconds), not an exception and not a hang", lambda: u_locked is None and slept == [2.0, 2.0])
def stl(name, used=None, events=(), settled=None):
    root = folder(name)
    db = make_db(root / "bzw.duckdb", used=used)
    ddir = I.day_dir(root, MON)
    for calls in events: I.log_event(ddir, kind="chain", status="ok", calls=calls)
    if settled is not None: (ddir / "settled.txt").write_text(str(settled))
    return root, db, ddir
def used_of(db): return I.read_used(db, MON)
r0, db0, dd0 = stl("settle_new", used=None, events=(2, 2, 2, 2))
a0, m0 = I.settle(db0, dd0, MON)
check("SETTLING adds the day's calls to the database's count: no row for today yet, 8 calls recorded: a row of 8 is inserted and the settled counter becomes 8", lambda: a0 == 8 and used_of(db0) == 8 and I.read_settled(dd0) == 8 and "8 call(s) added" in m0)
a0b, m0b = I.settle(db0, dd0, MON)
check("settling again adds nothing (idempotent): still 8, the message says every call is already counted", lambda: a0b == 0 and used_of(db0) == 8 and "already in the database" in m0b)
I.log_event(dd0, kind="chain", status="ok", calls=2)
a0c, _ = I.settle(db0, dd0, MON)
check("calls made AFTER a settle are added next time, only the new ones: 2 more calls make 10, not 18", lambda: a0c == 2 and used_of(db0) == 10 and I.read_settled(dd0) == 10)
r1_, db1, dd1 = stl("settle_update", used=1000, events=(2, 2, 2))
a1, _ = I.settle(db1, dd1, MON)
check("an existing row is UPDATED (1,000 + 6 = 1,006), not duplicated: exactly one row for the day", lambda: a1 == 6 and used_of(db1) == 1006 and (lambda c: (c.execute("SELECT COUNT(*) FROM api_calls_daily").fetchall()[0][0], c.close())[0] == 1)(duckdb.connect(str(db1), read_only=True)))
r2_, db2, dd2 = stl("settle_locked", used=500, events=(2, 2))
os.environ["SHIM_LOCKED"] = "1" if ENGINE != "duckdb" else ""
if ENGINE == "duckdb":
    duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("IO Error: Could not set lock on file X: Conflicting lock is held"))
try:
    a2, m2 = I.settle(db2, dd2, MON, retries=2, wait=0, sleep=lambda s: None)
finally:
    os.environ.pop("SHIM_LOCKED", None)
    if ENGINE == "duckdb": duckdb.connect = real_connect_
a2b, _ = I.settle(db2, dd2, MON)
check("A BUSY DATABASE LOSES NOTHING: settling is refused with the command to run later ('NOT added yet ... run: python scripts/intraday.py settle'), no raw engine text, the settled counter is unchanged - and when the database is free the same 4 calls are added (500 -> 504)",
      lambda: a2 == 0 and "NOT added yet" in m2 and "intraday.py settle" in m2 and "Conflicting" not in m2 and a2b == 4 and used_of(db2) == 504 and I.read_settled(dd2) == 4)
r3_, db3, dd3 = stl("settle_fail", used=700, events=(2, 2))
class Spy:
    def __init__(self, real): self.real, self.sql = real, []
    def execute(self, sql, params=None):
        self.sql.append(sql)
        if sql.startswith("UPDATE"): raise RuntimeError("simulated failure at the update")
        return self.real.execute(sql, params)
    def close(self): self.real.close()
real_conn = I._connect
SPIES = []
I._connect = lambda *a, **k: (SPIES.append(Spy(real_conn(*a, **k))), SPIES[-1])[1]
try:
    a3, m3 = I.settle(db3, dd3, MON)
finally:
    I._connect = real_conn
check("A FAILURE HALF WAY CHANGES NOTHING: the update fails inside the transaction, the tool itself issues the ROLLBACK (and never a COMMIT), the count is still 700, the counter is unchanged and the message says the database was not changed", lambda: a3 == 0 and used_of(db3) == 700 and I.read_settled(dd3) == 0 and "database was not changed" in m3 and "ROLLBACK" in SPIES[0].sql and SPIES[0].sql.index("ROLLBACK") > SPIES[0].sql.index("BEGIN TRANSACTION") and "COMMIT" not in SPIES[0].sql)
check("with no database, or an unknown path, the calls stay pending and the message says there is nothing to add them to; no events at all is 'nothing to add'", lambda: I.settle(None, dd3, MON)[0] == 0 and "no database to add" in I.settle(None, dd3, MON)[1] and I.settle(db3, folder("quiet") / "d", MON)[1].startswith("nothing to add"))
DBX = make_db(folder("db_exp") / "bzw.duckdb")
ex = I.expiries_from_db(DBX, ["NIFTY", "CNXBAN"], MON, 2)
check("EXPIRIES FROM THE STORED CHAIN: the newest end-of-day chain day is used (11 Dec, not 10 Dec's), only 'eod' chains count (the intraday label's 30 Dec is ignored), only the asked codes are returned (not TCS), and the nearest two are picked",
      lambda: ex == {"NIFTY": [D(15), D(22)], "CNXBAN": [D(29), date(2027, 1, 26)]} and I.expiries_from_db(DBX, ["nifty"], MON, 1) == {"NIFTY": [D(15)]})
check("expiries that have already passed are dropped: on Tuesday 15 Dec the expiry of 15 Dec still counts (not passed until the day is over), on 16 Dec it does not; a code with no chain gives an empty list", lambda: I.expiries_from_db(DBX, ["NIFTY"], D(15), 2)["NIFTY"] == [D(15), D(22)] and I.expiries_from_db(DBX, ["NIFTY"], D(16), 2)["NIFTY"] == [D(22)] and I.expiries_from_db(DBX, ["BANKNIFTY"], MON, 2) == {"BANKNIFTY": []})
def raises(fn):
    try:
        fn()
    except I.IntradayError as e:
        return str(e)
    return None
check("EXPIRIES WHEN THE TABLE OR COLUMN IS NOT THERE: an IntradayError that shows how to give them by hand (--expiries); no database gives the same advice", lambda: "--expiries" in (raises(lambda: I.expiries_from_db(make_db(folder("db_noch") / "bzw.duckdb", chains=False), ["NIFTY"], MON, 2)) or "") and "--expiries" in (raises(lambda: I.expiries_from_db(None, ["NIFTY"], MON, 2)) or ""))
pe = I.parse_expiries_arg("NIFTY:2026-12-22,2026-12-15; cnxban : 2026-12-29 ;")
check("--expiries 'NIFTY:2026-12-22,2026-12-15;cnxban:2026-12-29' is read, sorted and upper-cased; empty gives {}", lambda: pe == {"NIFTY": [D(15), D(22)], "CNXBAN": [D(29)]} and I.parse_expiries_arg("") == {})
check("a badly formed --expiries is refused with the form to use: no colon, a date that is not a date, a date in another format (15-12-2026), a code with no dates, a date with text after it (2026-12-15xyz)", lambda: all("--expiries" in (raises(lambda a=a: I.parse_expiries_arg(a)) or "") for a in ("NIFTY", "NIFTY:2026-13-40", "NIFTY:15-12-2026", "NIFTY:", "NIFTY:2026-12-15xyz", "NIFTY:2026-12-15T09:00")))

# ================================================================ 5. the polling loop, over simulated days
from contextlib import contextmanager, nullcontext
@contextmanager
def short_day(close):
    """The session ends earlier (a test shortens it so that a simulated day is cheap); everything else is the real logic."""
    real = I.CLOSE
    I.CLOSE = close
    try:
        yield
    finally:
        I.CLOSE = real
ONE = {"NIFTY": [D(15)]}
TWO = {"NIFTY": [D(15)], "CNXBAN": [D(29)]}
_sim_inner = simulate
def simulate(name, close=None, **kw):
    with (short_day(close) if close else nullcontext()):
        return _sim_inner(name, **kw)
def ctrl_c_at(clock):
    if clock.now() >= T(14, 9, 45): raise KeyboardInterrupt()
SL = lambda every, close=None: [s_.strftime("%Y-%m-%d %H:%M:%S") for s_ in (I.slot_times(MON, every) if close is None else [t for t in I.slot_times(MON, every) if (t.hour, t.minute) <= close])]

S1 = simulate("full_day", start=T(14, 9, 0), cfg_kw={"every": 15})
sm1 = summary_of(S1)
check("A WHOLE SESSION from the open to the close (every 15 minutes, started at 09:00 so the poller waits for the open): 26 polls from 09:15 to 15:30 inclusive, 4 chains each = 104 chains stored, 8 calls a poll = 208 calls, no gap, reason 'complete', the clock ends at 15:30 or later, one small chain file and one small summary file per poll",
      lambda: S1["res"].reason == "complete" and S1["res"].polls == 26 and S1["res"].stored == 104 and S1["res"].calls == 208 and S1["res"].gaps == 0 and S1["res"].failed == 0 and S1["client"].calls == 208 and S1["clock"].now() >= T(14, 15, 30) and len(I.spool_files(S1["ddir"], "chain")) == 26 and len(I.spool_files(S1["ddir"], "summary")) == 26)
check("...every poll is stamped with its own poll time to the second (09:15:00, 09:30:00 ... 15:30:00: the poller sleeps until the slot, it does not drift), 4 summary lines each; the first is the 09:15 open and the last the 15:30 close",
      lambda: sorted(set(sm1["polled_at"])) == SL(15) and len(sm1) == 104 and sm1["polled_at"].min() == "2026-12-14 09:15:00" and sm1["polled_at"].max() == "2026-12-14 15:30:00")
nf = sm1[(sm1["underlying"] == "NIFTY") & (sm1["expiry"] == "2026-12-15")]
check("...the figures are the simulated market's: NIFTY resistance (most call OI) is the top strike 26050 and support (most put OI) the bottom strike 25550 in every poll, 11 strikes, quality 'ok' in every line, and open interest rises through the day",
      lambda: (nf["max_call_oi_strike"] == 26050.0).all() and (nf["max_put_oi_strike"] == 25550.0).all() and (nf["strikes"] == 11).all() and (sm1["quality"] == "ok").all() and nf["call_oi"].iloc[0] < nf["call_oi"].iloc[-1])
ev1 = I.read_events(S1["ddir"])
check("...the event log has one start line, 26 poll lines (each with its slot time), 104 chain lines each saying 2 calls, and a stop line; the day's call total from the log is 208; the printed lines show the time, both underlyings, PCR and the call count against the allowance",
      lambda: [e["kind"] for e in ev1].count("start") == 1 and [e["kind"] for e in ev1].count("poll") == 26 and [e["slot"] for e in ev1 if e["kind"] == "poll"][:3] == ["09:15", "09:30", "09:45"] and sum(1 for e in ev1 if e["kind"] == "chain" and e["status"] == "ok" and e["calls"] == 2) == 104
      and ev1[-1]["kind"] == "stop" and ev1[-1]["reason"] == "complete" and I.calls_in_events(S1["ddir"]) == 208 and S1["lines"][0].lstrip().startswith("09:15") and "NIFTY" in S1["lines"][0] and "CNXBAN" in S1["lines"][0] and "PCR" in S1["lines"][0] and "calls 8/100000" in S1["lines"][0])
chains1 = pd.read_parquet(S1["ddir"] / "chain_091500.parquet")
check("a stored chain file keeps Breeze's own columns as TEXT exactly as the market returned them (strike_price, open_interest, ltp, the 'right' column 'Call' or 'Put', ltp_percent_change) alongside the numeric n_ columns; 4 chains x 11 strikes x 2 sides = 88 rows",
      lambda: len(chains1) == 88 and chains1["right"].isin(["Call", "Put"]).all() and is_text(chains1["open_interest"]) and "ltp_percent_change" in chains1.columns and chains1["n_oi"].dtype.kind == "f" and set(chains1["underlying"]) == {"NIFTY", "CNXBAN"})
S2 = simulate("late_start", close=(10, 0), start=T(14, 9, 30, 30), expiries=ONE)
ev2 = [e for e in I.read_events(S2["ddir"]) if e["kind"] == "gap"]
check("A LATE START (09:30:30): the 5 poll times from 09:15 to 09:27 are recorded as ONE gap (not 5 lines), not filled in and not caught up with a burst of calls; the 09:30 slot (30 seconds ago) is still taken; 11 polls follow (09:30 to 10:00), 2 calls each; a poll is stamped with the time it was really taken (the first, 09:30:30), not the slot it belonged to (09:30)",
      lambda: S2["res"].gaps == 5 and len(ev2) == 1 and ev2[0]["first"] == "09:15" and ev2[0]["last"] == "09:27" and ev2[0]["slots"] == 5 and S2["res"].polls == 11 and S2["res"].calls == 22 and I.read_events(S2["ddir"])[1]["kind"] == "gap" and sorted(set(summary_of(S2)["polled_at"]))[0] == "2026-12-14 09:30:30" and [e for e in I.read_events(S2["ddir"]) if e["kind"] == "poll"][0]["slot"] == "09:30")
state = {"done": False}
def laptop_sleeps(client, code, expiry, right):
    if not state["done"] and client.clock.now() >= T(14, 9, 30):
        state["done"] = True
        client.clock.advance(2400)
    return None
S3 = simulate("laptop_sleeps", close=(10, 30), intercept=laptop_sleeps, expiries=ONE)
g3 = [e for e in I.read_events(S3["ddir"]) if e["kind"] == "gap"]
check("A LAPTOP THAT SLEEPS 40 MINUTES during the 09:30 poll: the poll times it slept through (09:33 to 10:09, 13 of them) become ONE gap, nothing is invented for them, polling carries on at the next slot (10:12) and reaches 10:30; 13 polls in all",
      lambda: S3["res"].reason == "complete" and len(g3) == 1 and g3[0]["first"] == "09:33" and g3[0]["last"] == "10:09" and g3[0]["slots"] == 13 and S3["res"].gaps == 13 and S3["res"].polls == 13 and "2026-12-14 09:33:00" not in set(summary_of(S3)["polled_at"]) and "2026-12-14 10:12:00" in set(summary_of(S3)["polled_at"]))
S4 = simulate("budget", cfg_kw={"allowance": 100})
sm4 = summary_of(S4)
check("THE CALL BUDGET STOPS THE RUN: with 100 calls allowed it takes 12 full polls (96 calls), then 2 of the 4 chains of the 13th (98, 100) and stops BEFORE a call that would pass 100 - exactly 100 calls, reason 'budget', and what was stored is kept",
      lambda: S4["res"].reason == "budget" and S4["res"].calls == 100 and S4["client"].calls == 100 and S4["res"].polls == 13 and len(sm4[sm4["polled_at"] == "2026-12-14 09:51:00"]) == 2 and len(sm4) == 12 * 4 + 2 and I.calls_in_events(S4["ddir"]) == 100)
S5 = simulate("session_expired", intercept=lambda c, code, e, r: (_ for _ in ()).throw(exc(I.SessionExpired)) if c.calls == 52 else None)
f5 = [e for e in I.read_events(S5["ddir"]) if e["kind"] == "chain" and e["status"] == "failed"]
check("YOUR SESSION EXPIRING (call 52, the put side of the second chain of the 7th poll) stops the run cleanly: reason 'session', exactly 52 calls, the failed chain is recorded with the note 'session expired' and its 2 calls, the 6 earlier polls are kept and the 7th keeps the one chain it had (6 x 4 + 1 = 25 summary lines)",
      lambda: S5["res"].reason == "session" and S5["res"].calls == 52 and len(f5) == 1 and f5[0]["note"] == "session expired" and f5[0]["calls"] == 2 and S5["res"].polls == 7 and len(summary_of(S5)) == 25)
S6 = simulate("daily_limit", intercept=lambda c, code, e, r: (_ for _ in ()).throw(exc(I.DailyLimitReached)) if c.calls == 20 else None)
check("BREEZE'S DAILY LIMIT (call 20, the put side of the second chain of the third poll) stops the run: reason 'daily_limit', the failed chain says so with its 2 calls, the one chain that poll had is kept (3 polls, 2 x 4 + 1 = 9 summary lines), 20 calls",
      lambda: S6["res"].reason == "daily_limit" and S6["res"].calls == 20 and S6["res"].polls == 3 and len(summary_of(S6)) == 9 and any(e.get("note") == "daily limit reached" and e["calls"] == 2 for e in I.read_events(S6["ddir"]) if e["kind"] == "chain"))
S7 = simulate("one_chain_fails", close=(10, 0), expiries=TWO, intercept=lambda c, code, e, r: (_ for _ in ()).throw(exc(I.BreezeError, "timeout")) if c.calls == 3 else None)
f7 = [e for e in I.read_events(S7["ddir"]) if e["kind"] == "chain" and e["status"] == "failed"]
check("A TRANSIENT BREEZE ERROR on one chain (call 3, the call side of the second chain) skips only that chain: it is recorded as failed with 1 call and its message, the other chain of that poll is stored, and the run goes on to the end (16 polls, 4 calls each except the one that lost a call: 63)",
      lambda: S7["res"].reason == "complete" and len(f7) == 1 and f7[0]["note"] == "timeout" and f7[0]["calls"] == 1 and len(summary_of(S7)[summary_of(S7)["polled_at"] == "2026-12-14 09:15:00"]) == 1 and S7["res"].failed == 1 and S7["res"].polls == 16 and S7["res"].calls == 63)
S8 = simulate("always_fails", intercept=lambda c, code, e, r: (_ for _ in ()).throw(exc(I.BreezeError, "down")))
check("EVERYTHING FAILING stops the run after 5 polls in a row with nothing stored (reason 'errors'): 5 polls x 4 chains x 1 call = 20 calls spent, not a whole day's", lambda: S8["res"].reason == "errors" and S8["res"].calls == 20 and S8["res"].polls == 0 and not I.spool_files(S8["ddir"], "chain") and sum(1 for e in I.read_events(S8["ddir"]) if e["kind"] == "chain" and e["status"] == "failed") == 20)
def lose_put(client, code, expiry, right):
    return pd.DataFrame(columns=["stock_code"]) if (code == "CNXBAN" and expiry == D(29) and right == "put") else None
S9 = simulate("empty_side", cfg_kw={"every": 60}, intercept=lose_put)
f9 = [e for e in I.read_events(S9["ddir"]) if e["kind"] == "chain" and e["status"] == "failed"]
check("A CHAIN WITH AN EMPTY PUT SIDE is NOT stored (the call side is thrown away with it) while the other three are, every poll (7 polls at 60-minute intervals); both calls were spent and counted (2 each); the reason names the side",
      lambda: S9["res"].reason == "complete" and S9["res"].polls == 7 and len(f9) == 7 and all("no PE rows" in e["note"] and e["calls"] == 2 for e in f9) and len(summary_of(S9)) == 7 * 3 and S9["res"].calls == 7 * 8)
S10 = simulate("wrong_expiry", cfg_kw={"every": 60}, intercept=lambda c, code, e, r: c.m.chain(code, e + timedelta(days=7), r) if (code == "NIFTY" and e == D(15)) else None)
f10 = [e for e in I.read_events(S10["ddir"]) if e["kind"] == "chain" and e["status"] == "failed"]
check("A RESPONSE FOR THE WRONG EXPIRY is not stored, with the asked and the returned dates in the reason, one failed event per poll (7), and the other three chains of every poll are stored", lambda: len(f10) == 7 and all("asked for expiry 2026-12-15" in e["note"] and "2026-12-22" in e["note"] for e in f10) and len(summary_of(S10)) == 7 * 3)
S11 = simulate("frozen", market_kw={"frozen": True})
check("A FROZEN MARKET (an exchange holiday, or Breeze serving old figures): the first poll is stored, then 5 polls identical to their predecessor stop the run - 6 polls, 48 calls, reason 'frozen' - instead of spending a whole day's calls on nothing", lambda: S11["res"].reason == "frozen" and S11["res"].polls == 6 and S11["res"].calls == 48 and I.read_events(S11["ddir"])[-1]["reason"] == "frozen")
S12 = simulate("frozen_one", close=(10, 0), expiries=TWO, market_kw={"frozen": True}, intercept=lambda c, code, e, r: (c.m.chain(code, e, r).assign(open_interest=lambda d: (pd.to_numeric(d["open_interest"]) + c.calls).astype(str))) if code == "NIFTY" else None)
check("ONE UNDERLYING STILL MOVING is enough to keep going: NIFTY's open interest changes every poll, BANKNIFTY's does not - the run is NOT stopped as frozen and reaches the end (16 polls)", lambda: S12["res"].reason == "complete" and S12["res"].polls == 16)
S13a = simulate("frozen_four", close=(10, 0), expiries=ONE, market_kw={"frozen_until": T(14, 9, 30)})
S13b = simulate("frozen_five", close=(10, 0), expiries=ONE, market_kw={"frozen_until": T(14, 9, 33)})
check("BOUNDARY OF THE FROZEN RULE: a market frozen for the first 5 polls (09:15 to 09:27) has only 4 polls identical to their predecessor, so the run is NOT stopped and finishes the session; frozen one poll longer (to 09:30) makes 5 in a row and stops it at 09:30 after 6 polls",
      lambda: S13a["res"].reason == "complete" and S13a["res"].polls == 16 and S13b["res"].reason == "frozen" and S13b["res"].polls == 6 and S13b["res"].calls == 12)
S14 = simulate("frozen_resets", close=(10, 0), expiries=ONE, market_kw={"frozen_until": T(14, 9, 25)})
S14b = simulate("frozen_two", close=(10, 0), expiries=ONE, market_kw={"frozen": True}, cfg_kw={"frozen_stop": 2})
check("--frozen-polls changes the threshold: with 2, a market frozen from the start stops after 3 polls (6 calls); and the count RESETS when the figures move (frozen at 09:15 to 09:24, moving from 09:27: not stopped, finishes the session)", lambda: S14["res"].reason == "complete" and S14["res"].polls == 16 and S14b["res"].reason == "frozen" and S14b["res"].polls == 3 and S14b["res"].calls == 6)
S14c = simulate("frozen_twice", close=(10, 0), expiries=ONE, cfg_kw={"frozen_stop": 3}, market_kw={"frozen_windows": [(T(14, 9, 15), T(14, 9, 24)), (T(14, 9, 30), T(14, 9, 37))]})
S14d = simulate("frozen_thrice", close=(10, 0), expiries=ONE, cfg_kw={"frozen_stop": 3}, market_kw={"frozen_windows": [(T(14, 9, 30), T(14, 9, 40))]})
check("THE FROZEN COUNT STARTS AGAIN AFTER MOVEMENT: two separate stretches of 2 identical polls (09:18, 09:21 and 09:33, 09:36) with movement in between never reach a threshold of 3 in a row, so the run finishes; one unbroken stretch of 3 (09:33, 09:36, 09:39) does stop it",
      lambda: S14c["res"].reason == "complete" and S14c["res"].polls == 16 and S14d["res"].reason == "frozen" and S14d["res"].polls == 9)
S15 = simulate("ctrl_c", close=(10, 30), expiries=ONE, hook=ctrl_c_at)
check("CTRL+C while waiting (after the 09:45 poll): the run stops at once with reason 'interrupted', the 11 polls stored so far are kept as small files (nothing is merged or deleted on an interrupt), the stop line is written", lambda: S15["res"].reason == "interrupted" and S15["res"].polls == 11 and len(I.spool_files(S15["ddir"], "chain")) == 11 and I.read_events(S15["ddir"])[-1]["reason"] == "interrupted")
run_a = simulate("restart", close=(10, 30), expiries=ONE, hook=ctrl_c_at)
clock_b = FakeClock(T(14, 10, 0)); market_b = Market(clock_b); client_b = FakeClient(market_b, clock_b); lines_b = []
with short_day((10, 30)):
    res_b = I.Poller(client_b, make_cfg(run_a["data"], expiries=ONE), clock_b, lines_b.append).run()
I.consolidate(run_a["ddir"])
sm_b = summary_of({"data": run_a["data"], "cfg": run_a["cfg"]})
gap_b = [e for e in I.read_events(run_a["ddir"]) if e["kind"] == "gap"]
check("A RESTART THE SAME DAY (first run interrupted after 09:45, second started at 10:00): the second run does NOT repeat the 11 slots the first one collected and does NOT call them gaps - only 09:48 to 09:57 (4 slots) are the gap - then collects 10:00 to 10:30; the merged day has 22 polls, each once, and the log shows both runs",
      lambda: res_b.gaps == 4 and len(gap_b) == 1 and gap_b[0]["first"] == "09:48" and gap_b[0]["last"] == "09:57" and res_b.polls == 11 and sm_b["polled_at"].nunique() == 22 and sm_b.groupby(["polled_at", "underlying", "expiry"]).size().max() == 1
      and [e["kind"] for e in I.read_events(run_a["ddir"])].count("start") == 2 and (run_a["ddir"] / "chains.parquet").exists())
rest_c = FakeClock(T(14, 9, 46)); rest_cl = FakeClient(Market(rest_c), rest_c)
with short_day((10, 0)):
    res_c = I.Poller(rest_cl, make_cfg(run_a["data"], expiries=ONE), rest_c, lambda s_: None).run()
check("a restart at 09:46 does not repeat the 09:45 slot (already collected) and starts with 09:48: its first poll is 09:48, and nothing is recorded as a gap", lambda: res_c.gaps == 0 and "2026-12-14 09:48:00" in set(summary_of({"data": run_a["data"], "cfg": run_a["cfg"]})["polled_at"]) and rest_cl.calls > 0)
S16 = simulate("jump", cfg_kw={"every": 30}, expiries=TWO, market_kw={"jump_at": T(14, 12, 0)})
q16 = summary_of(S16)
check("A SPOT JUMP between two polls (about 5% in 30 minutes) is stored, with a note in the quality column ('spot moved 5.x% since the last poll'); the polls before it say 'ok'", lambda: q16[q16["quality"].str.contains(r"spot moved [45]\.\d% since the last poll", regex=True)].shape[0] > 0 and (q16[q16["polled_at"] < "2026-12-14 12:00:00"]["quality"] == "ok").all())
S17 = simulate("alt_cols", cfg_kw={"every": 60}, market_kw={"alt_names": True})
check("A MARKET THAT USES OTHER COLUMN NAMES (strike, oi, last_traded_price, underlying_price, with thousands commas) is stored and summarised correctly: resistance 26050, support 25550, quality 'ok'", lambda: S17["res"].reason == "complete" and (summary_of(S17).query("underlying == 'NIFTY'")["max_call_oi_strike"] == 26050.0).all() and (summary_of(S17)["quality"] == "ok").all())
S18 = simulate("no_spot", cfg_kw={"every": 60}, market_kw={"no_spot": True})
check("A MARKET WITH NO SPOT PRICE is stored, spot and straddle are empty, every line says 'no spot price', and no number is invented", lambda: summary_of(S18)["spot"].isna().all() and summary_of(S18)["straddle"].isna().all() and summary_of(S18)["quality"].str.contains("no spot price").all() and S18["res"].polls > 0)
S19 = simulate("one_underlying", cfg_kw={"every": 60}, expiries=ONE)
check("one underlying, one expiry: 1 chain a poll = 2 calls, 7 polls at 60-minute intervals = 14 calls", lambda: S19["res"].polls == 7 and S19["res"].calls == 14 and set(summary_of(S19)["underlying"]) == {"NIFTY"})
S20 = simulate("slow_calls", close=(11, 0), cfg_kw={"every": 15}, latency=150, expiries=ONE)
check("slow calls (150 seconds each, so a poll takes 5 minutes against a 15-minute interval) still land on their slots and never overlap: 8 polls from 09:15 to 11:00, polled_at on the slot, no gap", lambda: S20["res"].polls == 8 and S20["res"].gaps == 0 and sorted(set(summary_of(S20)["polled_at"])) == SL(15, (11, 0)))
S21 = simulate("too_slow", close=(10, 0), latency=100, expiries=ONE)
check("calls so slow that a poll (2 x 100 s = 200 s) is longer than the interval (180 s): the poll times it overran are recorded as gaps, not run back to back as a burst", lambda: S21["res"].gaps > 0 and any(e["kind"] == "gap" for e in I.read_events(S21["ddir"])) and S21["res"].polls < 16)
S22 = simulate("before_open", close=(9, 30), start=T(14, 8, 50), expiries=ONE)
check("started before the open (08:50): the first call is made at 09:15:00 exactly, after one wait of 25 minutes, with a first poll stamped 09:15:00; nothing is called before then", lambda: S22["clock"].sleeps[0] == 25 * 60 and sorted(set(summary_of(S22)["polled_at"]))[0] == "2026-12-14 09:15:00" and S22["res"].polls == 6)

# ================================================================ 6. the commands
def run_cmd(args, now=T(14, 8, 55), client=None, db=None, data=None, clock=None, close=None, market_kw=None, intercept=None, hook=None):
    data = data or folder("cmd_" + str(abs(hash(tuple(args) + (str(now), str(client), str(market_kw), str(bool(intercept)), str(bool(hook)), str(close))))))
    clock = clock or FakeClock(now)
    clock.hook = hook
    out = []
    state_ = {"made": 0}
    def factory():
        state_["made"] += 1
        if client == "fail_client": raise I.ClientError("simulated: no login found")
        if client == "fail_login": raise RuntimeError("invalid session key")
        return FakeClient(Market(clock, **(market_kw or {})), clock, 1, intercept)
    argv = list(args) + ["--data", str(data)] + (["--db", str(db)] if db else [])
    try:
        with (short_day(close) if close else nullcontext()):
            code = I.main(argv, out=out.append, clock=clock, client_factory=factory)
    except SystemExit as e:
        code = e.code
    except BaseException as e:                                       # noqa: BLE001
        code = -99
        out.append(f"(the tool crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, "".join(out), data, state_["made"], clock
DB_OK = make_db(folder("cmd_db") / "bzw.duckdb", used=0)
c1, t1, d1, made1, _ = run_cmd(["plan"], db=DB_OK)
check("PLAN: prints the expiries it will use (NIFTY 15 and 22 Dec, CNXBAN 29 Dec and 26 Jan), the budget (nothing used; 1,700 kept for the routines; 3,300 allowed), the cost (4 chains x 2 = 8 calls a poll, 1,008 a session) and that it covers all 126 polls - makes NO login, writes NO files, exit 0",
      lambda: c1 == 0 and made1 == 0 and "NIFTY expiries 2026-12-15, 2026-12-22" in t1 and "CNXBAN expiries 2026-12-29, 2027-01-26" in t1 and "calls used today so far 0" in t1 and "1,700 are kept for the evening and morning routines" in t1 and "may use 3,300" in t1
      and "4 chain(s) x 2 calls = 8 calls a poll, every 3 minutes" in t1 and "1,008 calls" in t1 and "covers the 126 poll(s) left today" in t1 and "Nothing was run (plan only)" in t1 and not (d1 / "intraday").exists())
DB_US = make_db(folder("cmd_db_used") / "bzw.duckdb", used=3000)
c2, t2, *_ = run_cmd(["plan"], db=DB_US)
check("PLAN with 3,000 calls already used warns that only 37 of 126 polls are covered and when it will run out (about 11:03), and suggests a longer interval, fewer expiries or fewer underlyings", lambda: c2 == 0 and "WARNING: that covers only 37 of the 126 poll(s) left today and run out at about 11:03" in t2 and "longer --every" in t2)
c2b, t2b, *_ = run_cmd(["plan", "--underlyings", "nifty, cnxban"], db=DB_OK)
check("--underlyings is case-insensitive: 'nifty, cnxban' (with a space) is read as NIFTY and CNXBAN and their expiries are found", lambda: c2b == 0 and "NIFTY expiries 2026-12-15, 2026-12-22; CNXBAN expiries 2026-12-29, 2027-01-26" in t2b)
c3, t3, d3, made3, _ = run_cmd(["run"], now=T(12, 10, 0), db=DB_OK)
check("RUN ON A SATURDAY: nothing is run (exit 0), it says so and how to force it, no login was made; --force goes ahead", lambda: c3 == 0 and made3 == 0 and "Today is Saturday" in t3 and "--force" in t3 and "Logged in" in run_cmd(["run", "--force", "--every", "60", "--n-expiries", "1"], now=T(12, 9, 0), db=DB_OK)[1])
c4, t4, d4, made4, _ = run_cmd(["run"], now=T(14, 15, 45), db=DB_OK)
check("RUN AFTER THE CLOSE (15:45): 'the session ended at 15:30. Nothing was run.', exit 0, no login", lambda: c4 == 0 and made4 == 0 and "session ended at 15:30" in t4)
DB_NOCH = make_db(folder("cmd_db_noch") / "bzw.duckdb", used=0, chains=False)
c5, t5, d5, made5, _ = run_cmd(["run"], db=DB_NOCH)
check("RUN WHEN THE EXPIRIES CAN NOT BE FOUND: STOP with the way out (--expiries), exit 1, no login made, nothing written", lambda: c5 == 1 and made5 == 0 and "STOP:" in t5 and "--expiries" in t5 and not (d5 / "intraday").exists())
c6, t6, d6, made6, _ = run_cmd(["run", "--every", "60", "--expiries", "NIFTY:2026-12-15;CNXBAN:2026-12-29"], db=folder("nodb") / "none.duckdb")
check("EXPIRIES GIVEN BY HAND work without any database: it runs, and with the database missing the call total is unknown - the plan says '0 is assumed; the reserve still protects your routines' - but the reserve and the call limit are still applied (allowance 3,300)", lambda: c6 == 0 and "could not be read (0 is assumed; the reserve still protects your routines)" in t6 and "may use 3,300" in t6)
c7, t7, d7, made7, _ = run_cmd(["run"], db=DB_OK, client="fail_client")
c8, t8, d8, made8, _ = run_cmd(["run"], db=DB_OK, client="fail_login")
check("A LOGIN THAT CAN NOT BE FOUND or that FAILS (wrong or expired key) is a plain STOP with exit 1, nothing collected and nothing written: the first says what is missing, the second names the error", lambda: c7 == 1 and "STOP: simulated: no login found" in t7 and not (d7 / "intraday").exists() and c8 == 1 and "the login failed (RuntimeError: invalid session key)" in t8 and "Nothing was collected" in t8 and not (d8 / "intraday").exists())
DB_RUN = make_db(folder("cmd_db_run") / "bzw.duckdb", used=0)
c9, t9, d9, made9, ck9 = run_cmd(["run", "--n-expiries", "1"], db=DB_RUN, close=(10, 0))
cd9 = I.day_dir(d9, MON)
check("A WHOLE RUN THROUGH THE COMMAND (a short session, 09:15 to 10:00, 2 chains a poll): exit 0; it logs in once, says it is waiting for the open, prints a line per poll, merges the day's files (chains.parquet, summary.parquet, no small files left), adds the 64 calls to the database's daily total (0 -> 64) and ends with the totals",
      lambda: c9 == 0 and made9 == 1 and "Logged in. Waiting for the open at 09:15" in t9 and t9.count("PCR") >= 16 and "Merging the day's files" in t9 and (cd9 / "chains.parquet").exists() and (cd9 / "summary.parquet").exists() and not I.spool_files(cd9, "chain") and I.read_used(DB_RUN, MON) == 64
      and "64 call(s) added to today's total" in t9 and "Stopped: the session is over (15:30). Polls stored: 16; chains stored 32, failed 0; calls this run 64; gaps 0." in t9)
check("...and a SECOND run the same day counts the first run's calls: the plan says 64 already used and that the allowance is 5,000 - 1,700 - 64 = 3,236", lambda: "calls used today so far 64" in run_cmd(["plan", "--n-expiries", "1"], db=DB_RUN, data=d9, now=T(14, 8, 55))[1] and "may use 3,236" in run_cmd(["plan", "--n-expiries", "1"], db=DB_RUN, data=d9, now=T(14, 8, 55))[1])
DB_U2 = make_db(folder("cmd_db_unsettled") / "bzw.duckdb", used=100)
d_us = folder("cmd_unsettled"); I.log_event(I.day_dir(d_us, MON), kind="chain", status="ok", calls=400)
check("CALLS NOT YET ADDED TO THE DATABASE STILL COUNT: 100 in the database plus 400 recorded in today's log and not yet settled = 500 used, so the allowance is 5,000 - 1,700 - 500 = 2,800", lambda: "calls used today so far 500" in run_cmd(["plan"], db=DB_U2, data=d_us)[1] and "may use 2,800" in run_cmd(["plan"], db=DB_U2, data=d_us)[1])
DB_B = make_db(folder("cmd_db_budget") / "bzw.duckdb", used=3250)
c10, t10, d10, *_ = run_cmd(["run", "--n-expiries", "1"], db=DB_B)
check("A BUDGET THAT RUNS OUT EXITS 2 and says why: 3,250 used leaves 50 (2 chains = 4 calls a poll): 12 full polls (48 calls) and the first chain of the 13th (the 50th call); the plan warns before it starts, the run stops with 'the call budget for this run is used up', the day is still merged and the 50 calls settled (3,250 -> 3,300)",
      lambda: c10 == 2 and "WARNING: that covers only 12 of the 126" in t10 and "run out at about 09:48" in t10 and "the call budget for this run is used up" in t10 and (I.day_dir(d10, MON) / "chains.parquet").exists() and I.read_used(DB_B, MON) == 3300)
DB_Z = make_db(folder("cmd_db_zero") / "bzw.duckdb", used=3300)
c11, t11, d11, made11, _ = run_cmd(["run"], db=DB_Z)
check("NO BUDGET AT ALL (3,300 used leaves nothing after the reserve): STOP 'the budget does not allow even one poll today', exit 1, no login, nothing written", lambda: c11 == 1 and made11 == 0 and "the budget does not allow even one poll today" in t11 and not (d11 / "intraday").exists())
db_m1 = make_db(folder("cmdm_db1") / "bzw.duckdb", used=0)
cf, tf, df_, *_ = run_cmd(["run", "--n-expiries", "1"], db=db_m1, market_kw={"frozen": True})
check("A FROZEN DAY THROUGH THE COMMAND: exit 2, the text explains 'an exchange holiday, or Breeze is serving old figures', the data stored so far is merged, the 24 calls (6 polls x 4) are settled into the database", lambda: cf == 2 and "every chain was identical for several polls in a row: an exchange holiday" in tf and (I.day_dir(df_, MON) / "chains.parquet").exists() and I.read_used(db_m1, MON) == 24)
db_m2 = make_db(folder("cmdm_db2") / "bzw.duckdb", used=0)
cs, ts_, ds_, *_ = run_cmd(["run", "--n-expiries", "1"], db=db_m2, intercept=lambda c, code, e, r: (_ for _ in ()).throw(exc(I.SessionExpired)) if c.calls == 30 else None)
check("A SESSION EXPIRY THROUGH THE COMMAND: exit 1, the text says the key is no longer valid and to log in and start again, what was collected is kept and merged, and the 30 calls are settled", lambda: cs == 1 and "your Breeze session key is no longer valid: log in again and start this again" in ts_ and (I.day_dir(ds_, MON) / "chains.parquet").exists() and I.read_used(db_m2, MON) == 30)
db_m3 = make_db(folder("cmdm_db3") / "bzw.duckdb", used=0)
cc, tc, dc_, *_ = run_cmd(["run", "--n-expiries", "1"], db=db_m3, hook=ctrl_c_at, close=(10, 30))
check("CTRL+C THROUGH THE COMMAND: exit 130, no merging (the small files are left), but the calls made are STILL added to the database's total, and the text says it stopped with Ctrl+C", lambda: cc == 130 and "Merging the day's files" not in tc and "Stopped: Ctrl+C" in tc and not (I.day_dir(dc_, MON) / "chains.parquet").exists() and len(I.spool_files(I.day_dir(dc_, MON), "chain")) > 0 and I.read_used(db_m3, MON) == I.calls_in_events(I.day_dir(dc_, MON)) > 0)
cst, tst, dst, *_ = run_cmd(["status"], data=d9, now=T(14, 16, 0))
check("STATUS after the short session: 16 polls from 09:15 to 10:00, no gap, 32 chains stored and 0 failed, 64 calls used with 0 not yet added to the database, the merged file present, and the latest figures per underlying and expiry with spot, PCR, resistance, support and straddle",
      lambda: cst == 0 and "polls stored: 16, first 09:15, last 10:00" in tst and "gap:" not in tst and "chains stored 32, failed 0; calls used 64 (0 not yet added to the database's daily count)" in tst and "merged file present" in tst and "NIFTY exp 2026-12-15: spot" in tst and "resistance (most call OI) 26,050" in tst
      and "support (most put OI) 25,550" in tst and "ATM straddle" in tst and "quality: ok" in tst and "last run stopped: the session is over (15:30)" in tst)
cst2, tst2, *_ = run_cmd(["status"], data=folder("cmd_status_empty"), now=T(14, 16, 0))
S_late = simulate("status_gap", start=T(14, 10, 0, 30), cfg_kw={"every": 30}, expiries=ONE)
cst3, tst3, *_ = run_cmd(["status"], data=S_late["data"], now=T(14, 16, 0))
check("STATUS of a day with nothing recorded says so (exit 0); of a day that started late it lists the gap ('gap: 2 poll time(s) 09:15 to 09:45 were missed')", lambda: cst2 == 0 and "Nothing is recorded for Mon 14 Dec 2026" in tst2 and cst3 == 0 and "gap: 2 poll time(s) 09:15 to 09:45 were missed" in tst3)
cst4, tst4, *_ = run_cmd(["status", "--day", "2026-12-15"], data=d9)
cst5, tst5, *_ = run_cmd(["status", "--day", "tomorrow"], data=d9)
check("STATUS --day picks another day (nothing recorded for 15 Dec); a bad --day is a plain STOP (exit 1)", lambda: cst4 == 0 and "Nothing is recorded for Tue 15 Dec 2026" in tst4 and cst5 == 1 and "STOP: --day must look like" in tst5)
DB_P = make_db(folder("cmd_db_probe") / "bzw.duckdb", used=0)
cp, tp, dp, madep, _ = run_cmd(["probe"], db=DB_P)
probe_files = sorted((dp / "intraday" / "probe").glob("*.parquet"))
check("PROBE: one chain (NIFTY, nearest expiry, 2 calls): prints each side's columns with their types, which of Breeze's columns were recognised as strike, oi, ltp, volume and spot, the first row, the summary line it would store, and where the raw copies went - saves 2 raw files (CE and PE), logs 2 calls into today's log, exit 0",
      lambda: cp == 0 and madep == 1 and "Probe: NIFTY expiry 2026-12-15 (2 calls)" in tp and "CE side: 11 rows, 9 columns" in tp and "open_interest (" in tp and "recognised as: strike = strike_price, oi = open_interest, ltp = ltp, volume = volume, spot = spot_price" in tp and "first row:" in tp and "This chain would be stored. Its summary line:" in tp
      and "send me the 'columns', 'recognised as' and 'first row' lines" in tp and len(probe_files) == 2 and I.calls_in_events(I.day_dir(dp, MON)) == 2)
class OddClient:
    def option_chain(self, stock_code, expiry_date, right): return pd.DataFrame([{"stock_code": "NIFTY", "expiry_date": "15-Dec-2026", "weird": "1"}])
o_odd = []
I.main(["probe", "--data", str(folder("probe_odd")), "--db", str(DB_P)], out=o_odd.append, clock=FakeClock(T(14, 10, 0)), client_factory=lambda: OddClient())
check("the probe's raw files hold Breeze's columns exactly as text (what the next step needs: 11 rows, 9 columns, open interest as text), and with other column names the probe shows 'NOT FOUND' for the facts it could not recognise",
      lambda: pd.read_parquet(probe_files[0]).shape == (11, 9) and is_text(pd.read_parquet(probe_files[0])["open_interest"]) and "strike = NOT FOUND" in "".join(o_odd) and "oi = NOT FOUND" in "".join(o_odd) and "This chain would be stored" in "".join(o_odd))
cpf, tpf, *_ = run_cmd(["probe"], db=DB_P, client="fail_login")
cpe, tpe, *_ = run_cmd(["probe"], db=DB_NOCH)
check("a probe whose login fails, or whose expiries can not be found, is a plain STOP (exit 1)", lambda: cpf == 1 and "the login failed" in tpf and cpe == 1 and "STOP:" in tpe and "--expiries" in tpe)
d_con = folder("cmd_consol"); make_spool(I.day_dir(d_con, MON), ["09:15:00", "09:18:00"])
ccn, tcn, *_ = run_cmd(["consolidate"], data=d_con)
ccn2, tcn2, *_ = run_cmd(["consolidate"], data=d_con)
check("CONSOLIDATE as a command merges and says how many small files it merged and deleted; the second time it says there is nothing to merge", lambda: ccn == 0 and "Merged 4 small file(s); deleted 4 after checking the merged files." in tcn and ccn2 == 0 and "Nothing to merge." in tcn2)
d_set = folder("cmd_settle"); db_set = make_db(d_set / "bzw.duckdb", used=10); I.log_event(I.day_dir(d_set, MON), kind="chain", status="ok", calls=6)
cse, tse, *_ = run_cmd(["settle"], data=d_set, db=db_set)
cse2, tse2, *_ = run_cmd(["settle"], data=d_set, db=db_set)
os.environ["SHIM_LOCKED"] = "1" if ENGINE != "duckdb" else ""
if ENGINE == "duckdb":
    duckdb.connect = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("IO Error: Could not set lock on file X: Conflicting lock is held"))
try:
    I.log_event(I.day_dir(d_set, MON), kind="chain", status="ok", calls=2)
    csl, tsl, *_ = run_cmd(["settle"], data=d_set, db=db_set)
finally:
    os.environ.pop("SHIM_LOCKED", None)
    if ENGINE == "duckdb": duckdb.connect = real_connect_
check("SETTLE as a command: adds 6 calls (10 -> 16), says nothing is left to add the second time, and when the database is busy it exits 1 saying the calls were NOT added and how to run it again", lambda: cse == 0 and "6 call(s) added" in tse and I.read_used(db_set, MON) == 16 and cse2 == 0 and "nothing to add" in tse2 and csl == 1 and "NOT added" in tsl)
_real_stderr = sys.stderr
sys.stderr = open(os.devnull, "w")                                   # the argument parser prints its usage text to stderr: keep the test's output clean
try:
    bogus_result = run_cmd(["bogus"])
finally:
    sys.stderr.close()
    sys.stderr = _real_stderr
bad = {"every0": run_cmd(["plan", "--every", "0"]), "calls0": run_cmd(["plan", "--max-calls", "0"]), "nexp0": run_cmd(["plan", "--n-expiries", "0"]), "frozen0": run_cmd(["plan", "--frozen-polls", "0"]), "empty": run_cmd(["plan", "--underlyings", " , "], db=DB_OK), "cmd": bogus_result}
check("BAD OPTIONS are refused with a plain STOP and exit 1 (--every 0, --max-calls 0, --n-expiries 0, --frozen-polls 0, an empty --underlyings); an unknown command is refused by the argument parser (exit 2)", lambda: all(bad[k][0] == 1 and "STOP:" in bad[k][1] for k in ("every0", "calls0", "nexp0", "frozen0", "empty")) and bad["cmd"][0] == 2)

# ================================================================ 7. finding the login
class _Mod(types.ModuleType): pass
def with_module(name, attrs, fn):
    real = sys.modules.get(name)
    m = _Mod(name)
    for k, v in attrs.items(): setattr(m, k, v)
    sys.modules[name] = m
    try:
        return fn()
    finally:
        if real is None: sys.modules.pop(name, None)
        else: sys.modules[name] = real
class Good:
    def option_chain(self, **k): return None
def err_of(fn):
    try:
        fn(); return None
    except I.ClientError as e:
        return str(e)
fake_pkg = types.ModuleType("fakeclientmod"); fake_pkg.make = lambda: Good(); fake_pkg.bad = lambda: object(); fake_pkg.needs_args = lambda key, secret: Good()
sys.modules["fakeclientmod"] = fake_pkg
check("--client-factory module:function: the function is called with no arguments and its client returned; a missing module, a missing function and a spec without a colon each give a plain ClientError", lambda: isinstance(I.make_client("fakeclientmod:make"), Good) and "could not be loaded" in err_of(lambda: I.make_client("nosuchmodule_zz:f")) and "could not be loaded" in err_of(lambda: I.make_client("fakeclientmod:nosuchfn")) and "module:function" in err_of(lambda: I.make_client("fakeclientmod")))
check("what the login returns must be a Breeze client: an object without option_chain is refused and named; a login function that needs arguments is refused with its signature and the way out", lambda: "has no option_chain method" in err_of(lambda: I.make_client("fakeclientmod:bad")) and "(key, secret)" in err_of(lambda: I.make_client("fakeclientmod:needs_args")) and "takes none" in err_of(lambda: I.make_client("fakeclientmod:needs_args")))
check("WITHOUT --client-factory the usual entry points of core.breeze_client are tried in order (connect, login, get_client, create_client, make_client, new_client): 'login' is found and used; with none, the error lists what the module offers and says to use --client-factory",
      lambda: isinstance(with_module("core.breeze_client", {"login": lambda: Good()}, lambda: I.make_client(None)), Good) and isinstance(with_module("core.breeze_client", {"connect": lambda: Good(), "login": lambda: object()}, lambda: I.make_client(None)), Good)
      and (lambda m: "It offers: helper_one, other_thing" in m and "--client-factory" in m)(with_module("core.breeze_client", {"helper_one": 1, "other_thing": 2}, lambda: err_of(lambda: I.make_client(None)))))

# ================================================================ 8. safety and the shape of the tool
src = (HERE / "intraday.py").read_text(encoding="utf-8")
check("THE TOOL ONLY READS MARKET DATA AND WRITES FILES: no order-placing call anywhere, no Breeze library, no secrets file, no network library; the only statements that change the database are the one UPDATE and the one INSERT into api_calls_daily inside settle, and the database is opened read-only everywhere else",
      lambda: all(w not in src for w in ("place_order", "square_off", "cancel_order", "modify_order", "breeze_connect", "BreezeConnect", "secrets.toml", "requests", "urllib", "http://", "https://", "DELETE ", "DROP ", "CREATE ", "ALTER ")) and src.count("UPDATE api_calls_daily") == 1 and src.count("INSERT INTO api_calls_daily") == 1
      and src.count("_connect(db, False") == 1 and src.count("_connect(db, True") == 2 and src.count("INSERT ") == 1)
check("NO DATABASE IS HELD OPEN BY THE POLLING LOOP: the loop and the poller never touch the database (they only write files); the database is opened for a moment only to read the call total at the start, to read the expiries, and to settle at the end",
      lambda: "_connect(" not in src[src.index("class Poller"):src.index("# ================================================================ the client")] and "duckdb" not in src[src.index("class Poller"):src.index("# ================================================================ the client")])
print(f"\nAll {passed} checks passed.")
