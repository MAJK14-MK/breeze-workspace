"""Apply Step 26: stop the download scripts from recording a 'checked up to' day that the stored data does not support. Makes no Breeze calls, needs no secrets, does not touch your database.

THE BUG. core/history.py (daily candles) and core/fno.py (futures) keep a marker per instrument or contract: 'checked up to this day'. A run fetched candles up to the clock's 'latest finished trading day' and
then wrote THAT day as the marker, even when the data provider had not published that day's candle yet and nothing new was stored. Every later run saw 'checked up to yesterday = up to date' and never fetched the
missing day: the markers ran one day ahead of the data (224 instruments and 447 futures contracts in your database).

THE FIX (six small edits in two files; nothing else changes)
  core/history.py   a new helper, supported_marker(), and update_status() uses it: the marker is never later than the newest 1day candle stored for that instrument. plan_calls() and sync_instrument() also treat a
                    marker that is later than the stored data as 'not checked', so markers already ahead (from the old behaviour) correct themselves on the next run: no separate repair is needed.
  core/fno.py       the same for futures: _set_fut_checked() never writes a marker later than the newest candle stored for THAT contract, and futures_needs_call() no longer trusts a marker the data does not reach.

WHAT IT COSTS. While the provider has not published a day, each run asks again: one call per instrument (about 224 for the cash candles, about 447 for the futures). On a market holiday those calls find nothing.
Before, such a run was silent about it and the day was lost for good. A contract that trades rarely keeps asking each run until it trades. No other behaviour changes.

SAFE BY DESIGN: it first checks that every file it is about to change contains exactly the text it expects, once. If anything does not match it changes NOTHING and tells you which file and which line. It keeps a copy of
each changed file in data/backups/. After writing, it imports the patched modules in a fresh Python; if they no longer import (when they did before) it puts your original files back. Works on Windows line endings and can be run twice.

Run:  python scripts/apply_step26.py            (add --no-import-check to skip the import test)
"""
import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
ap.add_argument("--no-import-check", action="store_true", help="do not import the patched modules afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

HISTORY_HELPER = '''def supported_marker(con, code: str, checked):
    """The 'checked up to' marker a run may record: never later than the newest 1day candle actually stored for this instrument.

    The data provider can lag: the newest finished day may not be published yet. A marker that claims that day anyway makes every later run
    say 'already up to date' and skip it for good. The price of this rule is small: while a day is still unpublished each run asks again
    (one call per instrument), and on a market holiday those calls find nothing."""
    if checked is None:
        return None
    _, newest, _ = get_range(con, code)
    return checked if newest is None or checked <= newest else newest


def update_status(con, code: str, done=None, checked=None) -> None:'''

FNO_HELPERS = '''def _supported_day(con, code, expiry, d):
    """The marker a run may record for a contract: never later than the newest candle stored for THAT contract (see core.history.supported_marker)."""
    if d is None:
        return None
    _, newest, _ = _fut_range(con, code, expiry)
    return d if newest is None or d <= newest else newest


def _marker_supported(con, code, expiry, checked):
    """True when the candles stored for this contract reach the marker. A marker the data does not support (written by the older code, which recorded
    the clock's 'latest finished day' even when the provider had not published it) is not trusted."""
    _, newest, _ = _fut_range(con, code, expiry)
    return newest is not None and newest >= checked


def _set_fut_checked(con, code, expiry, d):
    _write_fut_checked(con, code, expiry, _supported_day(con, code, expiry, d))


def _write_fut_checked(con, code, expiry, d):'''

EDITS = {
    "core/history.py": [
        ("def update_status(con, code: str, done=None, checked=None) -> None:", HISTORY_HELPER),
        ("    checked = cur_checked if checked is None else checked",
         "    checked = cur_checked if checked is None else checked\n    checked = supported_marker(con, code, checked)           # never claim more than the stored candles show"),
        ("elif checked is None or checked < exp:", "elif checked is None or checked < exp or checked > mx:"),
        ("        if checked is None or checked < exp:", "        if checked is None or checked < exp or checked > mx:"),
    ],
    "core/fno.py": [
        ("def _set_fut_checked(con, code, expiry, d):", FNO_HELPERS),
        ("if checked is not None and checked >= exp:", "if checked is not None and checked >= exp and _marker_supported(con, code, expiry, checked):"),
    ],
}
IMPORT_CODE = "import sys; sys.path.insert(0, {root!r}); import core.history, core.fno"
SMOKE_CODE = ("import sys; sys.path.insert(0, {root!r}); import core.history as h, core.fno as f; "
              "assert callable(h.supported_marker) and callable(f._marker_supported) and callable(f._write_fut_checked)")


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def can_import(code: str) -> tuple:
    try:
        r = subprocess.run([sys.executable, "-c", code.format(root=str(ROOT))], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"{type(e).__name__}"
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems, plan, texts, crlf, notes = [], [], {}, {}, []
for rel, edits in EDITS.items():
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} was not found in {ROOT}.")
        continue
    texts[rel], crlf[rel] = read(p)
    for old, new in edits:
        t = texts[rel]
        if new in t:                                # checked first: for some edits the old text is part of the new text
            plan.append((rel, "already applied"))
        elif t.count(old) == 1:
            texts[rel] = t.replace(old, new)
            plan.append((rel, "will change"))
        else:
            first = old.strip().splitlines()[0][:110]
            problems.append(f"{rel}: the expected text {'was not found' if t.count(old) == 0 else 'appears ' + str(t.count(old)) + ' times, not once'}:\n      {first}")
changed = sorted({rel for rel, s in plan if s == "will change"})
for rel in changed:
    try:
        compile(texts[rel], rel, "exec")
    except SyntaxError as e:
        problems.append(f"{rel}: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
if problems:
    print("STOP. Nothing was changed.\n")
    for x in problems:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)
if not changed:
    print("Already applied. Nothing to do.")
    raise SystemExit(0)

baseline_ok, baseline_msg = (True, "") if args.no_import_check else can_import(IMPORT_CODE)
backup = ROOT / "data" / "backups"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
saved = {}
for rel in changed:
    p = ROOT / rel
    saved[rel] = p.read_bytes()
    (backup / f"{Path(rel).name}.{stamp}.bak").write_bytes(saved[rel])
for rel in changed:
    text = texts[rel].replace("\n", "\r\n") if crlf[rel] else texts[rel]
    (ROOT / rel).write_bytes(text.encode("utf-8"))
    print(f"Changed {rel}  (copy kept in data/backups/{Path(rel).name}.{stamp}.bak)")

if args.no_import_check:
    notes.append("the import test was skipped (--no-import-check).")
elif not baseline_ok:
    notes.append(f"the modules could not be imported even BEFORE the change ({baseline_msg}), so the patched ones could not be tested. "
                 "Run this in the same environment you run your scripts in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(SMOKE_CODE)
    if not ok:
        for rel, data in saved.items():
            (ROOT / rel).write_bytes(data)
        print(f"\nSTOP. The patched files could not be imported ({msg}), so your original files were put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the patched modules load and the new functions are there.")
for x in notes:
    print("NOTE:", x)
print("\nDone. Next: python scripts/test_marker_fix_offline.py   (expect: All 62 checks passed.)")
