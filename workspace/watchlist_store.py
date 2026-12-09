"""Named watchlists kept in a small JSON file (data/workspace/watchlists.json). No Streamlit calls here.

  {"version": 1, "active": "Default", "lists": {"Default": ["NIFTY", "RELIANCE"], "Banks": ["HDFCBANK", "SBIN"]}}

Rules: symbols are NSE symbols in capitals; a list holds each symbol once, in the order it was added; the last list can not be deleted;
a symbol is accepted only when it is in the universe (an instrument that has daily candles). The file is replaced atomically, and a
damaged file is moved aside (watchlists.json.bad) so a fresh default list can be used without losing the old text.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

VERSION = 1
MAX_LISTS = 20
MAX_SYMBOLS = 300
DEFAULT_NAME = "Default"
SEED = ("NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "SBIN")
_SPLIT = re.compile(r"[,\s;]+")


@dataclass
class Watchlists:
    lists: dict = field(default_factory=dict)
    active: str = DEFAULT_NAME

    def symbols(self, name: str | None = None) -> list:
        return list(self.lists.get(name or self.active, []))


def seed_list(valid) -> list:
    valid = set(valid)
    return [s for s in SEED if s in valid]


def parse_symbols(text: str) -> list:
    """'reliance, tcs  sbin' -> ['RELIANCE', 'TCS', 'SBIN'] (capitals, no empties, order kept, no repeats)."""
    seen, out = set(), []
    for part in _SPLIT.split(text or ""):
        s = part.strip().upper()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def load(path, valid=()) -> tuple:
    """(Watchlists, warnings). Symbols not in `valid` are dropped (when valid is given) and reported. Never raises."""
    path = Path(path)
    warnings = []
    wl = None
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            lists = raw["lists"]
            if not isinstance(lists, dict) or not lists:
                raise ValueError("no lists")
            clean = {}
            for name, syms in lists.items():
                if not isinstance(name, str) or not name.strip() or not isinstance(syms, list):
                    raise ValueError("bad list")
                clean[name.strip()] = parse_symbols(" ".join(str(s) for s in syms))[:MAX_SYMBOLS]
            active = raw.get("active") if raw.get("active") in clean else next(iter(clean))
            wl = Watchlists(clean, active)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            bad = path.with_name(path.name + ".bad")
            try:
                os.replace(path, bad)
                warnings.append(f"The watchlist file could not be read, so it was moved to {bad.name} and a new default list was started.")
            except OSError:
                warnings.append("The watchlist file could not be read; a new default list is used.")
    if wl is None:
        wl = Watchlists({DEFAULT_NAME: seed_list(valid) if valid else []}, DEFAULT_NAME)
    valid = set(valid)
    if valid:
        for name, syms in wl.lists.items():
            keep = [s for s in syms if s in valid]
            if len(keep) != len(syms):
                warnings.append(f"{', '.join(s for s in syms if s not in valid)} left list '{name}': no daily candles for it in the snapshot.")
                wl.lists[name] = keep
    return wl, warnings


def save(path, wl: Watchlists) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": VERSION, "active": wl.active, "lists": wl.lists}, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return path


def add_symbols(wl: Watchlists, text: str, valid, name: str | None = None) -> dict:
    """Add the symbols in `text` to a list. Returns {'added', 'present', 'unknown', 'full'}; nothing is added when it would pass MAX_SYMBOLS."""
    name = name or wl.active
    cur = wl.lists.setdefault(name, [])
    valid = set(valid)
    res = {"added": [], "present": [], "unknown": [], "full": False}
    for s in parse_symbols(text):
        if s in cur:
            res["present"].append(s)
        elif s not in valid:
            res["unknown"].append(s)
        elif len(cur) >= MAX_SYMBOLS:
            res["full"] = True
        else:
            cur.append(s)
            res["added"].append(s)
    return res


def remove_symbols(wl: Watchlists, symbols, name: str | None = None) -> list:
    name = name or wl.active
    cur = wl.lists.get(name, [])
    gone = [s for s in symbols if s in cur]
    wl.lists[name] = [s for s in cur if s not in set(symbols)]
    return gone


def create_list(wl: Watchlists, name: str) -> tuple:
    """(ok, message). The new list becomes the active one."""
    name = (name or "").strip()
    if not name:
        return False, "Give the list a name."
    if len(name) > 40:
        return False, "Use a shorter name (40 characters at most)."
    if name in wl.lists:
        return False, f"A list called '{name}' already exists."
    if len(wl.lists) >= MAX_LISTS:
        return False, f"You can keep {MAX_LISTS} lists at most."
    wl.lists[name] = []
    wl.active = name
    return True, f"Created '{name}'."


def delete_list(wl: Watchlists, name: str) -> tuple:
    if name not in wl.lists:
        return False, "There is no such list."
    if len(wl.lists) == 1:
        return False, "The last list can not be deleted."
    del wl.lists[name]
    if wl.active == name:
        wl.active = next(iter(wl.lists))
    return True, f"Deleted '{name}'."
