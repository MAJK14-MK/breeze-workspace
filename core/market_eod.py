"""The roadmap's market_eod table: one row per trading day with the NIFTY trend, the market regime, the breadth and India VIX. Pure functions plus two small read-only file readers; the files are written by
scripts/market_eod.py.

  data/market/indiavix.parquet     date, close        India VIX daily closes, fetched from Breeze under the stock code INDVIX (scripts/market_eod.py vix)
  data/market/market_eod.parquet   the table below    built from the daily candles you already store and the VIX file (scripts/market_eod.py build)

COLUMNS  date, nifty_close, nifty_ret_1 and nifty_ret_5 (percent), er (efficiency ratio: 1 = a straight line, 0 = no progress), rv_pct (where today's 10-day realised volatility ranks within the last year), regime
('trending', 'range_bound', 'volatile', 'unknown' - the same rule as the Signal Lab), breadth (the share of instruments above their own 20-day average), vix (the latest India VIX close on or before the day), vix_chg_5
(percent change over 5 trading days). A value that can not be worked out is empty.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from core import signal_lab as L

VIX_FILE, EOD_FILE = "market/indiavix.parquet", "market/market_eod.parquet"
VIX_MAX = 200.0
COLUMNS = ["date", "nifty_close", "nifty_ret_1", "nifty_ret_5", "er", "rv_pct", "regime", "breadth", "vix", "vix_chg_5"]
DATE_NAMES, CLOSE_NAMES = ("datetime", "date", "ts", "timestamp"), ("close", "last", "ltp")


class MarketError(Exception):
    """The market data could not be worked out. The message says why."""


def parse_vix_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Breeze's historical rows for INDVIX as a clean table (date, close): the date column is the first of datetime/date/ts/timestamp, the close column the first of close/last/ltp (names compared without regard to
    case); rows whose date or close can not be read, or whose close is not above zero or is above 200 (a misread), are dropped; a day that appears twice keeps the last row. Raises MarketError naming the columns found when none matches."""
    lower = {str(c).lower(): c for c in df.columns}
    dc = next((lower[n] for n in DATE_NAMES if n in lower), None)
    cc = next((lower[n] for n in CLOSE_NAMES if n in lower), None)
    if dc is None or cc is None:
        raise MarketError(f"Breeze's rows have no date or close column that this tool recognises (columns: {', '.join(map(str, df.columns)) or 'none'}).")
    out = pd.DataFrame({"date": pd.to_datetime(df[dc].astype(str).str[:10], errors="coerce"), "close": pd.to_numeric(df[cc].astype(str).str.replace(",", "", regex=False), errors="coerce")})
    out = out.dropna()
    out = out[(out["close"] > 0) & (out["close"] <= VIX_MAX)]                 # India VIX has never been near 200: a value above it is a misread (for example a decimal comma), not data
    return out.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)


def merge_vix(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """The saved history plus the fetched rows: a day in both takes the NEW value (Breeze's latest word), everything else is kept, sorted."""
    both = new if old is None or not len(old) else pd.concat([old, new], ignore_index=True)
    return both.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)[["date", "close"]]


def read_vix(data) -> pd.DataFrame:
    """The saved India VIX closes (date, close), or an empty table when the file is missing or unreadable."""
    p = Path(data) / VIX_FILE
    try:
        df = pd.read_parquet(p)
        df["date"] = pd.to_datetime(df["date"])
        return df[["date", "close"]].dropna().sort_values("date").reset_index(drop=True)
    except Exception:                                                # noqa: BLE001
        return pd.DataFrame(columns=["date", "close"])


def latest_vix(data, asof=None):
    """(value, date) of the newest saved India VIX close on or before `asof` (default: the newest), or None."""
    v = read_vix(data)
    if asof is not None:
        v = v[v["date"] <= pd.Timestamp(asof)]
    return (float(v.iloc[-1]["close"]), v.iloc[-1]["date"]) if len(v) else None


def build_market_eod(candles: pd.DataFrame, vix: pd.DataFrame | None = None, index_symbol: str = "NIFTY") -> pd.DataFrame:
    """The market_eod table from the daily candles (symbol, date, close ...) and the saved VIX. Empty (with the columns) when the index has no candles."""
    nifty = candles[candles["symbol"] == index_symbol].sort_values("date").drop_duplicates("date", keep="last").set_index("date")["close"].astype(float)
    if not len(nifty):
        return pd.DataFrame(columns=COLUMNS)
    reg = L.classify_regime(nifty)
    wide = candles.pivot_table(index="date", columns="symbol", values="close")
    breadth = L.breadth_above_ma(wide, 20).reindex(nifty.index)
    out = pd.DataFrame({"date": nifty.index, "nifty_close": nifty.to_numpy(), "nifty_ret_1": (nifty.pct_change(1) * 100).to_numpy(), "nifty_ret_5": (nifty.pct_change(5) * 100).to_numpy(), "er": reg["er"].to_numpy(),
                        "rv_pct": reg["rv_pct"].to_numpy(), "regime": reg["regime"].to_numpy(), "breadth": breadth.to_numpy()})
    if vix is not None and len(vix):
        v = vix.sort_values("date").set_index("date")["close"].astype(float)
        aligned = pd.merge_asof(out[["date"]], v.reset_index().rename(columns={"close": "vix"}), on="date", direction="backward")["vix"].to_numpy()
        out["vix"] = aligned
        out["vix_chg_5"] = (pd.Series(aligned) / pd.Series(aligned).shift(5) - 1.0).to_numpy() * 100.0
    else:
        out["vix"], out["vix_chg_5"] = np.nan, np.nan
    return out[COLUMNS].reset_index(drop=True)
