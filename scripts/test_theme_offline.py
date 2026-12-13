"""Offline test of workspace/theme.py (the compact look and the grouped menu). No network, no database, no Breeze, no secrets.

A stylesheet can not be looked at here, so what is tested is what CAN be pinned down: that it never hides navigation or page content (only the Deploy button, the footer and its own injection element), keeps the top
padding above the fixed header, loads nothing from the internet, is well formed, switches off with BZW_COMPACT=0, and is injected exactly once; and that the grouping puts every page in the right drop-down, never
loses a page, and falls back to the plain row when Streamlit refuses groups. Streamlit's own test harness runs the real thing."""
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from streamlit.testing.v1 import AppTest
from workspace import theme as TH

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
class Pg:
    def __init__(self, title): self.title = title
    def __repr__(self): return f"Pg({self.title})"
ALL = ["Watchlist", "Screener", "Stock 360", "F&O Move", "Evidence", "Intraday OI", "Strategy Desk", "Signal Lab", "F&O Overview", "Swing F&O Check", "Signal Lab F&O", "Stops & VWAP", "Data Health"]
def titles(g): return {k: [p.title for p in v] for k, v in g.items()}

# ================================================================ 1. the grouping
G = TH.group_pages([Pg(t) for t in ALL])
check("ALL THIRTEEN PAGES LAND IN THE RIGHT DROP-DOWN, in the menu's order: Market (Watchlist, Screener, Stock 360), F&O (F&O Move, F&O Overview, Swing F&O Check, Evidence), Intraday (Intraday OI, Stops & VWAP, Strategy Desk), Research (Signal Lab, Signal Lab F&O), System (Data Health); no 'More' when nothing is unknown",
      lambda: titles(G) == {"Market": ["Watchlist", "Screener", "Stock 360"], "F&O": ["F&O Move", "F&O Overview", "Swing F&O Check", "Evidence"], "Intraday": ["Intraday OI", "Stops & VWAP", "Strategy Desk"], "Research": ["Signal Lab", "Signal Lab F&O"], "System": ["Data Health"]} and list(G) == ["Market", "F&O", "Intraday", "Research", "System"])
check("NO PAGE IS EVER LOST OR DUPLICATED: the grouped pages are exactly the pages given (same objects, each once), whatever the input order; an UNKNOWN TITLE (a page added later) goes to 'More', last", lambda: (lambda pages, g: sorted(id(p) for v in g.values() for p in v) == sorted(id(p) for p in pages))(*(lambda pgs: (pgs, TH.group_pages(pgs)))([Pg(t) for t in reversed(ALL)]))
      and (lambda g: list(g)[-1] == "More" and [p.title for p in g["More"]] == ["Brand New Page"] and sum(len(v) for v in g.values()) == 14)(TH.group_pages([Pg(t) for t in ALL] + [Pg("Brand New Page")])))
check("INSIDE A SECTION THE ORDER FOLLOWS THE MENU'S LIST, NOT THE INPUT ORDER (pages given reversed still come out Watchlist, Screener, Stock 360); a section whose pages are all absent is left out (no empty drop-down); two pages with the same title are both kept", lambda: titles(TH.group_pages([Pg(t) for t in reversed(ALL)]))["Market"] == ["Watchlist", "Screener", "Stock 360"]
      and "Research" not in TH.group_pages([Pg(t) for t in ALL if not t.startswith("Signal Lab")]) and (lambda g: [p.title for p in g["Market"]].count("Watchlist") == 2)(TH.group_pages([Pg(t) for t in ALL] + [Pg("Watchlist")])))
few = [Pg(t) for t in ALL[:6]]
unknown = [Pg(f"X{i}") for i in range(9)]
r_few, r_unknown = TH.group_pages(few), TH.group_pages(unknown)
check("FEW PAGES, OR NONE WITH A KNOWN TITLE, STAY A PLAIN ROW (grouping would only add clicks): six pages come back as the very same list; nine pages none of which is known come back as the same plain list, not a one-section 'More' menu", lambda: isinstance(r_few, list) and r_few == few and isinstance(r_unknown, list) and r_unknown == unknown)
check("EVERY TITLE THE WORKSPACE HAS TODAY IS KNOWN (so none relies on 'More'): the sections' titles are exactly the thirteen pages", lambda: sorted(t for _, ts in TH.SECTIONS for t in ts) == sorted(ALL) and len({t for _, ts in TH.SECTIONS for t in ts}) == 13)

