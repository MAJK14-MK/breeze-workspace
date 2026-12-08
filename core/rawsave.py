"""Save every fetched option chain to disk BEFORE it is processed.

Why: Breeze gives only the CURRENT chain, so a chain fetched but not stored cannot be fetched
again once the market data moves on. If the code that stores the chains fails, the raw
responses are still here, and scripts/restore_raw_chains.py can store them later with no Breeze
calls. Each run gets its own folder under data/raw_chains/ with one CSV per chain.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pandas as pd

from core import settings

RAW_DIR = settings.DATA_DIR / "raw_chains"
META = "_meta.txt"


def save_raw_chains(chains, now: datetime, label: str, root: Path | None = None) -> Path | None:
    """chains: list of (code, expiry date, DataFrame). Returns the folder, or None if there was nothing."""
    if not chains:
        return None
    folder = Path(root or RAW_DIR) / f"{now:%Y-%m-%d_%H%M%S}_{label}"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.csv"):          # the folder belongs to this run only
        old.unlink()
    for code, expiry, df in chains:
        df.to_csv(folder / f"{code}_{pd.Timestamp(expiry):%Y-%m-%d}.csv", index=False)
    (folder / META).write_text(
        f"label={label}\nsaved_at={now:%Y-%m-%d %H:%M:%S}\nchains={len(chains)}\n", encoding="utf-8")
    return folder


def list_runs(root: Path | None = None) -> list[Path]:
    base = Path(root or RAW_DIR)
    return sorted(p for p in base.iterdir() if p.is_dir() and (p / META).exists()) if base.exists() else []


def load_raw_chains(folder: Path):
    """Read a saved run. Returns (chains, label, saved_at). Values are read as text, the way Breeze sent them."""
    folder = Path(folder)
    meta_file = folder / META
    if not meta_file.exists():
        raise FileNotFoundError(f"{folder} is not a saved chain run (no {META}).")
    meta = dict(line.split("=", 1) for line in meta_file.read_text(encoding="utf-8").splitlines() if "=" in line)
    label = meta["label"]
    saved_at = datetime.strptime(meta["saved_at"], "%Y-%m-%d %H:%M:%S")
    chains = []
    for f in sorted(folder.glob("*.csv")):
        code, exp = f.stem.rsplit("_", 1)
        df = pd.read_csv(f, dtype=str, keep_default_na=False)
        chains.append((code, datetime.strptime(exp, "%Y-%m-%d").date(), df))
    if len(chains) != int(meta.get("chains", len(chains))):
        raise ValueError(f"{folder.name}: expected {meta['chains']} chains but found {len(chains)} files.")
    return chains, label, saved_at
