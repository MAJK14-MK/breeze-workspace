"""Fix for scripts/test_watchlist_panel_offline.py on Windows. Makes no Breeze call, reads no secret, touches nothing except that one test file (and keeps a backup of it).

THE PROBLEM. The test builds a temporary folder whose name comes from the Python dictionary it is testing, for example  panel_{'wl_panel': 'Compact'} . Windows does not allow  :  '  {  }  and some other
characters in a folder name, so the test stopped with  NotADirectoryError: [WinError 267]  before it could test anything. (Linux allows them, which is why it was not seen there.) The Watchlist page itself
is not involved.

THE FIX. The helper  new_data(name)  of the test now turns every character that is not a letter, a digit, an underscore, a dot or a hyphen into an underscore before it makes the folder. Nothing else changes.

SAFE BY DESIGN: it changes NOTHING unless it finds exactly one  def new_data(...):  line; it keeps a copy in data/backups/step38/; it checks the result compiles; it keeps Windows line endings; and a second
run says 'Already applied'.

Run:  python scripts/fix_panel_test.py
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "scripts" / "test_watchlist_panel_offline.py"
MARK = "# windows-safe folder name (fix_panel_test.py)"
DEF_RE = re.compile(r"(?m)^def new_data\((?P<first>\w+)(?P<rest>[^)]*)\):[ \t]*\n")

if not TARGET.exists():
    print(f"STOP. Nothing was changed: {TARGET} was not found.")
    sys.exit(1)
raw = TARGET.read_bytes().decode("utf-8-sig")
crlf = "\r\n" in raw
text = raw.replace("\r\n", "\n")
if MARK in text:
    print("Already applied. Nothing to do.")
    sys.exit(0)
found = DEF_RE.findall(text)
if len(found) != 1:
    print(f"STOP. Nothing was changed: the line  def new_data(...):  was {'not found' if not found else f'found {len(found)} times, not once'} in scripts/test_watchlist_panel_offline.py.")
    print("Paste this message into the chat.")
    sys.exit(1)
m = DEF_RE.search(text)
param = m.group("first")
insert = f'    {param} = __import__("re").sub(r"[^A-Za-z0-9_.-]", "_", str({param})).strip(". ") or "x"      {MARK}\n'
new_text = text[:m.end()] + insert + text[m.end():]
try:
    compile(new_text, str(TARGET), "exec")
except SyntaxError as e:
    print(f"STOP. Nothing was changed: the result would not be valid Python ({e.msg}, line {e.lineno}).")
    print("Paste this message into the chat.")
    sys.exit(1)
backup = ROOT / "data" / "backups" / "step38"
backup.mkdir(parents=True, exist_ok=True)
(backup / "test_watchlist_panel_offline.py.before_fix.bak").write_bytes(TARGET.read_bytes())
tmp = TARGET.with_name(TARGET.name + ".tmp")
tmp.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
os.replace(tmp, TARGET)
print("Changed scripts/test_watchlist_panel_offline.py (original kept in data/backups/step38/)")
print("Next:  python scripts/test_watchlist_panel_offline.py   (about 3 minutes; expect: All 52 checks passed.)")
