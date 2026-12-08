"""Offline test of core/history.py with a FAKE Breeze. No network, no secrets,
and an in-memory database, so your real data is never touched."""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
import pandas as pd
from core import db, history
from core.breeze_client import BreezeClient

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1


class FakeApi:
    """Returns one candle per weekday (except holidays) for each requested range."""
    def __init__(self, specs, last_day, holidays=(), fail_at=None, boom=()):
        self.specs, self.last_day, self.holidays = specs, last_day, set(holidays)
        self.fail_at, self.boom, self.n, self.log = fail_at, set(boom), 0, []

    def get_historical_data_v2(self, **kw):
        self.n += 1
        code = kw["stock_code"]
        self.log.append(code)
        if self.fail_at and self.n == self.fail_at:
            raise Exception("Unexpected error: Session key is expired.")
        if code in self.boom:
            raise ConnectionError("net down")
        spec = self.specs.get(code)
        if spec is None:
            return {"Success": [], "Status": 200, "Error": None}
        d0 = datetime.strptime(kw["from_date"][:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(kw["to_date"][:10], "%Y-%m-%d").date()
        d, end, rows = max(d0, spec.get("listing", date(2000, 1, 1))), min(d1, self.last_day), []
        while d <= end:
            if d.weekday() < 5 and d not in self.holidays:
                px = 100 + (d - date(2020, 1, 1)).days * 0.01
                close = 0.0 if d in spec.get("bad", ()) else px
                rows.append({"close": str(close), "datetime": f"{d} 00:00:00", "exchange_code": "NSE",
                             "high": str(px + 1), "low": str(px - 1), "open": str(px),
                             "stock_code": code, "volume": "0" if code == "NIFTY" else "1000"})
            d += timedelta(days=1)
        return {"Success": rows, "Status": 200, "Error": None}


def client(fake, **kw):
    return BreezeClient("KEY123abc", "SECRETxyz789", "SESSION55555", api=fake, min_gap=0,
                        per_minute=10 ** 6, sleep=lambda s: None, **kw)

def new_db():
    con = duckdb.connect(":memory:")
    db.init_schema(con)
    history.ensure_tables(con)
    return con

def state(con):
    return con.execute('SELECT stock_code, count(*), min(ts), max(ts) FROM candles_cash '
                       'GROUP BY 1 ORDER BY 1').fetchall()

def weekdays(a, b, holidays):
    n, d = 0, a
    while d <= b:
        n += d.weekday() < 5 and d not in holidays
        d += timedelta(days=1)
    return n


NOW = datetime(2026, 12, 8, 17, 0)            # Tuesday, after the close
EXP = date(2026, 12, 8)
HOL = {date(2026, 11, 9), date(2026, 3, 2)}
YEARS, CHUNK = 2, 300
TARGET = history.target_start(NOW.date(), YEARS)
LISTING = EXP - timedelta(days=200)
SPECS = {"NIFTY": {}, "AAA": {}, "NEWCO": {"listing": LISTING},
         "BADROW": {"bad": {date(2026, 6, 1)}}}            # EMPTY has no spec = no data
INST = [{"symbol": s, "code": s} for s in ("NIFTY", "AAA", "NEWCO", "EMPTY", "BADROW")]

# ---- dates ----
check("after close on a weekday -> today", history.expected_complete(datetime(2026, 12, 8, 17, 0)) == date(2026, 12, 8))
check("before close -> previous weekday", history.expected_complete(datetime(2026, 12, 8, 11, 0)) == date(2026, 12, 7))
check("Monday before close -> Friday", history.expected_complete(datetime(2026, 12, 7, 11, 0)) == date(2026, 12, 4))
check("Saturday -> Friday", history.expected_complete(datetime(2026, 12, 5, 12, 0)) == date(2026, 12, 4))
check("Sunday -> Friday", history.expected_complete(datetime(2026, 12, 6, 20, 0)) == date(2026, 12, 4))

# ---- cleaning ----
df = pd.DataFrame({"ts": pd.to_datetime(["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-06"]),
                   "open": [1, 1, 1, None], "high": [2, 2, 0.5, 2], "low": [1, 1, 1, 1], "close": [1, 0, 1, 1]})
clean, nbad = history.clean_candles(df)
check("bad rows dropped (zero close, high<low, missing price)", nbad == 3 and len(clean) == 1)

# ---- fresh run ----
con = new_db()
fake = FakeApi(SPECS, EXP, HOL)
plans = {i["code"]: history.plan_calls(con, i["code"], EXP, TARGET, CHUNK) for i in INST}
check("plan for a full instrument is 3 calls", plans["AAA"] == 3)
run = history.run_sync(client(fake), con, INST, NOW, YEARS, CHUNK)
res = {r["code"]: r for r in run["results"]}
check("run finished without stopping", run["stopped"] is None)
check("full instrument used exactly the planned 3 calls", fake.log.count("AAA") == 3 == res["AAA"]["calls"])
for code in ("NIFTY", "AAA", "BADROW"):
    mn, mx, n = history.get_range(con, code)
    check(f"{code} covers the full period", TARGET <= mn <= TARGET + timedelta(days=10) and mx == EXP)
check("no gaps or duplicates across chunk boundaries",
      history.get_range(con, "AAA")[2] == weekdays(*history.get_range(con, "AAA")[:2], HOL))
check("bad candle dropped and counted", res["BADROW"]["bad"] == 1
      and history.get_range(con, "BADROW")[2] == history.get_range(con, "AAA")[2] - 1)
mn, mx, n = history.get_range(con, "NEWCO")
check("newly listed stock starts at its listing date", LISTING <= mn <= LISTING + timedelta(days=3))
check("newly listed stock stops after 1 call and is marked done",
      fake.log.count("NEWCO") == 1 and history.get_status(con, "NEWCO")[0] is True)
check("note says listed later", "listed later than the requested start" in res["NEWCO"]["notes"])
check("stock with no data is reported failed after 1 call",
      res["EMPTY"]["status"] == "failed" and fake.log.count("EMPTY") == 1
      and history.get_range(con, "EMPTY")[2] == 0)
check("actual calls never exceed the plan", all(res[c]["calls"] <= plans[c] for c in res))
check("checked-through date saved", history.get_status(con, "AAA")[1] == EXP)
fresh_state = state(con)
check("plan after the run is zero for finished instruments",
      all(history.plan_calls(con, c, EXP, TARGET, CHUNK) == 0 for c in ("NIFTY", "AAA", "NEWCO", "BADROW")))

# ---- same day again: nothing to do ----
fake2 = FakeApi(SPECS, EXP, HOL)
run2 = history.run_sync(client(fake2), con, INST, NOW, YEARS, CHUNK)
check("second run makes no calls for finished instruments",
      all(c == "EMPTY" for c in fake2.log) and state(con) == fresh_state)

# ---- next day: one new candle each ----
NOW2 = datetime(2026, 12, 9, 17, 0)
fake3 = FakeApi(SPECS, date(2026, 12, 9), HOL)
run3 = history.run_sync(client(fake3), con, [i for i in INST if i["code"] != "EMPTY"], NOW2, YEARS, CHUNK)
check("next day: one call per instrument", sorted(fake3.log) == sorted(["NIFTY", "AAA", "NEWCO", "BADROW"]))
check("next day: newest candle added once", history.get_range(con, "AAA")[1] == date(2026, 12, 9)
      and history.get_range(con, "AAA")[2] == dict((s[0], s[1]) for s in fresh_state)["AAA"] + 1)

# ---- before the close: unfinished candle never requested ----
fake4 = FakeApi(SPECS, date(2026, 12, 9), HOL)
history.run_sync(client(fake4), con, [i for i in INST if i["code"] != "EMPTY"], datetime(2026, 12, 10, 11, 0), YEARS, CHUNK)
check("before the close nothing is requested (yesterday is already stored)", fake4.log == [])

# ---- holiday: no candle, but no repeated calls either ----
HOL2 = HOL | {date(2026, 12, 10)}
NOW3 = datetime(2026, 12, 10, 17, 0)
fake5 = FakeApi(SPECS, date(2026, 12, 10), HOL2)
history.run_sync(client(fake5), con, [i for i in INST if i["code"] == "AAA"], NOW3, YEARS, CHUNK)
check("holiday: one call, no new candle", fake5.log == ["AAA"] and history.get_range(con, "AAA")[1] == date(2026, 12, 9))
fake6 = FakeApi(SPECS, date(2026, 12, 10), HOL2)
history.run_sync(client(fake6), con, [i for i in INST if i["code"] == "AAA"], NOW3, YEARS, CHUNK)
check("holiday: re-run makes no call", fake6.log == [])
con.close()

# ---- session expires in the middle of an instrument, then resume ----
for fail_at in (2, 5):
    con2 = new_db()
    f1 = FakeApi(SPECS, EXP, HOL, fail_at=fail_at)
    r1 = history.run_sync(client(f1), con2, INST, NOW, YEARS, CHUNK)
    check(f"session expiry (call {fail_at}) stops the run cleanly", r1["stopped"] == "session")
    f2 = FakeApi(SPECS, EXP, HOL)
    r2 = history.run_sync(client(f2), con2, INST, NOW, YEARS, CHUNK)
    check(f"resume after expiry at call {fail_at} gives identical data", state(con2) == fresh_state and r2["stopped"] is None)
    con2.close()

# ---- per-run call limit, then resume ----
con3 = new_db()
f1 = FakeApi(SPECS, EXP, HOL)
r1 = history.run_sync(client(f1), con3, INST, NOW, YEARS, CHUNK, max_calls=4)
check("max_calls respected", r1["stopped"] == "run_cap" and f1.n == 4)
f2 = FakeApi(SPECS, EXP, HOL)
history.run_sync(client(f2), con3, INST, NOW, YEARS, CHUNK)
check("resume after max_calls gives identical data", state(con3) == fresh_state)
con3.close()

# ---- daily cap ----
con4 = new_db()
f1 = FakeApi(SPECS, EXP, HOL)
r1 = history.run_sync(client(f1, daily_cap=2), con4, INST, NOW, YEARS, CHUNK)
check("daily cap stops the run", r1["stopped"] == "daily_cap" and f1.n == 2)
con4.close()

# ---- repeated errors ----
con5 = new_db()
codes = [f"E{i}" for i in range(8)]
f1 = FakeApi({c: {} for c in codes}, EXP, HOL, boom=codes)
r1 = history.run_sync(client(f1), con5, [{"symbol": c, "code": c} for c in codes], NOW, YEARS, CHUNK)
check("5 errors in a row stop the run", r1["stopped"] == "errors" and len(r1["results"]) == 5)
check("error text hides secrets", all("SECRETxyz789" not in str(r) for r in r1["results"]))
con5.close()

print(f"\nAll {passed} checks passed.")
