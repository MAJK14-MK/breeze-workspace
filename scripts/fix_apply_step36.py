"""Repairs scripts/apply_step36.py so that it recognises the menu line the way YOUR workspace/main.py has it: indented, inside a try/except TypeError block (a fallback for older Streamlit versions):

        try:
            nav_bar = st.navigation(pages, position="top")
        except TypeError:          # an older Streamlit without a top navigation bar
            nav_bar = st.navigation(pages)

The patcher looked for that line with NO indentation, so it stopped ("was not found") and changed nothing. After this repair it finds the line at any indentation, replaces ONLY that call with
theme.navigation(st, pages, position="top") and keeps the indentation, the try and the except exactly as they are (so an old Streamlit still falls back to the plain menu as before).

Safe by design: it refuses (changing nothing) unless both lines it edits exist exactly once; keeps a copy of the patcher in data/backups/step36/; checks the result compiles; keeps the file's line endings;
can be run twice.   Run:  python scripts/fix_apply_step36.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "scripts" / "apply_step36.py"

OLD_RE = "NAV_RE = re.compile(r'(?m)^nav_bar = st\\.navigation\\(pages, position=\"top\"\\)[ \\t]*$')\n"
NEW_RE = "NAV_RE = re.compile(r'(?m)^(?P<indent>[ \\t]*)nav_bar = st\\.navigation\\(pages, position=\"top\"\\)[ \\t]*$')      # at any indentation (it may sit inside a try block)\n"
OLD_SUB = "    t = NAV_RE.sub('nav_bar = theme.navigation(st, pages, position=\"top\")', t, count=1)\n"
NEW_SUB = "    t = NAV_RE.sub(lambda m: m.group('indent') + 'nav_bar = theme.navigation(st, pages, position=\"top\")', t, count=1)\n"


def main() -> int:
    if not TARGET.exists():
        print(f"STOP. {TARGET} was not found. Run this from the project folder.")
        return 1
    raw = TARGET.read_bytes().decode("utf-8-sig")
    crlf = "\r\n" in raw
    t = raw.replace("\r\n", "\n")
    if "(?P<indent>[ \\t]*)nav_bar" in t:
        print("Already applied.")
        return 0
    if t.count(OLD_RE) != 1 or t.count(OLD_SUB) != 1:
        print("STOP. Nothing was changed: the two lines this script edits (the NAV_RE pattern and the NAV_RE.sub call) were not each found exactly once in scripts/apply_step36.py. Paste this message to the chat.")
        return 1
    new = t.replace(OLD_RE, NEW_RE).replace(OLD_SUB, NEW_SUB)
    try:
        compile(new, str(TARGET), "exec")
    except SyntaxError as e:
        print(f"STOP. Nothing was changed: the result would not be valid Python ({e.msg}, line {e.lineno}).")
        return 1
    backup = ROOT / "data" / "backups" / "step36"
    backup.mkdir(parents=True, exist_ok=True)
    (backup / "apply_step36.py.before_fix.bak").write_bytes(TARGET.read_bytes())
    tmp = TARGET.with_name(TARGET.name + ".tmp")
    tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    os.replace(tmp, TARGET)
    print("Changed scripts/apply_step36.py (original kept in data/backups/step36/)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
