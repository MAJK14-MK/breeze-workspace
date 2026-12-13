"""Offline test of the new Watchlist page (workspace/views/watchlist_kite.py). No network, no Breeze, no database, no secrets; every data folder is a temporary one.

The page runs under Streamlit's own test harness (AppTest), exactly as in the browser. The modules around it (tables, charts, store, snapshot ...) are STAND-INS installed by scripts/watchlist_stubs.py, built only from how
your ORIGINAL watchlist page calls the real ones, so this test runs the same on any machine. Two things keep that honest: the stand-ins are first shown to run your original page (see test_apply_step37_offline.py),
and one check here proves the new page calls NOTHING in the store, tables, charts, nav or ui modules that the original page did not call - so whatever works for the original works for the new one. What the page does
with YOUR real data is what scripts/check_watchlist_live.py is for.

Checked here: the LAYOUT (read from the element tree: the header starts on the same line as the list controls, the chart controls share one line), the numbers in the header, adding by search, removing, renaming
(with the cases where it must refuse), creating, deleting with confirmation, restoring, and above all that nothing is ever lost: every change is preceded by a safety copy and the lists survive new sessions."""
import hashlib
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
STUBS.install_modules()
from streamlit.testing.v1 import AppTest
from core import watchlist_guard as G
from workspace.views import watchlist_kite as K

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s37k_"))
SCRIPT = f'import sys\nsys.path.insert(0, r"{ROOT}")\nfrom workspace.views import watchlist_kite\nwatchlist_kite.render()\n'
STORE = sys.modules["workspace.watchlist_store"]
DEFAULT8 = ["NIFTY", "CNXBAN", "RELIANCE", "HDFCBANK", "ICICIBANK", "TCS", "INFY", "SBIN"]

def new_data(name):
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
def types_in(el): return [type(x).__name__ for x in walk(el)]
def top_row(at): return next(x for x in at.main.children.values() if type(x).__name__ == "Block" and any(type(c).__name__ == "Column" for c in x.children.values()))
def left_right(at):
    row = top_row(at)
    return row.children[0], row.children[1]
def head(at): return next((m.value for m in at.markdown if "class='wl-head'" in m.value), "")
def toasts(at): return [t.value for t in at.toast]
def copies(data): return G.list_backups(lists_file(data))
def exc(at): return [e.value[:150] for e in at.exception]
def click(at, key): at.button(key=key).click().run(); return at
def pick(at, key, value): at.selectbox(key=key).select(value).run(); return at

# ================================================================ 1. what it shows
D1 = new_data("first")
A = run(D1)
h = head(A)
check("THE PAGE OPENS WITHOUT AN ERROR AND SHOWS NIFTY'S HEADER ON ONE LINE WITH THE FIGURES OF YOUR SCREENSHOT: symbol, name, price 25,921.80, a green '▲ +0.79%' chip and 'Close of 2026-12-11'; no st.metric any more", lambda: not exc(A) and "<span class='wl-sym'>NIFTY</span>" in h and "<span class='wl-name'>Nifty 50</span>" in h and "<span class='wl-price'>25,921.80</span>" in h and "<span class='wl-chg wl-up'>▲ +0.79%</span>" in h and "Close of 2026-12-11" in h and len(A.metric) == 0)
L, R = left_right(A)
lc, rc = list(L.children.values()), list(R.children.values())
check("THE LEFT COLUMN IS, TOP TO BOTTOM: one row of controls (List | View | Edit), the search box that adds a symbol, the table, and a row with the count and the Remove button - nothing else", lambda: [type(c).__name__ for c in lc] == ["Block", "Selectbox", "Dataframe", "Block"] and {"wl_list", "wl_view", "wl_add_btn", "wl_layout"} <= keys_in(lc[0]) and lc[1].key == "wl_quick_add" and lc[2].key == "wl_table" and {"wl_remove_sel"} <= keys_in(lc[3]))
check("THE RIGHT COLUMN STARTS WITH THE HEADER ROW, AT THE SAME HEIGHT AS THE LIST CONTROLS: its FIRST child is one row holding the instrument picker, the header line and 'Open in Stock 360'; its second child is the Chart / Indicators / F&O tabs - there is no 'Selected instrument' box above them and no separate price block",
      lambda: type(rc[0]).__name__ == "Block" and {"wl_symbol", "wl_open_360"} <= keys_in(rc[0]) and any("wl-head" in getattr(x, "value", "") for x in walk(rc[0])) and [t.label for t in A.tabs] == ["Chart", "Indicators", "F&O"] and len(rc) == 2 and not any(getattr(s, "label", "") == "Selected instrument" for s in A.selectbox))
