"""Apply Step 19 to your existing workspace files. Makes no Breeze calls and does not touch your database.

WHAT IT CHANGES (and only this)
  workspace/main.py             replaced: the same entry point with one more page (F&O Move) in the top bar
  workspace/views/stock360.py   one block added: an 'Open F&O Move' button under the price, shown only for instruments that have an option chain
  scripts/build_snapshot.py     one block added at the end: after the snapshot is built, the F&O files the F&O Move page reads are built too
                                (only when you build the default snapshot; a build into another folder never touches them)

  scripts/test_screener_offline.py  (optional) one line of the Step 18 test that expects exactly four pages in main.py; it is updated to five. If that line is
                                not found it only tells you, and nothing else depends on it.

SAFE BY DESIGN: it first checks that the new files from the zip are present and that every file it is about to change contains exactly the text it expects.
If anything does not match it changes NOTHING and tells you which file and which line. It keeps a copy of every file it changes in data/backups/, works on Windows
line endings, and can be run twice.

Run:  python scripts/apply_step19.py
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
args = ap.parse_args()
ROOT = Path(args.root)

NEW_FILES = ["core/fno_move.py", "core/fno_files.py", "workspace/move_charts.py", "workspace/move_tables.py", "workspace/fno_data.py", "workspace/views/fno_move.py", "scripts/build_fno_files.py"]

NEW_MAIN = '"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""\nimport sys\nfrom pathlib import Path\n\nsys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so \'core\' and \'workspace\' can be imported\n\nimport streamlit as st                                              # noqa: E402\n\nst.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")\n\nfrom workspace import nav, ui                                       # noqa: E402\nfrom workspace.views import data_health, fno_move, screener, stock360, watchlist   # noqa: E402\n\nui.inject_css()\nPAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),\n             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),\n             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),\n             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),\n             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]\npages = []\nfor key, fn, title, icon, path, default in PAGE_DEFS:\n    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)\n    nav.register(key, page)\n    pages.append(page)\ntry:\n    nav_bar = st.navigation(pages, position="top")\nexcept TypeError:                                                   # an older Streamlit without a top navigation bar\n    nav_bar = st.navigation(pages)\nui.render_header(ui.load_snapshot())\nnav_bar.run()\n'
MAIN_REL = "workspace/main.py"
MAIN_NEEDS = ["Breeze Workspace", "from workspace.views import data_health, screener, stock360, watchlist", "nav.register(key, page)"]
MAIN_DONE = "fno_move"

EDITS = [
    ("workspace/views/stock360.py",
     '    left, right = st.columns([7, 5], gap="medium")\n',
     '    if bool(series.get("has_options")):\n'
     '        nav.open_button("fno_move", "Open F&O Move", "s360_open_fno", fm_request=sym)\n'
     '    left, right = st.columns([7, 5], gap="medium")\n'),
    ("scripts/build_snapshot.py",
     'print("\\nNext: python scripts/run_workspace.py")\n',
     'if Path(args.out).resolve() == (Path(settings.DATA_DIR) / "snapshot").resolve():          # the F&O files are built beside the real snapshot only\n'
     '    try:\n'
     '        from core import fno_files\n'
     '        fm = fno_files.build_from_path(settings.DB_PATH, Path(settings.DATA_DIR) / "fno", Path(settings.DATA_DIR) / "fno_cache", args.overrides)\n'
     '        print(f"\\n  F&O files: {len(fm[\'days\'])} chain day(s), strikes kept for {len(fm[\'strike_days\'])}, {fm[\'counts\'][\'computed_summaries\']} new day(s) worked on in {fm[\'seconds\']} s. "\n'
     '              f"Change in open interest on {fm[\'strike_days\'][-1]}: " + (", ".join(f"{k} {v:,}" for k, v in sorted(fm["newest_day_status"].items(), key=lambda kv: -kv[1])) or "none"))\n'
     '        for n in fm["notes"]:\n'
     '            print("  note:", n)\n'
     '    except Exception as e:                                          # noqa: BLE001 - the snapshot is built either way\n'
     '        print(f"\\n  (The F&O files were not updated: {type(e).__name__}: {str(e)[:160]})")\n'
     'print("\\nNext: python scripts/run_workspace.py")\n'),
]


OPTIONAL = [
    ("scripts/test_screener_offline.py",
     'check("main.py: starts without an exception and registers the four pages (watchlist, screener, stock360, data_health) for jumps", not am.exception and set(nav.PAGES) == {"watchlist", "screener", "stock360", "data_health"})',
     'check("main.py: starts without an exception and registers the five pages (watchlist, screener, stock360, fno_move, data_health) for jumps", not am.exception and set(nav.PAGES) == {"watchlist", "screener", "stock360", "fno_move", "data_health"})'),
]


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


problems, plan, texts, crlf = [], [], {}, {}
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
        problems.append(f"{MAIN_REL} is not the file Step 18 wrote (it should import the screener and stock360 pages and register each page). It was not replaced.")
for rel, old, new in EDITS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} not found in {ROOT}.")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t:                                    # checked first: for these edits the old text is a part of the new text, so only this order is safe to repeat
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        first = old.strip().splitlines()[0][:100]
        problems.append(f"{rel}: the expected text {'was not found' if t.count(old) == 0 else 'appears ' + str(t.count(old)) + ' times, not once'}:\n      {first}")
notes = []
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
        notes.append(f"{rel}: the line that expects four pages was not found. If the test fails on 'registers the four pages', change the set in that line to include fno_move.")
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
print("\nDone. Next: python scripts/test_fno_move_offline.py   (expect: All 169 checks passed.)")
