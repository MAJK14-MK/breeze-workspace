"""Safe reading and editing of .streamlit/secrets.toml (Step 36). It exists so that today's Breeze session key can be written into the file WITHOUT hand-editing it, and without any chance of damaging the rest of it
(your API key, API secret, Hugging Face token, the workspace password's hash ...).

  names(path)                       the names of the keys in the file (never their values)
  get_value(path, key)              one value, or None
  set_value(path, key, value, backup_path=None)
                                    replace the key's value on its own line (or add the key if it is missing) and nothing else

WHAT set_value GUARANTEES
  * Every other byte of the file is kept: comments, blank lines, order, the line endings (Windows CR LF stays CR LF) and a byte-order mark.
  * The file must parse as TOML before the change (a file that is already broken is refused, not 'repaired'), and after the change the result is parsed again: the key must hold the new value and EVERY OTHER
    value must be exactly what it was. If any of that fails nothing is written.
  * The new file is written to a temporary file next to it and moved into place in one step (a crash can not leave a half-written secrets file); it is read back and checked once more, and the original is put
    back if that check fails.
  * One backup of the previous version is kept at `backup_path` (overwritten each time, so old keys do not pile up). Put it somewhere git ignores, for example data/backups/secrets/.
  * A value is a string of 4 to 512 characters with no spaces or control characters. Messages and errors NEVER contain a value, old or new.
A key that is missing is added before the first [table] heading (so it stays a top-level key); if it can not be added without changing the meaning of the file the change is refused.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

try:
    import tomllib
except ImportError:                                                  # Python older than 3.11
    tomllib = None

MIN_LEN, MAX_LEN = 4, 512
BOM = b"\xef\xbb\xbf"


class SecretsError(Exception):
    """The secrets file could not be read or changed. The message never contains a secret."""


def _need_toml():
    if tomllib is None:
        raise SecretsError("this needs Python 3.11 or newer (the tomllib module).")


def _read(path) -> tuple:
    """(raw bytes, text without a BOM, had_bom)."""
    p = Path(path)
    if not p.exists():
        raise SecretsError(f"{p} does not exist.")
    raw = p.read_bytes()
    bom = raw.startswith(BOM)
    try:
        text = (raw[len(BOM):] if bom else raw).decode("utf-8")
    except UnicodeDecodeError:
        raise SecretsError(f"{p.name} is not valid UTF-8 text.")
    return raw, text, bom


def _parse(text: str, what: str) -> dict:
    _need_toml()
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise SecretsError(f"{what} is not valid TOML ({str(e)[:80]}).")


def _walk(d: dict, prefix: str = ""):
    for k, v in d.items():
        name = f"{prefix}{k}"
        if isinstance(v, dict):
            yield from _walk(v, name + ".")
        else:
            yield name, v


def names(path) -> list:
    """The key names of the file, as 'KEY' or 'table.KEY', sorted. Values are never returned."""
    _, text, _ = _read(path)
    return sorted(n for n, _ in _walk(_parse(text, "the secrets file")))


def _find(d: dict, key: str):
    """The value of `key`: top level first, then inside any table. (True, value) or (False, None)."""
    if key in d and not isinstance(d[key], dict):
        return True, d[key]
    for v in d.values():
        if isinstance(v, dict):
            ok, val = _find(v, key)
            if ok:
                return True, val
    return False, None


def get_value(path, key: str):
    """The value of `key` (a string), or None when the file does not have it."""
    _, text, _ = _read(path)
    ok, val = _find(_parse(text, "the secrets file"), key)
    return val if ok else None


def _without(d: dict, key: str) -> dict:
    return {k: (_without(v, key) if isinstance(v, dict) else v) for k, v in d.items() if k != key or isinstance(v, dict)}


def check_value(value) -> str:
    """The value as a string, or SecretsError saying (without quoting it) what is wrong."""
    if not isinstance(value, str):
        raise SecretsError("the value must be text.")
    if not (MIN_LEN <= len(value) <= MAX_LEN):
        raise SecretsError(f"the value must be {MIN_LEN} to {MAX_LEN} characters long (it is {len(value)}).")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise SecretsError("the value must not contain spaces or control characters.")
    return value


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)                      # a TOML basic string: JSON's escapes (\\, \", \uXXXX) are TOML's


def _line_pattern(key: str):
    k = re.escape(key)
    return re.compile(rf"^(?P<head>[ \t]*(?:{k}|\"{k}\"|'{k}')[ \t]*=[ \t]*)(?:\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*')(?P<tail>[ \t]*(?:#.*)?)$")


def _split_eol(line: str) -> tuple:
    for eol in ("\r\n", "\n", "\r"):
        if line.endswith(eol):
            return line[:-len(eol)], eol
    return line, ""


def _build(text: str, key: str, value: str) -> tuple:
    """(new text, 'replaced' | 'inserted'). Raises SecretsError when the key's line is ambiguous."""
    lines = text.splitlines(keepends=True)
    pat = _line_pattern(key)
    hits = [i for i, ln in enumerate(lines) if pat.match(_split_eol(ln)[0])]
    if len(hits) > 1:
        raise SecretsError(f"the key {key} appears more than once in the file; fix that by hand first.")
    if hits:
        i = hits[0]
        body, eol = _split_eol(lines[i])
        m = pat.match(body)
        lines[i] = f"{m.group('head')}{_toml_string(value)}{m.group('tail')}{eol}"
        return "".join(lines), "replaced"
    eol = next((_split_eol(ln)[1] for ln in lines if _split_eol(ln)[1]), "\n")
    new_line = f"{key} = {_toml_string(value)}{eol}"
    at = next((i for i, ln in enumerate(lines) if _split_eol(ln)[0].lstrip().startswith("[")), None)
    if at is None:
        if lines and not _split_eol(lines[-1])[1]:
            lines[-1] = lines[-1] + eol
        lines.append(new_line)
    else:
        lines.insert(at, new_line)
    return "".join(lines), "inserted"