chart_tab = A.tabs[0]
ct = list(chart_tab.children.values())
check("ON THE CHART TAB WINDOW, PANELS AND OVERLAYS ARE ONE ROW (the first thing in the tab), the overlays opening from a small menu so they do not wrap; below it only the charts and the caption", lambda: type(ct[0]).__name__ == "Block" and {"wl_window", "wl_panels", "wl_overlays"} <= keys_in(ct[0]) and sum(type(x).__name__ == "ButtonGroup" for x in walk(chart_tab)) == 3 and sum("vega_lite_chart" in str(getattr(x, "type", "")) for x in walk(chart_tab)) == 3 and type(ct[-1]).__name__ == "Block")
def outer_weights(at):
    """The widths (as shares of the row) of the two outer columns, or None when the page has no outer columns."""
    row = next(x for x in at.main.children.values() if type(x).__name__ == "Block")
    cols = [k for k in row.children.values() if type(k).__name__ == "Column"]
    return [round(c.proto.weight, 4) for c in cols] if cols else None
check("THE DEFAULT LAYOUT IS 'SPLIT': the list takes 5 parts and the details 7 (5/12 and 7/12 of the row), and that is what a brand-new session shows", lambda: outer_weights(A) == [round(5 / 12, 4), round(7 / 12, 4)])
def max_column_depth(el, depth=0):
    here = depth + (1 if type(el).__name__ == "Column" else 0)
    return max([here] + [max_column_depth(c, here) for c in getattr(el, "children", {}).values()])
pop = next(x for x in walk(lc[0]) if getattr(x, "type", "") == "popover")
check("COLUMNS ARE NEVER NESTED MORE THAN TWO LEVELS (some Streamlit versions refuse more), AND THE EDIT MENU CONTAINS NO COLUMNS AT ALL", lambda: max_column_depth(A.main) <= 2 and not any(type(x).__name__ == "Column" for x in walk(pop)))
tbl = next(d.value for d in A.dataframe if "Symbol" in d.value.columns)
check("THE TABLE LISTS THE SEEDED LIST IN ORDER (NIFTY, CNXBAN, RELIANCE, HDFCBANK, ICICIBANK, TCS, INFY, SBIN) WITH ITS PRICES AND DAY CHANGES; the caption counts 8 symbols; the Remove button names the selected one", lambda: list(tbl["Symbol"]) == DEFAULT8 and tbl.iloc[0]["Price"] == 25921.80 and round(tbl.iloc[5]["1d %"], 2) == -0.88 and any("8 symbol(s) · click a row to see it on the right" in c.value for c in A.caption) and A.button(key="wl_remove_sel").label == "✕ Remove NIFTY")
A2 = pick(run(D1), "wl_symbol", "TCS")
check("A FALLING INSTRUMENT SHOWS A RED '▼ -0.88%' CHIP (TCS), A RISING ONE GREEN", lambda: "wl-chg wl-down'>▼ -0.88%" in head(A2) and "<span class='wl-price'>2,646.60</span>" in head(A2) and "wl-chg wl-up'>▲ +1.07%" in head(pick(run(D1), "wl_symbol", "CNXBAN")))
D1b = new_data("nan_and_html")
Ab = run(D1b); Ab.selectbox(key="wl_quick_add").select("WIPRO").run(); Ab.selectbox(key="wl_quick_add").select("EVIL").run()
Ab = pick(run(D1b), "wl_symbol", "WIPRO"); hw = head(Ab)
Ac = pick(run(D1b), "wl_symbol", "EVIL"); he = head(Ac)
check("AN INSTRUMENT WITH NO DAY CHANGE (WIPRO) SHOWS ITS PRICE AND NO CHIP, NEVER 'nan'; A NAME CONTAINING HTML (EVIL: '<b>Bold</b> & <script>x</script>') IS ESCAPED, NOT RUN", lambda: "<span class='wl-price'>268.40</span>" in hw and "wl-chg" not in hw and "nan" not in hw.lower() and "&lt;b&gt;Bold&lt;/b&gt; &amp; &lt;script&gt;x&lt;/script&gt;" in he and "<script>" not in he and "<b>Bold</b>" not in he)
check("A ROW CLICK IS READ CORRECTLY: the table's selection state names a row position, which is turned into that row's symbol; nothing, an empty selection, a position outside the list (including the first one past the end) and a malformed state give None", lambda: K.symbol_from_selection({"selection": {"rows": [2]}}, DEFAULT8) == "RELIANCE" and K.symbol_from_selection({"selection": {"rows": []}}, DEFAULT8) is None and K.symbol_from_selection({"selection": {"rows": [99]}}, DEFAULT8) is None and K.symbol_from_selection({"selection": {"rows": [8]}}, DEFAULT8) is None and K.symbol_from_selection({"selection": {"rows": [7]}}, DEFAULT8) == "SBIN" and K.symbol_from_selection({"selection": {"rows": [-1]}}, DEFAULT8) is None and K.symbol_from_selection(None, DEFAULT8) is None and K.symbol_from_selection({"x": 1}, DEFAULT8) is None and K.symbol_from_selection({"selection": {"rows": ["a"]}}, DEFAULT8) is None)

