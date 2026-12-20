"""The account controls of every page (Step 38, redesigned in Step 41).
STEP 41: 'Account' and 'Sign out' sit ON THE MENU BAR, at the top right next to the menu, instead of on a row of their own. The 'Prices to ...' line stays at the top of the page, so a whole row is freed.
Change password opens in a centred WINDOW (a dialog) instead of a drop-down, so nothing on the page moves while you type, and the window closes after a successful change.
  * 'Choose my own'           type the new password twice; a strength bar and the reasons it is too weak are shown as soon as you leave the field.
  * 'Suggest a memorable one' three random passphrases of 4 to 6 words (workspace/passwords.py) are shown in plain text, you pick one and TYPE IT to confirm.
  * The current password is always asked for. A wrong one counts against the same lock as the sign-in form. The change is written atomically, read back and logged (never the password).
OTHER SESSIONS (unchanged from Step 38): after a password change every OTHER open session is signed out on its next click; the session that made the change keeps going.
Step 41b: the bar sits a little further left, so Streamlit's own 'Running' / 'Connecting' sign (top right) never covers Sign out.
main.py is unchanged: it still calls  account.top_row(ui). If the menu-bar placement or the window ever fails, the old one-line row is drawn instead, and Sign out always works.
"""
from __future__ import annotations

import streamlit as st

from workspace import auth, passwords, ui
from workspace import authcore as core

K = "acct_"
MODES = ["Choose my own", "Suggest a memorable one"]
WORD_CHOICES = [4, 5, 6]
SESSION_ENDED = "Your password was changed: please sign in again."
BAR_KEY = "bzw_acctbar"
BAR_CSS = """<style>
.st-key-bzw_acctbar {position: fixed; top: 0.45rem; right: 11rem; z-index: 1000002; width: auto !important; max-width: 22rem; background: transparent;}
.st-key-bzw_acctbar [data-testid="stHorizontalBlock"] {gap: 0.35rem; flex-wrap: nowrap; align-items: center;}
.st-key-bzw_acctbar [data-testid="stColumn"] {width: auto !important; flex: 0 0 auto !important; min-width: 0 !important;}
.st-key-bzw_acctbar button {min-height: 2rem; padding: 0.1rem 0.75rem; border-radius: 1rem; white-space: nowrap;}
.bzw-strength {height: 6px; border-radius: 3px; background: rgba(128,128,128,0.2); overflow: hidden; margin: 0.2rem 0 0.1rem 0;}
.bzw-strength > div {height: 100%; border-radius: 3px;}
</style>"""


# ================================================================ sessions
def enforce_session() -> None:
    """Sign this session out if the password was changed after it signed in. Does nothing without a login in use."""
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
    cur = st.session_state.get(K + "cands")
    if not cur or cur.get("words") != words:
        st.session_state.pop(K + "pick", None)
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
            sess["fp"] = passwords.fingerprint(auth.settings().password_hash)
        for k in ("cands", "pick", "cur", "new", "new2", "typed"):
            st.session_state.pop(K + k, None)
    return out


def strength(pw: str) -> tuple:
    """(score 0-4, label, colour, problems) for the strength bar. The problems are authcore's own rules, so the bar can never call a password good that the change would refuse."""
    problems = core.check_strength(pw) if pw else []
    if not pw:
        return 0, "", "#999999", []
    if problems:
        return 1, "Too weak", "#d92d20", problems
    n = len(pw)
    score = 2 if n < 16 else (3 if n < 22 else 4)
    return score, {2: "Fair", 3: "Good", 4: "Strong"}[score], {2: "#e0a000", 3: "#3a9d5d", 4: "#0a8f3c"}[score], []


def _strength_bar(pw: str):
    score, label, colour, problems = strength(pw)
    if not pw:
        return
    st.markdown(f"<div class='bzw-strength'><div style='width:{score * 25}%;background:{colour}'></div></div>", unsafe_allow_html=True)
    st.caption(label + (": " + "; ".join(problems) if problems else ""))


