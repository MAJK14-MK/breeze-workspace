"""The Watchlist page, Kite-style (Step 37, updated in Step 38 and Step 41).
STEP 41 (look and handling, nothing about how lists are saved changed; Step 41b: the figures and icons of a row line up on one line):
  * The lists are TABS across the top (one click to switch; a drop-down when there are many), with a  ⋮  menu beside them for New list, Rename, Delete (asks to confirm) and moving the list.
  * ROWS view (the default, like Kite): one line per symbol, coloured green or red, with the change, % change and price always visible on the right. Click a symbol to show it on the right.
    Hover a row (or select it) to get  ↑  ↓  ⤒  ✕  on that row: move it, send it to the top, remove it, in ONE click. The selected symbol stays selected after a move, and after a removal the
    next one is selected. The list scrolls inside its own panel. TABLE view is the Step 38 table (Overview / Swing / Positional / F&O columns), unchanged.
  * The  ⚙  menu keeps the bulk tools: add several, remove several, sort A to Z, layout, panel height, restore an earlier version.
 Same data, same lists, same session keys as the original page (kept untouched as watchlist_classic.py); the layout is rearranged.

  LEFT   one control line (List | View | Edit), a search box that adds a symbol the moment you pick it, the table (click a row to select it), and a line with the count, ▲ ▼ (move the selected symbol up or
         down) and  ✕ Remove <symbol>.
  RIGHT  starts on the SAME line as the list controls: the instrument picker, its name, price, day change and close date, and  Open in Stock 360  - all on one line. The Chart / Indicators / F&O tabs are
         directly under it. STEP 38: the CONTENT of each tab (the charts, the indicator table, the F&O table) is in its own SCROLL PANEL of fixed height, so you scroll the details without moving the list on
         the left, and the header, the tabs and the Window | Panels | Overlays line stay where they are. The panel's height is chosen in the Edit menu (Compact / Standard / Tall).
  EDIT   (the Edit button) add several symbols, remove symbols, rename the list, create a list, delete a list (asks to confirm), change the layout (Split / Wide / Table), the detail panel height, the order
         (selected symbol to the top, sort A to Z, move this list earlier or later), and restore an earlier saved version.

YOUR LISTS ARE KEPT. They are saved in data/workspace/watchlists.json by the same store as before; nothing in the workspace expires or deletes them. Before EVERY change (add, remove, move, sort, rename,
create, delete, restore) the file is copied to data/workspace/watchlist_backups/ (the newest 40 versions are kept), so even a deleted list can be brought back from the Edit menu or with
python scripts/watchlist_tools.py. Rename is done with the store's own create / add / delete steps and is only saved if the new list holds exactly the same symbols in the same order.
Moving only reorders the symbols of the list: the same symbols, in another order.

If this page ever fails, the workspace shows the original layout instead (see workspace/views/watchlist.py). It only uses the functions the original page used.
"""
from __future__ import annotations

import html
import math
import re

import pandas as pd
import streamlit as st

from core import watchlist_guard as guard
from workspace import charts, nav, tables, ui, watchlist_store as store