def set_value(path, key: str, value: str, backup_path=None) -> dict:
    """Set `key` to `value` in the file. Returns {'action': 'replaced' | 'inserted' | 'unchanged', 'backup': path or None}. See the module text for what is guaranteed."""
    _need_toml()
    value = check_value(value)
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", key or ""):
        raise SecretsError("the key name may only contain letters, digits, underscores and hyphens.")
    p = Path(path)
    raw, text, bom = _read(p)
    old = _parse(text, "the secrets file")
    ok, current = _find(old, key)
    if ok and current == value and isinstance(current, str):
        return {"action": "unchanged", "backup": None}
    new_text, action = _build(text, key, value)
    new = _parse(new_text, "the result of the change")
    found, got = _find(new, key)
    if not (found and got == value):
        raise SecretsError("the change would not have stored the value correctly, so nothing was written.")
    if _without(old, key) != _without(new, key):
        raise SecretsError("the change would have altered another value in the file, so nothing was written.")
    new_raw = (BOM if bom else b"") + new_text.encode("utf-8")
    backup = None
    if backup_path is not None:
        backup = Path(backup_path)
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(raw)
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_bytes(new_raw)
        os.replace(tmp, p)
    except OSError as e:
        raise SecretsError(f"the file could not be written ({type(e).__name__}).")
    finally:
        if tmp.exists():
            tmp.unlink()
    try:
        _, back_text, _ = _read(p)
        again = _parse(back_text, "the written file")
        f2, v2 = _find(again, key)
        good = f2 and v2 == value and _without(old, key) == _without(again, key)
    except SecretsError:
        good = False
    if not good:
        p.write_bytes(raw)
        raise SecretsError("the written file did not check out, so the original was put back.")
    return {"action": action, "backup": backup}