def _change_form(cfg) -> None:
    ok, why = passwords.can_change(cfg)
    if not ok:
        st.info(why)
        return
    mode = st.segmented_control("How", MODES, default=MODES[0], key=K + "mode", label_visibility="collapsed") or MODES[0]
    suggest = mode == MODES[1]
    current = st.text_input("Current password", type="password", key=K + "cur", autocomplete="current-password")
    if suggest:
        words = st.segmented_control("Words", WORD_CHOICES, default=4, key=K + "words", format_func=lambda n: f"{n} words") or 4
        chosen = st.radio("Pick one", _candidates(words), key=K + "pick", label_visibility="collapsed")
        st.caption(passwords.entropy_text(words) + ". Write it down or learn it, then type it below.")
        st.button("↻ Other suggestions", key=K + "more", on_click=_more, type="tertiary")
        typed = st.text_input("Type the passphrase to confirm", key=K + "typed", autocomplete="off")
        new, confirm = chosen, (typed or "").strip()
    else:
        new = st.text_input("New password", type="password", key=K + "new", autocomplete="new-password",
                            help=f"At least {core.MIN_PASSWORD_CHARS} characters. Several unrelated words are easy to remember and hard to guess.")
        _strength_bar(new or "")
        confirm = st.text_input("Repeat the new password", type="password", key=K + "new2", autocomplete="new-password")
        if confirm and new and confirm != new:
            st.caption(":red[The two new passwords are not the same.]")
    if st.button("Change password", key=K + "go", type="primary", **ui.stretch(st.button)):
        out = _submit(current or "", new or "", confirm or "")
        if out.ok:
            st.session_state[K + "done"] = out.message
            st.rerun()
        st.error(out.message)


def _dialog_body():
    cfg = auth.settings()
    st.caption(f"Signed in. The session ends after {cfg.idle_minutes} minutes without activity, or {cfg.max_hours} hours after you signed in.")
    _change_form(cfg)


_DIALOG = None
if hasattr(st, "dialog"):
    _DIALOG = st.dialog("Change password", width="small")(_dialog_body)


def account_menu() -> None:
    """The Account menu: who is signed in and 'Change password…' (a centred window). Falls back to the Step 38 drop-down when this Streamlit has no dialogs."""
    done = st.session_state.pop(K + "done", None)
    if done:
        st.toast("Password changed. " + done)
    with st.popover("👤 Account"):
        cfg = auth.settings()
        st.caption(f"Signed in · session ends after {cfg.idle_minutes} min idle or {cfg.max_hours} h")
        if _DIALOG is not None:
            if st.button("🔑 Change password…", key=K + "open", type="tertiary"):
                _DIALOG()
        else:
            st.markdown("**Change password**")
            _change_form(cfg)


# ================================================================ the row
def _columns(spec):
    try:
        return st.columns(spec, vertical_alignment="center")
    except TypeError:
        return st.columns(spec)


def _old_row(ui_mod):
    cols = _columns([7.4, 1.5, 1.2])
    with cols[0]:
        ui_mod.render_header(ui_mod.load_snapshot())
    with cols[1]:
        try:
            account_menu()
        except Exception:                                            # noqa: BLE001
            st.caption("Account menu unavailable.")
    with cols[2]:
        auth.sign_out_button()


def top_row(ui_mod=None) -> None:
    """The 'Prices to ...' line at the top of the page, and Account + Sign out on the menu bar (top right)."""
    ui_mod = ui_mod or ui
    enforce_session()
    if auth.SESSION_KEY not in st.session_state:
        ui_mod.render_header(ui_mod.load_snapshot())
        return
    try:
        bar = st.container(key=BAR_KEY)
    except TypeError:                                                # an older Streamlit without keyed containers: the Step 38 row
        _old_row(ui_mod)
        return
    st.markdown(BAR_CSS, unsafe_allow_html=True)
    with bar:
        c1, c2 = _columns([1, 1])
        with c1:
            try:
                account_menu()
            except Exception:                                        # noqa: BLE001 - st.stop and st.rerun pass through; a bug here must never take Sign out with it
                st.caption("Account unavailable")
        with c2:
            auth.sign_out_button()
    ui_mod.render_header(ui_mod.load_snapshot())
