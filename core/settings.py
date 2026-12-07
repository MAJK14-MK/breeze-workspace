"""Central settings for the Breeze workspace.

Secret names all start with BZW_ so they never clash with other apps.
Lookup order: environment variable, local .streamlit/secrets.toml,
then Streamlit secrets (used later by the cloud viewer).
"""
from __future__ import annotations

import os
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None

APP_PREFIX = "bzw"
LOCAL_PORT = 8502

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PARQUET_DIR = DATA_DIR / "parquet"
DB_PATH = DATA_DIR / "bzw.duckdb"
SECRETS_FILE = ROOT / ".streamlit" / "secrets.toml"


def _read_secrets_file() -> dict:
    if tomllib is not None and SECRETS_FILE.exists():
        return tomllib.loads(SECRETS_FILE.read_text(encoding="utf-8"))
    return {}


_FILE_SECRETS = _read_secrets_file()


def get_secret(name: str, default=None):
    """Return a secret by name, or default if it is not set anywhere."""
    if name in os.environ:
        return os.environ[name]
    if name in _FILE_SECRETS:
        return _FILE_SECRETS[name]
    try:
        import streamlit as st

        if name in st.secrets:
            return st.secrets[name]
    except Exception:
        pass
    return default


def has_secret(name: str) -> bool:
    value = get_secret(name)
    return bool(value) and "paste" not in str(value).lower()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    PARQUET_DIR.mkdir(exist_ok=True)