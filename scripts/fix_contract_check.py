"""Fix one check in scripts/test_evidence_offline.py. Touches nothing else, makes no Breeze calls and does not touch your database.

WHAT WAS WRONG. The first contract check asked the Step 18 module core/signals.py for a name called SIGNAL_COLUMNS. In your real project that name lives in core/screener.py
(signals.py builds its LOG_COLUMNS from it). My test copy of signals.py had it in the wrong place, so the check passed there and failed on your machine. Your code is fine.
The check now looks for SIGNAL_COLUMNS in screener.py, where it really is.

SAFE BY DESIGN: it changes nothing unless the old text is found exactly once, keeps a copy in data/backups/, works on Windows line endings and can be run twice.

Run:  python scripts/fix_contract_check.py
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
args = ap.parse_args()
ROOT = Path(args.root)
REL = "scripts/test_evidence_offline.py"
OLD = 'all(hasattr(SG, n) for n in ("read_log", "append_day", "LOG_COLUMNS", "SIGNAL_COLUMNS"))'
NEW = 'all(hasattr(SG, n) for n in ("read_log", "append_day", "LOG_COLUMNS")) and hasattr(screener, "SIGNAL_COLUMNS")'

p = ROOT / REL
if not p.exists():
    raise SystemExit(f"STOP: {REL} not found in {ROOT}.")
raw = p.read_bytes().decode("utf-8-sig")
crlf = "\r\n" in raw
text = raw.replace("\r\n", "\n")
if NEW in text:
    print("Already fixed. Nothing to do.")
    raise SystemExit(0)
n = text.count(OLD)
if n != 1:
    raise SystemExit(f"STOP: expected to find the old check exactly once in {REL} but found it {n} times. Nothing was changed. Paste this message into the chat.")
new_text = text.replace(OLD, NEW)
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
print("Next: python scripts/test_evidence_offline.py   (expect: All 181 checks passed.)")
