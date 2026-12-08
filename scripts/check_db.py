"""Step 7: show what is in the local database. Prints no secrets."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
from core import db

pd.set_option("display.width", 200)
pd.set_option("display.max_columns", 30)

con = db.connect(read_only=True)


def q(sql: str) -> pd.DataFrame:
    cur = con.execute(sql)
    cols = [c[0] for c in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


print("=== Row counts ===")
for t in ("instruments", "candles_cash", "futures_daily", "options_daily",
          "option_chain_snapshots", "collection_log", "api_calls_daily"):
    print(f"{t:26s}", con.execute(f"SELECT count(*) FROM {t}").fetchall()[0][0])

print("\n=== Futures: date range and OI per contract ===")
print(q("""SELECT stock_code, expiry_date, count(*) AS days,
                 min(trade_date) AS first_day, max(trade_date) AS last_day,
                 max(open_interest) AS max_oi
          FROM futures_daily GROUP BY 1, 2 ORDER BY 1, 2"""))

print("\n=== Futures buildup check (price change vs OI change) ===")
print(q("""SELECT stock_code, trade_date, close,
                 close - lag(close) OVER w AS price_chg,
                 open_interest - lag(open_interest) OVER w AS oi_chg,
                 CASE
                   WHEN close > lag(close) OVER w AND open_interest > lag(open_interest) OVER w THEN 'long buildup'
                   WHEN close < lag(close) OVER w AND open_interest > lag(open_interest) OVER w THEN 'short buildup'
                   WHEN close > lag(close) OVER w AND open_interest < lag(open_interest) OVER w THEN 'short covering'
                   WHEN close < lag(close) OVER w AND open_interest < lag(open_interest) OVER w THEN 'long unwinding'
                 END AS buildup
          FROM futures_daily WINDOW w AS (PARTITION BY stock_code, expiry_date ORDER BY trade_date)
          ORDER BY stock_code, trade_date"""))

print("\n=== Option chain snapshot summary (sample only, not a trading signal) ===")
print(q("""SELECT snapshot_date, snapshot_label, stock_code, expiry_date,
                 count(*) AS rows, min(strike_price) AS min_strike,
                 max(strike_price) AS max_strike, max(spot_price) AS spot,
                 sum(CASE WHEN is_stale THEN 1 ELSE 0 END) AS stale_rows
          FROM option_chain_snapshots
          GROUP BY 1, 2, 3, 4 ORDER BY 1, 2"""))

print("\n=== Put/call OI ratio and OI walls from the sample snapshot ===")
print(q("""SELECT
            round(sum(CASE WHEN opt_type='PE' THEN open_interest END) * 1.0 /
                  sum(CASE WHEN opt_type='CE' THEN open_interest END), 3) AS pcr_oi,
            arg_max(strike_price, open_interest) FILTER (WHERE opt_type='CE') AS max_call_oi_strike,
            arg_max(strike_price, open_interest) FILTER (WHERE opt_type='PE') AS max_put_oi_strike
          FROM option_chain_snapshots"""))

print("\n=== Previous-day OI recovered from one snapshot (oi - oi_change) ===")
print(q("""SELECT opt_type, strike_price, open_interest, oi_change,
                 open_interest - oi_change AS prev_day_oi
          FROM option_chain_snapshots
          ORDER BY open_interest DESC LIMIT 4"""))

con.close()
print("\nDatabase check finished.")
