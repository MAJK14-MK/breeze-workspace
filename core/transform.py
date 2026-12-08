"""Turn raw Breeze responses (as DataFrames) into rows for our tables.

The same functions are used by the sample loader now and by the collectors later.
"""
from __future__ import annotations

import pandas as pd

_OPT = {"call": "CE", "put": "PE", "ce": "CE", "pe": "PE"}


def _date(s: pd.Series) -> pd.Series:
    # Breeze writes dates like '08-Dec-2026' or '29-DEC-2026'
    return pd.to_datetime(s, format="%d-%b-%Y", errors="coerce").dt.date


def _opt_type(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lower().map(_OPT)


def _int(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce").round().astype("Int64")


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def cash_candles(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    out = pd.DataFrame({
        "stock_code": df["stock_code"],
        "interval": interval,
        "ts": pd.to_datetime(df["datetime"]),
        "open": _num(df["open"]), "high": _num(df["high"]),
        "low": _num(df["low"]), "close": _num(df["close"]),
        "volume": _int(df["volume"]),
    })
    return out.drop_duplicates(["stock_code", "interval", "ts"])


def futures_daily(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({
        "stock_code": df["stock_code"],
        "expiry_date": _date(df["expiry_date"]),
        "trade_date": pd.to_datetime(df["datetime"]).dt.date,
        "open": _num(df["open"]), "high": _num(df["high"]),
        "low": _num(df["low"]), "close": _num(df["close"]),
        "volume": _int(df["volume"]),
        "open_interest": _int(df["open_interest"]),
    })
    return out.drop_duplicates(["stock_code", "expiry_date", "trade_date"])


def options_daily(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({
        "stock_code": df["stock_code"],
        "expiry_date": _date(df["expiry_date"]),
        "opt_type": _opt_type(df["right"]),
        "strike_price": _num(df["strike_price"]),
        "trade_date": pd.to_datetime(df["datetime"]).dt.date,
        "open": _num(df["open"]), "high": _num(df["high"]),
        "low": _num(df["low"]), "close": _num(df["close"]),
        "volume": _int(df["volume"]),
        "open_interest": _int(df["open_interest"]),
    })
    return out.drop_duplicates(
        ["stock_code", "expiry_date", "opt_type", "strike_price", "trade_date"])


def option_chain(df: pd.DataFrame, snapshot_label: str,
                 captured_at: pd.Timestamp | None = None) -> pd.DataFrame:
    ltt = pd.to_datetime(df["ltt"], format="%d-%b-%Y %H:%M:%S", errors="coerce")
    snap_date = (captured_at.date() if captured_at is not None
                 else ltt.max().date())
    out = pd.DataFrame({
        "snapshot_date": snap_date,
        "snapshot_label": snapshot_label,
        "captured_at": captured_at if captured_at is not None else ltt.max(),
        "stock_code": df["stock_code"],
        "expiry_date": _date(df["expiry_date"]),
        "opt_type": _opt_type(df["right"]),
        "strike_price": _num(df["strike_price"]),
        "ltp": _num(df["ltp"]),
        "ltt": ltt,
        "best_bid_price": _num(df["best_bid_price"]),
        "best_bid_qty": _int(df["best_bid_quantity"]),
        "best_offer_price": _num(df["best_offer_price"]),
        "best_offer_qty": _int(df["best_offer_quantity"]),
        "open": _num(df["open"]), "high": _num(df["high"]), "low": _num(df["low"]),
        "previous_close": _num(df["previous_close"]),
        "ltp_pct_change": _num(df["ltp_percent_change"]),
        "upper_circuit": _num(df["upper_circuit"]),
        "lower_circuit": _num(df["lower_circuit"]),
        "total_qty_traded": _int(df["total_quantity_traded"]),
        "spot_price": _num(df["spot_price"]),
        "ltq": _int(df["ltq"]),
        "open_interest": _int(df["open_interest"]),
        "oi_change": _int(df["chnge_oi"]),
        "total_buy_qty": _int(df["total_buy_qty"]),
        "total_sell_qty": _int(df["total_sell_qty"]),
    })
    # A contract that did not trade on the snapshot day carries an old price.
    # A missing trade time counts as stale. This compares datetimes with a Timestamp, never with a
    # date object, so it works however pandas hands back the date.
    out["is_stale"] = ~(ltt.dt.normalize() >= pd.Timestamp(snap_date))
    return out.drop_duplicates(
        ["snapshot_date", "snapshot_label", "stock_code",
         "expiry_date", "opt_type", "strike_price"])
