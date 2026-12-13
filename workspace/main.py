"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported

import streamlit as st                                              # noqa: E402

st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")

from workspace import nav, theme, ui                                       # noqa: E402
from workspace.views import data_health, evidence, fno_move, fno_overview, intraday, screener, signal_lab, signal_lab_fno, stock360, stops_vwap, strategy, swing_check, watchlist   # noqa: E402

ui.inject_css()
theme.apply_compact()
from workspace import auth                                         # noqa: E402
auth.gate()                                                         # nothing below runs for a visitor who is not let in
PAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),
             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False),
             ("stock360", stock360.render, "Stock 360", ":material/query_stats:", "stock-360", False),
             ("fno_move", fno_move.render, "F&O Move", ":material/swap_vert:", "fno-move", False),
             ("evidence", evidence.render, "Evidence", ":material/fact_check:", "evidence", False),
             ("intraday", intraday.render, "Intraday OI", ":material/timeline:", "intraday-oi", False),
             ("strategy", strategy.render, "Strategy Desk", ":material/calculate:", "strategy-desk", False),
             ("signal_lab", signal_lab.render, "Signal Lab", ":material/psychology:", "signal-lab", False),
             ("fno_overview", fno_overview.render, "F&O Overview", ":material/dashboard:", "fno-overview", False),
             ("swing_check", swing_check.render, "Swing F&O Check", ":material/rule:", "swing-check", False),
             ("signal_lab_fno", signal_lab_fno.render, "Signal Lab F&O", ":material/science:", "signal-lab-fno", False),
             ("stops_vwap", stops_vwap.render, "Stops & VWAP", ":material/straighten:", "stops-vwap", False),
             ("data_health", data_health.render, "Data Health", ":material/health_and_safety:", "data-health", False)]
pages = []
for key, fn, title, icon, path, default in PAGE_DEFS:
    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)
    nav.register(key, page)
    pages.append(page)
try:
    nav_bar = theme.navigation(st, pages, position="top")
except TypeError:                                                   # an older Streamlit without a top navigation bar
    nav_bar = st.navigation(pages)
try:
    from workspace import account                                  # noqa: E402
except ImportError:                                                 # the account module is missing: the old two lines
    auth.sign_out_button()
    ui.render_header(ui.load_snapshot())
else:
    account.top_row(ui)                                             # 'Prices to ...', the Account menu and Sign out on ONE line
nav_bar.run()