LAYOUTS = ["Split", "Wide", "Table"]
MODES = ["Rows", "Table"]
MAX_TABS = 6
DEFAULT_OVERLAYS = ["EMA 20", "EMA 50", "EMA 200"]
PANEL_HEIGHTS = {"Compact": 440, "Standard": 560, "Tall": 700}
DEFAULT_PANEL = "Standard"
CSS = """<style>
.wl-head {display:flex; align-items:baseline; gap:0.7rem; flex-wrap:wrap; line-height:1.15; margin:0; padding:0.1rem 0;}
.wl-sym {font-weight:700; font-size:1.0rem;}
.wl-name {opacity:0.7; font-size:0.82rem;}
.wl-price {font-size:1.4rem; font-weight:600; font-variant-numeric:tabular-nums;}
.wl-chg {font-size:0.85rem; font-weight:600; padding:0.05rem 0.5rem; border-radius:1rem; font-variant-numeric:tabular-nums;}
.wl-up {color:#0a8f3c; background:rgba(10,143,60,0.12);}
.wl-down {color:#d92d20; background:rgba(217,45,32,0.12);}
.wl-flat {opacity:0.75; background:rgba(128,128,128,0.15);}
.wl-date {opacity:0.65; font-size:0.76rem;}
[class*="st-key-wl_scroll"] {max-height: calc(100vh - 17rem);}
[class*="st-key-wlrow_"] {border-bottom: 1px solid rgba(128,128,128,0.16); padding: 0.05rem 0.2rem; border-radius: 0.3rem;}
[class*="st-key-wlrow_"]:hover {background: rgba(128,128,128,0.07);}
[class*="st-key-wlrow_"][class*="_on"] {background: rgba(229,72,63,0.08); border-left: 3px solid #e5483f;}
[class*="st-key-wlrow_"] [data-testid="stHorizontalBlock"] {gap: 0.25rem; align-items: center; flex-wrap: nowrap;}
[class*="st-key-wlrow_"] [data-testid="stColumn"] {min-width: 0 !important;}
[class*="st-key-wlrow_"] button {min-height: 1.7rem !important; padding: 0 0.35rem !important;}
[class*="st-key-wlrow_"] [class*="st-key-wlpick_"] button {justify-content: flex-start; font-weight: 600; width: 100%;}
[class*="st-key-wlrow_"] [class*="st-key-wlact_"] {opacity: 0; transition: opacity 0.12s;}
[class*="st-key-wlrow_"]:hover [class*="st-key-wlact_"], [class*="st-key-wlrow_"][class*="_on"] [class*="st-key-wlact_"] {opacity: 1;}
@media (hover: none) { [class*="st-key-wlrow_"] [class*="st-key-wlact_"] {opacity: 1;} }
.wl-cell {text-align: right; font-variant-numeric: tabular-nums; font-size: 0.86rem; white-space: nowrap; margin: 0;}
.wl-cell.dim {opacity: 0.65;}
/* Step 41b: every part of a row on ONE line of the same height (symbol, change, % change, price, icons) */
[class*="st-key-wlrow_"] [data-testid="stColumn"] {display: flex; flex-direction: column; justify-content: center;}
[class*="st-key-wlrow_"] [data-testid="stVerticalBlock"] {gap: 0 !important;}
[class*="st-key-wlrow_"] [data-testid="stElementContainer"], [class*="st-key-wlrow_"] [data-testid="stMarkdown"],
[class*="st-key-wlrow_"] [data-testid="stMarkdownContainer"], [class*="st-key-wlrow_"] [data-testid="stButton"] {margin: 0 !important; padding: 0 !important;}
[class*="st-key-wlrow_"] [data-testid="stMarkdownContainer"] p, [class*="st-key-wlrow_"] button p {margin: 0 !important; line-height: 1.9rem !important;}
[class*="st-key-wlrow_"] button {height: 1.9rem; min-height: 1.9rem !important;}
[class*="st-key-wlrow_"] [class*="st-key-wlact_"] button {width: 100%; justify-content: center; font-size: 0.95rem;}
.wl-vals {display: grid; grid-template-columns: 1fr 1fr 1.2fr; column-gap: 0.6rem; align-items: center; height: 1.9rem; line-height: 1.9rem; margin: 0;}
.wl-vals > span {text-align: right; font-variant-numeric: tabular-nums; font-size: 0.86rem; white-space: nowrap;}
.wl-vals > span.dim {opacity: 0.65;}
.wl-vals > span.px {font-weight: 600;}
.wl-pos {color: #0a8f3c;} .wl-neg {color: #d92d20;}
.wl-count {opacity: 0.7; font-size: 0.78rem;}
</style>"""


def _stretch(fn):
    return ui.stretch(fn)


