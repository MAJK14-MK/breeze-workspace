"""Apply the option-chain saving fix to your existing files. Makes no Breeze calls.

What it changes (and only this):
  core/transform.py       one line: how a stale option row is detected. The old line compared a
                          datetime column with a plain date, which pandas 3.1.2 on your machine
                          refuses to do. That crashed the run AFTER the chains had been fetched.
  core/fno.py             run_chains now (a) can save every fetched chain to data/raw_chains/ before
                          processing it, and (b) turns a saving error into a message instead of
                          a crash, so the run goes on to the futures.
  scripts/collect_fno.py  switches the raw saving on for real runs. (Offline tests keep it off, so
                          fake chains never reach data/raw_chains.)

Safe by design: it checks that the text it expects is really there, changes nothing at all if any
file does not match, keeps a copy of every file it changes in data/backups/, and can be run twice.

Run:  python scripts/apply_chain_fix.py
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
args = ap.parse_args()
ROOT = Path(args.root)

EDITS = [
    ("core/transform.py",
     '    out["is_stale"] = ltt.dt.date < snap_date\n',
     '    # A missing trade time counts as stale. This compares datetimes with a Timestamp, never with a\n'
     '    # date object, so it works however pandas hands back the date.\n'
     '    out["is_stale"] = ~(ltt.dt.normalize() >= pd.Timestamp(snap_date))\n'),
    ("core/fno.py",
     "from core import db, master, transform\n",
     "from core import db, master, rawsave, transform\n"),
    ("core/fno.py",
     "def run_chains(client, con, jobs, now: datetime, label: str, max_calls: int | None = None,\n"
     "               progress=None) -> dict:\n",
     "def run_chains(client, con, jobs, now: datetime, label: str, max_calls: int | None = None,\n"
     "               progress=None, save_raw: bool = False) -> dict:\n"),
    ("core/fno.py",
     '    try:\n'
     '        loop()\n'
     '    finally:                      # chains already fetched are saved even if the run is cut short\n'
     '        stored = store_chains(con, fetched, label, now)\n'
     '    if stored["error"]:\n'
     '        for r in results:\n'
     '            if r["status"] == "ok":\n'
     '                r["status"] = "not_stored"\n'
     '    return {"results": results, "stopped": state["stopped"], "stored": stored}\n',
     '    raw_folder = None\n'
     '    try:\n'
     '        loop()\n'
     '    finally:                      # chains already fetched are saved even if the run is cut short\n'
     '        if save_raw:              # first the raw responses go to disk; a full disk must never stop the real save\n'
     '            try:\n'
     '                raw_folder = rawsave.save_raw_chains(fetched, now, label)\n'
     '            except Exception:\n'
     '                raw_folder = None\n'
     '        try:\n'
     '            stored = store_chains(con, fetched, label, now)\n'
     '        except Exception as e:    # a bug in the saving step becomes a message, not a lost run\n'
     '            where = f" The raw chains are in {raw_folder}." if raw_folder else ""\n'
     '            stored = {"run_date": None, "rows": 0, "chains": 0,\n'
     '                      "error": f"saving failed ({type(e).__name__}: {str(e)[:160]}).{where}"}\n'
     '    if stored["error"]:\n'
     '        for r in results:\n'
     '            if r["status"] == "ok":\n'
     '                r["status"] = "not_stored"\n'
     '    return {"results": results, "stopped": state["stopped"], "stored": stored, "raw_folder": raw_folder}\n'),
    ("scripts/collect_fno.py",
     "    cres = fno.run_chains(client, con, chain_jobs, now, label, args.max_calls,\n",
     "    cres = fno.run_chains(client, con, chain_jobs, now, label, args.max_calls, save_raw=True,\n"),
]
NEEDS = ["core/rawsave.py", "scripts/restore_raw_chains.py"]


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


problems, new_text, status = [], {}, []
for rel in NEEDS:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is missing. Extract the zip into the project folder first.")
files = {}
for rel, old, new in EDITS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} not found in {ROOT}.")
        continue
    if rel not in files:
        files[rel] = read(p)
    text, crlf = files[rel]
    if new in text and old not in text:
        status.append((rel, "already applied"))
    elif text.count(old) == 1:
        files[rel] = (text.replace(old, new), crlf)
        status.append((rel, "will change"))
    elif text.count(old) == 0:
        problems.append(f"{rel}: the expected text was not found:\n      {old.strip().splitlines()[0]}")
    else:
        problems.append(f"{rel}: the expected text appears {text.count(old)} times, not once:\n      {old.strip().splitlines()[0]}")
for rel, (text, crlf) in files.items():
    try:
        compile(text, rel, "exec")
    except SyntaxError as e:
        problems.append(f"{rel}: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")

if problems:
    print("STOP. Nothing was changed.\n")
    for p in problems:
        print(" -", p)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)

changed = [rel for rel in files if any(r == rel and s == "will change" for r, s in status)]
if not changed:
    print("Already applied. Nothing to do.")
    raise SystemExit(0)
backup = ROOT / "data" / "backups"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
for rel in changed:
    p = ROOT / rel
    (backup / f"{Path(rel).name}.{stamp}.bak").write_bytes(p.read_bytes())
    text, crlf = files[rel]
    p.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    print(f"Changed {rel}  (copy kept in data/backups/{Path(rel).name}.{stamp}.bak)")
print("\nDone. Next: python scripts/test_fno_offline.py   (expect: All 62 checks passed.)")
