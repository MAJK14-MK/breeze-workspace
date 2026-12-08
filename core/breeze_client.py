"""Safe wrapper around the Breeze SDK.

What it adds on top of breeze_connect:
- Clear error when the daily session key has expired.
- Pacing: stays under Breeze's 100 calls a minute (default cap 90).
- Daily budget: counts every call in the database and stops at a cap below
  Breeze's 5,000 a day (default 4,800, leaving room for manual use).
- Retries with waiting for network problems and server errors only. Errors
  that retrying cannot fix (expired session, bad request) are raised at once.
- Secrets are removed from any error message before it is shown.

The wrapper only READS data. It has no order-placement methods.
"""
from __future__ import annotations

import time
from collections import deque
from datetime import date, datetime
from typing import Callable

import pandas as pd

from core import settings

TRANSIENT_STATUS = {429, 500, 502, 503, 504}


class BreezeError(Exception):
    """Any Breeze problem. The message never contains secrets."""


class SessionExpired(BreezeError):
    """The daily session key is expired or invalid."""


class DailyLimitReached(BreezeError):
    """Our own daily call budget has been used up."""


def iso(d, hour: int = 7) -> str:
    """Breeze date format, e.g. 2026-12-08T07:00:00.000Z."""
    if isinstance(d, str):
        d = datetime.strptime(d[:10], "%Y-%m-%d")
    return d.strftime(f"%Y-%m-%dT{hour:02d}:00:00.000Z")


def _is_session_problem(msg: str) -> bool:
    m = msg.lower()
    return "session" in m and ("expired" in m or "invalid" in m)


class BreezeClient:
    def __init__(self, api_key: str, api_secret: str, session_token: str,
                 con=None, per_minute: int = 90, min_gap: float = 0.25,
                 daily_cap: int = 4800, retries: int = 3,
                 api=None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic):
        self._key, self._secret, self._session = api_key, api_secret, session_token
        self._api = api  # injected only in tests
        self._con = con
        self.per_minute, self.min_gap = per_minute, min_gap
        self.daily_cap, self.retries = daily_cap, retries
        self._sleep, self._clock = sleep, clock
        self._stamps: deque[float] = deque()
        self.calls_this_run = 0
        self.calls_today = self._read_today()

    # ---------- construction ----------
    @classmethod
    def from_secrets(cls, con=None, **kw) -> "BreezeClient":
        names = ("BZW_BREEZE_API_KEY", "BZW_BREEZE_API_SECRET", "BZW_BREEZE_SESSION")
        missing = [n for n in names if not settings.has_secret(n)]
        if missing:
            raise BreezeError(f"Missing in secrets.toml: {missing}")
        return cls(*(settings.get_secret(n) for n in names), con=con, **kw)

    def connect(self) -> "BreezeClient":
        if self._api is not None:
            return self
        from breeze_connect import BreezeConnect

        self._api = BreezeConnect(api_key=self._key)
        try:
            self._api.generate_session(api_secret=self._secret,
                                       session_token=self._session)
        except Exception as e:
            msg = self._clean(str(e))
            if _is_session_problem(msg):
                raise SessionExpired(
                    "Session key is expired or invalid. Generate a new one and "
                    "update BZW_BREEZE_SESSION in .streamlit/secrets.toml."
                ) from None
            raise BreezeError(f"Login failed: {type(e).__name__}: {msg}") from None
        self._register_call()  # login makes at least one request
        return self

    # ---------- helpers ----------
    def _clean(self, text: str) -> str:
        for secret in (self._key, self._secret, self._session):
            if secret:
                text = text.replace(str(secret), "***")
        return text[:400]

    def _read_today(self) -> int:
        if self._con is None:
            return 0
        rows = self._con.execute(
            "SELECT calls FROM api_calls_daily WHERE day = ?", [date.today()]
        ).fetchall()
        return int(rows[0][0]) if rows else 0

    def _register_call(self) -> None:
        self.calls_this_run += 1
        self.calls_today += 1
        if self._con is not None:
            from core import db

            db.add_api_calls(self._con, 1)

    def _pace(self) -> None:
        if self.calls_today >= self.daily_cap:
            raise DailyLimitReached(
                f"Daily call budget reached ({self.calls_today}/{self.daily_cap}).")
        while True:
            now = self._clock()
            while self._stamps and now - self._stamps[0] >= 60:
                self._stamps.popleft()
            wait = 0.0
            if self._stamps:
                wait = max(wait, self.min_gap - (now - self._stamps[-1]))
                if len(self._stamps) >= self.per_minute:
                    wait = max(wait, 60 - (now - self._stamps[0]))
            if wait <= 0:
                break
            self._sleep(wait)
        self._stamps.append(self._clock())
        self._register_call()

    def _request(self, label: str, fn: Callable, **kw) -> pd.DataFrame:
        if self._api is None:
            raise BreezeError("Not connected. Call connect() first.")
        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self._pace()
            try:
                res = fn(**kw)
            except Exception as e:
                msg = self._clean(str(e))
                if _is_session_problem(msg):
                    raise SessionExpired(
                        "Session key expired while running. Generate a new one."
                    ) from None
                last = BreezeError(f"{label}: {type(e).__name__}: {msg}")
            else:
                if not isinstance(res, dict):
                    raise BreezeError(f"{label}: unexpected response type {type(res).__name__}")
                status, err = res.get("Status"), res.get("Error")
                if status in TRANSIENT_STATUS:
                    last = BreezeError(f"{label}: server status {status}: {self._clean(str(err))}")
                elif err or (status not in (None, 200)):
                    msg = self._clean(str(err))
                    if _is_session_problem(msg):
                        raise SessionExpired("Session key is expired or invalid.")
                    raise BreezeError(f"{label}: status {status}: {msg}")
                else:
                    rows = res.get("Success") or []
                    if isinstance(rows, dict):
                        rows = [rows]
                    return pd.DataFrame(rows)
            if attempt < self.retries:
                self._sleep(2 ** attempt)  # 2 s, 4 s ...
        raise last  # type: ignore[misc]

    # ---------- read-only data methods ----------
    def historical(self, *, interval: str, from_date, to_date, stock_code: str,
                   exchange_code: str, product_type: str, expiry_date=None,
                   right: str = "", strike_price="") -> pd.DataFrame:
        kw = dict(interval=interval, from_date=iso(from_date), to_date=iso(to_date),
                  stock_code=stock_code, exchange_code=exchange_code,
                  product_type=product_type)
        if expiry_date:
            kw["expiry_date"] = iso(expiry_date, 6)
        if right:
            kw["right"] = right
        if strike_price != "":
            kw["strike_price"] = str(strike_price)
        label = f"historical {stock_code} {product_type} {interval}"
        return self._request(label, self._api.get_historical_data_v2, **kw)

    def option_chain(self, *, stock_code: str, expiry_date, right: str,
                     strike_price="") -> pd.DataFrame:
        kw = dict(stock_code=stock_code, exchange_code="NFO",
                  product_type="options", expiry_date=iso(expiry_date, 6),
                  right=right, strike_price=str(strike_price))
        label = f"option chain {stock_code} {right}"
        return self._request(label, self._api.get_option_chain_quotes, **kw)

    def summary(self) -> str:
        return (f"Calls this run: {self.calls_this_run} | "
                f"today: {self.calls_today}/{self.daily_cap} (cap)")