def _num(x):
    """A finite float, or None."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _msg(res: dict) -> str:
    parts = []
    if res["added"]:
        parts.append("Added " + ", ".join(res["added"]))
    if res["present"]:
        parts.append("already in the list: " + ", ".join(res["present"]))
    if res["unknown"]:
        parts.append("not found (no daily candles): " + ", ".join(res["unknown"]))
    if res["full"]:
        parts.append(f"the list is full ({store.MAX_SYMBOLS} symbols)")
    return "; ".join(parts) or "Nothing to add."


def head_html(r) -> str:
    """The instrument's name, price, day change and close date as ONE line of HTML (every text from the data is escaped)."""
    sym = html.escape(str(r["symbol"]))
    name = html.escape(str(tables.display_name(r["symbol"], r.get("name"))))
    close, chg = _num(r.get("close")), _num(r.get("chg_1d"))
    price = "–" if close is None else f"{close:,.2f}"
    if chg is None:
        chip = ""
    else:
        cls, arrow = ("wl-up", "▲") if chg > 0 else (("wl-down", "▼") if chg < 0 else ("wl-flat", "■"))
        chip = f"<span class='wl-chg {cls}'>{arrow} {chg * 100:+.2f}%</span>"
    date = html.escape(str(r.get("px_date"))[:10])
    return f"<div class='wl-head'><span class='wl-sym'>{sym}</span><span class='wl-name'>{name}</span><span class='wl-price'>{price}</span>{chip}<span class='wl-date'>Close of {date}</span></div>"


def symbol_from_selection(selection, order):
    """The symbol of the clicked table row, or None. `selection` is Streamlit's dataframe state (rows are positions in the table as given)."""
    try:
        rows = list(selection["selection"]["rows"]) if selection else []
    except (KeyError, TypeError):
        return None
    if rows and isinstance(rows[0], int) and 0 <= rows[0] < len(order):
        return order[rows[0]]
    return None


def table_key() -> str:
    """The key of the table widget. It changes after the rows are reordered or the selected one is removed, so the table starts without a stale highlighted row (a table's selection is by position)."""
    return st.session_state.get("wl_table_key", "wl_table")


def _new_table_key():
    n = st.session_state.get("wl_table_n", 0) + 1
    st.session_state["wl_table_n"] = n
    st.session_state["wl_table_key"] = f"wl_table_{n}"


def _on_table_select():
    sym = symbol_from_selection(st.session_state.get(table_key()), st.session_state.get("wl_order", []))
    if sym:
        st.session_state["wl_symbol"] = sym


def move_symbol(symbols: list, symbol, delta: int):
    """`symbols` with `symbol` moved `delta` places (-1 up, +1 down); None when it is not there or would leave the list. The same symbols, only another order."""
    cur = list(symbols)
    if symbol not in cur:
        return None
    i = cur.index(symbol)
    j = i + delta
    if not (0 <= j < len(cur)):
        return None
    cur[i], cur[j] = cur[j], cur[i]
    return cur