A3 = pick(run(D1), "wl_symbol", "ICICIBANK"); click(A3, "wl_open_360")
check("'OPEN IN STOCK 360' OPENS THE INSTRUMENT SHOWN: with ICICIBANK selected, pressing it sends the Stock 360 page the request for ICICIBANK (not NIFTY, the first one)", lambda: not exc(A3) and A3.session_state["opened_stock360"] == {"s360_request": "ICICIBANK"})

# ================================================================ 2. adding by search
D2 = new_data("add")
A = run(D2); before = saved(D2); n0 = len(copies(D2))
opts = list(A.selectbox(key="wl_quick_add").options)
A.selectbox(key="wl_quick_add").select("ITC").run()
check("THE SEARCH BOX OFFERS ONLY SYMBOLS NOT YET IN THE LIST (the seven others, ITC, LT, AXISBANK ... and none of the eight already there); PICKING ONE ADDS IT AT ONCE: it is in the saved file after the eight, a toast says 'Added ITC', and the box is empty again", lambda: not exc(A) and "ITC" in opts and not set(DEFAULT8) & set(opts) and saved(D2)["lists"]["Default"] == DEFAULT8 + ["ITC"] and "Added ITC" in toasts(A) and A.selectbox(key="wl_quick_add").value is None)
check("A SAFETY COPY WAS MADE BEFORE THE CHANGE: exactly one new copy, and it is the file as it was (the list WITHOUT ITC)", lambda: len(copies(D2)) == n0 + 1 and json.loads(copies(D2)[0].read_text())["lists"]["Default"] == DEFAULT8 and json.loads(copies(D2)[0].read_text()) == before)
check("THE NEW LIST SURVIVES A COMPLETELY NEW SESSION (nothing but the file carries it): a fresh page shows nine symbols, ITC last", lambda: (lambda a: list(next(d.value for d in a.dataframe if 'Symbol' in d.value.columns)["Symbol"]) == DEFAULT8 + ["ITC"] and any("9 symbol(s)" in c.value for c in a.caption))(run(D2)))
D2b = new_data("full")
Af = run(D2b)
for s in ("ITC", "LT", "AXISBANK", "KOTAKBANK"): Af.selectbox(key="wl_quick_add").select(s).run()
nfull = len(copies(D2b)); snapfull = md5(lists_file(D2b))
Af.selectbox(key="wl_quick_add").select("MARUTI").run()
check("A FULL LIST (12 symbols) REFUSES ANOTHER, SAYS SO ('the list is full (12 symbols)'), CHANGES NOTHING AND MAKES NO COPY", lambda: len(saved(D2b)["lists"]["Default"]) == 12 and "the list is full (12 symbols)" in " ".join(toasts(Af)) and md5(lists_file(D2b)) == snapfull and len(copies(D2b)) == nfull)

