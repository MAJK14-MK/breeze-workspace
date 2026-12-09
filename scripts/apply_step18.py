"""Apply Step 18 to your existing workspace files. Makes no Breeze calls and does not touch your database.

WHAT IT CHANGES (and only this)
  workspace/main.py           replaced: the same entry point with two more pages (Screener and Stock 360) and the page registry for jumps between pages
  workspace/views/watchlist.py  five small edits: a 'Wide' layout option (more room for the table), the chart controls on two rows instead of three columns
                              (the Window and Supertrend buttons were being cut off), and an 'Open in Stock 360' button under the selected instrument
  scripts/build_snapshot.py   one block added at the end: after the snapshot is built, the day's screener signals are written to the signal log (data/signals/),
                              only when you build the default snapshot (a build into another folder is never logged)

SAFE BY DESIGN: it first checks that the new files from the zip are present and that every file it is about to change contains exactly the text it expects.
If anything does not match it changes NOTHING and tells you which file and which line. It keeps a copy of every file it changes in data/backups/, works on Windows
line endings, and can be run twice.

Run:  python scripts/apply_step18.py
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
args = ap.parse_args()
ROOT = Path(args.root)

NEW_FILES = ["core/screener.py", "core/signals.py", "workspace/nav.py", "workspace/plan_chart.py", "workspace/screen_tables.py", "workspace/screen_data.py",
             "workspace/views/screener.py", "workspace/views/stock360.py"]

NEW_MAIN = '"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""\nimport sys\nfrom pathlib import Path\n\nsys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so \'core\' and \'workspace\' can be imported\n\nimport streamlit as st                                              # noqa: E402\n\nst.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")\n\nfrom workspace import nav, ui                                       # noqa: E402\nfrom workspace.views import data_health, screener, stock360, watchlist   # noqa: E402\n\nui.inject_css()\nPAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),\n             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),\n             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),\n             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]\npages = []\nfor key, fn, title, icon, path, default in PAGE_DEFS:\n    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)\n    nav.register(key, page)\n    pages.append(page)\ntry:\n    nav_bar = st.navigation(pages, position="top")\nexcept TypeError:                                                   # an older Streamlit without a top navigation bar\n    nav_bar = st.navigation(pages)\nui.render_header(ui.load_snapshot())\nnav_bar.run()\n'
MAIN_REL = "workspace/main.py"
MAIN_MARK_OLD = "workspace.views import data_health, watchlist"
MAIN_MARK_NEW = "stock360"

EDITS = [
    ("workspace/views/watchlist.py",
     "from workspace import charts, tables, ui, watchlist_store as store\n",
     "from workspace import charts, nav, tables, ui, watchlist_store as store\n"),
    ("workspace/views/watchlist.py",
     'st.segmented_control("Layout", ["Split", "Table"], default="Split", key="wl_layout") or "Split"',
     'st.segmented_control("Layout", ["Split", "Wide", "Table"], default="Split", key="wl_layout") or "Split"'),
    ("workspace/views/watchlist.py",
     '        left, detail_col = st.columns([5, 7], gap="medium")\n',
     '        left, detail_col = st.columns([5, 7] if layout == "Split" else [8, 6], gap="medium")\n'),
    ("workspace/views/watchlist.py",
     '    c1, c2, c3 = st.columns([1.2, 3.4, 2.4])\n'
     '    with c1:\n'
     '        win = st.segmented_control("Window", list(charts.WINDOWS), default="6M", key="wl_window") or "6M"\n'
     '    with c2:\n'
     '        over = st.pills("Overlays", charts.OVERLAYS, selection_mode="multi", default=["EMA 20", "EMA 50", "EMA 200"], key="wl_overlays") or []\n'
     '    with c3:\n'
     '        pan = st.pills("Panels", charts.PANELS, selection_mode="multi", default=["Volume", "RSI"], key="wl_panels") or []\n',
     '    c1, c2 = st.columns([1, 1.6])\n'
     '    with c1:\n'
     '        win = st.segmented_control("Window", list(charts.WINDOWS), default="6M", key="wl_window") or "6M"\n'
     '    with c2:\n'
     '        pan = st.pills("Panels", charts.PANELS, selection_mode="multi", default=["Volume", "RSI"], key="wl_panels") or []\n'
     '    over = st.pills("Overlays", charts.OVERLAYS, selection_mode="multi", default=["EMA 20", "EMA 50", "EMA 200"], key="wl_overlays") or []\n'),
    ("workspace/views/watchlist.py",
     '        _price_header(row)\n        tabs = st.tabs(["Chart", "Indicators", "F&O"])\n',
     '        _price_header(row)\n        nav.open_button("stock360", "Open in Stock 360", "wl_open_360", s360_request=sym)\n        tabs = st.tabs(["Chart", "Indicators", "F&O"])\n'),
    ("scripts/build_snapshot.py",
     'print("\\nNext: python scripts/run_workspace.py")\n',
     'if Path(args.out).resolve() == (Path(settings.DATA_DIR) / "snapshot").resolve():          # only the real snapshot is logged, never a test build\n'
     '    try:\n'
     '        from core import signals\n'
     '        sig = signals.log_from_snapshot(args.out, Path(settings.DATA_DIR) / "signals")\n'
     '        print(f"\\n  Signal log {sig[\'signal_date\']}: {sig[\'new\']} new, {sig[\'kept\']} already logged, {sig[\'skipped_lagging\']} left out (candle older than that date).")\n'
     '    except Exception as e:                                          # noqa: BLE001 - the snapshot is built either way\n'
     '        print(f"\\n  (The signal log was not updated: {type(e).__name__}: {str(e)[:160]})")\n'
     'print("\\nNext: python scripts/run_workspace.py")\n'),
]


def read(path: Path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


problems, plan, texts, crlf = [], [], {}, {}
for rel in NEW_FILES:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is missing. Extract the zip into the project folder first.")
# main.py
mp = ROOT / MAIN_REL
if not mp.exists():
    problems.append(f"{MAIN_REL} not found in {ROOT}.")
else:
    texts[MAIN_REL], crlf[MAIN_REL] = read(mp)
    t = texts[MAIN_REL]
    if t == NEW_MAIN:
        plan.append((MAIN_REL, "already applied"))
    elif MAIN_MARK_NEW in t:
        plan.append((MAIN_REL, "already applied"))
    elif MAIN_MARK_OLD in t and "Breeze Workspace" in t:
        texts[MAIN_REL] = NEW_MAIN
        plan.append((MAIN_REL, "will change"))
    else:
        problems.append(f"{MAIN_REL} is not the file Step 17 wrote (it does not import data_health and watchlist as expected).")
for rel, old, new in EDITS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} not found in {ROOT}.")
        continue
    if rel not in texts:
        texts[rel], crlf[rel] = read(p)
    t = texts[rel]
    if new in t:                                    # checked first: for one edit the old text is a part of the new text, so only this order is safe to repeat
        plan.append((rel, "already applied"))
    elif t.count(old) == 1:
        texts[rel] = t.replace(old, new)
        plan.append((rel, "will change"))
    else:
        first = old.strip().splitlines()[0][:100]
        problems.append(f"{rel}: the expected text {'was not found' if t.count(old) == 0 else 'appears ' + str(t.count(old)) + ' times, not once'}:\n      {first}")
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
print("\nDone. Next: python scripts/test_screener_offline.py   (expect: All 195 checks passed.)")