# ================================================================ the actions (callbacks): each reloads the file, changes it, copies the old file, saves
def make_actions(path, valid) -> dict:
    def _load():
        w, _ = store.load(path, valid)
        pick = st.session_state.get("wl_list")
        w.active = pick if pick in w.lists else w.active
        return w

    def _commit(w, toast):
        guard.backup(path)
        store.save(path, w)
        st.session_state["wl_toast"] = toast

    def _quick_add():
        sym = st.session_state.get("wl_quick_add")
        st.session_state["wl_quick_add"] = None
        if not sym:
            return
        w = _load()
        res = store.add_symbols(w, sym, valid)
        if res["added"]:
            _commit(w, _msg(res))
        else:
            st.session_state["wl_toast"] = _msg(res)

    def _add():
        w = _load()
        res = store.add_symbols(w, st.session_state.get("wl_add", ""), valid)
        if res["added"]:
            _commit(w, _msg(res))
        else:
            st.session_state["wl_toast"] = _msg(res)
        st.session_state["wl_add"] = ""

    def _remove():
        w = _load()
        gone = store.remove_symbols(w, st.session_state.get("wl_remove", []))
        if gone:
            _commit(w, "Removed " + ", ".join(gone))
        else:
            st.session_state["wl_toast"] = "Nothing selected."
        st.session_state["wl_remove"] = []

    def _remove_selected():
        sym = st.session_state.get("wl_symbol")
        w = _load()
        gone = store.remove_symbols(w, [sym] if sym else [])
        if gone:
            _commit(w, "Removed " + ", ".join(gone))
            _new_table_key()
        else:
            st.session_state["wl_toast"] = "Nothing to remove."

    def _reorder(change, toast):
        """Save the active list with its symbols in another order. `change(list) -> new list or None`."""
        w = _load()
        cur = list(w.lists.get(w.active, []))
        new = change(cur)
        if new is None or new == cur or sorted(new) != sorted(cur):
            st.session_state["wl_toast"] = "Nothing to move."
            return
        w.lists[w.active] = new
        _commit(w, toast)
        _new_table_key()

    def _up():
        sym = st.session_state.get("wl_symbol")
        _reorder(lambda cur: move_symbol(cur, sym, -1), f"Moved {sym} up.")

    def _down():
        sym = st.session_state.get("wl_symbol")
        _reorder(lambda cur: move_symbol(cur, sym, +1), f"Moved {sym} down.")

    def _to_top():
        sym = st.session_state.get("wl_symbol")
        _reorder(lambda cur: ([sym] + [s for s in cur if s != sym]) if sym in cur else None, f"Moved {sym} to the top.")

    def _sort():
        _reorder(lambda cur: sorted(cur), "Sorted A to Z.")

    def _move_list(delta):
        w = _load()
        names = list(w.lists)
        if w.active not in names:
            return
        i = names.index(w.active)
        j = i + delta
        if not (0 <= j < len(names)):
            st.session_state["wl_toast"] = "Nothing to move."
            return
        names[i], names[j] = names[j], names[i]
        w.lists = {n: w.lists[n] for n in names}
        _commit(w, f"Moved the list {w.active} " + ("earlier." if delta < 0 else "later."))

    def _create():
        w = _load()
        before = set(w.lists)
        ok, text = store.create_list(w, st.session_state.get("wl_new", ""))
        if ok:
            made = [n for n in w.lists if n not in before]
            if len(made) == 1:
                w.active = made[0]
            guard.backup(path)
            store.save(path, w)
            st.session_state["wl_list"] = w.active
            st.session_state["wl_new"] = ""
        st.session_state["wl_toast"] = text

    def _rename():
        new = (st.session_state.get("wl_rename") or "").strip()
        w = _load()
        old = w.active
        if not new:
            st.session_state["wl_toast"] = "Type the new name first."
            return
        if new == old:
            st.session_state["wl_toast"] = "That is already its name."
            return
        syms = list(w.symbols())
        before = set(w.lists)
        ok, text = store.create_list(w, new)
        if not ok:
            st.session_state["wl_toast"] = text
            return
        made = [n for n in w.lists if n not in before]
        if len(made) != 1:
            st.session_state["wl_toast"] = "The list was not renamed (the new list could not be created cleanly). Nothing was changed."
            return
        w.active = made[0]
        if syms:
            store.add_symbols(w, ", ".join(syms), valid)
        if list(w.symbols()) != syms:
            st.session_state["wl_toast"] = "The list was not renamed: its symbols could not be copied exactly, so nothing was changed."
            return
        ok2, text2 = store.delete_list(w, old)
        if not ok2:
            st.session_state["wl_toast"] = "The list was not renamed: " + text2
            return
        w.active = made[0]
        guard.backup(path)
        store.save(path, w)
        st.session_state["wl_list"] = made[0]
        st.session_state["wl_rename"] = ""
        st.session_state["wl_toast"] = f"Renamed {old} to {made[0]}."

    def _delete_ask():
        st.session_state["wl_confirm_delete"] = st.session_state.get("wl_list")

    def _delete_cancel():
        st.session_state.pop("wl_confirm_delete", None)

    def _delete_do():
        st.session_state.pop("wl_confirm_delete", None)
        w = _load()
        ok, text = store.delete_list(w, w.active)
        if ok:
            guard.backup(path)
            store.save(path, w)
            st.session_state["wl_list"] = w.active
        st.session_state["wl_toast"] = text

    def _restore():
        name = st.session_state.get("wl_restore_pick")
        st.session_state["wl_restore_pick"] = None
        if not name:
            return
        try:
            guard.restore(path, name)
            st.session_state["wl_toast"] = f"Restored the version of {guard.label(name)}."
        except guard.GuardError as e:
            st.session_state["wl_toast"] = str(e)

    return {"quick_add": _quick_add, "add": _add, "remove": _remove, "remove_selected": _remove_selected, "create": _create, "rename": _rename,
            "delete_ask": _delete_ask, "delete_cancel": _delete_cancel, "delete_do": _delete_do, "restore": _restore,
            "up": _up, "down": _down, "to_top": _to_top, "sort": _sort, "list_earlier": lambda: _move_list(-1), "list_later": lambda: _move_list(+1)}


