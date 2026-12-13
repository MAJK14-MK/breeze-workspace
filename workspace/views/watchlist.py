"""The Watchlist page. Step 37: the Kite-style layout is in watchlist_kite.py. This file only chooses between it and your original page, which is kept untouched as watchlist_classic.py:
the original is shown if the new page fails to load or raises an error (with a button to try the new one again), or always when BZW_WATCHLIST=classic is set before the workspace is started."""
from __future__ import annotations

import os

import streamlit as st

ERROR_KEY = "_wl_kite_error"


def render():
    from workspace.views import watchlist_classic
    if os.environ.get("BZW_WATCHLIST", "").strip().lower() == "classic":
        return watchlist_classic.render()
    if st.session_state.get(ERROR_KEY):
        st.warning(f"The new Watchlist layout hit a problem ({st.session_state[ERROR_KEY]}), so your original layout is shown. Your lists are not affected.")
        if st.button("Try the new layout again", key="_wl_kite_retry"):
            st.session_state.pop(ERROR_KEY, None)
            st.rerun()
        return watchlist_classic.render()
    try:
        from workspace.views import watchlist_kite
        return watchlist_kite.render()
    except Exception as e:                                           # noqa: BLE001 - Streamlit's own stop and rerun signals are not Exceptions, so they pass through
        st.session_state[ERROR_KEY] = f"{type(e).__name__}: {str(e)[:120]}"
        st.rerun()
