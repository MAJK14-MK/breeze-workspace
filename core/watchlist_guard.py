"""Safety copies of the watchlists file (Step 37). Your lists live in ONE file, data/workspace/watchlists.json; they never expire (nothing in the workspace deletes them) but a mistake, a bug or a damaged
file could lose them. This module keeps the previous versions beside it so that nothing you built can be lost for good:

  data/workspace/watchlist_backups/watchlists_YYYYMMDD_HHMMSS_ffffff.json     the file as it was BEFORE a change, newest 40 kept

backup(path)           copy the file as it is now (not when it is missing or empty, and not when it is identical to the newest copy); prune to the newest `keep`
list_backups(path)     the copies, newest first
restore(path, name)    put a copy back (the current file is backed up first, the copy must be readable JSON, the swap is atomic)
status(path)           what the file looks like: exists, size, modified, valid JSON, list names with their symbol counts when the layout is the usual {'lists': {name: [symbols]}}, number of copies
label(name)            '13 Dec 2026 10:15:00' for a copy's name
describe_backups(path) '1. 13 Dec 2026 10:15:30 · 2 lists, 9 symbols' for each copy, newest first (what the Restore menu shows)

It reads and copies bytes only. It does not know or care how the lists are laid out inside the file, so it can not damage them.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

KEEP = 40
BACKUP_DIRNAME = "watchlist_backups"
NAME_RE = re.compile(r"^watchlists_(\d{8})_(\d{6})_(\d{6})\.json$")


class GuardError(Exception):
    """A copy could not be restored. The message says why."""


def backup_dir(path) -> Path:
    return Path(path).parent / BACKUP_DIRNAME


def list_backups(path) -> list:
    d = backup_dir(path)
    files = [p for p in d.iterdir() if p.is_file() and NAME_RE.match(p.name)] if d.is_dir() else []
    return sorted(files, key=lambda p: p.name, reverse=True)


def _digest(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _write_atomic(dest: Path, data: bytes):
    tmp = dest.with_name(dest.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def backup(path, keep: int = KEEP, now=None):
    """Copy the file as it is now. Returns the copy's path, or None when there was nothing to copy (no file, an empty file) or the newest copy is already identical."""
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError:
        return None
    if not data.strip():
        return None
    existing = list_backups(p)
    if existing:
        try:
            if _digest(existing[0].read_bytes()) == _digest(data):
                return None
        except OSError:
            pass
    d = backup_dir(p)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"watchlists_{(now or datetime.now()).strftime('%Y%m%d_%H%M%S_%f')}.json"
    _write_atomic(dest, data)
    for old in list_backups(p)[max(int(keep), 1):]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


def restore(path, name: str, keep: int = KEEP, now=None) -> Path:
    """Put the copy called `name` back as the watchlists file. The current file is backed up first. Raises GuardError for a name that is not a copy's, a copy that is gone, or one that is not readable JSON."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise GuardError("that is not the name of a saved version.")
    src = backup_dir(path) / name
    if not src.is_file():
        raise GuardError("that saved version no longer exists.")
    data = src.read_bytes()
    try:
        json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise GuardError("that saved version is not readable, so nothing was restored.")
    backup(path, keep, now)
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(dest, data)
    return src


def label(name: str) -> str:
    m = NAME_RE.match(name or "")
    if not m:
        return str(name)
    try:
        return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").strftime("%d %b %Y %H:%M:%S")
    except ValueError:
        return str(name)


def summary(path, name: str) -> str:
    """A few words about a copy so that versions made seconds apart can be told apart: '2 lists, 9 symbols' when the file has the usual layout ({'lists': {name: [symbols]}}), else its size, or 'not readable'."""
    try:
        data = (backup_dir(path) / name).read_bytes()
        obj = json.loads(data.decode("utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return "not readable"
    lists = obj.get("lists") if isinstance(obj, dict) else None
    if isinstance(lists, dict) and all(isinstance(v, (list, tuple)) for v in lists.values()):
        n, s = len(lists), sum(len(v) for v in lists.values())
        return f"{n} list{'' if n == 1 else 's'}, {s} symbol{'' if s == 1 else 's'}"
    return f"{len(data):,} bytes"


def describe_backups(path) -> list:
    """[(name, text)] newest first, the text being '1. 13 Dec 2026 10:15:30 · 2 lists, 9 symbols' (the number is the position, 1 = newest, so two copies made in the same second never look alike)."""
    return [(c.name, f"{i}. {label(c.name)} · {summary(path, c.name)}") for i, c in enumerate(list_backups(path), 1)]


def status(path) -> dict:
    p = Path(path)
    out = {"path": str(p), "exists": p.is_file(), "size": None, "modified": None, "valid_json": None, "lists": None, "backups": len(list_backups(p))}
    if not out["exists"]:
        return out
    st = p.stat()
    out["size"], out["modified"] = st.st_size, datetime.fromtimestamp(st.st_mtime)
    try:
        obj = json.loads(p.read_bytes().decode("utf-8-sig"))
        out["valid_json"] = True
    except (ValueError, UnicodeDecodeError):
        out["valid_json"] = False
        return out
    lists = obj.get("lists") if isinstance(obj, dict) else None
    if isinstance(lists, dict):
        out["lists"] = {str(k): (len(v) if isinstance(v, (list, tuple)) else None) for k, v in lists.items()}
    return out
