"""Apply Step 20 to your existing workspace files. Makes no Breeze calls and does not touch your database.

WHAT IT CHANGES (and only this)
  workspace/main.py            replaced: the same entry point with one more page (Evidence) in the top bar
  scripts/build_snapshot.py    one block added at the end: after the snapshot is built and the signals are logged, the live outcomes are worked out
                               (only when you build the default snapshot; a build into another folder never touches them)
  scripts/test_screener_offline.py and scripts/test_fno_move_offline.py   (optional) one line each that expects exactly five pages in main.py; it is updated to six.
                               If a line is not found it only tells you, and nothing else depends on it.

SAFE BY DESIGN: it first checks that the new files from the zip are present and that every file it is about to change contains exactly the text it expects.
If anything does not match it changes NOTHING and tells you which file and which line. It keeps a copy of every file it changes in data/backups/, works on Windows
line endings, and can be run twice.

Run:  python scripts/apply_step20.py
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
args = ap.parse_args()
ROOT = Path(args.root)

NEW_FILES = ["core/costs.py", "core/simulate.py", "core/outcomes.py", "core/backtest.py", "workspace/evidence_tables.py", "workspace/evidence_charts.py", "workspace/evidence_data.py",
             "workspace/views/evidence.py", "scripts/run_backtest.py", "scripts/build_outcomes.py", "scripts/check_evidence.py"]

NEW_MAIN = '"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""\nimport sys\nfrom pathlib import Path\n\nsys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so \'core\' and \'workspace\' can be imported\n\nimport streamlit as st                                              # noqa: E402\n\nst.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")\n\nfrom workspace import nav, ui                                       # noqa: E402\nfrom workspace.views import data_health, evidence, fno_move, screener, stock360, watchlist   # noqa: E402\n\nui.inject_css()\nPAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),\n             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),\n             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),\n             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),\n             ("evidence", evidence.render, "Evidence", ":material/fact_check:", "evidence", False),\n             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]\npages = []\nfor key, fn, title, icon, path, default in PAGE_DEFS:\n    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)\n    nav.register(key, page)\n    pages.append(page)\ntry:\n    nav_bar = st.navigation(pages, position="top")\nexcept TypeError:                                                   # an older Streamlit without a top navigation bar\n    nav_bar = st.navigation(pages)\nui.render_header(ui.load_snapshot())\nnav_bar.run()\n'
MAIN_REL = "workspace/main.py"
MAIN_NEEDS = ["Breeze Workspace", "fno_move", "nav.register(key, page)"]
MAIN_DONE = "evidence"

EDITS = [
    ("scripts/build_snapshot.py",
     'print("\\nNext: python scripts/run_workspace.py")\n',
     'if Path(args.out).resolve() == (Path(settings.DATA_DIR) / "snapshot").resolve():          # the live outcomes are built beside the real snapshot only\n'
     '    try:\n'
     '        from core import outcomes\n'
     '        om = outcomes.build_from_folders(args.out, Path(settings.DATA_DIR) / "signals", Path(settings.DATA_DIR) / "outcomes")\n'
     '        print(f"\\n  Live outcomes: {sum(om[\'counts\'].values())} signal(s) replayed on candles to {om[\'asof\']}: " + (", ".join(f"{k} {v}" for k, v in sorted(om["counts"].items(), key=lambda kv: -kv[1])) or "none"))\n'
     '    except Exception as e:                                          # noqa: BLE001 - the snapshot is built either way\n'
     '        print(f"\\n  (The live outcomes were not updated: {type(e).__name__}: {str(e)[:160]})")\n'
     'print("\\nNext: python scripts/run_workspace.py")\n'),
]
OPTIONAL = [
    ("scripts/test_screener_offline.py",
     'check("main.py: starts without an exception and registers the five pages (watchlist, screener, stock360, fno_move, data_health) for jumps", not am.exception and set(nav.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "data_health"})',
     'check("main.py: starts without an exception and registers the six pages (watchlist, screener, stock360, fno_move, evidence, data_health) for jumps", not am.exception and set(nav.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "evidence", "data_health"})'),
    ("scripts/test_fno_move_offline.py",
     'check("main.py: starts without an exception and registers the five pages (watchlist, screener, stock360, fno_move, data_health) for jumps", not am.exception and set(navmod.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "data_health"})',
     'check("main.py: starts without an exception and registers the six pages (watchlist, screener, stock360, fno_move, evidence, data_health) for jumps", not am.exception and set(navmod.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "evidence", "data_health"})'),
]


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


problems, plan, texts, crlf, notes = [], [], {}, {}, []
for rel in NEW_FILES:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is missing. Extract the zip into the project folder first.")
mp = ROOT / MAIN_REL
if not mp.exists():
    problems.append(f"{MAIN_REL} not found in {ROOT}.")
else:
    texts[MAIN_REL], crlf[MAIN_REL] = read(mp)
    t = texts[MAIN_REL]
    if MAIN_DONE in t:
        plan.append((MAIN_REL, "already applied"))
    elif all(x in t for x in MAIN_NEEDS):
        texts[MAIN_REL] = NEW_MAIN
        plan.append((MAIN_REL, "will change"))
    else:
        problems.append(f"{MAIN_REL} is not the file Step 19 wrote (it should register the F&O Move page and each page through nav.register). It was not replaced.")
for rel, old, new in EDITS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} not found in {ROOT}.")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t:                                    # checked first: the old text is a part of the new text, so only this order is safe to repeat
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        first = old.strip().splitlines()[0][:100]
        problems.append(f"{rel}: the expected text {'was not found' if t.count(old) == 0 else 'appears ' + str(t.count(old)) + ' times, not once'}:\n      {first}")
for rel, old, new in OPTIONAL:
    p = ROOT / rel
    if not p.exists():
        notes.append(f"{rel} was not found, so its page-count check was not updated (nothing else depends on it).")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t:
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        notes.append(f"{rel}: the line that expects five pages was not found. If that test fails on 'registers the five pages', add \"evidence\" to the set in that line.")
for rel in sorted({r for r, s in plan if s == "will change"}):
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

changed = sorted({rel for rel, s in plan if s == "will change"})
if not changed:
    print("Already applied. Nothing to do.")
    for x in notes:
        print("NOTE:", x)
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
print("\nDone. Next: python scripts/test_evidence_offline.py   (expect: All 181 checks passed.)")
