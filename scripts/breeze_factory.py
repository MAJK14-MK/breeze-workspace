"""Step 32: the logged-in Breeze client, built exactly the way your own scripts/download_history.py builds it:

    BreezeClient.from_secrets().connect()

The API key, the API secret and today's session key come from .streamlit/secrets.toml (BZW_BREEZE_API_KEY, BZW_BREEZE_API_SECRET, BZW_BREEZE_SESSION), so NOTHING IS TYPED. Update BZW_BREEZE_SESSION there
each morning, as you do for the other scripts.

WHY THIS EXISTS. scripts/breeze_login.py built your BreezeClient from its constructor and never called connect(), so the client had no connection to Breeze: the probe stopped with
"'NoneType' object has no attribute 'get_option_chain_quotes'". This file does the two steps. scripts/intraday.py uses it by default after  python scripts/apply_step32.py  (or by hand with
--client-factory breeze_factory:make).

NO DATABASE IS HELD. The client is built without a database connection, on purpose: the poller runs all day and must not lock the database. Its calls are added to the day's total in api_calls_daily
when it finishes (intraday.py does that itself), exactly as before.

  python scripts/breeze_factory.py check     log in now and say what came back. Makes ONE request to Breeze (the login itself). Places no order.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def make():
    """A logged-in BreezeClient, with no database connection. Raises core.breeze_client's own errors (BreezeError for missing secrets or a failed login, SessionExpired for an old session key): their
    messages never contain a secret."""
    from core.breeze_client import BreezeClient
    client = BreezeClient.from_secrets().connect()
    if not hasattr(client, "option_chain"):
        raise RuntimeError(f"what BreezeClient.from_secrets().connect() returned ({type(client).__name__}) has no option_chain method")
    return client


def main(argv=None, out=print) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] != ["check"]:
        out("usage: python scripts/breeze_factory.py check")
        return 1
    try:
        client = make()
    except Exception as e:                                           # noqa: BLE001 - BreezeError and SessionExpired carry a safe message; anything else is named by type only
        text = str(e) if type(e).__module__ == "core.breeze_client" else f"{type(e).__name__}"
        out(f"STOP: {text}")
        return 1
    out(f"OK: logged in with the session key from .streamlit/secrets.toml. {client.summary()}. No order was placed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