# ================================================================ 3. removing
D3 = new_data("remove")
A = run(D3); pick(A, "wl_symbol", "SBIN"); n0 = len(copies(D3))
label = A.button(key="wl_remove_sel").label
click(A, "wl_remove_sel")
check("THE REMOVE BUTTON NAMES THE SELECTED SYMBOL ('✕ Remove SBIN') AND REMOVES IT: gone from the saved file, a toast says 'Removed SBIN', a safety copy of the list WITH it exists, and the selection moves to the first symbol (NIFTY)", lambda: label == "✕ Remove SBIN" and "SBIN" not in saved(D3)["lists"]["Default"] and "Removed SBIN" in toasts(A) and len(copies(D3)) == n0 + 1 and "SBIN" in json.loads(copies(D3)[0].read_text())["lists"]["Default"] and A.selectbox(key="wl_symbol").value == "NIFTY" and "<span class='wl-sym'>NIFTY</span>" in head(A))
D3b = new_data("bulk")
A = run(D3b)
A.text_input(key="wl_add").set_value("wipro, maruti zzzz, tcs").run(); click(A, "wl_add_btn")
check("SEVERAL SYMBOLS CAN BE ADDED AT ONCE FROM THE EDIT MENU (any case, commas or spaces): WIPRO and MARUTI are added, TCS is 'already in the list', ZZZZ is 'not found'; the box is emptied", lambda: saved(D3b)["lists"]["Default"][-2:] == ["WIPRO", "MARUTI"] and "Added WIPRO, MARUTI" in " ".join(toasts(A)) and "already in the list: TCS" in " ".join(toasts(A)) and "not found (no daily candles): ZZZZ" in " ".join(toasts(A)) and A.text_input(key="wl_add").value == "")
nb = len(copies(D3b)); snapb = md5(lists_file(D3b))
A.text_input(key="wl_add").set_value("tcs, zzzz").run(); click(A, "wl_add_btn")
check("ADDING ONLY SYMBOLS THAT ARE ALREADY THERE OR UNKNOWN CHANGES NOTHING AND MAKES NO SAFETY COPY (the file is byte for byte the same), and the toast says why", lambda: md5(lists_file(D3b)) == snapb and len(copies(D3b)) == nb and "already in the list: TCS" in " ".join(toasts(A)) and "not found (no daily candles): ZZZZ" in " ".join(toasts(A)))
A.multiselect(key="wl_remove").set_value(["CNXBAN", "INFY"]).run(); click(A, "wl_remove_btn")
check("SEVERAL SYMBOLS CAN BE REMOVED AT ONCE FROM THE EDIT MENU; removing with nothing chosen says 'Nothing selected.' and changes nothing", lambda: "CNXBAN" not in saved(D3b)["lists"]["Default"] and "INFY" not in saved(D3b)["lists"]["Default"] and "Removed CNXBAN, INFY" in " ".join(toasts(A)) and (lambda snap: (click(A, "wl_remove_btn"), md5(lists_file(D3b)) == snap and "Nothing selected." in " ".join(toasts(A)))[1])(md5(lists_file(D3b))))

# ================================================================ 4. creating, and the case where the store does not make the new list active
for variant in ("0", "1"):
    os.environ["STUB_CREATE_KEEPS_ACTIVE"] = variant
    Dc = new_data("create" + variant)
    A = run(Dc); A.text_input(key="wl_new").set_value("Banks").run(); n0 = len(copies(Dc)); click(A, "wl_create_btn")
    ok = saved(Dc)["lists"].get("Banks") == [] and A.selectbox(key="wl_list").value == "Banks" and "Created Banks." in toasts(A) and len(copies(Dc)) == n0 + 1
    ok_empty = any("This list is empty. Search a symbol above to add the first one." in i.value for i in A.info) and not A.tabs and not [d for d in A.dataframe] and "wl_quick_add" in keys_in(A.main) and "wl_add_btn" in keys_in(A.main)
    def _add_first():
        try:
            A.selectbox(key="wl_quick_add").select("SBIN").run()
            return saved(Dc)["lists"]["Banks"] == ["SBIN"] and "SBIN" in head(A)
        except Exception:                                            # noqa: BLE001 - a new list that did not become active can not take the symbol: that is a failed check, not a crash
            return False
    ok_add = _add_first()
    check(f"A NEW LIST BECOMES THE ACTIVE ONE WHETHER OR NOT THE STORE MAKES IT ACTIVE (store variant {variant}): it is saved empty, a copy of the old file was made, the empty list shows a plain message with the search box and the Edit menu still there (no table, no tabs), and the first symbol can be added from it",
          lambda: ok and ok_empty and ok_add)