def _editor(path, wl, symbols, actions):
    """The Edit menu. No columns inside it (the workspace already nests two levels of columns around it)."""
    with st.popover("⚙", help="Add or remove several symbols, sort, layout, restore an earlier version", **_stretch(st.popover)):
        st.caption(f"List: {wl.active} · saved in {path}")
        st.text_input("Add several symbols", key="wl_add", placeholder="RELIANCE, TCS, SBIN")
        st.button("Add", key="wl_add_btn", on_click=actions["add"])
        st.multiselect("Remove symbols", options=symbols, key="wl_remove")
        st.button("Remove selected", key="wl_remove_btn", on_click=actions["remove"])
        st.divider()
        st.caption("Order (the selected symbol is the one shown on the right)")
        st.button("Move the selected symbol to the top", key="wl_to_top", on_click=actions["to_top"], disabled=len(symbols) < 2)
        st.button("Sort this list A to Z", key="wl_sort", on_click=actions["sort"], disabled=len(symbols) < 2)
        st.divider()
        st.segmented_control("Layout", LAYOUTS, default="Split", key="wl_layout")
        st.segmented_control("Detail panel height", list(PANEL_HEIGHTS), default=DEFAULT_PANEL, key="wl_panel")
        described = guard.describe_backups(path)
        if described:
            labels = dict(described)
            st.selectbox("Restore an earlier version", [n for n, _ in described], index=None, key="wl_restore_pick", format_func=lambda n: labels.get(n, n), placeholder="Choose a saved version…")
            st.button("Restore it", key="wl_restore_btn", on_click=actions["restore"], disabled=not st.session_state.get("wl_restore_pick"))
        else:
            st.caption("No earlier versions yet: one is saved before every change.")


# ================================================================ Step 41: the list tabs, the list menu and the Kite rows
def _list_switcher(names):
    """One click to switch lists: tabs (a segmented control) for up to MAX_TABS lists, a drop-down beyond that."""
    if len(names) <= MAX_TABS and hasattr(st, "segmented_control"):
        st.segmented_control("List", names, key="wl_list", label_visibility="collapsed")
    else:
        st.selectbox("List", names, key="wl_list", label_visibility="collapsed")


def _list_menu(wl, actions):
    """⋮ beside the list tabs: New list, Rename, Delete (asks first), move the list earlier or later."""
    with st.popover("⋮", help="New list, rename, delete, reorder lists"):
        st.markdown(f"**{html.escape(wl.active)}** · {len(wl.symbols())} symbol(s)")
        st.text_input("New list", key="wl_new", placeholder="Name of the new list")
        st.button("＋ Create list", key="wl_create_btn", on_click=actions["create"], **_stretch(st.button))
        st.divider()
        st.text_input("Rename this list", key="wl_rename", placeholder=wl.active)
        st.button("✎ Rename", key="wl_rename_btn", on_click=actions["rename"], **_stretch(st.button))
        st.divider()
        c = st.columns(2)
        with c[0]:
            st.button("◀ Earlier", key="wl_list_earlier", on_click=actions["list_earlier"], disabled=len(wl.lists) < 2 or list(wl.lists)[0] == wl.active, **_stretch(st.button))
        with c[1]:
            st.button("Later ▶", key="wl_list_later", on_click=actions["list_later"], disabled=len(wl.lists) < 2 or list(wl.lists)[-1] == wl.active, **_stretch(st.button))
        if st.session_state.get("wl_confirm_delete") == wl.active:
            st.warning(f"Delete '{wl.active}' and its symbols? It stays in the saved versions (⚙ → Restore).")
            st.button("Yes, delete it", key="wl_delete_yes", on_click=actions["delete_do"], type="primary", **_stretch(st.button))
            st.button("Cancel", key="wl_delete_no", on_click=actions["delete_cancel"], **_stretch(st.button))
        else:
            st.button("🗑 Delete this list…", key="wl_delete_btn", on_click=actions["delete_ask"], disabled=len(wl.lists) <= 1, **_stretch(st.button))


def _list_box():
    """The rows scroll inside their own panel (as in Kite), so a long list never pushes the page down."""
    h = max(PANEL_HEIGHTS.get(st.session_state.get("wl_panel") or DEFAULT_PANEL, 560), 360)
    try:
        return st.container(height=h, key="wl_rowsbox", border=False)
    except TypeError:
        return st.container()


