"""Fix scripts/test_backup_offline.py on Windows. Touches that one file only, makes no Breeze calls and does not touch your database or your real files.

WHAT WAS WRONG. On Windows, Path.write_text turns every "\\n" into "\\r\\n". The backup test creates small files and then compares their contents byte for byte
(for example b"NIFTY\\nCNXBAN\\n"), so on Windows the comparison failed. The backup tool itself reads and stores raw bytes, so it was never affected: a config file with
Windows line endings is backed up and restored exactly as it is. The fix makes the TEST write its files exactly as given. It does not change the tool.

SAFE BY DESIGN: it changes nothing unless the expected text is found exactly once, keeps a copy in data/backups/, works on Windows line endings and can be run twice.

Run:  python scripts/fix_backup_test_newlines.py
"""
import argparse
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
args = ap.parse_args()
ROOT = Path(args.root)
REL = "scripts/test_backup_offline.py"
ANCHOR = "passed = 0\ndef check(name, cond):\n"
INSERT = '''# Windows' Path.write_text turns "\\n" into "\\r\\n". These tests compare file contents byte for byte, so every file they create is written exactly as given.
def _exact_write_text(self, data, encoding=None, errors=None, newline=None):
    return self.write_bytes(data.encode(encoding or "utf-8", errors or "strict"))
Path.write_text = _exact_write_text

'''
DONE = "Path.write_text = _exact_write_text"

p = ROOT / REL
if not p.exists():
    raise SystemExit(f"STOP: {REL} not found in {ROOT}.")
raw = p.read_bytes().decode("utf-8-sig")
crlf = "\r\n" in raw
text = raw.replace("\r\n", "\n")
if DONE in text:
    print("Already fixed. Nothing to do.")
    raise SystemExit(0)
n = text.count(ANCHOR)
if n != 1:
    raise SystemExit(f"STOP: expected to find the start of the check helper exactly once in {REL} but found it {n} times. Nothing was changed. Paste this message into the chat.")
if "from pathlib import Path" not in text.split(ANCHOR)[0]:
    raise SystemExit(f"STOP: {REL} does not import Path before the check helper, so the fix would not work. Nothing was changed. Paste this message into the chat.")
new_text = text.replace(ANCHOR, INSERT + ANCHOR)
try:
    compile(new_text, REL, "exec")
except SyntaxError as e:
    raise SystemExit(f"STOP: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
backup = ROOT / "data" / "backups"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
(backup / f"{p.name}.{stamp}.bak").write_bytes(p.read_bytes())
p.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
print(f"Changed {REL}  (copy kept in data/backups/{p.name}.{stamp}.bak)")
print("Next: python scripts/test_backup_offline.py   (expect: All 79 checks passed.)")
