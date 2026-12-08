"""Local DuckDB database for the Breeze workspace.

Rules used in every table:
- Quantities (volume, open interest) are stored as Breeze returns them, in units
  (not lots). Lot size is kept in the instruments table when we know it.
- Option type is stored as CE / PE (the word "right" is an SQL keyword).
- Dates are DATE, times are TIMESTAMP in Indian time, with no time zone.
"""
from __future__ import annotations

from datetime import date, datetime

import duckdb
import pandas as pd

from core import settings

SCHEMA = [
    # Symbol master. Filled from Breeze's security master file in a later step.
    """
    CREATE TABLE IF NOT EXISTS instruments (
        nse_symbol      VARCHAR PRIMARY KEY,
        breeze_code     VARCHAR NOT NULL,
        company_name    VARCHAR,
        is_index        BOOLEAN DEFAULT FALSE,
        has_fno         BOOLEAN DEFAULT FALSE,
        lot_size        INTEGER,
        mapping_status  VARCHAR DEFAULT 'unverified',
        updated_at      TIMESTAMP DEFAULT current_timestamp
    )
    """,
    # Cash candles, any interval ('1day', '5minute', ...).
    """
    CREATE TABLE IF NOT EXISTS candles_cash (
        stock_code  VARCHAR,
        interval    VARCHAR,
        ts          TIMESTAMP,
        open        DOUBLE,
        high        DOUBLE,
        low         DOUBLE,
        close       DOUBLE,
        volume      BIGINT,
        PRIMARY KEY (stock_code, interval, ts)
    )
    """,
    # One row per futures contract per trading day.
    """
    CREATE TABLE IF NOT EXISTS futures_daily (
        stock_code     VARCHAR,
        expiry_date    DATE,
        trade_date     DATE,
        open           DOUBLE,
        high           DOUBLE,
        low            DOUBLE,
        close          DOUBLE,
        volume         BIGINT,
        open_interest  BIGINT,
        PRIMARY KEY (stock_code, expiry_date, trade_date)
    )
    """,
    # One row per option contract per trading day (history from candles).
    """
    CREATE TABLE IF NOT EXISTS options_daily (
        stock_code     VARCHAR,
        expiry_date    DATE,
        opt_type       VARCHAR,
        strike_price   DOUBLE,
        trade_date     DATE,
        open           DOUBLE,
        high           DOUBLE,
        low            DOUBLE,
        close          DOUBLE,
        volume         BIGINT,
        open_interest  BIGINT,
        PRIMARY KEY (stock_code, expiry_date, opt_type, strike_price, trade_date)
    )
    """,
    # Option-chain snapshots (the data we collect ourselves every day).
    """
    CREATE TABLE IF NOT EXISTS option_chain_snapshots (
        snapshot_date    DATE,
        snapshot_label   VARCHAR,
        captured_at      TIMESTAMP,
        stock_code       VARCHAR,
        expiry_date      DATE,
        opt_type         VARCHAR,
        strike_price     DOUBLE,
        ltp              DOUBLE,
        ltt              TIMESTAMP,
        best_bid_price   DOUBLE,
        best_bid_qty     BIGINT,
        best_offer_price DOUBLE,
        best_offer_qty   BIGINT,
        open             DOUBLE,
        high             DOUBLE,
        low              DOUBLE,
        previous_close   DOUBLE,
        ltp_pct_change   DOUBLE,
        upper_circuit    DOUBLE,
        lower_circuit    DOUBLE,
        total_qty_traded BIGINT,
        spot_price       DOUBLE,
        ltq              BIGINT,
        open_interest    BIGINT,
        oi_change        BIGINT,
        total_buy_qty    BIGINT,
        total_sell_qty   BIGINT,
        is_stale         BOOLEAN,
        PRIMARY KEY (snapshot_date, snapshot_label, stock_code,
                     expiry_date, opt_type, strike_price)
    )
    """,
    "CREATE SEQUENCE IF NOT EXISTS collection_log_seq",
    # What each collector run did. Feeds the Data Health page.
    """
    CREATE TABLE IF NOT EXISTS collection_log (
        id           BIGINT DEFAULT nextval('collection_log_seq') PRIMARY KEY,
        job          VARCHAR,
        started_at   TIMESTAMP,
        finished_at  TIMESTAMP,
        status       VARCHAR,
        rows_written BIGINT,
        calls_used   INTEGER,
        message      VARCHAR
    )
    """,
    # Breeze allows 5,000 calls a day, so every call is counted here.
    """
    CREATE TABLE IF NOT EXISTS api_calls_daily (
        day    DATE PRIMARY KEY,
        calls  INTEGER
    )
    """,
]


def connect(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    settings.ensure_dirs()
    return duckdb.connect(str(settings.DB_PATH), read_only=read_only)


def init_schema(con: duckdb.DuckDBPyConnection) -> None:
    for stmt in SCHEMA:
        con.execute(stmt)


def upsert(con: duckdb.DuckDBPyConnection, table: str, df: pd.DataFrame) -> int:
    """Insert rows, replacing any row with the same primary key. Returns row count."""
    if df is None or df.empty:
        return 0
    cols = list(df.columns)
    col_sql = ", ".join(cols)
    con.register("_incoming", df)
    try:
        con.execute(
            f"INSERT OR REPLACE INTO {table} ({col_sql}) SELECT {col_sql} FROM _incoming"
        )
    finally:
        con.unregister("_incoming")
    return len(df)


def add_api_calls(con: duckdb.DuckDBPyConnection, n: int = 1) -> int:
    """Add n to today's call counter and return today's total."""
    today = date.today()
    con.execute(
        """
        INSERT INTO api_calls_daily (day, calls) VALUES (?, ?)
        ON CONFLICT (day) DO UPDATE SET calls = calls + excluded.calls
        """,
        [today, n],
    )
    return con.execute(
        "SELECT calls FROM api_calls_daily WHERE day = ?", [today]
    ).fetchall()[0][0]


def log_run(con, job: str, started_at: datetime, status: str,
            rows_written: int = 0, calls_used: int = 0, message: str = "") -> None:
    con.execute(
        """
        INSERT INTO collection_log
            (job, started_at, finished_at, status, rows_written, calls_used, message)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [job, started_at, datetime.now(), status, rows_written, calls_used, message],
    )