def row_key(i: int, sym: str) -> str:
    """A widget-key-safe, unique id for row i (symbols like M&M contain characters a CSS class can not)."""
    return f"{i}_" + re.sub(r"[^A-Za-z0-9]", "_", str(sym))


def row_figures(r) -> tuple:
    """(price, absolute change, fractional change) of a universe row; None where unknown. The absolute change is worked out from the close and the 1-day change."""
    close, chg = _num(r.get("close")), _num(r.get("chg_1d"))
    absch = None
    if close is not None and chg is not None and chg > -1:
        absch = close - close / (1 + chg)
    return close, absch, chg


def values_html(close, absch, chg, cls: str) -> str:
    """Change, % change and price of one row as ONE line with three right-aligned columns of fixed share (Step 41b), so the figures line up from row to row."""
    a = "–" if absch is None else f"{absch:+,.2f}"
    p = "–" if chg is None else f"{chg * 100:+.2f}%"
    c = "–" if close is None else f"{close:,.2f}"
    return f"<div class='wl-vals'><span class='dim'>{a}</span><span class='{cls}'>{p}</span><span class='px {cls}'>{c}</span></div>"


def _row_actions(actions):
    """Row buttons: each first selects its row, then does the move or removal, so the action is on THAT row whatever was selected before."""
    def pick(sym):
        st.session_state["wl_symbol"] = sym

    def run(kind, sym, order):
        st.session_state["wl_symbol"] = sym
        if kind == "remove":
            i = order.index(sym) if sym in order else -1
            rest = [s for s in order if s != sym]
            actions["remove_selected"]()
            if rest:
                st.session_state["wl_symbol"] = rest[min(max(i, 0), len(rest) - 1)]
        else:
            actions[kind]()
            st.session_state["wl_symbol"] = sym                        # the moved symbol stays selected
    return pick, run


def _rows(u, order, actions):
    """The Kite-style list: one line per symbol, actions on the row."""
    pick, run = _row_actions(actions)
    by = u.set_index("symbol")
    sel = st.session_state.get("wl_symbol")
    n = len(order)
    for i, sym in enumerate(order):
        r = by.loc[sym] if sym in by.index else {}
        close, absch, chg = row_figures(r if isinstance(r, dict) else r.to_dict())
        colour = "green" if (chg or 0) > 0 else ("red" if (chg or 0) < 0 else "gray")
        cls = "wl-pos" if (chg or 0) > 0 else ("wl-neg" if (chg or 0) < 0 else "")
        rk = row_key(i, sym)
        with st.container(key=f"wlrow_{rk}" + ("_on" if sym == sel else "")):
            c = st.columns([3.0, 4.2, 0.55, 0.55, 0.55, 0.55], vertical_alignment="center")
            with c[0]:
                st.button(f":{colour}[{sym}]", key=f"wlpick_{rk}", type="tertiary", on_click=pick, args=(sym,), help="Show it on the right")
            with c[1]:
                st.markdown(values_html(close, absch, chg, cls), unsafe_allow_html=True)
            with c[2]:
                st.button("↑", key=f"wlact_up_{rk}", type="tertiary", on_click=run, args=("up", sym, order), disabled=i == 0, help="Move up")
            with c[3]:
                st.button("↓", key=f"wlact_dn_{rk}", type="tertiary", on_click=run, args=("down", sym, order), disabled=i == n - 1, help="Move down")
            with c[4]:
                st.button("⤒", key=f"wlact_top_{rk}", type="tertiary", on_click=run, args=("to_top", sym, order), disabled=i == 0, help="Move to the top")
            with c[5]:
                st.button("✕", key=f"wlact_rm_{rk}", type="tertiary", on_click=run, args=("remove", sym, order), help=f"Remove {sym}")


# ================================================================ the right-hand side
def panel_height() -> int:
    return PANEL_HEIGHTS.get(st.session_state.get("wl_panel") or DEFAULT_PANEL, PANEL_HEIGHTS[DEFAULT_PANEL])


def _scroll_box(name: str):
    """A container of fixed height that scrolls inside itself (its content never moves the list on the left). On a Streamlit too old for a keyed or sized container it falls back to a plain one."""
    h = panel_height()
    for kw in ({"height": h, "key": f"wl_scroll_{name}"}, {"height": h}, {}):
        try:
            return st.container(**kw)
        except TypeError:
            continue
    return st.container()


