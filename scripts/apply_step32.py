"""Apply Step 32: make scripts/intraday.py log in through scripts/breeze_factory.py by default (one line). Makes no Breeze call, needs no secrets, does not touch your database.

  scripts/intraday.py     the default of --client-factory becomes  breeze_factory:make   (you can still pass your own --client-factory)

SAFE BY DESIGN: it checks that the line it changes exists exactly once and that scripts/breeze_factory.py is there; if not it changes NOTHING and says what it found. It keeps a copy of the file in
data/backups/step32/, checks that the result compiles, works on Windows line endings and can be run twice.

Run:  python scripts/apply_step32.py
"""
import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
args = ap.parse_args()
ROOT = Path(args.root)
OLD = 'ap.add_argument("--client-factory", default=None)'
NEW = 'ap.add_argument("--client-factory", default="breeze_factory:make")'
target, factory = ROOT / "scripts" / "intraday.py", ROOT / "scripts" / "breeze_factory.py"

problems = []
if not factory.exists():
    problems.append("scripts/breeze_factory.py is not there: extract the Step 32 zip into the project folder first.")
if not target.exists():
    problems.append(f"scripts/intraday.py was not found in {ROOT}.")
text = crlf = None
if target.exists():
    raw = target.read_bytes().decode("utf-8-sig")
    crlf, text = "\r\n" in raw, raw.replace("\r\n", "\n")
    if NEW in text:
        print("Already applied. Nothing to do.")
        raise SystemExit(0)
    n = text.count(OLD)
    if n != 1:
        problems.append(f"scripts/intraday.py: the line  {OLD}  was {'not found' if n == 0 else f'found {n} times, not once'}. "
                        "Run the poller with  --client-factory breeze_factory:make  instead (nothing needs changing).")
if problems:
    print("STOP. Nothing was changed.\n")
    for p in problems:
        print(" -", p)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)
new_text = text.replace(OLD, NEW)
try:
    compile(new_text, "scripts/intraday.py", "exec")
except SyntaxError as e:
    print("STOP. Nothing was changed.\n")
    print(f" - scripts/intraday.py: the result would not be valid Python ({e.msg}, line {e.lineno}).")
    print("\nPaste this message into the chat.")
    raise SystemExit(1)
backup = ROOT / "data" / "backups" / "step32"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
(backup / f"intraday.py.{stamp}.bak").write_bytes(target.read_bytes())
tmp = target.with_name("intraday.py.tmp")
tmp.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode("utf-8"))
os.replace(tmp, target)
print(f"Changed scripts/intraday.py  (copy kept in data/backups/step32/intraday.py.{stamp}.bak)")
print("\nDone. Next: python scripts/test_breeze_factory_offline.py   then   python scripts/intraday.py probe")