os.environ.pop("STUB_CREATE_KEEPS_ACTIVE", None)
A.text_input(key="wl_new").set_value("banks").run(); snap = md5(lists_file(Dc)); click(A, "wl_create_btn")
check("A NAME THAT ALREADY EXISTS (in any case) IS REFUSED WITH THE STORE'S OWN MESSAGE AND CHANGES NOTHING", lambda: "already exists" in " ".join(toasts(A)) and md5(lists_file(Dc)) == snap)

# ================================================================ 5. renaming
def banks_world(name):
    d = new_data(name)
    a = run(d)
    a.text_input(key="wl_new").set_value("Banks").run(); click(a, "wl_create_btn")
    for s in ("HDFCBANK", "SBIN", "ICICIBANK", "AXISBANK"): a.selectbox(key="wl_quick_add").select(s).run()
    return d, a
for variant in ("0", "1"):
    os.environ["STUB_CREATE_KEEPS_ACTIVE"] = variant
    Dr, A = banks_world("rename" + variant); n0 = len(copies(Dr)); order0 = saved(Dr)["lists"]["Banks"]
    A.text_input(key="wl_rename").set_value("  Big banks ").run(); click(A, "wl_rename_btn")
    s = saved(Dr)
    check(f"RENAMING KEEPS EVERY SYMBOL IN THE SAME ORDER AND MAKES THE RENAMED LIST ACTIVE (store variant {variant}): 'Banks' becomes 'Big banks' (spaces trimmed) with HDFCBANK, SBIN, ICICIBANK, AXISBANK in that order; the old name is gone, the other list is untouched, a copy of the file before exists, a toast says so",
          lambda: "Banks" not in s["lists"] and s["lists"].get("Big banks") == ["HDFCBANK", "SBIN", "ICICIBANK", "AXISBANK"] == order0 and s["lists"]["Default"] == DEFAULT8 and s["active"] == "Big banks" and A.selectbox(key="wl_list").value == "Big banks" and "Renamed Banks to Big banks." in toasts(A) and len(copies(Dr)) == n0 + 1 and "Banks" in json.loads(copies(Dr)[0].read_text())["lists"] and A.text_input(key="wl_rename").value == "")
os.environ.pop("STUB_CREATE_KEEPS_ACTIVE", None)
Dr, A = banks_world("rename_refuse"); snap = md5(lists_file(Dr)); n0 = len(copies(Dr))
refusals = {}
for label_, text in (("to an existing name", "default"), ("to the same name", "Banks"), ("to nothing", "   ")):
    A.text_input(key="wl_rename").set_value(text).run(); click(A, "wl_rename_btn")
    refusals[label_] = (" ".join(toasts(A)), md5(lists_file(Dr)) == snap and len(copies(Dr)) == n0)
check("RENAMING IS REFUSED, CHANGING NOTHING (the file is byte for byte as it was and no copy is made), WHEN THE NEW NAME IS TAKEN ('already exists'), IS THE SAME ('That is already its name.') OR IS EMPTY ('Type the new name first.')", lambda: "already exists" in refusals["to an existing name"][0] and "That is already its name." in refusals["to the same name"][0] and "Type the new name first." in refusals["to nothing"][0] and all(v[1] for v in refusals.values()))
real_add = STORE.add_symbols
STORE.add_symbols = lambda w, text, valid: (lambda res: (w.lists[w.active].__delitem__(-1) if len(w.lists[w.active]) > 1 and text.count(",") >= 2 else None, res)[1])(real_add(w, text, valid))
try:
    A.text_input(key="wl_rename").set_value("Lossy").run(); click(A, "wl_rename_btn")
finally:
    STORE.add_symbols = real_add