def _chart_tab(view, r):
    h = ui.history_for(r["stock_code"], view)
    if h.empty:
        st.info("No chart history is stored for this instrument.")
        return
    c1, c2, c3 = st.columns([2.3, 2.7, 1.5], vertical_alignment="center")
    with c1:
        win = st.segmented_control("Window", list(charts.WINDOWS), default="6M", key="wl_window", label_visibility="collapsed") or "6M"
    with c2:
        pan = st.pills("Panels", charts.PANELS, selection_mode="multi", default=["Volume", "RSI"], key="wl_panels", label_visibility="collapsed") or []
    with c3:
        n = len(st.session_state.get("wl_overlays", DEFAULT_OVERLAYS) or [])
        with st.popover(f"Overlays ({n})", **_stretch(st.popover)):
            over = st.pills("Overlays", charts.OVERLAYS, selection_mode="multi", default=DEFAULT_OVERLAYS, key="wl_overlays", label_visibility="collapsed") or []
    with _scroll_box("chart"):
        for name, ch in charts.build_panels(h, win, tuple(over), tuple(pan)):
            st.altair_chart(ch, **_stretch(st.altair_chart))
        st.caption("Prices are split- and bonus-adjusted. Candles: green closed above the open, red below.")


def _indicator_tab(r):
    rows = pd.DataFrame(tables.indicator_rows(r), columns=["Group", "Indicator", "Value", "Reading"])
    with _scroll_box("ind"):
        st.dataframe(rows, hide_index=True, height=38 * len(rows) + 40, **_stretch(st.dataframe))
        for w in tables.data_warnings(r):
            st.caption("⚠ " + w)
        st.caption("States describe what the numbers show today. They are not forecasts, and their thresholds are untested until Step 20.")


def _fno_tab(r):
    rows = pd.DataFrame(tables.fno_rows(r), columns=["Section", "Metric", "Value", "Note"])
    with _scroll_box("fno"):
        if not (r.get("has_futures") or r.get("has_options")):
            st.info("No futures or option data for this instrument." if not r.get("has_fno") else "This instrument has F&O, but nothing is stored for it yet.")
        st.dataframe(rows, hide_index=True, height=38 * len(rows) + 40, **_stretch(st.dataframe))
        for w in tables.data_warnings(r):
            st.caption("⚠ " + w)


def _detail(view, row, order):
    """Header on one line (picker | name, price, change, date | Open in Stock 360), then the tabs; the content of each tab scrolls in its own panel."""
    c1, c2, c3 = st.columns([1.6, 5.0, 1.8], vertical_alignment="center")
    with c1:
        st.selectbox("Instrument", order, key="wl_symbol", label_visibility="collapsed")
    with c2:
        st.markdown(head_html(row), unsafe_allow_html=True)
    with c3:
        nav.open_button("stock360", "Open in Stock 360", "wl_open_360", s360_request=row["symbol"])
    tabs = st.tabs(["Chart", "Indicators", "F&O"])
    with tabs[0]:
        _chart_tab(view, row)
    with tabs[1]:
        _indicator_tab(row)
    with tabs[2]:
        _fno_tab(row)


