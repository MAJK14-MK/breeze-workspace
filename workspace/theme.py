"""The workspace's look (Step 36): a compact theme and a grouped top menu. Two small, independent pieces; neither changes what any page shows.

  apply_compact()     injects one stylesheet: smaller base text, tighter spacing between widgets, metric cards with a thin border, compact buttons, tabs, alerts and captions, aligned digits in tables, the
                      'Deploy' button and the footer removed. The top navigation bar and every page's content are never hidden. Switch it off with the environment variable BZW_COMPACT=0 (in the terminal before
                      starting the workspace: set BZW_COMPACT=0).
  navigation(st, pages)   the top menu with the pages GROUPED into drop-downs (Market, F&O, Intraday, Research, System) instead of one long row ending in '4 more'. If your Streamlit does not support groups it
                      quietly falls back to the plain row. A page whose title is not in the list goes to 'More', so a page added later is never lost.

THE STYLESHEET IS A FIRST PASS made without seeing the pages on screen: it only uses neutral colours (so it suits the light and the dark theme), keeps the top padding above the fixed header, and touches
spacing, size and borders, never colour schemes or visibility of content. If something looks wrong, set BZW_COMPACT=0 to compare, and send a screenshot.
"""
from __future__ import annotations

import os

SECTIONS = (("Market", ("Watchlist", "Screener", "Stock 360")),
            ("F&O", ("F&O Move", "F&O Overview", "Swing F&O Check", "Evidence")),
            ("Intraday", ("Intraday OI", "Stops & VWAP", "Strategy Desk")),
            ("Research", ("Signal Lab", "Signal Lab F&O")),
            ("System", ("Data Health",)))
MIN_PAGES_TO_GROUP = 7
EDGE = "rgba(128, 128, 128, 0.28)"
CSS = f"""
html {{ font-size: 14px; }}
[data-testid="stMainBlockContainer"], .block-container {{ padding: 4.6rem 1.4rem 2rem 1.4rem; max-width: 100%; }}
[data-testid="stVerticalBlock"] {{ gap: 0.6rem; }}
[data-testid="stHorizontalBlock"] {{ gap: 0.7rem; }}
h1 {{ font-size: 1.6rem; padding: 0.2rem 0 0.4rem 0; }}
h2 {{ font-size: 1.3rem; padding: 0.2rem 0 0.3rem 0; }}
h3 {{ font-size: 1.12rem; padding: 0.15rem 0 0.25rem 0; }}
hr {{ margin: 0.7rem 0; }}
[data-testid="stCaptionContainer"] {{ font-size: 0.78rem; line-height: 1.35; }}
[data-testid="stWidgetLabel"] p, label p {{ font-size: 0.8rem; margin-bottom: 0.15rem; }}
[data-testid="stMetric"] {{ border: 1px solid {EDGE}; border-radius: 0.6rem; padding: 0.5rem 0.8rem; }}
[data-testid="stMetricLabel"] p {{ font-size: 0.75rem; }}
[data-testid="stMetricValue"] {{ font-size: 1.3rem; font-variant-numeric: tabular-nums; }}
[data-testid="stDataFrame"] {{ border: 1px solid {EDGE}; border-radius: 0.6rem; font-variant-numeric: tabular-nums; }}
[data-testid="stExpander"] {{ border-radius: 0.6rem; }}
[data-testid="stAlert"] {{ padding: 0.5rem 0.8rem; border-radius: 0.6rem; }}
.stButton > button, [data-testid^="stBaseButton"] {{ min-height: 2rem; padding: 0.15rem 0.8rem; border-radius: 0.5rem; }}
button[role="tab"] {{ padding: 0.35rem 0.9rem; }}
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
    """The pages as {section: [pages]} in the order of SECTIONS (a page keeps the order it had inside its section; unknown titles go last under 'More'; empty sections are left out), or the plain list when there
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
