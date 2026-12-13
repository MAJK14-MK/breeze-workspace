"""Offline test of the Step 38 changes to the Watchlist page (workspace/views/watchlist_kite.py): the details panel that scrolls on its own, ▲ ▼ and the other ways to put the list in order, and a regression run of
everything the Step 37 page did. No network, no Breeze, no database, no secrets; every data folder is a temporary one.

The page runs under Streamlit's own test runner (AppTest), exactly as in the browser. The modules around it (tables, charts, snapshot, ...) are the STAND-INS of scripts/watchlist_stubs.py (the same ones the Step 37
tests use). The list store is tested TWICE: with the stand-in, and with YOUR real workspace/watchlist_store.py (limits of 300 symbols and 20 lists, a case-sensitive list name, a damaged file moved aside), so what is
checked is the page together with the store you really have. What matters most: reordering only ever changes the ORDER of the same symbols; every change is preceded by a safety copy; the scroll panels are
separate from the list; and the page still does everything it did before."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(HERE))
import watchlist_stubs as STUBS
from streamlit.testing.v1 import AppTest
from core import watchlist_guard as G

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1
TMP = Path(tempfile.mkdtemp(prefix="bzw_s38k_"))
SCRIPT = f'import sys\nsys.path.insert(0, r"{ROOT}")\nfrom workspace.views import watchlist_kite\nwatchlist_kite.render()\n'
DEFAULT8 = ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "SBIN"]
REAL_STORE = ROOT / "workspace" / "watchlist_store.py"

def purge_view():
    """Forget the page module so that the next run imports it afresh with whichever store is installed: it must be removed from sys.modules AND from its package (`from workspace.views import watchlist_kite` would otherwise find the old one there)."""
    import workspace.views
    for name in ("watchlist_kite", "watchlist"):
        sys.modules.pop("workspace.views." + name, None)
        workspace.views.__dict__.pop(name, None)
def which_store(at_script_store=None):
    """The file of the store module the NEXT run of the page will import."""
    return getattr(sys.modules.get("workspace.watchlist_store"), "__file__", "")
def use_stub_store():
    STUBS.install_modules()
    purge_view()
def use_real_store():
    spec = importlib.util.spec_from_file_location("workspace.watchlist_store", REAL_STORE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["workspace.watchlist_store"] = mod
    spec.loader.exec_module(mod)
    import workspace
    workspace.watchlist_store = mod
    purge_view()
    return mod
def new_data(name):
    name = __import__("re").sub(r"[^A-Za-z0-9_.-]", "_", str(name)).strip(". ") or "x"      # windows-safe folder name (fix_panel_test.py)
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    os.environ["BZW_WORKSPACE_DATA"] = str(p)
    return p
def lists_file(data): return data / "workspace" / "watchlists.json"
def saved(data): return json.loads(lists_file(data).read_text(encoding="utf-8"))
def run(data, state=None):
    os.environ["BZW_WORKSPACE_DATA"] = str(data)
    at = AppTest.from_string(SCRIPT, default_timeout=90)
    for k, v in (state or {}).items(): at.session_state[k] = v
    at.run()
    return at
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def walk(el):
    yield el
    for k in sorted(getattr(el, "children", {})):
        yield from walk(el.children[k])
def keys_in(el): return {getattr(x, "key", None) for x in walk(el)} - {None}
def exc(at): return [e.value[:150] for e in at.exception]
def toasts(at): return [t.value for t in at.toast]
def copies(data): return G.list_backups(lists_file(data))
def click(at, key): at.button(key=key).click().run(); return at
def pick(at, key, value): at.selectbox(key=key).select(value).run(); return at
def table_symbols(at): return list(next(d.value for d in at.dataframe if "Symbol" in d.value.columns)["Symbol"])
def find(el, key):
    for x in walk(el):
        if getattr(x, "key", None) == key: return x
def left_right(at):
    row = next(x for x in at.main.children.values() if type(x).__name__ == "Block" and any(type(c).__name__ == "Column" for c in x.children.values()))
    return row.children[0], row.children[1]
def max_column_depth(el, depth=0):
    here = depth + (1 if type(el).__name__ == "Column" else 0)
    return max([here] + [max_column_depth(c, here) for c in getattr(el, "children", {}).values()])

# ================================================================ 1. the scroll panels (stand-in store)
use_stub_store()
D1 = new_data("layout"); A = run(D1)
L, R = left_right(A)
lc, rc = list(L.children.values()), list(R.children.values())
check("THE PAGE STILL HAS THE STEP 37 SHAPE: the left column is the control row, the search box, the table and the bottom row (nothing else); the right column is the header row (picker, price line, Open in Stock 360) and the Chart / Indicators / F&O tabs; no error",
      lambda: not exc(A) and [type(c).__name__ for c in lc] == ["Block", "Selectbox", "Dataframe", "Block"] and lc[1].key == "wl_quick_add" and lc[2].key == "wl_table" and {"wl_list", "wl_view", "wl_add_btn", "wl_layout"} <= keys_in(lc[0]) and len(rc) == 2 and {"wl_symbol", "wl_open_360"} <= keys_in(rc[0]) and [t.label for t in A.tabs] == ["Chart", "Indicators", "F&O"])
boxes = {n: find(A.main, f"wl_scroll_{n}") for n in ("chart", "ind", "fno")}
check("THE CONTENT OF EACH TAB IS IN ITS OWN SCROLL PANEL OF FIXED HEIGHT: three containers (chart, indicators, F&O), each 560 pixels high (the 'Standard' height) and bordered, one inside each tab",
      lambda: all(b is not None and b.proto.height_config.pixel_height == 560 and b.proto.flex_container.border for b in boxes.values()) and find(A.tabs[0], "wl_scroll_chart") is not None and find(A.tabs[1], "wl_scroll_ind") is not None and find(A.tabs[2], "wl_scroll_fno") is not None)
chart_tab = A.tabs[0]; ct = list(chart_tab.children.values())
check("ON THE CHART TAB THE CONTROLS STAY OUTSIDE THE SCROLL PANEL (Window, Panels and Overlays are the first row of the tab and scroll away from nothing) AND THE PANEL HOLDS ONLY THE CHARTS AND THEIR CAPTION: three charts and a caption, no button, no selector inside it",
      lambda: type(ct[0]).__name__ == "Block" and {"wl_window", "wl_panels", "wl_overlays"} <= keys_in(ct[0]) and ct[1] is boxes["chart"] and sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in walk(boxes["chart"])) == 3 and type(list(boxes["chart"].children.values())[-1]).__name__ == "Caption"
      and not any(type(x).__name__ in ("ButtonGroup", "Selectbox", "Button", "TextInput") for x in walk(boxes["chart"])))
check("THE LIST ON THE LEFT AND THE HEADER ON THE RIGHT ARE NOT INSIDE ANY SCROLL PANEL (so scrolling a panel can not move them): no element of the left column and none of the header row, the tab bar or the chart controls has a 'wl_scroll' key above it - the only panels are the three, each inside a tab", lambda: not any(str(getattr(x, "key", "")).startswith("wl_scroll") for x in walk(L)) and not any(str(getattr(x, "key", "")).startswith("wl_scroll") for x in walk(rc[0])) and not any(str(getattr(x, "key", "")).startswith("wl_scroll") for x in walk(ct[0])) and sum(str(getattr(x, "key", "")).startswith("wl_scroll") for x in walk(A.main)) == 3)
def panel_px(state):
    a = run(new_data("panel_" + str(state)), state)
    return [find(a.main, f"wl_scroll_{n}").proto.height_config.pixel_height for n in ("chart", "ind", "fno")], a
px_c, a_c = panel_px({"wl_panel": "Compact"}); px_t, _ = panel_px({"wl_panel": "Tall"}); px_x, a_x = panel_px({"wl_panel": "nonsense"})
check("THE DETAIL PANEL HEIGHT IS CHOSEN IN THE EDIT MENU: Compact is 440 pixels, Standard 560, Tall 700 - for all three panels at once; a value that is not one of them falls back to Standard (560) without an error", lambda: px_c == [440] * 3 and px_t == [700] * 3 and px_x == [560] * 3 and not exc(a_c) and not exc(a_x))
pop = next(x for x in walk(L) if getattr(x, "type", "") == "popover")
check("THE HEIGHT CONTROL AND THE ORDER BUTTONS ARE IN THE EDIT MENU, WHICH STILL HAS NO COLUMNS (the workspace already nests two levels around it); columns are never nested more than two levels deep anywhere on the page", lambda: {"wl_panel", "wl_to_top", "wl_sort", "wl_list_earlier", "wl_list_later"} <= keys_in(pop) and not any(type(x).__name__ == "Column" for x in walk(pop)) and max_column_depth(A.main) <= 2)
css = next(m.value for m in A.markdown if "<style>" in m.value)
check("THE PANELS ARE CAPPED TO THE WINDOW HEIGHT BY THE PAGE'S STYLE (so a tall panel does not push the page past a short screen): the style carries  [class*=\"st-key-wl_scroll\"] {max-height: calc(100vh - 17rem);}  for the keyed panels, and is injected once", lambda: '[class*="st-key-wl_scroll"] {max-height: calc(100vh - 17rem);}' in css and sum("<style>" in m.value for m in A.markdown) == 1)
real_container = None
import streamlit as st
real_container = st.container
st.container = lambda *a, **k: (_ for _ in ()).throw(TypeError("old streamlit: no height or key")) if ("height" in k or "key" in k) else real_container(*a, **k)
try:
    A_old = run(new_data("oldstreamlit"))
finally:
    st.container = real_container
check("ON A STREAMLIT THAT HAS NO SIZED OR KEYED CONTAINER THE PAGE STILL WORKS: no error, the charts and the tables are all there, just not in scroll panels (a plain container instead)", lambda: not exc(A_old) and find(A_old.main, "wl_scroll_chart") is None and sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in walk(A_old.main)) == 3 and len([d for d in A_old.dataframe]) == 3)
src = (ROOT / "workspace" / "views" / "watchlist_kite.py").read_text(encoding="utf-8")
def uses(mod): return set(re.findall(rf"\b{mod}\.([A-Za-z_]\w*)", src))
ALLOWED = {"store": {"load", "save", "add_symbols", "remove_symbols", "create_list", "delete_list", "MAX_SYMBOLS"}, "tables": {"display_name", "VIEWS", "build_table", "column_formats", "style_table", "indicator_rows", "fno_rows", "data_warnings"},
           "charts": {"WINDOWS", "PANELS", "OVERLAYS", "build_panels"}, "nav": {"open_button"}, "ui": {"stretch", "load_snapshot", "show_snapshot_problem", "watchlist_path", "history_for"}}
check("THE PAGE CALLS NOTHING IN YOUR STORE, TABLES, CHARTS, NAV OR UI MODULES THAT YOUR ORIGINAL PAGE DID NOT (reordering is done on the lists themselves, then saved with the store's own save): it runs wherever the original runs; and it still opens with  def render():  followed by  view = ui.load_snapshot()  (the install tests rely on that text)",
      lambda: all(uses(m) <= ALLOWED[m] for m in ALLOWED) and src.count("def render():\n    view = ui.load_snapshot()") == 1)
check("THE PAGE PLACES NO ORDER, USES NO NETWORK OR BREEZE LIBRARY AND WRITES NO FILE ITSELF (every write goes through the store or the safety-copy module)", lambda: all(w not in src for w in ("place_order", "breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "open(", "write_text", "write_bytes", "unlink", "os.remove", "rmtree", "subprocess")))

# ================================================================ 2. moving a symbol (pure)
import workspace.views.watchlist_kite as K          # only for the pure function move_symbol; the page itself is imported afresh by every run
check("move_symbol, BY HAND: moving TCS (5th of 8) up swaps it with ICICIBANK, down swaps it with INFY; the first symbol can not go up and the last can not go down (None); a symbol that is not in the list gives None; the input list is not changed; the same symbols come out in another order",
      lambda: K.move_symbol(DEFAULT8, "TCS", -1) == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "TCS", "ICICIBANK", "INFY", "SBIN"] and K.move_symbol(DEFAULT8, "TCS", 1) == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "SBIN"] and K.move_symbol(DEFAULT8, "NIFTY", -1) is None and K.move_symbol(DEFAULT8, "SBIN", 1) is None
      and K.move_symbol(DEFAULT8, "ZZZ", 1) is None and DEFAULT8[5] == "TCS" and sorted(K.move_symbol(DEFAULT8, "TCS", -1)) == sorted(DEFAULT8) and K.move_symbol(DEFAULT8, "NIFTY", 1)[:2] == ["CNXBAN", "NIFTY"] and K.move_symbol(DEFAULT8, "SBIN", -1)[-2:] == ["SBIN", "INFY"])

# ================================================================ 3. the flows, with each store
def flows(tag, store):
    n = "[" + tag + "] "
    # ---- the order buttons
    D = new_data("order_" + tag); A = run(D)
    check(n + "▲ AND ▼ ARE IN THE BOTTOM ROW WITH THE COUNT AND THE REMOVE BUTTON, AND ARE SWITCHED OFF AT THE ENDS: with NIFTY (the first) selected ▲ is off and ▼ on; with SBIN (the last) ▼ is off and ▲ on; in the middle both are on",
          lambda: {"wl_up", "wl_down", "wl_remove_sel"} <= keys_in(list(left_right(A)[0].children.values())[3]) and A.button(key="wl_up").disabled is True and A.button(key="wl_down").disabled is False and (lambda a: a.button(key="wl_down").disabled is True and a.button(key="wl_up").disabled is False)(pick(run(D), "wl_symbol", "SBIN")) and (lambda a: not a.button(key="wl_up").disabled and not a.button(key="wl_down").disabled)(pick(run(D), "wl_symbol", "TCS")))
    A = pick(run(D), "wl_symbol", "TCS"); before = saved(D); n0 = len(copies(D)); click(A, "wl_up")
    s = saved(D)["lists"]["Default"]
    check(n + "▲ MOVES THE SELECTED SYMBOL ONE PLACE UP AND NOTHING ELSE: TCS is now 5th, the others keep their order, the saved file has exactly the same eight symbols, a toast says 'Moved TCS up.', the selection is still TCS and the table shows the new order",
          lambda: not exc(A) and s == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "TCS", "ICICIBANK", "INFY", "SBIN"] and sorted(s) == sorted(DEFAULT8) and "Moved TCS up." in toasts(A) and A.selectbox(key="wl_symbol").value == "TCS" and table_symbols(A) == s)
    check(n + "A SAFETY COPY OF THE FILE AS IT WAS (the old order) WAS MADE BEFORE THE MOVE: exactly one new copy, equal to the file before", lambda: len(copies(D)) == n0 + 1 and json.loads(copies(D)[0].read_text()) == before)
    check(n + "THE TABLE STARTS FRESH AFTER A MOVE (its key changes to wl_table_1, so no row stays highlighted at the old position), and the click on a row still selects it with the new key", lambda: A.session_state["wl_table_key"] == "wl_table_1" and find(A.main, "wl_table_1") is not None and find(A.main, "wl_table") is None and K.symbol_from_selection({"selection": {"rows": [2]}}, s) == "RELIANCE")
    click(A, "wl_down"); click(A, "wl_down")
    check(n + "▼ MOVES IT DOWN, TWICE: TCS is back to 6th and then 7th (after INFY), the symbols are still the same eight", lambda: saved(D)["lists"]["Default"] == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "SBIN"] and A.session_state["wl_table_key"] == "wl_table_3")
    A = pick(run(D), "wl_symbol", "SBIN"); snap = md5(lists_file(D)); nc = len(copies(D)); click(A, "wl_to_top")
    check(n + "'MOVE THE SELECTED SYMBOL TO THE TOP' PUTS SBIN FIRST AND KEEPS THE ORDER OF THE REST", lambda: saved(D)["lists"]["Default"] == ["SBIN", "NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS"] and "Moved SBIN to the top." in toasts(A) and len(copies(D)) == nc + 1)
    A = run(D); nc2 = len(copies(D)); click(A, "wl_sort")
    check(n + "'SORT THIS LIST A TO Z' SORTS IT: the same eight symbols in alphabetical order (CNXBAN, HDFCBANK, ICICIBANK, INFY, NIFTY, RELIANCE, SBIN, TCS), a toast says so, one more safety copy; sorting a list that is already sorted changes nothing and makes no copy",
          lambda: saved(D)["lists"]["Default"] == sorted(DEFAULT8) and "Sorted A to Z." in toasts(A) and len(copies(D)) == nc2 + 1 and (lambda snap2, n3: (click(A, "wl_sort"), md5(lists_file(D)) == snap2 and len(copies(D)) == n3 and "Nothing to move." in toasts(A))[1])(md5(lists_file(D)), len(copies(D))))
    # ---- the earlier order comes back from a saved version
    A = run(D)
    labels = list(A.selectbox(key="wl_restore_pick").options)
    A.selectbox(key="wl_restore_pick").select(labels[0]).run(); click(A, "wl_restore_btn")                 # 1 = the newest copy = the file as it was just before the sort
    check(n + "THE EARLIER ORDER CAN BE BROUGHT BACK FROM THE SAVED VERSIONS (Edit menu): restoring the version before the sort gives the list as it was, in its earlier order", lambda: saved(D)["lists"]["Default"] == ["SBIN", "NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS"] and "Restored the version of" in " ".join(toasts(A)))
    # ---- the other lists, the active list and the order of the lists
    D2 = new_data("lists_" + tag); A = run(D2)
    A.text_input(key="wl_new").set_value("Banks").run(); click(A, "wl_create_btn")
    A.text_input(key="wl_new").set_value("Tech").run(); click(A, "wl_create_btn")
    for s in ("HDFCBANK", "SBIN"): A.selectbox(key="wl_quick_add").select(s).run()
    other = saved(D2)["lists"]["Tech"]
    A = run(D2); A.selectbox(key="wl_list").select("Default").run(); pick(A, "wl_symbol", "TCS"); click(A, "wl_up")
    check(n + "A MOVE CHANGES ONLY THE LIST IT WAS MADE IN AND KEEPS WHICH LIST IS OPEN: the other lists (Banks empty, Tech with HDFCBANK and SBIN) are exactly as they were, the active list is still Default, and the lists are in the same order", lambda: saved(D2)["lists"]["Tech"] == other == ["HDFCBANK", "SBIN"] and saved(D2)["lists"]["Banks"] == [] and saved(D2)["active"] == "Default" and list(saved(D2)["lists"]) == ["Default", "Banks", "Tech"] and saved(D2)["lists"]["Default"][4] == "TCS")
    A = run(D2); A.selectbox(key="wl_list").select("Default").run()
    first_off = A.button(key="wl_list_earlier").disabled; last_on = A.button(key="wl_list_later").disabled
    A.selectbox(key="wl_list").select("Banks").run(); click(A, "wl_list_earlier")
    check(n + "A LIST CAN BE MOVED EARLIER OR LATER: 'earlier' is off for the first list and 'later' for the last; moving Banks earlier puts it first (Banks, Default, Tech), the lists keep their symbols, a toast says 'Moved the list Banks earlier.', and the drop-down shows the new order",
          lambda: first_off is True and last_on is False and list(saved(D2)["lists"]) == ["Banks", "Default", "Tech"] and saved(D2)["lists"]["Tech"] == ["HDFCBANK", "SBIN"] and "Moved the list Banks earlier." in toasts(A) and list(A.selectbox(key="wl_list").options) == ["Banks", "Default", "Tech"] and A.selectbox(key="wl_list").value == "Banks")
    A = run(D2); A.selectbox(key="wl_list").select("Banks").run(); click(A, "wl_list_later")
    check(n + "'MOVE THIS LIST LATER' MOVES IT ONE PLACE TOWARDS THE END: Banks (first of Banks, Default, Tech) goes after Default, the lists keep their symbols, the toast says 'Moved the list Banks later.', and Banks is still the open list", lambda: list(saved(D2)["lists"]) == ["Default", "Banks", "Tech"] and saved(D2)["lists"]["Tech"] == ["HDFCBANK", "SBIN"] and "Moved the list Banks later." in toasts(A) and A.selectbox(key="wl_list").value == "Banks")
    A = run(D2); A.selectbox(key="wl_list").select("Tech").run()
    check(n + "...AND THE LAST LIST HAS 'MOVE LATER' SWITCHED OFF, THE FIRST 'MOVE EARLIER' (a list can not leave the ends)", lambda: A.button(key="wl_list_later").disabled is True and A.button(key="wl_list_earlier").disabled is False)
    # ---- what a move does when the file holds a symbol the data no longer has, and when the file changed elsewhere
    D3 = new_data("gone_" + tag); lists_file(D3).parent.mkdir(parents=True)
    lists_file(D3).write_text(json.dumps({"active": "Default", "lists": {"Default": ["NIFTY", "GONE", "TCS", "INFY"]}}), encoding="utf-8")
    A = run(D3); pick(A, "wl_symbol", "INFY"); nc = len(copies(D3)); click(A, "wl_up")
    check(n + "A SYMBOL THE DATA NO LONGER HAS (GONE) IS NEVER LOST WITHOUT A COPY: after the page cleans the list and a move is made, the file has NIFTY, INFY, TCS in the new order, and a safety copy of the file as it was (with GONE still in it) exists", lambda: saved(D3)["lists"]["Default"] == ["NIFTY", "INFY", "TCS"] and any("GONE" in c.read_text() for c in copies(D3)) and len(copies(D3)) >= 1)
    D4 = new_data("stale_" + tag); A = run(D4); pick(A, "wl_symbol", "TCS")
    other_tab = json.loads(lists_file(D4).read_text()); other_tab["lists"]["Default"].append("ITC"); lists_file(D4).write_text(json.dumps(other_tab), encoding="utf-8")        # another browser tab added ITC after this page was drawn
    click(A, "wl_up")
    check(n + "A MOVE IS MADE ON THE FILE AS IT IS NOW, NOT ON WHAT THE PAGE DREW EARLIER: when another tab added ITC in between, the move keeps ITC and moves TCS up", lambda: saved(D4)["lists"]["Default"] == ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "TCS", "ICICIBANK", "INFY", "SBIN", "ITC"])
    # ---- the Step 37 behaviours still hold
    D5 = new_data("regress_" + tag); A = run(D5); A.selectbox(key="wl_quick_add").select("ITC").run()
    check(n + "REGRESSION - SEARCHING A SYMBOL ADDS IT AT ONCE (at the end), with a toast, a safety copy of the file before, and the box emptied", lambda: saved(D5)["lists"]["Default"] == DEFAULT8 + ["ITC"] and "Added ITC" in toasts(A) and len(copies(D5)) == 1 and json.loads(copies(D5)[0].read_text())["lists"]["Default"] == DEFAULT8 and A.selectbox(key="wl_quick_add").value is None)
    A = pick(run(D5), "wl_symbol", "SBIN"); click(A, "wl_remove_sel")
    check(n + "REGRESSION - ✕ REMOVE REMOVES THE SELECTED SYMBOL, THE SELECTION MOVES TO THE FIRST ONE, THE TABLE STARTS FRESH (its key changes), AND A COPY STILL HOLDS THE REMOVED SYMBOL", lambda: "SBIN" not in saved(D5)["lists"]["Default"] and "Removed SBIN" in toasts(A) and A.selectbox(key="wl_symbol").value == "NIFTY" and A.session_state["wl_table_key"].startswith("wl_table_") and any("SBIN" in c.read_text() for c in copies(D5)))
    A = run(D5); A.text_input(key="wl_new").set_value("Banks").run(); click(A, "wl_create_btn")
    for s in ("HDFCBANK", "SBIN", "ICICIBANK"): A.selectbox(key="wl_quick_add").select(s).run()
    A.text_input(key="wl_rename").set_value("  Big banks ").run(); click(A, "wl_rename_btn")
    check(n + "REGRESSION - RENAMING A LIST KEEPS EVERY SYMBOL IN THE SAME ORDER: 'Banks' becomes 'Big banks' with HDFCBANK, SBIN, ICICIBANK in that order, and it is the open list", lambda: saved(D5)["lists"].get("Big banks") == ["HDFCBANK", "SBIN", "ICICIBANK"] and "Banks" not in saved(D5)["lists"] and A.selectbox(key="wl_list").value == "Big banks" and "Renamed Banks to Big banks." in toasts(A))
    A = run(D5); A.selectbox(key="wl_list").select("Big banks").run(); click(A, "wl_delete_btn"); click(A, "wl_delete_yes")
    check(n + "REGRESSION - DELETING A LIST ASKS FIRST AND A SAFETY COPY KEEPS IT: after 'Yes, delete it' the list is gone and the newest copy still has 'Big banks' with its three symbols", lambda: "Big banks" not in saved(D5)["lists"] and json.loads(copies(D5)[0].read_text())["lists"]["Big banks"] == ["HDFCBANK", "SBIN", "ICICIBANK"])

use_stub_store()
D0 = new_data("which_stub"); A0 = run(D0)
check("THE FIRST RUN USES THE STAND-IN STORE (the page module is imported afresh and its store is the stand-in: its list limit is 12 and its file is the stand-in's)", lambda: sys.modules["workspace.views.watchlist_kite"].store.MAX_SYMBOLS == 12 and "stand-in" in which_store())
flows("stand-in store", None)
if REAL_STORE.exists():
    rs = use_real_store()
    D0r = new_data("which_real"); A0r = run(D0r)
    check("THE SECOND RUN REALLY USES YOUR REAL STORE (the page module is imported afresh and its store is workspace/watchlist_store.py: its limit is 300, not the stand-in's 12) - so what follows is the page together with the store you have", lambda: sys.modules["workspace.views.watchlist_kite"].store is rs and rs.MAX_SYMBOLS == 300 and which_store().endswith("watchlist_store.py") and "stand-in" not in which_store())
    flows("your real store", rs)
    # ---- what only the real store does
    D6 = new_data("real_limits"); A = run(D6)
    A.text_input(key="wl_new").set_value("Banks").run(); click(A, "wl_create_btn"); A.text_input(key="wl_new").set_value("banks").run(); click(A, "wl_create_btn")
    check("[your real store] A LIST NAME IS CASE-SENSITIVE IN YOUR STORE ('banks' and 'Banks' are two lists), WHICH THE PAGE ACCEPTS; an exact duplicate is refused with the store's own message ('A list called 'Banks' already exists.'); a name over 40 characters is refused ('Use a shorter name')", lambda: set(saved(D6)["lists"]) == {"Default", "Banks", "banks"} and (lambda a: (a.text_input(key="wl_new").set_value("Banks").run(), click(a, "wl_create_btn"), "already exists" in " ".join(toasts(a)))[2])(A) and (lambda a: (a.text_input(key="wl_new").set_value("x" * 41).run(), click(a, "wl_create_btn"), "Use a shorter name" in " ".join(toasts(a)))[2])(A))
    D7 = new_data("real_bad"); lists_file(D7).parent.mkdir(parents=True); lists_file(D7).write_text("{this is not json", encoding="utf-8")
    A = run(D7)
    check("[your real store] A DAMAGED LISTS FILE IS MOVED ASIDE BY YOUR STORE (watchlists.json.bad keeps the old text) AND THE PAGE SHOWS ITS WARNING AND A WORKING DEFAULT LIST - then a move works on the new list", lambda: not exc(A) and any("could not be read" in w.value and "watchlists.json.bad" in w.value for w in A.warning) and (lists_file(D7).parent / "watchlists.json.bad").read_text() == "{this is not json" and saved(D7)["lists"]["Default"] == DEFAULT8 and (lambda a: (pick(a, "wl_symbol", "TCS"), click(a, "wl_up"), saved(D7)["lists"]["Default"][4] == "TCS")[2])(A))
    check("[your real store] THE LIMITS COME FROM YOUR STORE, NOT FROM THE PAGE: the page reports 'the list is full' with the store's own MAX_SYMBOLS (300), not a number of its own", lambda: rs.MAX_SYMBOLS == 300 and "{store.MAX_SYMBOLS}" in src and re.search(r"the list is full \(\d", src) is None)
else:
    print("NOTE: workspace/watchlist_store.py was not found, so the second run (with your real store) was skipped.")
use_stub_store()
print(f"\nAll {passed} checks passed.")