# ================================================================ 2. the navigation call and its fallback
class FakeSt:
    def __init__(self, fail_on_dict=False, fail_always=False): self.calls, self.fail_on_dict, self.fail_always = [], fail_on_dict, fail_always
    def navigation(self, pages, position="top"):
        self.calls.append((type(pages).__name__, position))
        if self.fail_always or (self.fail_on_dict and isinstance(pages, dict)): raise TypeError("groups not supported")
        return "NAV"
pgs = [Pg(t) for t in ALL]
s1, s2, s3 = FakeSt(), FakeSt(fail_on_dict=True), FakeSt(fail_always=True)
def raised(fn):
    try:
        fn()
    except Exception as e:                                           # noqa: BLE001
        return type(e).__name__
check("THE MENU IS BUILT FROM THE GROUPS (one call, a dict, position top); IF STREAMLIT REFUSES GROUPS IT FALLS BACK TO THE PLAIN ROW (two calls: the dict, then the list); IF EVEN THE PLAIN ROW FAILS THE ERROR IS NOT HIDDEN; fewer pages go straight to the plain row",
      lambda: TH.navigation(s1, pgs) == "NAV" and s1.calls == [("dict", "top")] and TH.navigation(s2, pgs) == "NAV" and s2.calls == [("dict", "top"), ("list", "top")] and raised(lambda: TH.navigation(s3, pgs)) == "TypeError" and (lambda f: (TH.navigation(f, pgs[:4]), f.calls == [("list", "top")])[1])(FakeSt()))
s4, s5 = FakeSt(), FakeSt(fail_on_dict=True)
TH.navigation(s4, pgs, position="sidebar"); TH.navigation(s5, pgs, position="sidebar")
check("THE REQUESTED POSITION IS PASSED ON IN BOTH THE GROUPED CALL AND THE FALLBACK (here 'sidebar', not the default 'top')", lambda: s4.calls == [("dict", "sidebar")] and s5.calls == [("dict", "sidebar"), ("list", "sidebar")])

# ================================================================ 3. the stylesheet
css = TH.CSS
check("THE STYLESHEET IS WELL FORMED AND SELF-CONTAINED: braces balance, no @import, no url(...), no http address, no script", lambda: css.count("{") == css.count("}") > 10 and "@import" not in css and "url(" not in css and "http" not in css.lower() and "<script" not in css.lower() and "expression(" not in css.lower())
hides = [m.group(1).strip() for m in re.finditer(r"(?m)^(.+?)\s*\{[^}]*display:\s*none", css)] + [m.group(1).strip() for m in re.finditer(r"(?m)^(.+?)\s*\{[^}]*visibility:\s*hidden", css)]
check("IT HIDES ONLY THREE THINGS - THE DEPLOY BUTTON, THE FOOTER AND ITS OWN INJECTION ELEMENT - AND NEVER THE NAVIGATION BAR, THE HEADER, THE SIDEBAR, THE TABS OR ANY PAGE CONTENT", lambda: sorted(hides) == sorted(TH.HIDDEN) and all(w not in " ".join(hides) for w in ("stHeader", "stToolbar", "stSidebar", "stMainBlockContainer", "stDataFrame", "stMetric", "stTabs", "tab", "stNavigation")))
m = re.search(r"\.block-container\s*\{\s*padding:\s*([\d.]+)rem", css)
check("THE TOP PADDING KEEPS CONTENT BELOW THE FIXED TOP MENU: at least 4rem (the menu bar is about 3.75rem), so nothing slides under it; the base text is 14px; digits are aligned (tabular numbers) in tables and metrics; borders use a translucent grey that suits light and dark themes", lambda: m is not None and float(m.group(1)) >= 4.0 and "font-size: 14px" in css and css.count("tabular-nums") >= 2 and "rgba(128, 128, 128" in css)
check("THE STYLESHEET SETS NO COLOUR SCHEME: no background or text colour is forced on any Streamlit element (only the two optional .bzw-up / .bzw-down helper classes carry colour)", lambda: not re.search(r"(?m)^(?!\.bzw-)[^\n{]*\{[^}]*(?<![-\w])(background|background-color|color)\s*:", css))
check("BZW_COMPACT SWITCHES IT OFF: unset, '1' and 'yes' are on; '0', 'false', 'off', 'no' (any capitalisation, with spaces) are off", lambda: all((os.environ.pop("BZW_COMPACT", None), TH.compact_enabled())[1] for _ in [0]) and all((os.environ.__setitem__("BZW_COMPACT", v), TH.compact_enabled())[1] for v in ("1", "yes", "on", "")) and all((os.environ.__setitem__("BZW_COMPACT", v), not TH.compact_enabled())[1] for v in ("0", "false", "OFF", " No ")) and (os.environ.pop("BZW_COMPACT", None), True)[1])

