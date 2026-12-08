"""Offline test of core/breeze_client.py using a fake Breeze object.
Makes NO network calls, needs NO secrets, and uses an in-memory database."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db
from core.breeze_client import (BreezeClient, BreezeError, DailyLimitReached,
                                SessionExpired, iso)

KEY, SEC, SES = "KEY123abc", "SECRETxyz789", "SESSION55555"


class Clock:
    def __init__(self): self.t = 0.0
    def now(self): return self.t
    def sleep(self, s): self.t += s


class FakeApi:
    def __init__(self, script): self.script, self.calls = list(script), []
    def _next(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    get_historical_data_v2 = _next
    get_option_chain_quotes = _next


def ok(rows): return {"Success": rows, "Status": 200, "Error": None}


def make(script, **kw):
    clk = Clock()
    api = FakeApi(script)
    c = BreezeClient(KEY, SEC, SES, api=api, sleep=clk.sleep, clock=clk.now, **kw)
    return c, api, clk


passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

# 1. normal call returns a DataFrame; empty result returns empty DataFrame
c, api, _ = make([ok([{"close": "1"}, {"close": "2"}]), ok(None)])
df = c.historical(interval="1day", from_date="2026-12-01", to_date="2026-12-07",
                  stock_code="NIFTY", exchange_code="NSE", product_type="cash")
check("returns rows", len(df) == 2)
check("cash call omits expiry/right/strike",
      set(api.calls[0]) == {"interval", "from_date", "to_date", "stock_code",
                            "exchange_code", "product_type"})
check("empty result gives empty DataFrame",
      c.historical(interval="1day", from_date="2026-12-01", to_date="2026-12-07",
                   stock_code="X", exchange_code="NSE", product_type="cash").empty)

# 2. futures call passes expiry/right/strike
c, api, _ = make([ok([{"a": 1}])])
c.historical(interval="1day", from_date="2026-12-01", to_date="2026-12-07",
             stock_code="NIFTY", exchange_code="NFO", product_type="futures",
             expiry_date="2026-12-29", right="others", strike_price="0")
check("futures params", api.calls[0]["expiry_date"] == "2026-12-29T06:00:00.000Z"
      and api.calls[0]["strike_price"] == "0")

# 3. expired session raised at once, not retried, secret not leaked
c, api, _ = make([Exception(f"Unexpected error: Session key is expired. {SES}")])
try:
    c.option_chain(stock_code="NIFTY", expiry_date="2026-12-08", right="call")
    check("session expired raised", False)
except SessionExpired as e:
    check("session expired raised", True)
    check("session error not retried", len(api.calls) == 1)
    check("secret not in message", SES not in str(e))

# 4. transient server error is retried then succeeds
c, api, clk = make([{"Success": None, "Status": 503, "Error": "busy"}, ok([{"a": 1}])])
df = c.option_chain(stock_code="NIFTY", expiry_date="2026-12-08", right="put")
check("retry after 503", len(api.calls) == 2 and len(df) == 1)
check("waited before retry", clk.t >= 2)

# 5. network exception retried, gives up after 3 with a clean message
c, api, _ = make([ConnectionError(f"boom {SEC}")] * 3)
try:
    c.option_chain(stock_code="NIFTY", expiry_date="2026-12-08", right="call")
    check("gives up after retries", False)
except BreezeError as e:
    check("gives up after retries", len(api.calls) == 3)
    check("secret scrubbed from error", SEC not in str(e) and "***" in str(e))

# 6. non-transient error (bad request) is not retried
c, api, _ = make([{"Success": None, "Status": 400, "Error": "bad stock code"}])
try:
    c.option_chain(stock_code="ZZZ", expiry_date="2026-12-08", right="call")
    check("bad request raised", False)
except BreezeError:
    check("bad request raised", True)
    check("bad request not retried", len(api.calls) == 1)

# 7. pacing: with per_minute=3 the 4th call must wait until 60 s after the 1st
c, api, clk = make([ok([{"a": 1}])] * 5, per_minute=3, min_gap=0.0)
times = []
for _ in range(5):
    c.option_chain(stock_code="NIFTY", expiry_date="2026-12-08", right="call")
    times.append(clk.t)
check("4th call waits for the minute window", times[3] >= 60)
check("calls counted", c.calls_this_run == 5)

# 8. min gap between calls
c, api, clk = make([ok([{"a": 1}])] * 3, per_minute=90, min_gap=0.5)
for _ in range(3):
    c.option_chain(stock_code="NIFTY", expiry_date="2026-12-08", right="call")
check("min gap respected", clk.t >= 1.0)

# 9. daily cap stops further calls, and the count is stored in the database
import duckdb
con = duckdb.connect(":memory:"); db.init_schema(con)  # in-memory: never touches your real database
con.execute("DELETE FROM api_calls_daily")
clk = Clock(); api = FakeApi([ok([{"a": 1}])] * 5)
c = BreezeClient(KEY, SEC, SES, con=con, api=api, daily_cap=3, min_gap=0,
                 sleep=clk.sleep, clock=clk.now)
n = 0
try:
    for _ in range(5):
        c.option_chain(stock_code="NIFTY", expiry_date="2026-12-08", right="call")
        n += 1
except DailyLimitReached:
    pass
check("daily cap stops at 3 calls", n == 3)
check("count stored in database",
      con.execute("SELECT calls FROM api_calls_daily").fetchall()[0][0] == 3)
c2 = BreezeClient(KEY, SEC, SES, con=con, api=FakeApi([]), daily_cap=3)
check("new client reads today's count", c2.calls_today == 3)
con.execute("DELETE FROM api_calls_daily"); con.close()

# 10. date helper
check("iso helper", iso("2026-12-08", 6) == "2026-12-08T06:00:00.000Z")

# 11. no order methods exist
check("no order methods", not any("order_placement" in m or "place" in m
                                  for m in dir(BreezeClient) if not m.startswith("_")
                                  and m != "option_chain"))
print(f"\nAll {passed} checks passed.")
