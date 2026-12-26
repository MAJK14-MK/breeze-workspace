"""Step 44: the Watchlist search box finds a stock by its SYMBOL or its COMPANY NAME.

Changes ONE statement in workspace/views/watchlist_kite.py (the "Add a symbol" search box) and nothing else:
  * each entry shows as  SYMBOL · Company name, so typing "mahindra", "bank" or "m&m" lists every match;
  * stocks already in the list stay visible, marked  ✓ in list  (picking one just says it is already there).
A copy of the original file is saved next to it as watchlist_kite.py.bak_step44 before anything is written.
Run from the project folder:   python scripts/fix_watchlist_search.py
Undo:                          python scripts/fix_watchlist_search.py --undo
"""
import py_compile
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "workspace" / "views" / "watchlist_kite.py"
BACKUP = TARGET.with_name("watchlist_kite.py.bak_step44")
MARK = "Step 44: search by symbol or company name"
PATTERN = re.compile(r'^([ \t]*)st\.selectbox\("Add a symbol",.*?on_change=actions\["quick_add"\]\)[ \t]*$', re.S | re.M)

NEW = '''{i}# {mark}: each entry reads "SYMBOL · Company name"; stocks already in the list stay visible with a tick
{i}_wl_names = {{s: str(tables.display_name(s, n)) for s, n in zip(u["symbol"], u["name"] if "name" in u.columns else u["symbol"])}}
{i}_wl_have = set(symbols)
{i}st.selectbox("Add a symbol", sorted(valid), index=None, key="wl_quick_add", placeholder="＋  Search by symbol or company name (e.g. mahindra)",
{i}             format_func=lambda s, _n=_wl_names, _h=_wl_have: f"{{s}} · {{_n.get(s, s)}}" + ("  ✓ in list" if s in _h else ""),
{i}             label_visibility="collapsed", on_change=actions["quick_add"])'''


def main() -> int:
    if not TARGET.exists():
        print(f"STOP: {TARGET} was not found. Run this from the project folder.")
        return 1
    if "--undo" in sys.argv:
        if not BACKUP.exists():
            print("Nothing to undo: no backup from this step was found.")
            return 1
        shutil.copy2(BACKUP, TARGET)
        print(f"Restored the original {TARGET.name}.")
        return 0
    raw = TARGET.read_bytes()
    crlf = b"\r\n" in raw
    text = raw.decode("utf-8").replace("\r\n", "\n")
    if MARK in text:
        print("Already done: the search box already finds stocks by company name. Nothing changed.")
        return 0
    found = PATTERN.findall(text)
    if len(found) != 1:
        print(f"STOP: the search box statement was found {len(found)} time(s), expected exactly 1. Nothing changed. Paste this line into the chat.")
        return 1
    new_text = PATTERN.sub(lambda m: NEW.format(i=m.group(1), mark=MARK), text, count=1)
    shutil.copy2(TARGET, BACKUP)
    out = new_text.replace("\n", "\r\n") if crlf else new_text
    TARGET.write_bytes(out.encode("utf-8"))
    try:
        py_compile.compile(str(TARGET), doraise=True)
    except py_compile.PyCompileError as e:
        shutil.copy2(BACKUP, TARGET)
        print(f"STOP: the changed file did not compile, so the original was put back. Nothing changed.\n{e}")
        return 1
    print(f"Done: {TARGET.relative_to(ROOT)} updated (original saved as {BACKUP.name}).")
    print("Restart the workspace (Breeze.bat option 5) and type a company name in the Watchlist search box.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