# ================================================================ 4. in a running app
def run_app(env=None, fail_dict=False):
    code = f'''import sys
sys.path.insert(0, r"{ROOT}")
import streamlit as st
from workspace import theme
injected = theme.apply_compact()
st.session_state["injected"] = injected
def mk(name):
    def render(): st.write("page:" + name)
    render.__name__ = "render_" + "".join(c for c in name if c.isalnum())
    return render
real = st.navigation
def spy(pages, **kw):
    st.session_state["arg"] = ("dict:" + ",".join(pages)) if isinstance(pages, dict) else "list"
    if {fail_dict!r} and isinstance(pages, dict): raise TypeError("no groups here")
    return real(pages, **kw)
st.navigation = spy
titles = {ALL!r}
pages = [st.Page(mk(t), title=t, url_path=("" if i == 0 else "p%d" % i), default=(i == 0)) for i, t in enumerate(titles)]
theme.navigation(st, pages).run()
'''
    for k, v in (env or {}).items(): os.environ[k] = v
    try:
        at = AppTest.from_string(code, default_timeout=60)
        at.run()
    finally:
        for k in (env or {}): os.environ.pop(k, None)
    return at
A = run_app()
check("IN A RUNNING APP THE STYLESHEET IS INJECTED EXACTLY ONCE AND THE MENU IS GROUPED: no error, one <style> block (with the compact rules), the menu was built from the five sections, and the default page (Watchlist) rendered", lambda: not A.exception and A.session_state["injected"] is True and sum("<style>" in m.value for m in A.markdown) == 1 and "html { font-size: 14px; }" in next(m.value for m in A.markdown if "<style>" in m.value)
      and A.session_state["arg"] == "dict:Market,F&O,Intraday,Research,System" and any(m.value == "page:Watchlist" for m in A.markdown))
B = run_app(env={"BZW_COMPACT": "0"})
check("WITH BZW_COMPACT=0 NO STYLESHEET IS INJECTED (the app still runs and the menu is still grouped - the two pieces are independent)", lambda: not B.exception and B.session_state["injected"] is False and not any("<style>" in m.value for m in B.markdown) and B.session_state["arg"].startswith("dict:"))
C = run_app(fail_dict=True)
check("IN A STREAMLIT WITHOUT GROUPS THE APP STILL STARTS WITH THE PLAIN ROW (simulated: the dict call raises): no error, the default page renders", lambda: not C.exception and C.session_state["arg"] == "list" and any(m.value == "page:Watchlist" for m in C.markdown))
src = (ROOT / "workspace" / "theme.py").read_text(encoding="utf-8")
check("THE MODULE ONLY STYLES AND ARRANGES: no file or database access, no network, no Breeze, no order call, no secrets; its only environment read is BZW_COMPACT", lambda: all(w not in src for w in ("open(", "duckdb", "requests", "urllib", "breeze", "place_order", "secrets", "write_text", "subprocess")) and src.count("os.environ") == 1)
print(f"\nAll {passed} checks passed.")
