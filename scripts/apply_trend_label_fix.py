"""Add the two missing trend labels, turning_up and turning_down, to core/indicators.py. Makes no Breeze calls.

WHY. Your 20 Nov indicator file had 28 rows that were above all three averages (EMA 20, 50 and 200) with ADX of 20 or
more, yet were labelled 'range', because the 50-day average was still just under the 200-day one after a sharp rally.
NIFTY itself was one of them. The mirror case, below all three with the 50 above the 200, had 4 rows. The new labels:

  turning_up    close above EMA 20, EMA 50 and EMA 200, ADX 20 or more, and EMA 50 not above EMA 200
                (once EMA 50 is above EMA 200 the label becomes 'up' or 'strong_up' as before)
  turning_down  close below all three, ADX 20 or more, and EMA 50 not below EMA 200

Nothing else changes: every row that was labelled anything but 'range' keeps its label, and every 'range' row that is not
one of these cases stays 'range'.

WHAT IT CHANGES (and only this)
  core/indicators.py                the trend_state rule, and its entry in STATE_RULES
  scripts/test_indicators_offline.py   the list of allowed trend labels in the full-size check (optional: if that line is not
                                       found it only tells you; the indicator fix does not depend on it)

SAFE BY DESIGN: it checks that the text it expects is really there, changes nothing at all if core/indicators.py does not
match, keeps a copy of every file it changes in data/backups/, works on Windows line endings, and can be run twice.

Run:  python scripts/apply_trend_label_fix.py
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
args = ap.parse_args()
ROOT = Path(args.root)

REQUIRED = [
    ("core/indicators.py",
     '    "trend_state": "strong_up: close>ema_20>ema_50>ema_200 and adx_14>=25 | up: close>ema_50>ema_200 and adx_14>=20 | "\n'
     '                   "strong_down / down: the mirror | range: anything else, including every day with adx_14<20 | n/a: ema_200 or adx_14 missing",\n',
     '    "trend_state": "strong_up: close>ema_20>ema_50>ema_200 and adx_14>=25 | up: close>ema_50>ema_200 and adx_14>=20 | "\n'
     '                   "turning_up: close above all three averages, adx_14>=20 and ema_50 not above ema_200 | "\n'
     '                   "strong_down / down / turning_down: the mirror | range: anything else, including every day with adx_14<20 | "\n'
     '                   "n/a: ema_200 or adx_14 missing",\n'),
    ("core/indicators.py",
     '    out["trend_state"] = np.select([~have, s_up, up, s_dn, dn], ["n/a", "strong_up", "up", "strong_down", "down"], "range")\n',
     '    with np.errstate(invalid="ignore"):\n'
     '        t_up = (c > e20) & (c > e50) & (c > e200) & (adx_v >= 20)\n'
     '        t_dn = (c < e20) & (c < e50) & (c < e200) & (adx_v >= 20)\n'
     '    out["trend_state"] = np.select([~have, s_up, up, t_up, s_dn, dn, t_dn],\n'
     '                                   ["n/a", "strong_up", "up", "turning_up", "strong_down", "down", "turning_down"], "range")\n'),
]
OPTIONAL = [
    ("scripts/test_indicators_offline.py",
     '{"n/a", "strong_up", "up", "strong_down", "down", "range"}',
     '{"n/a", "strong_up", "up", "turning_up", "strong_down", "down", "turning_down", "range"}'),
]


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


texts, crlf, plan, problems, notes = {}, {}, [], [], []
for rel, old, new in REQUIRED + OPTIONAL:
    optional = (rel, old, new) in OPTIONAL
    p = ROOT / rel
    if not p.exists():
        (notes if optional else problems).append(f"{rel} not found in {ROOT}.")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t and old not in t:
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        what = f"{rel}: the expected text {'was not found' if t.count(old) == 0 else 'appears ' + str(t.count(old)) + ' times, not once'}:\n      {old.strip().splitlines()[0][:110]}"
        (notes if optional else problems).append(what)
for rel in sorted({r for r, state in plan if state == "will change"}):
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

changed = sorted({rel for rel, state in plan if state == "will change"})
if not changed:
    print("Already applied. Nothing to do.")
    for x in notes:
        print(" -", x)
    raise SystemExit(0)
backup = ROOT / "data" / "backups"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
for rel in changed:
    p = ROOT / rel
    (backup / f"{Path(rel).name}.{stamp}.bak").write_bytes(p.read_bytes())
    text = texts[rel].replace("\n", "\r\n") if crlf[rel] else texts[rel]
    p.write_bytes(text.encode("utf-8"))
    print(f"Changed {rel}  (copy kept in data/backups/{Path(rel).name}.{stamp}.bak)")
for x in notes:
    print("NOTE:", x)
    if "test_indicators_offline" in x:
        print("      Open scripts/test_indicators_offline.py, find the line that contains  {\"n/a\", \"strong_up\", \"up\", \"strong_down\", \"down\", \"range\"}")
        print("      and add \"turning_up\" and \"turning_down\" to that set, or the full-size label check in that test can fail.")
print("\nDone. Next: python scripts/test_indicators_offline.py   (expect: All 142 checks passed.)")