check("A RENAME THAT WOULD LOSE A SYMBOL IS NOT SAVED (simulated: the store drops the last symbol while copying): 'its symbols could not be copied exactly, so nothing was changed', and the file is byte for byte as it was", lambda: "could not be copied exactly, so nothing was changed" in " ".join(toasts(A)) and md5(lists_file(Dr)) == snap and "Lossy" not in saved(Dr)["lists"])
os.environ["STUB_DEFAULT_PROTECTED"] = "1"
A.selectbox(key="wl_list").select("Default").run(); A.text_input(key="wl_rename").set_value("Home").run(); snap2 = md5(lists_file(Dr)); click(A, "wl_rename_btn")
os.environ.pop("STUB_DEFAULT_PROTECTED")
check("A RENAME WHOSE LAST STEP (deleting the old list) THE STORE REFUSES IS NOT SAVED: 'The list was not renamed: The default list can not be deleted.' and no 'Home' list exists in the file", lambda: "The list was not renamed: The default list can not be deleted." in " ".join(toasts(A)) and "Home" not in saved(Dr)["lists"] and saved(Dr)["lists"]["Default"] == DEFAULT8)

# ================================================================ 6. deleting, with confirmation, and getting it back
Dd, A = banks_world("delete"); n0 = len(copies(Dd)); snap = md5(lists_file(Dd)); lists0 = saved(Dd)["lists"]
A.selectbox(key="wl_list").select("Banks").run()
check("'DELETE THIS LIST…' ONLY ASKS: it shows a warning naming the list and 'Yes, delete it' / 'Cancel' buttons, and the file is untouched (no copy, same bytes)", lambda: (lambda a: (click(a, "wl_delete_btn"), "Banks" in " ".join(w.value for w in a.warning) and "wl_delete_yes" in keys_in(a.main) and "wl_delete_no" in keys_in(a.main) and md5(lists_file(Dd)) == snap and len(copies(Dd)) == n0)[1])(A))
A.selectbox(key="wl_list").select("Default").run()                       # the question about Banks is still pending from the check above
check("A PENDING 'DELETE THIS LIST?' DOES NOT FOLLOW YOU TO ANOTHER LIST: after the question 'Delete this list?' was asked about Banks and you then switch to Default, the Edit menu shows Default's normal 'Delete this list…' button - there is no 'Yes, delete it' that could delete the wrong list - and no list or symbol has changed, no safety copy was made", lambda: "wl_delete_yes" not in keys_in(A.main) and "wl_delete_btn" in keys_in(A.main) and not any("Default" in w.value for w in A.warning) and saved(Dd)["lists"] == lists0 and len(copies(Dd)) == n0)
A.selectbox(key="wl_list").select("Banks").run()
check("...and when you come back to Banks the question is still waiting there (it belongs to Banks)", lambda: "wl_delete_yes" in keys_in(A.main) and any("Banks" in w.value for w in A.warning))
click(A, "wl_delete_no")
check("CANCEL CHANGES NOTHING AND GOES BACK TO THE 'Delete this list…' BUTTON", lambda: md5(lists_file(Dd)) == snap and "wl_delete_btn" in keys_in(A.main) and "wl_delete_yes" not in keys_in(A.main) and "Banks" in saved(Dd)["lists"])
click(A, "wl_delete_btn"); click(A, "wl_delete_yes")
check("'YES, DELETE IT' DELETES THE LIST: gone from the file, the page moves to a remaining list, and a SAFETY COPY STILL HOLDS THE DELETED LIST WITH ITS SYMBOLS", lambda: "Banks" not in saved(Dd)["lists"] and A.selectbox(key="wl_list").value == "Default" and "Deleted Banks." in toasts(A) and json.loads(copies(Dd)[0].read_text())["lists"]["Banks"] == ["HDFCBANK", "SBIN", "ICICIBANK", "AXISBANK"])
check("THE LAST LIST CAN NOT BE DELETED: with one list left the delete button is disabled", lambda: A.button(key="wl_delete_btn").disabled is True)
newest_label = A.selectbox(key="wl_restore_pick").options[0]                     # the menu shows '1. <date> · 2 lists, 9 symbols': 1 is the newest
A.selectbox(key="wl_restore_pick").select(newest_label).run(); before_restore = saved(Dd); click(A, "wl_restore_btn")
check("THE DELETED LIST COMES BACK FROM THE EDIT MENU: choosing the saved version and pressing 'Restore it' puts 'Banks' (with its four symbols) back in the file; the toast names the version; and the file as it was just before the restore is itself saved as a copy, so a restore can be undone", lambda: saved(Dd)["lists"]["Banks"] == ["HDFCBANK", "SBIN", "ICICIBANK", "AXISBANK"] and "Restored the version of" in " ".join(toasts(A)) and any(json.loads(c.read_text()) == before_restore for c in copies(Dd)) and A.selectbox(key="wl_restore_pick").value is None)
shown = list(A.selectbox(key="wl_restore_pick").options)
check("THE RESTORE MENU SHOWS EVERY SAVED VERSION AS '<position>. <date and time> · <n lists, n symbols>' (1 = newest), SO TWO VERSIONS MADE IN THE SAME SECOND NEVER LOOK ALIKE: the texts are exactly the guard's, all different, in the right form", lambda: shown == [t_ for _, t_ in G.describe_backups(lists_file(Dd))] and len(set(shown)) == len(shown) >= 3 and all(re.match(r"^\d+\. \d{2} \w{3} \d{4} \d{2}:\d{2}:\d{2} · \d+ lists?, \d+ symbols?$", s) for s in shown))

