"""Step 37: run the new Watchlist page headless on YOUR REAL DATA (your snapshot, your real tables, charts and list store) and report whether it works - BEFORE you open it in the browser.

  python scripts/check_watchlist_live.py                 the new Kite-style page
  python scripts/check_watchlist_live.py --page classic  your original page, for comparison

What it does: it copies your lists file to a temporary folder and points the page at the COPY, so nothing can change your real lists (the real file's checksum is compared before and after and the result is printed).
Then, with Streamlit's own test runner, it opens the page, and tries every view (Overview, Swing, ...), every layout, and each of the first 12 symbols of the active list, in each case reporting any error with the
symbol or view it happened on. It reads your snapshot (read-only) and writes nothing in your project. No Breeze call, no order, no network.
Exit codes: 0 everything worked | 1 something raised an error or the page could not be run (the output says what).
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MAX_SYMBOLS = 12


def _md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest() if p.exists() else "(no file)"


def _short(e) -> str:
    return re.sub(r"\s+", " ", str(getattr(e, "value", e)))[:160]


def _plain(html_text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_text)).strip()


ARROWS = {"\u25b2": "up", "\u25bc": "down", "\u25a0": "flat"}


def _ascii(text: str) -> str:
    """Everything this script prints is plain ASCII (the arrows spelled out): a Windows console that is redirected to a file or a pipe uses an old code page that can not print them."""
    for k, v in ARROWS.items():
        text = text.replace(k, v)
    return text.encode("ascii", "replace").decode("ascii")


def run_live(page: str = "kite", out=print) -> int:
    raw_out = out
    out = lambda s: raw_out(_ascii(str(s)))                          # noqa: E731
    try:
        from streamlit.testing.v1 import AppTest
        from workspace import tables, ui
    except Exception as e:                                           # noqa: BLE001
        out(f"STOP: the workspace modules could not be loaded ({type(e).__name__}: {str(e)[:120]}). Run this from the project folder, in the environment you use for the workspace (the one with (.venv) in the prompt).")
        return 1
    module = f"watchlist_{page}"
    if not (ROOT / "workspace" / "views" / f"{module}.py").exists():
        out(f"STOP: workspace/views/{module}.py was not found.")
        return 1
    real = Path(ui.watchlist_path())
    before = _md5(real)
    tmp = Path(tempfile.mkdtemp(prefix="bzw_live_"))
    copy = tmp / "workspace" / "watchlists.json"
    copy.parent.mkdir(parents=True)
    if real.exists():
        shutil.copy2(real, copy)
    out(f"Real lists file: {real} ({'found' if real.exists() else 'not there yet: the page would create one'}). The page is pointed at a COPY: {copy}")
    ui.watchlist_path = lambda: copy                                 # the page asks ui for the path every time it runs
    script = f'import sys\nsys.path.insert(0, r"{ROOT}")\nfrom workspace.views import {module}\n{module}.render()\n'
    problems = []

    def go(label, state=None, picks=None):
        at = AppTest.from_string(script, default_timeout=180)
        for k, v in (state or {}).items():
            at.session_state[k] = v
        try:
            at.run()
            for k, v in (picks or {}).items():
                at.selectbox(key=k).select(v).run()
        except Exception as e:                                       # noqa: BLE001
            problems.append(f"{label}: could not be run ({type(e).__name__}: {_short(e)})")
            return None
        for e in at.exception:
            problems.append(f"{label}: ERROR {_short(e)}")
        return at

    base = go("the page")
    if base is None:
        return _finish(out, problems, before, real, tmp)
    errs = [e.value for e in base.error]
    if errs:
        out("The page shows an error message instead of the watchlist: " + _short(errs[0]))
        out("That is the workspace's own message (for example 'The workspace has no data yet'); nothing more can be checked until it is fixed.")
        problems.append("the page shows an error message: " + _short(errs[0]))
        return _finish(out, problems, before, real, tmp)
    names = [s.value for s in base.selectbox if getattr(s, "key", "") == "wl_list"]
    heads = [m.value for m in base.markdown if "wl-head" in m.value and "<style>" not in m.value]
    tabs = [t.label for t in base.tabs]
    frames = [d for d in base.dataframe]
    out(f"Active list: {names[0] if names else '?'} | table rows: {len(frames[0].value) if frames else 0} | tabs: {', '.join(tabs) or 'none'} | header: {_plain(heads[0]) if heads else '(not shown by this page)'}")
    for w in base.warning:
        out("Warning shown by the page: " + _short(w))
    symbols = []
    try:
        symbols = list(base.selectbox(key="wl_symbol").options)
    except Exception:                                                # noqa: BLE001
        pass
    views = list(tables.VIEWS) if hasattr(tables, "VIEWS") else []
    for v in views:
        at = go(f"view '{v}'", state={"wl_view": v})
        out(f"  view {v}: " + ("ok" if at is not None and not at.exception else "PROBLEM"))
    if page == "kite":
        for lay in ("Split", "Wide", "Table"):
            at = go(f"layout '{lay}'", state={"wl_layout": lay})
            out(f"  layout {lay}: " + ("ok" if at is not None and not at.exception else "PROBLEM"))
    bad = []
    for s in symbols[:MAX_SYMBOLS]:
        at = go(f"symbol {s}", picks={"wl_symbol": s})
        if at is None or at.exception:
            bad.append(s)
    out(f"  symbols tried: {', '.join(symbols[:MAX_SYMBOLS]) or 'none'}" + (f" | PROBLEM with: {', '.join(bad)}" if bad else " | all ok"))
    return _finish(out, problems, before, real, tmp, "view, layout and symbol" if page == "kite" else "view and symbol")


def _finish(out, problems, before, real, tmp, what="view, layout and symbol") -> int:
    after = _md5(real)
    out(f"Your real lists file was {'NOT touched (same checksum before and after)' if before == after else 'CHANGED - this should never happen: tell the chat'}.")
    shutil.rmtree(tmp, ignore_errors=True)
    if before != after:
        problems.append("the real lists file changed")
    if problems:
        out("\nRESULT: PROBLEMS")
        for p in problems[:25]:
            out(" - " + p)
        out("\nPaste this output into the chat.")
        return 1
    out(f"\nRESULT: OK - the page ran on your real data in every {what} tried.")
    return 0


def main(argv=None, out=print) -> int:
    ap = argparse.ArgumentParser(description="Run the Watchlist page on your real data, on a copy of your lists. See the top of this file.")
    ap.add_argument("--page", choices=["kite", "classic"], default="kite")
    args = ap.parse_args(argv)
    return run_live(args.page, out)


if __name__ == "__main__":
    raise SystemExit(main())