# ================================================================ the page
def render():
    view = ui.load_snapshot()
    if view.universe is None:
        ui.show_snapshot_problem(view.status)
        return
    st.markdown(CSS, unsafe_allow_html=True)
    u = view.universe
    valid = set(u["symbol"])
    path = ui.watchlist_path()
    wl, warnings = store.load(path, valid)
    if warnings:
        for w in warnings:
            st.warning(w)
        guard.backup(path)
        store.save(path, wl)
    names = list(wl.lists)
    if st.session_state.get("wl_list") not in names:
        st.session_state["wl_list"] = wl.active if wl.active in names else names[0]
    wl.active = st.session_state["wl_list"]
    if st.session_state.get("wl_list_saved") != wl.active:
        store.save(path, wl)
        st.session_state["wl_list_saved"] = wl.active
    toast = st.session_state.pop("wl_toast", None)
    if toast:
        st.toast(toast)
    symbols = wl.symbols()
    order = [s for s in symbols if s in valid]
    st.session_state["wl_order"] = order
    if order and st.session_state.get("wl_symbol") not in order:
        st.session_state["wl_symbol"] = order[0]
    actions = make_actions(path, valid)
    layout = st.session_state.get("wl_layout") or "Split"
    if layout not in LAYOUTS:
        layout = "Split"
    if layout == "Table":
        left, right = st.container(), st.container()
    else:
        left, right = st.columns([5, 7] if layout == "Split" else [8, 6], gap="medium")
    has_rows = False
    with left:
        top = st.columns([6.2, 0.7, 0.7], vertical_alignment="center")
        with top[0]:
            _list_switcher(names)
        with top[1]:
            _list_menu(wl, actions)
        with top[2]:
            _editor(path, wl, symbols, actions)
        mode = st.session_state.get("wl_mode") or "Rows"
        table_view = st.session_state.get("wl_view") or "Overview"
        # Step 44: search by symbol or company name: each entry reads "SYMBOL · Company name"; stocks already in the list stay visible with a tick
        _wl_names = {s: str(tables.display_name(s, n)) for s, n in zip(u["symbol"], u["name"] if "name" in u.columns else u["symbol"])}
        _wl_have = set(symbols)
        st.selectbox("Add a symbol", sorted(valid), index=None, key="wl_quick_add", placeholder="＋  Search by symbol or company name (e.g. mahindra)",
                     format_func=lambda s, _n=_wl_names, _h=_wl_have: f"{s} · {_n.get(s, s)}" + ("  ✓ in list" if s in _h else ""),
                     label_visibility="collapsed", on_change=actions["quick_add"])
        table = tables.build_table(u, symbols, table_view) if mode == "Table" else None
        if not order or (table is not None and table.empty):
            st.info("This list is empty. Search a symbol above to add the first one.")
        elif mode == "Rows":
            has_rows = True
            h1, h2 = st.columns([3, 2], vertical_alignment="center")
            with h1:
                st.markdown(f"<span class='wl-count'>{len(order)} / {store.MAX_SYMBOLS} · click a name to open it · hover a row for ↑ ↓ ⤒ ✕</span>", unsafe_allow_html=True)
            with h2:
                st.segmented_control("Mode", MODES, default="Rows", key="wl_mode", label_visibility="collapsed")
            with _list_box():
                _rows(u, order, actions)
        else:
            has_rows = True
            h1, h2 = st.columns([3, 2], vertical_alignment="center")
            with h1:
                table_view = st.segmented_control("View", list(tables.VIEWS), default="Overview", key="wl_view", label_visibility="collapsed") or "Overview"
            with h2:
                st.segmented_control("Mode", MODES, default="Rows", key="wl_mode", label_visibility="collapsed")
            table = tables.build_table(u, symbols, table_view)
            cfg = {h: st.column_config.NumberColumn(h, format=f) for h, f in tables.column_formats(table_view).items()}
            cfg["Symbol"] = st.column_config.TextColumn("Symbol", width="small")
            st.dataframe(tables.style_table(table), hide_index=True, height=min(36 * len(table) + 40, 640), column_config=cfg, on_select=_on_table_select,
                         selection_mode="single-row", key=table_key(), **_stretch(st.dataframe))
            idx = order.index(st.session_state["wl_symbol"])
            b1, b2, b3, b4 = st.columns([2.6, 0.7, 0.7, 2.2], vertical_alignment="center")
            with b1:
                st.caption(f"{len(order)} symbol(s) · click a row to see it" + (" on the right" if layout != "Table" else " below"))
            with b2:
                st.button("▲", key="wl_up", on_click=actions["up"], disabled=idx == 0, help="Move the selected symbol up", **_stretch(st.button))
            with b3:
                st.button("▼", key="wl_down", on_click=actions["down"], disabled=idx == len(order) - 1, help="Move the selected symbol down", **_stretch(st.button))
            with b4:
                st.button(f"✕ Remove {st.session_state['wl_symbol']}", key="wl_remove_sel", on_click=actions["remove_selected"], **_stretch(st.button))
    if has_rows:
        sym = st.session_state["wl_symbol"]
        row = u[u["symbol"] == sym].iloc[0]
        with right:
            _detail(view, row, order)