# ================================================================ 7. nothing is lost
D7 = new_data("persist")
A = run(D7); A.selectbox(key="wl_quick_add").select("ITC").run(); A.text_input(key="wl_new").set_value("Watch").run(); click(A, "wl_create_btn")
fresh = run(D7)
check("EVERYTHING SURVIVES NEW SESSIONS: a brand-new session (no memory of the old one) shows both lists, the one created last is the remembered active list, and the first list still has ITC - the file is the only memory, and it is a normal file in data/workspace/", lambda: set(saved(D7)["lists"]) == {"Default", "Watch"} and fresh.selectbox(key="wl_list").value == "Watch" and "ITC" in saved(D7)["lists"]["Default"] and lists_file(D7).parent.name == "workspace")
D7b = new_data("plain")
A = run(D7b); snap = md5(lists_file(D7b)); nc = len(copies(D7b))
for s in ("TCS", "INFY", "SBIN"): pick(A, "wl_symbol", s)
for lay in ("Wide", "Table", "Split"): A.session_state["wl_layout"] = lay; A.run()
for v in ("Swing", "Positional", "F&O"): A.session_state["wl_view"] = v; A.run()
check("LOOKING AT THINGS CHANGES NOTHING: picking other instruments, changing the layout and the view rewrite no list and make no safety copy (the file is byte for byte the same)", lambda: not exc(A) and md5(lists_file(D7b)) == snap and len(copies(D7b)) == nc == 0)
Ds = new_data("switch")
A = run(Ds); A.text_input(key="wl_new").set_value("Second").run(); click(A, "wl_create_btn"); nc = len(copies(Ds)); A.selectbox(key="wl_list").select("Default").run()
check("SWITCHING LISTS ONLY REMEMBERS WHICH ONE WAS OPEN: 'active' in the file changes to Default, no list's symbols change, and NO safety copy is made (so switching can never push real versions out of the 40 kept)", lambda: saved(Ds)["active"] == "Default" and saved(Ds)["lists"] == {"Default": DEFAULT8, "Second": []} and len(copies(Ds)) == nc)
Dw = new_data("warn"); lists_file(Dw).parent.mkdir(parents=True)
lists_file(Dw).write_text(json.dumps({"active": "Default", "lists": {"Default": ["NIFTY", "GONE", "TCS"]}}), encoding="utf-8")
A = run(Dw)
check("A SYMBOL THAT HAS LEFT THE DATA (not in the snapshot any more) IS REPORTED AND REMOVED FROM THE LIST, BUT FIRST THE FILE IS COPIED WITH IT STILL IN: a warning names it, the file no longer has it, and the safety copy still lists GONE - so a temporary gap in the data can never silently erase it for good", lambda: any("GONE" in w.value for w in A.warning) and saved(Dw)["lists"]["Default"] == ["NIFTY", "TCS"] and len(copies(Dw)) == 1 and json.loads(copies(Dw)[0].read_text())["lists"]["Default"] == ["NIFTY", "GONE", "TCS"])

