"""Repairs scripts/test_watchlist_guard_offline.py for Windows (the safety-copy code itself is not touched).

THE PROBLEM. The test writes small JSON files with Path.write_text() and then compares the FILE SIZE with the length of the text it wrote (the 'STATUS DESCRIBES THE FILE' check, and later the 'LIST shows ... bytes'
check). On Windows write_text turns every newline into TWO bytes (CR LF), so the file is a few bytes larger than the text and the comparison fails although nothing is wrong. On Linux the sizes agree, which is why it
passed where I tested it first.

THE FIX. The test now writes every file it makes with plain newlines on every system (one line added after its two import lines). Nothing else in the test changes.

Safe by design: refuses (changing nothing) unless the two import lines it anchors on exist exactly once; keeps a copy of the test in data/backups/step37/; checks the result compiles; keeps the file's line endings;
can be run twice.   Run:  python scripts/fix_guard_test.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST = ROOT / "scripts" / "test_watchlist_guard_offline.py"
ANCHOR = "from core import watchlist_guard as G\nimport watchlist_tools as T\n"
MARK = "_write_text_lf"
BLOCK = '''
_write_text_original = Path.write_text
def _write_text_lf(self, data, encoding="utf-8", errors=None, newline=None):
    """This test compares file sizes and bytes, so every file it writes uses plain \\\\n line ends on every system (Windows would otherwise turn each newline into two bytes)."""
    return _write_text_original(self, data, encoding=encoding, errors=errors, newline="\\n")
Path.write_text = _write_text_lf
'''


def main() -> int:
    if not TEST.exists():
        print(f"STOP. {TEST} was not found. Run this from the project folder.")
        return 1
    raw = TEST.read_bytes().decode("utf-8-sig")
    crlf = "\r\n" in raw
    t = raw.replace("\r\n", "\n")
    if MARK in t:
        print("Already applied.")
        return 0
    if t.count(ANCHOR) != 1:
        print("STOP. Nothing was changed: the two import lines  from core import watchlist_guard as G  /  import watchlist_tools as T  were not found exactly once (together) in scripts/test_watchlist_guard_offline.py. Paste this message to the chat.")
        return 1
    new = t.replace(ANCHOR, ANCHOR + BLOCK)
    try:
        compile(new, str(TEST), "exec")
    except SyntaxError as e:
        print(f"STOP. Nothing was changed: the result would not be valid Python ({e.msg}, line {e.lineno}).")
        return 1
    backup = ROOT / "data" / "backups" / "step37"
    backup.mkdir(parents=True, exist_ok=True)
    (backup / "test_watchlist_guard_offline.py.before_fix.bak").write_bytes(TEST.read_bytes())
    tmp = TEST.with_name(TEST.name + ".tmp")
    tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    os.replace(tmp, TEST)
    print("Changed scripts/test_watchlist_guard_offline.py (original kept in data/backups/step37/)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
