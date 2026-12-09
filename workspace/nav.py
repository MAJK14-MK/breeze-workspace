"""Jumps between workspace pages. main.py registers each page once per run; a page asks for a jump with go_to()."""
from __future__ import annotations

import streamlit as st

PAGES: dict = {}


def register(key: str, page) -> None:
    PAGES[key] = page


def go_to(key: str, **state) -> bool:
    """Set session values for the target page, then switch to it. Returns False (and does nothing) when the page is not registered."""
    page = PAGES.get(key)
    if page is None:
        return False
    for k, v in state.items():
        st.session_state[k] = v
    st.switch_page(page)
    return True


def open_button(key: str, label: str, button_key: str, **state) -> bool:
    """A button that jumps to another page. Draws nothing when that page is not registered (for example when a page runs on its own)."""
    if key not in PAGES:
        return False
    if st.button(label, key=button_key):
        go_to(key, **state)
    return True
