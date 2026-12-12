"""Test helper (no checks of its own): a synthetic market for the F&O tests. Used by test_fno_features_offline.py and test_signal_lab_fno_view_offline.py.

TWO WORLDS. In every world each symbol has a hidden trend STATE (up or down, flipping now and then) and a price that follows it.
  EDGE world   the state drives the returns (+-0.6% a day on a 1% daily noise) AND is revealed more cleanly by the F&O data: the put/call ratio sits near 1 + 0.6 x state, the future's open interest grows with the
               state. A model that reads the F&O features can therefore do better than one that reads only recent returns.
  NOISE world  returns are pure chance and the F&O data is pure noise around the same levels: nothing in it predicts anything, and no lab verdict may ever say otherwise.
Signals are long trades (stop -2%, target +3%) taken at every symbol's close on most days; the chains have three strikes around the spot and ONE expiry (monthly grid), the futures only the near month, so the
near-month rolls are exercised too. The data is returned in the clean shapes of core/fno_data.py; write_db() puts it into the raw table shapes of your database."""
from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core import opt_greeks as G

GRID = [pd.Timestamp("2025-06-26") + pd.Timedelta(days=28 * k) for k in range(0, 10)]


def expiry_for(d: pd.Timestamp) -> pd.Timestamp:
    return next(e for e in GRID if e >= d)


def make_world(seed: int, edge: bool, n_sym: int = 14, n_days: int = 120, every: int = 1, mu: float = 0.006, first_signal_day: int = 30) -> dict:
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2025-06-02", periods=n_days)
    chains, futs, candles, sigs = [], [], [], []
    for s in range(n_sym):
        sym = f"S{s:02d}"
        state, px, oi_by_exp = 1, 100.0, {}
        for t, d in enumerate(days):
            if rng.random() < 0.04:
                state = -state
            ret = (mu * state if edge else 0.0) + 0.01 * rng.normal()
            o = px
            px = px * math.exp(ret)
            hi, lo = max(o, px) * (1 + abs(rng.normal(0, 0.004))), min(o, px) * (1 - abs(rng.normal(0, 0.004)))
            candles.append({"symbol": sym, "date": d, "open": o, "high": hi, "low": lo, "close": px, "volume": 1e5 * (1 + 0.1 * rng.normal())})
            exp = expiry_for(d)
            tt = max((exp - d).days, 1) / 365.0
            pcr = 1.0 + (0.6 * state if edge else 0.0) + 0.15 * rng.normal()
            k0 = round(px / 10) * 10
            for k in (k0 - 10, k0, k0 + 10):
                if k <= 0:
                    continue
                for side in ("CE", "PE"):
                    oi = 1000.0 if side == "CE" else max(1000.0 * pcr, 50.0)
                    chains.append({"date": d, "symbol": sym, "expiry": exp, "strike": float(k), "side": side, "oi": oi, "ltp": G.bs_price(side, px, k, tt, 0.20, G.RATE), "spot": px})
            prev = oi_by_exp.get(exp)
            oi_by_exp[exp] = 1000.0 if prev is None else prev * (1 + (0.03 * state if edge else 0.0) + 0.03 * rng.normal())
            futs.append({"date": d, "symbol": sym, "expiry": exp, "close": px * (1 + 0.003 + 0.0015 * rng.normal()), "oi": max(oi_by_exp[exp], 10.0), "volume": 1000.0})
            if t >= first_signal_day and (t + s) % every == 0:
                sigs.append({"symbol": sym, "date": d, "close": px, "stop": px * 0.98, "t1": px * 1.03, "setup": ("a", "b", "c")[int(rng.integers(0, 3))], "fo_verdict": ("Supports", "Neutral", "Against")[int(rng.integers(0, 3))]})
    return {"chains": pd.DataFrame(chains), "futures": pd.DataFrame(futs), "candles": pd.DataFrame(candles), "signals": pd.DataFrame(sigs)}


def write_db(path, world: dict, with_fno: bool = True, with_instruments: bool = True) -> Path:
    """The world in the raw table shapes of the user's database (option_chain_snapshots, futures_daily, candles_cash, instruments)."""
    import duckdb
    path = Path(path)
    con = duckdb.connect(str(path))
    if with_fno:
        con.execute('CREATE TABLE option_chain_snapshots (snapshot_date VARCHAR, snapshot_label VARCHAR, stock_code VARCHAR, expiry_date VARCHAR, strike_price DOUBLE, "right" VARCHAR, open_interest DOUBLE, ltp DOUBLE, spot_price DOUBLE)')
        con.execute("CREATE TABLE futures_daily (stock_code VARCHAR, expiry_date VARCHAR, trade_date VARCHAR, close DOUBLE, open_interest DOUBLE, volume DOUBLE)")
        c = world["chains"]
        con.executemany("INSERT INTO option_chain_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [(r.date.strftime("%Y-%m-%d"), "eod", r.symbol, r.expiry.strftime("%Y-%m-%d"), r.strike, "Call" if r.side == "CE" else "Put", r.oi, r.ltp, r.spot) for r in c.itertuples()])
        f = world["futures"]
        con.executemany("INSERT INTO futures_daily VALUES (?, ?, ?, ?, ?, ?)", [(r.symbol, r.expiry.strftime("%Y-%m-%d"), r.date.strftime("%Y-%m-%d"), r.close, r.oi, r.volume) for r in f.itertuples()])
    con.execute('CREATE TABLE candles_cash (stock_code VARCHAR, "interval" VARCHAR, ts TIMESTAMP, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE)')
    cd = world["candles"]
    con.executemany("INSERT INTO candles_cash VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(r.symbol, "1day", r.date.to_pydatetime(), r.open, r.high, r.low, r.close, r.volume) for r in cd.itertuples()])
    con.execute("CREATE TABLE instruments (nse_symbol VARCHAR, breeze_code VARCHAR, is_index BOOLEAN, has_fno BOOLEAN)")
    if with_instruments:
        con.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?)", [(s, s, False, True) for s in sorted(set(cd["symbol"]))])
    con.close()
    return path


def write_signals(data, signals: pd.DataFrame):
    """One signals_YYYY-MM-DD.parquet per day, as the Screener's log writes them."""
    folder = Path(data) / "signals"
    folder.mkdir(parents=True, exist_ok=True)
    for d, g in signals.groupby("date"):
        g.drop(columns=["date"]).to_parquet(folder / f"signals_{pd.Timestamp(d):%Y-%m-%d}.parquet", index=False)
