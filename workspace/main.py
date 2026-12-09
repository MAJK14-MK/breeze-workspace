"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported

import streamlit as st                                              # noqa: E402

st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")

from workspace import ui                                            # noqa: E402
from workspace.views import data_health, watchlist                  # noqa: E402

ui.inject_css()
pages = [st.Page(watchlist.render, title="Watchlist", icon=":material/monitoring:", url_path="watchlist", default=True),
         st.Page(data_health.render, title="Data Health", icon=":material/health_and_safety:", url_path="data-health")]
try:
    nav = st.navigation(pages, position="top")
except TypeError:                                                   # an older Streamlit without a top navigation bar
    nav = st.navigation(pages)
ui.render_header(ui.load_snapshot())
nav.run()
