"""The Streamlit side of the workspace login. main.py calls gate() right after set_page_config and BEFORE anything that reads data or draws a page, so a visitor who is not let in
never sees a page title, a symbol or a number. All the rules (when a login is required, the password check, the lock after wrong guesses, the session limits) are in workspace/authcore.py,
where they are tested without Streamlit; this file only draws the form and keeps the session.

THE ENTRY POINT. Every page of this workspace (watchlist, screener, ...) is served through main.py: st.navigation runs only after gate() has returned. gate() ends the script run with
st.stop() whenever the visitor is not let in, so no page function runs.

WHAT IS KEPT IN THE SESSION: only two timestamps (when you signed in, when you last did something). Signing out, an idle timeout and a session that is too old all clear the whole session,
so nothing you had selected stays behind.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import streamlit as st

from workspace import authcore as core

SESSION_KEY = "_bzw_auth"
_THROTTLE = core.Throttle()                      # one for the whole process, not per browser tab
_now = time.time                                 # the tests replace this to move the clock


def data_dir() -> Path:
    from workspace import ui
    return Path(ui.data_dir())


def settings() -> core.Settings:
    return core.load_settings(core.login_path(data_dir()))


def audit() -> core.AuditLog:
    return core.AuditLog(data_dir() / "auth" / "signins.log")


def bind_address() -> str:
    """The address the server was told to listen on, or '' when none was set (then Streamlit listens on every interface)."""
    try:
        v = st.get_option("server.address")
    except Exception:                                               # noqa: BLE001
        v = None
    return v.strip() if isinstance(v, str) else ""


def visitor() -> tuple:
    """(address, header names) of the browser making this request; ('', ()) when Streamlit does not say (the test runner, an old Streamlit)."""
    ctx = getattr(st, "context", None)
    try:
        ip = ctx.ip_address if ctx is not None else None
    except Exception:                                               # noqa: BLE001 - not available outside a real request
        ip = None
    try:
        names = list(ctx.headers.keys()) if ctx is not None else []
    except Exception:                                               # noqa: BLE001
        names = []
    return (ip if isinstance(ip, str) else ""), names


def _who(ip: str) -> str:
    return f" from {ip}" if ip else ""


def _clear_and_stop_with(message: str, level: str = "info"):
    """End the session: forget everything in it, say why, and show the sign-in form again on the next run."""
    st.session_state.clear()
    st.session_state["_bzw_notice"] = (level, message)


def _blocked(message: str):
    st.title("Breeze Workspace")
    st.error(message)
    st.code("python scripts/set_password.py", language="powershell")
    st.stop()


def _login_form(cfg: core.Settings, ip: str):
    log = audit()
    left, mid, right = st.columns([1, 1.4, 1])
    with mid:
        st.title("Breeze Workspace")
        notice = st.session_state.pop("_bzw_notice", None)
        if notice:
            getattr(st, notice[0])(notice[1])
        allowed, wait = _THROTTLE.check(_now())
        if not allowed:
            st.error(f"Too many wrong passwords. Try again in {core.wait_text(wait)}.")
        with st.form("bzw_login", clear_on_submit=True):
            pw = st.text_input("Password", type="password", key="bzw_pw", autocomplete="current-password")
            go = st.form_submit_button("Sign in")
        if go:
            now = _now()
            allowed, wait = _THROTTLE.check(now)
            if not allowed:
                st.error(f"Too many wrong passwords. Try again in {core.wait_text(wait)}.")
            elif core.verify_password(pw, cfg.password_hash):
                _THROTTLE.success()
                log.write(f"sign-in ok{_who(ip)}", now)
                st.session_state[SESSION_KEY] = {"login_at": now, "last_seen": now}
                st.rerun()
            else:
                lock = _THROTTLE.failure(now)
                log.write(f"sign-in FAILED{_who(ip)}" + (f", locked for {lock} s" if lock else ""), now)
                st.error("That password is not right." + (f" Locked for {core.wait_text(lock)}." if lock else ""))
        st.caption("Your session ends after " + (f"{cfg.idle_minutes} minutes without activity" if cfg.idle_minutes < 120 else f"{cfg.idle_minutes // 60} hours without activity") + f", or {cfg.max_hours} hours after you sign in.")
    st.stop()


def sign_out_button(label: str = "Sign out"):
    """A small sign-out control for the top of a page. Draws nothing when no login is in use."""
    if SESSION_KEY not in st.session_state:
        return
    try:
        clicked = st.button(label, key="bzw_signout", type="tertiary")
    except Exception:                                               # noqa: BLE001 - an older Streamlit without the 'tertiary' button type
        clicked = st.button(label, key="bzw_signout")
    if clicked:
        audit().write("signed out", _now())
        _clear_and_stop_with("You are signed out.")
        st.rerun()


def gate() -> str:
    """Let the visitor in, or draw the sign-in form / the lock screen and stop. Returns the mode that applied ('open', 'open_warn' or 'login') when the page may be shown."""
    cfg = settings()
    ip, header_names = visitor()
    remote = core.client_is_remote(ip, header_names)
    decision = core.decide(cfg, bind_address(), os.environ, remote)
    if decision.mode == "blocked":
        audit().write(f"blocked{_who(ip)}: " + ("no password" if not cfg.present else "login setting damaged"), _now())
        _blocked(decision.message)
    if decision.mode == "open_warn":
        st.warning(decision.message)
        return "open_warn"
    if decision.mode == "open":
        return "open"
    now = _now()
    state = core.session_status(st.session_state.get(SESSION_KEY), now, cfg.idle_minutes * 60, cfg.max_hours * 3600)
    if state == "ok":
        st.session_state[SESSION_KEY]["last_seen"] = now
        return "login"
    if state in ("idle", "expired"):
        audit().write(f"session ended ({state}){_who(ip)}", now)
        _clear_and_stop_with("You were signed out after being idle." if state == "idle" else "Your session ended: please sign in again.")
    _login_form(cfg, ip)
    return "login"