# ================================================================ 8. layouts and edge cases
DW = new_data("layoutWide"); AW = run(DW, {"wl_layout": "Wide"})
DT = new_data("layoutTable"); AT = run(DT, {"wl_layout": "Table"})
check("THE 'WIDE' LAYOUT GIVES THE LIST MORE ROOM: no error, the list takes 8 parts and the details 6 (8/14 and 6/14), the table, the header line and the tabs are all there", lambda: not exc(AW) and outer_weights(AW) == [round(8 / 14, 4), round(6 / 14, 4)] and bool([d for d in AW.dataframe]) and "wl-head" in head(AW) and [t.label for t in AW.tabs] == ["Chart", "Indicators", "F&O"])
rows_t = [x for x in AT.main.children.values() if type(x).__name__ == "Block"]
check("THE 'TABLE' LAYOUT IS ONE COLUMN, NOT A SPLIT: there are no outer columns at all - the list controls, the search box and the table come first in one block and the header line and the tabs follow BELOW it in the next block (the header is the first thing in that block); the table, the header and the tabs are all there", lambda: not exc(AT) and outer_weights(AT) is None and len(rows_t) == 2 and [type(c).__name__ for c in rows_t[0].children.values()] == ["Block", "Selectbox", "Dataframe", "Block"] and type(list(rows_t[1].children.values())[0]).__name__ == "Block" and {"wl_symbol", "wl_open_360"} <= keys_in(list(rows_t[1].children.values())[0]) and "wl-head" in head(AT) and [t.label for t in AT.tabs] == ["Chart", "Indicators", "F&O"])
D8 = new_data("layoutback")
A = run(D8, {"wl_layout": "Wide"}); A.session_state["wl_layout"] = "Split"; A.run()
check("THE LAYOUT CHOICE IS REMEMBERED IN THE EDIT MENU'S SEGMENTED CONTROL AND CAN BE CHANGED BACK (Wide, then Split)", lambda: not exc(A) and A.session_state["wl_layout"] == "Split" and len(left_right(A)) == 2)
os.environ["STUB_SNAPSHOT"] = "missing"
Dm = new_data("nosnap"); A = run(Dm)
os.environ.pop("STUB_SNAPSHOT")
check("WITH NO SNAPSHOT THE PAGE SAYS SO (the workspace's own message and the command to build it), SHOWS NO TABLE AND WRITES NO FILE", lambda: not exc(A) and any("The workspace has no data yet." in e.value for e in A.error) and not [d for d in A.dataframe] and not lists_file(Dm).exists())
Dp = new_data("popover"); A = run(Dp)
check("THE EDIT MENU TELLS WHERE THE LISTS ARE SAVED AND, BEFORE ANY CHANGE, THAT NO EARLIER VERSION EXISTS YET; with one list the delete button is disabled", lambda: any(f"saved in {lists_file(Dp)}" in c.value for c in A.caption) and any("No earlier versions yet: one is saved before every change." in c.value for c in A.caption) and A.button(key="wl_delete_btn").disabled is True)

# ================================================================ 9. it only does what the original page did
def uses(src, mod): return set(re.findall(rf"\b{mod}\.([A-Za-z_]\w*)", src))
kite_src = (ROOT / "workspace" / "views" / "watchlist_kite.py").read_text(encoding="utf-8")
orig_src = STUBS.ORIGINAL_WATCHLIST
extra = {m: uses(kite_src, m) - uses(orig_src, m) for m in ("store", "tables", "charts", "nav", "ui")}
check("THE NEW PAGE CALLS NOTHING THAT YOUR ORIGINAL PAGE DID NOT: every function it uses from the store, tables, charts, nav and ui modules is one the original page already used (so it runs wherever the original runs); the only new dependency is the safety-copy module", lambda: all(not v for v in extra.values()) and uses(kite_src, "store") >= {"load", "save", "add_symbols", "remove_symbols", "create_list", "delete_list", "MAX_SYMBOLS"})
check("THE PAGE PLACES NO ORDER, USES NO NETWORK OR BREEZE LIBRARY AND WRITES NO FILE ITSELF (every write goes through the store or the safety-copy module)", lambda: all(w not in kite_src for w in ("place_order", "breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "open(", "write_text", "write_bytes", "unlink", "os.remove", "rmtree", "subprocess")))
print(f"\nAll {passed} checks passed.")
