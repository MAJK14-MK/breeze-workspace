"""The account row at the top of every page (Step 38): the 'Prices to ...' line, an Account menu with CHANGE PASSWORD, and Sign out, all on ONE line instead of two (that frees a row of space above the pages).

main.py calls  account.top_row(ui)  in place of the two lines  auth.sign_out_button()  and  ui.render_header(ui.load_snapshot()) . It does nothing new for a workspace that has no password (it just draws the
'Prices to ...' line, as before).

THE ACCOUNT MENU (only when a password is in use and it comes from the login file):
  * 'Choose my own' - type a new password twice; or 'Suggest a memorable one' - three random passphrases of 4 to 6 words (workspace/passwords.py) are shown IN PLAIN TEXT, you pick one and TYPE IT to confirm
    (so you have read it before it replaces your password).
  * It always asks for the CURRENT password. A wrong one counts against the same lock as the sign-in form (5 free, then 30 seconds and doubling), and while locked even the right one is not accepted.
  * The change is written atomically, read back, and logged (never the password) in data/auth/signins.log.

OTHER SESSIONS. Each signed-in session remembers a fingerprint of the password hash it signed in with. After a password change, every OTHER open session (another tab, your phone) finds that its fingerprint no
longer matches and is signed out on its next click; the session that made the change keeps going. A session that signed in before this step simply gets its fingerprint the first time it passes through here.

If the account menu itself ever fails, the page, the 'Prices to ...' line and Sign out still work.
"""
from __future__ import annotations

import streamlit as st

from workspace import auth, passwords, ui
from workspace import authcore as core

K = "acct_"
MODES = ["Choose my own", "Suggest a memorable one"]
WORD_CHOICES = [4, 5, 6]
SESSION_ENDED = "Your password was changed: please sign in again."


# ================================================================ sessions
def enforce_session() -> None:
    """Sign this session out if the password was changed after it signed in (see the module text). Does nothing without a login in use."""
    sess = st.session_state.get(auth.SESSION_KEY)
    if not isinstance(sess, dict):
        return
    cfg = auth.settings()
    if not cfg.configured:
        return
    fp = passwords.fingerprint(cfg.password_hash)
    if "fp" not in sess:
        sess["fp"] = fp
        return
    if sess["fp"] != fp:
        auth.audit().write("session ended (password changed)", auth._now())
        auth._clear_and_stop_with(SESSION_ENDED)
        st.rerun()


# ================================================================ the change-password form
def _candidates(words: int) -> list:
    """The three suggestions for `words` words, made once and kept until the user asks for others or changes the number of words."""
    cur = st.session_state.get(K + "cands")
    if not cur or cur.get("words") != words:
        st.session_state.pop(K + "pick", None)                       # an old choice is not one of the new options
        st.session_state[K + "cands"] = {"words": words, "list": passwords.suggest(3, words)}
    return st.session_state[K + "cands"]["list"]


def _more():
    st.session_state.pop(K + "cands", None)
    st.session_state.pop(K + "pick", None)


def _submit(current, new, confirm) -> passwords.Outcome:
    ip, _ = auth.visitor()
    out = passwords.change_password(core.login_path(auth.data_dir()), current, new, confirm, auth._THROTTLE, auth._now(), auth.audit(), ip)
    if out.ok:
        sess = st.session_state.get(auth.SESSION_KEY)
        if isinstance(sess, dict):
            sess["fp"] = passwords.fingerprint(auth.settings().password_hash)          # this session carries on; every other one is signed out
        st.session_state.pop(K + "cands", None)
        st.session_state.pop(K + "pick", None)
    return out


def _change_form(cfg) -> None:
    ok, why = passwords.can_change(cfg)
    if not ok:
        st.info(why)
        return
    mode = st.segmented_control("How to choose the new password", MODES, default=MODES[0], key=K + "mode", label_visibility="collapsed") or MODES[0]
    suggest = mode == MODES[1]
    chosen = ""
    if suggest:
        words = st.segmented_control("Words", WORD_CHOICES, default=4, key=K + "words", format_func=lambda n: f"{n} words") or 4
        cands = _candidates(words)
        chosen = st.radio("Pick one", cands, key=K + "pick", label_visibility="collapsed")
        st.caption(passwords.entropy_text(words) + ". Write it down or learn it, then type it below to confirm.")
        st.button("Other suggestions", key=K + "more", on_click=_more)
    with st.form(K + "form", clear_on_submit=True):
        current = st.text_input("Current password", type="password", key=K + "cur", autocomplete="current-password")
        if suggest:
            typed = st.text_input("Type the passphrase to confirm", key=K + "typed", autocomplete="off")
            new, confirm = chosen, typed.strip()
        else:
            new = st.text_input("New password", type="password", key=K + "new", autocomplete="new-password")
            confirm = st.text_input("Repeat the new password", type="password", key=K + "new2", autocomplete="new-password")
        go = st.form_submit_button("Change password")
    if not suggest:
        st.caption(f"At least {core.MIN_PASSWORD_CHARS} characters. Several unrelated words are easy to remember and hard to guess.")
    if go:
        out = _submit(current, new, confirm)
        (st.success if out.ok else st.error)(out.message)
        if out.ok:
            st.toast("Password changed.")


def account_menu() -> None:
    cfg = auth.settings()
    with st.popover("Account", **ui.stretch(st.popover)):
        st.caption(f"Signed in. This session ends after {cfg.idle_minutes} minutes without activity, or {cfg.max_hours} hours after you signed in.")
        st.markdown("**Change password**")
        _change_form(cfg)


# ================================================================ the row
def _columns(spec):
    try:
        return st.columns(spec, vertical_alignment="center")
    except TypeError:                                                # an older Streamlit without vertical_alignment
        return st.columns(spec)


def top_row(ui_mod=None) -> None:
    """The one-line header of every page. `ui_mod` is the workspace's ui module (it draws the 'Prices to ...' line)."""
    ui_mod = ui_mod or ui
    enforce_session()
    if auth.SESSION_KEY not in st.session_state:
        ui_mod.render_header(ui_mod.load_snapshot())
        return
    cols = _columns([7.4, 1.5, 1.2])
    with cols[0]:
        ui_mod.render_header(ui_mod.load_snapshot())
    with cols[1]:
        try:
            account_menu()
        except Exception:                                            # noqa: BLE001 - st.stop and st.rerun are not Exceptions and pass through; a bug here must never take the page or Sign out with it
            st.caption("Account menu unavailable.")
    with cols[2]:
        auth.sign_out_button()
