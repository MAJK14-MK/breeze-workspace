"""Small checks that do not need Streamlit to be importable."""
from __future__ import annotations

import re

MIN_STREAMLIT = (1, 46)      # st.navigation(position='top'), st.badge, st.pills and st.segmented_control all exist from here


def parse_version(text: str) -> tuple:
    """'1.46.1' -> (1, 46, 1); '1.50.0.dev0' -> (1, 50, 0); anything unreadable -> ()."""
    m = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    return tuple(int(x) for x in m.groups() if x is not None) if m else ()


def streamlit_ok(version_text: str) -> tuple:
    """(ok, message). The message says what to run when the installed version is too old or unreadable."""
    v = parse_version(version_text)
    if not v:
        return False, f"Could not read the Streamlit version ({version_text!r}). Run:  pip install -U streamlit"
    if v[:2] < MIN_STREAMLIT:
        return False, f"Streamlit {version_text} is too old: the workspace needs {MIN_STREAMLIT[0]}.{MIN_STREAMLIT[1]} or newer. Run:  pip install -U streamlit"
    return True, f"Streamlit {version_text}"
