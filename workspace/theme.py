"""The workspace's look (Step 36, refined in Step 41): a compact theme and a grouped top menu. Two small, independent pieces; neither changes what any page shows or calculates.
  apply_compact()     injects one stylesheet: smaller base text, tighter spacing, a slimmer gap under the top menu, a clean header line with a red accent on the open menu item, bordered metric cards,
                      compact buttons, tabs, alerts and captions, aligned digits in tables, the 'Deploy' button and the footer removed. Page content is never hidden.
                      Switch it off with the environment variable BZW_COMPACT=0 (in the terminal before starting the workspace: set BZW_COMPACT=0).
  navigation(st, pages)   the top menu with the pages GROUPED into drop-downs, in the order you work through a day:
                      Markets (Watchlist, Screener, Stock 360) | F&O (Overview, Move, Swing check, Strategy Desk) | Intraday (Intraday OI, Stops & VWAP) | Research (Signal Lab, Signal Lab F&O, Evidence) | System (Data Health).
                      If your Streamlit does not support groups it quietly falls back to the plain row. A page whose title is not in the list goes to 'More', so a page added later is never lost.
Step 41 changes from Step 36: the menu sections (Strategy Desk moved to F&O, Evidence to Research, 'Market' renamed 'Markets'), less space under the menu, the header line and accent. The functions and
their arguments are unchanged, so workspace/main.py needs no change.
"""
from __future__ import annotations

import os

SECTIONS = (("Markets", ("Watchlist", "Screener", "Stock 360")),
            ("F&O", ("F&O Overview", "F&O Move", "Swing F&O Check", "Strategy Desk")),
            ("Intraday", ("Intraday OI", "Stops & VWAP")),
            ("Research", ("Signal Lab", "Signal Lab F&O", "Evidence")),
            ("System", ("Data Health",)))
MIN_PAGES_TO_GROUP = 7
EDGE = "rgba(128, 128, 128, 0.22)"
ACCENT = "#e5483f"            # the red of the open menu item and focused inputs
CSS = f"""
html {{ font-size: 14px; }}
[data-testid="stHeader"] {{ border-bottom: 1px solid {EDGE}; }}
[data-testid="stMainBlockContainer"], .block-container {{ padding: 4.0rem 1.2rem 1.5rem 1.2rem; max-width: 100%; }}
[data-testid="stVerticalBlock"] {{ gap: 0.5rem; }}
[data-testid="stHorizontalBlock"] {{ gap: 0.6rem; }}
h1 {{ font-size: 1.45rem; padding: 0.1rem 0 0.3rem 0; }}
h2 {{ font-size: 1.2rem; padding: 0.1rem 0 0.25rem 0; }}
h3 {{ font-size: 1.05rem; padding: 0.1rem 0 0.2rem 0; }}
hr {{ margin: 0.5rem 0; }}
[data-testid="stCaptionContainer"] {{ font-size: 0.76rem; line-height: 1.35; opacity: 0.85; }}
[data-testid="stWidgetLabel"] p, label p {{ font-size: 0.78rem; margin-bottom: 0.1rem; }}
[data-testid="stMetric"] {{ border: 1px solid {EDGE}; border-radius: 0.5rem; padding: 0.45rem 0.75rem; }}
[data-testid="stMetricLabel"] p {{ font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.02em; opacity: 0.8; }}
[data-testid="stMetricValue"] {{ font-size: 1.2rem; font-variant-numeric: tabular-nums; }}
[data-testid="stDataFrame"] {{ border: 1px solid {EDGE}; border-radius: 0.5rem; font-variant-numeric: tabular-nums; }}
[data-testid="stExpander"] {{ border-radius: 0.5rem; }}
[data-testid="stAlert"] {{ padding: 0.45rem 0.75rem; border-radius: 0.5rem; }}
.stButton > button, [data-testid^="stBaseButton"] {{ min-height: 1.9rem; padding: 0.1rem 0.75rem; border-radius: 0.4rem; }}
.stButton > button:hover {{ border-color: {ACCENT}; color: {ACCENT}; }}
button[role="tab"] {{ padding: 0.3rem 0.85rem; }}
button[role="tab"][aria-selected="true"] {{ color: {ACCENT}; }}
[data-baseweb="tab-highlight"] {{ background-color: {ACCENT}; }}
[data-baseweb="input"]:focus-within, [data-baseweb="select"] > div:focus-within {{ border-color: {ACCENT}; }}
[data-testid="stHeader"] a[aria-current="page"], [data-testid="stHeader"] [aria-selected="true"] {{ color: {ACCENT}; }}
[data-testid="stAppDeployButton"] {{ display: none; }}
footer {{ visibility: hidden; height: 0; }}
[data-testid="stElementContainer"]:has(> [data-testid="stMarkdown"] style) {{ display: none; }}
.bzw-up {{ color: #0a8f3c; }}
.bzw-down {{ color: #d92d20; }}
"""
HIDDEN = ("[data-testid=\"stAppDeployButton\"]", "footer", "[data-testid=\"stElementContainer\"]:has(> [data-testid=\"stMarkdown\"] style)")


def compact_enabled() -> bool:
    return os.environ.get("BZW_COMPACT", "1").strip().lower() not in ("0", "false", "off", "no")


def apply_compact() -> bool:
    """Inject the stylesheet (unless switched off). Returns whether it was injected."""
    if not compact_enabled():
        return False
    import streamlit as st
    st.markdown(f"<style>{CSS}</style>", unsafe_allow_html=True)
    return True


def group_pages(pages) -> object:
    """The pages as {section: [pages]} in the order of SECTIONS (a page keeps the order it has inside its section; unknown titles go last under 'More'; empty sections are left out), or the plain list when there
    are too few pages to be worth grouping (or no page has a known title)."""
    pages = list(pages)
    if len(pages) < MIN_PAGES_TO_GROUP:
        return pages
    by_title = {}
    for p in pages:
        by_title.setdefault(getattr(p, "title", None), []).append(p)
    groups, used = {}, set()
    for section, titles in SECTIONS:
        members = [p for t in titles for p in by_title.get(t, [])]
        if members:
            groups[section] = members
            used.update(id(p) for p in members)
    rest = [p for p in pages if id(p) not in used]
    if not groups:
        return pages
    if rest:
        groups["More"] = rest
    return groups


def navigation(st, pages, position: str = "top"):
    """st.navigation with the pages grouped; the plain row when grouping is not possible or not supported."""
    grouped = group_pages(pages)
    if isinstance(grouped, dict):
        try:
            return st.navigation(grouped, position=position)
        except Exception:                                            # noqa: BLE001 - an older Streamlit without groups in the top menu: use the plain row
            pass
    return st.navigation(list(pages), position=position)
