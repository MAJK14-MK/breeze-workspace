"""Checks that the project is set up correctly. Prints no secret values."""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import settings  # noqa: E402

print("Python:", sys.version.split()[0])
print("Project root:", settings.ROOT)
print("Secrets file found:", settings.SECRETS_FILE.exists())
for key in ("BZW_HF_TOKEN", "BZW_HF_REPO"):
    print(f"{key} set:", settings.has_secret(key))
for key in ("BZW_BREEZE_API_KEY", "BZW_BREEZE_API_SECRET"):
    print(f"{key} set:", settings.has_secret(key), "(not needed until Step 5)")

settings.ensure_dirs()
print("Data folder ready:", settings.DATA_DIR.exists())

import duckdb
import pandas as pd
import pyarrow

print("duckdb", duckdb.__version__, "| pandas", pd.__version__,
      "| pyarrow", pyarrow.__version__)

print("DuckDB test:", duckdb.sql("select 42 as answer").fetchall()[0][0])

buf = io.BytesIO()
pd.DataFrame({"symbol": ["TEST"], "close": [1.0]}).to_parquet(buf)
buf.seek(0)
print("Parquet round trip rows:", len(pd.read_parquet(buf)))
print("Setup check finished.")