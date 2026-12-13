"""Offline test of workspace/account.py (the one-line account row and CHANGE PASSWORD) running with YOUR workspace/auth.py and workspace/authcore.py. No network, no Breeze, no database, no secrets: every data folder
is a temporary one and every password is made up.

The page is run with Streamlit's own test runner (AppTest), exactly as in the browser: a tiny script does what main.py does (auth.gate(), then account.top_row(ui)) and then writes PAGE-CONTENT, so 'the page is shown'
means that text is on the screen and 'signed out' means it is not (the sign-in form is). The snapshot (which only feeds the 'Prices to ...' line) is replaced by a fixed one, the clock is a variable the test moves,
and the lock (auth._THROTTLE) is a fresh one for every scenario. What is checked, above all: a password can not be changed without the current one, the lock is the one of the sign-in form, a failed change
leaves the login file untouched, every OTHER session is signed out after a change while this one carries on, and no password ever appears on screen after being typed, in the log or in the file."""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from streamlit.testing.v1 import AppTest
from workspace import account, auth, passwords as P, ui
from workspace import authcore as core

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1
TMP = Path(tempfile.mkdtemp(prefix="bzw_s38a_"))
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
OLD, NEW = "old-password-for-tests-12345", "tiger-vivid-copper-lemon"
CLOCK = [1_800_000_000.0]
auth._now = lambda: CLOCK[0]
ui.load_snapshot = lambda: ui.SnapshotView({"state": "fresh", "meta": {"built_at": "b", "dates": {"prices": "2026-12-11", "futures": "2026-12-11", "options": "2026-12-11"}}, "built_at": "2026-12-12 09:15"}, pd.DataFrame({"symbol": ["A"]}))
SCRIPT = f'import sys\nsys.path.insert(0, r"{ROOT}")\nimport streamlit as st\nfrom workspace import auth, account, ui\nauth.gate()\naccount.top_row(ui)\nst.write("PAGE-CONTENT")\n'
def make(name, password=OLD, login=True):
    d = TMP / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    if login:
        core.write_login(core.login_path(d), core.hash_password(password), 45, 8)
    return d
def seed(at, fp=None):
    s = {"login_at": CLOCK[0] - 10, "last_seen": CLOCK[0] - 10}
    if fp is not None: s["fp"] = fp
    at.session_state["_bzw_auth"] = s
def run(d, signed_in=True, fp=None, state=None, env=None):
    os.environ["BZW_WORKSPACE_DATA"] = str(d)
    for k, v in (env or {}).items(): os.environ[k] = v
    auth._THROTTLE = core.Throttle()
    at = AppTest.from_string(SCRIPT, default_timeout=120)
    if signed_in: seed(at, fp)
    for k, v in (state or {}).items(): at.session_state[k] = v
    try:
        at.run()
    finally:
        for k in (env or {}): os.environ.pop(k, None)
    return at
def again(at, d=None):
    if d is not None: os.environ["BZW_WORKSPACE_DATA"] = str(d)
    at.run()
    return at
def page(at): return any(m.value == "PAGE-CONTENT" for m in at.markdown)
def exc(at): return [e.value[:140] for e in at.exception]
def hash_of(d): return core.load_settings(core.login_path(d), {}).password_hash
def submit(at): at.button(key="FormSubmitter:acct_form-Change password").click().run(); return at
def fill_own(at, cur, new, new2=None):
    at.text_input(key="acct_cur").set_value(cur); at.text_input(key="acct_new").set_value(new); at.text_input(key="acct_new2").set_value(new if new2 is None else new2)
def errors(at): return " | ".join(e.value for e in at.error)
def texts(at): return " ".join(e.value for k in ("markdown", "caption", "info", "warning", "error", "success") for e in getattr(at, k))
def walk(el):
    yield el
    for k in sorted(getattr(el, "children", {})):
        yield from walk(el.children[k])
def log_text(d):
    p = d / "auth" / "signins.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""

# ================================================================ 1. the row
D1 = make("row"); A1 = run(D1)
row = next(x for x in A1.main.children.values() if type(x).__name__ == "Block")
cols = [c for c in row.children.values() if type(c).__name__ == "Column"]
check("SIGNED IN, THE TOP IS ONE ROW OF THREE: the 'Prices to ...' line on the left, the Account menu in the middle and 'Sign out' on the right - and the page below it; before this step they were two separate rows",
      lambda: not exc(A1) and page(A1) and len(cols) == 3 and any("Prices to" in getattr(x, "value", "") for x in walk(cols[0])) and any(getattr(x, "type", "") == "popover" for x in walk(cols[1])) and any(getattr(x, "key", "") == "bzw_signout" for x in walk(cols[2])) and len(A1.get("popover")) == 1)
check("THE ACCOUNT MENU SAYS HOW LONG THE SESSION LASTS (from the login file: 45 minutes without activity, 8 hours in all) AND OFFERS 'Change password' with the choice 'Choose my own' / 'Suggest a memorable one'", lambda: any("Signed in. This session ends after 45 minutes without activity, or 8 hours after you signed in." in c.value for c in A1.caption) and any("Change password" in m.value for m in A1.markdown) and [b.label for b in A1.button] == ["Change password", "Sign out"])
D1b = make("open", login=False); A1b = run(D1b, signed_in=False)
check("WITH NO PASSWORD IN USE THE ROW IS JUST THE 'PRICES TO ...' LINE, AS BEFORE: no Account menu, no Sign out, nothing about passwords, and the page is shown", lambda: not exc(A1b) and page(A1b) and any("Prices to" in m.value for m in A1b.markdown) and not A1b.get("popover") and not [b for b in A1b.button if b.label == "Sign out"] and "password" not in " ".join(m.value for m in A1b.markdown).lower())
env_hash = core.hash_password("env-password-12345-xyz"); D1c = make("envpw", login=False)
A1c = run(D1c, env={core.ENV_HASH: env_hash})
check("A PASSWORD THAT COMES FROM THE BZW_PASSWORD_HASH VARIABLE CAN NOT BE CHANGED HERE: the Account menu says so (naming the variable) and shows no form; Sign out is still there", lambda: not exc(A1c) and any(core.ENV_HASH in i.value for i in A1c.info) and not [b for b in A1c.button if b.label == "Change password"] and [b.label for b in A1c.button] == ["Sign out"])

# ================================================================ 2. changing it: my own password
D2 = make("own"); A2 = run(D2); log_before = log_text(D2); h_old = hash_of(D2)
fill_own(A2, OLD, NEW); submit(A2)
check("A CORRECT CHANGE WITH MY OWN PASSWORD: the login file holds the new password and no longer the old one, a green message says it was changed and that other sessions are signed out, and a toast says 'Password changed.'", lambda: not exc(A2) and core.verify_password(NEW, hash_of(D2)) and not core.verify_password(OLD, hash_of(D2)) and any("Your password was changed" in s.value and "every other open session is signed out" in s.value for s in A2.success) and any(t.value == "Password changed." for t in A2.toast))
check("THIS SESSION CARRIES ON: the page is still shown after the change and its session fingerprint was moved to the new password (so it is not signed out by its own change); the idle and maximum times in the file are unchanged (45 minutes, 8 hours)", lambda: page(A2) and A2.session_state["_bzw_auth"]["fp"] == P.fingerprint(hash_of(D2)) and core.load_settings(core.login_path(D2), {}).idle_minutes == 45 and core.load_settings(core.login_path(D2), {}).max_hours == 8 and not exc(again(A2)) and page(A2))
check("NOTHING SECRET IS LEFT ANYWHERE: the sign-in log gained exactly 'password changed' (no password), the log and the login file contain neither the old nor the new password, the typed passwords are not in any text on the screen, and the form is built with clear_on_submit=True (Streamlit empties the boxes after submitting; the test runner does not imitate that, so it is checked in the source)", lambda: log_text(D2).count("password changed") == 1 and OLD not in log_text(D2) and NEW not in log_text(D2) and OLD not in core.login_path(D2).read_text() and NEW not in core.login_path(D2).read_text() and NEW not in texts(A2) and OLD not in texts(A2) and 'st.form(K + "form", clear_on_submit=True)' in (ROOT / "workspace" / "account.py").read_text(encoding="utf-8"))
A2b = run(D2, signed_in=False)
A2b.text_input(key="bzw_pw").set_value(NEW); A2b.button(key="FormSubmitter:bzw_login-Sign in").click().run()
A2c = run(D2, signed_in=False)
A2c.text_input(key="bzw_pw").set_value(OLD); A2c.button(key="FormSubmitter:bzw_login-Sign in").click().run()
check("THE NEW PASSWORD SIGNS IN THROUGH THE REAL SIGN-IN FORM AND THE OLD ONE DOES NOT: after typing the new one the page appears with the account row; the old one gives 'That password is not right.'", lambda: not exc(A2b) and page(A2b) and any(getattr(x, "type", "") == "popover" for x in walk(A2b.main)) and not page(A2c) and any("That password is not right." in e.value for e in A2c.error))
check("A SESSION THAT SIGNS IN FOR REAL GETS ITS FINGERPRINT THE FIRST TIME IT PASSES THROUGH THE ROW (so a later password change can sign it out)", lambda: A2b.session_state["_bzw_auth"].get("fp") == P.fingerprint(hash_of(D2)))

# ---- refusals leave everything as it was
def refused_with(name, cur, new, new2, expect, fails=None):
    d = make(name); a = run(d); snap = md5(core.login_path(d)); fill_own(a, cur, new, new2); submit(a)
    ok = not exc(a) and expect in errors(a) and md5(core.login_path(d)) == snap and not a.success and page(a)
    return ok and (fails is None or auth._THROTTLE.fails == fails), d, a
r_w, d_w, a_w = refused_with("wrongcur", "not-the-password-0000", NEW, None, "The current password is not right.", fails=1)
check("A WRONG CURRENT PASSWORD CHANGES NOTHING: a red 'The current password is not right.', the file is byte for byte the same, one failure is counted on the shared lock, the sign-in log says 'password change FAILED (wrong current password)', and the page stays usable", lambda: r_w and "password change FAILED (wrong current password)" in log_text(d_w) and "not-the-password-0000" not in log_text(d_w) and "not-the-password-0000" not in texts(a_w))
r_k, _, _ = refused_with("weaknew", OLD, "short1", None, "not strong enough: it is shorter than 12 characters", fails=0)
r_m, _, _ = refused_with("mismatch", OLD, NEW, NEW + "x", "The two new passwords are not the same.", fails=0)
r_s, _, _ = refused_with("samepw", OLD, OLD, None, "must be different from the current one", fails=0)
check("A WEAK NEW PASSWORD, TWO NEW PASSWORDS THAT DIFFER, AND A NEW PASSWORD EQUAL TO THE OLD ONE ARE EACH REFUSED WITH THE REASON, CHANGE NOTHING AND COUNT AS NO GUESS", lambda: r_k and r_m and r_s)
D3 = make("locked"); A3 = run(D3); snap3 = md5(core.login_path(D3))
for i in range(5):
    fill_own(A3, f"wrong-guess-number-{i}-xyz", NEW); submit(A3); CLOCK[0] += 1
fill_own(A3, OLD, NEW); submit(A3)
check("THE LOCK IS THE ONE OF THE SIGN-IN FORM: after five wrong current passwords the form says 'Locked for 30 second(s)'; the CORRECT current password is then refused too ('Too many wrong passwords. Try again in ...'), and nothing changed", lambda: not exc(A3) and "Too many wrong passwords. Try again in" in errors(A3) and md5(core.login_path(D3)) == snap3 and core.verify_password(OLD, hash_of(D3)) and log_text(D3).count("password change FAILED") == 5 and "locked for 30 s" in log_text(D3))
CLOCK[0] += 120
fill_own(A3, OLD, NEW); submit(A3)
check("...AND ONCE THE LOCK HAS PASSED THE RIGHT CURRENT PASSWORD WORKS AGAIN", lambda: core.verify_password(NEW, hash_of(D3)) and any("Your password was changed" in s.value for s in A3.success))
D3b = make("sharedlock"); A3b = run(D3b)
for i in range(5): auth._THROTTLE.failure(CLOCK[0] + i)           # five wrong passwords typed in the SIGN-IN form (the same lock object)
os.environ["BZW_WORKSPACE_DATA"] = str(D3b); fill_own(A3b, OLD, NEW); submit(A3b)
check("WRONG PASSWORDS TYPED IN THE SIGN-IN FORM ALSO LOCK THE CHANGE FORM (one lock for both): the right current password is refused while locked", lambda: "Too many wrong passwords. Try again in" in errors(A3b) and core.verify_password(OLD, hash_of(D3b)))

# ================================================================ 3. changing it: a memorable passphrase
D4 = make("suggest"); A4 = run(D4, state={"acct_mode": "Suggest a memorable one"})
opts = list(A4.radio(key="acct_pick").options)
check("'SUGGEST A MEMORABLE ONE' SHOWS THREE PASSPHRASES IN PLAIN TEXT, each of 4 hyphen-separated words from the list, all different, each acceptable as a password, with the strength in words ('4 random words, about 48 bits') and an 'Other suggestions' button; the form asks for the current password and for the passphrase to be TYPED",
      lambda: not exc(A4) and len(opts) == len(set(opts)) == 3 and all(len(o.split("-")) == 4 and core.check_strength(o) == [] for o in opts) and any("4 random words, about 48 bits" in c.value for c in A4.caption) and "acct_more" in [b.key for b in A4.button] and [t.label for t in A4.text_input] == ["Current password", "Type the passphrase to confirm"] and not [t for t in A4.text_input if t.type == "password" and t.label != "Current password"])
second = opts[1]
A4.radio(key="acct_pick").set_value(second).run()
A4.text_input(key="acct_cur").set_value(OLD); A4.text_input(key="acct_typed").set_value("  " + second + " "); submit(A4)
check("CHOOSING THE SECOND SUGGESTION AND TYPING IT (spaces around it are forgiven) CHANGES THE PASSWORD TO EXACTLY THAT PASSPHRASE: it signs in, the old one does not, a green message says so, and the session carries on", lambda: not exc(A4) and core.verify_password(second, hash_of(D4)) and not core.verify_password(opts[0], hash_of(D4)) and not core.verify_password(OLD, hash_of(D4)) and any("Your password was changed" in s.value for s in A4.success) and page(A4))
D5 = make("typedwrong"); A5 = run(D5, state={"acct_mode": "Suggest a memorable one"}); o5 = list(A5.radio(key="acct_pick").options); snap5 = md5(core.login_path(D5))
A5.text_input(key="acct_cur").set_value(OLD); A5.text_input(key="acct_typed").set_value(o5[1]); submit(A5)
check("TYPING A DIFFERENT SUGGESTION THAN THE ONE PICKED (so you have not really read the one you chose) IS REFUSED: 'The two new passwords are not the same.', nothing changed, no failure counted", lambda: "The two new passwords are not the same." in errors(A5) and md5(core.login_path(D5)) == snap5 and auth._THROTTLE.fails == 0)
D6 = make("words"); A6 = run(D6, state={"acct_mode": "Suggest a memorable one"}); first = list(A6.radio(key="acct_pick").options)
A6.session_state["acct_words"] = 5; A6.run(); five = list(A6.radio(key="acct_pick").options)
check("ASKING FOR 5 WORDS REPLACES THE SUGGESTIONS BY 5-WORD ONES WITHOUT AN ERROR (the old choice is not carried over) and the caption says 'about 60 bits'; 6 words say 'about 73 bits'", lambda: not exc(A6) and all(len(o.split("-")) == 5 for o in five) and set(five).isdisjoint(first) and any("5 random words, about 60 bits" in c.value for c in A6.caption) and (lambda a: (a.session_state.__setitem__("acct_words", 6), a.run(), not exc(a) and all(len(o.split("-")) == 6 for o in a.radio(key="acct_pick").options) and any("about 73 bits" in c.value for c in a.caption))[2])(A6))
A6.button(key="acct_more").click().run(); other = list(A6.radio(key="acct_pick").options)
check("'OTHER SUGGESTIONS' MAKES THREE NEW ONES (none of the previous three) WITHOUT AN ERROR, and the number of words is kept", lambda: not exc(A6) and len(other) == 3 and set(other).isdisjoint(five) and all(len(o.split("-")) == 6 for o in other))
A6c = run(D6, state={"acct_mode": "Suggest a memorable one"}); A6d = run(D6, state={"acct_mode": "Suggest a memorable one"})
check("THE SUGGESTIONS ARE KEPT WHILE YOU TYPE (a rerun does not change them - or you could never type one) BUT ARE NEW FOR A NEW SESSION", lambda: list(again(A6c).radio(key="acct_pick").options) == list(A6c.radio(key="acct_pick").options) and list(A6c.radio(key="acct_pick").options) != list(A6d.radio(key="acct_pick").options))

# ================================================================ 4. other sessions
D7 = make("sessions"); fp_old = P.fingerprint(hash_of(D7))
Aphone = run(D7, fp=fp_old); Alap = run(D7, fp=fp_old)
check("BEFORE ANY CHANGE BOTH SESSIONS ARE SIGNED IN AND SHOW THE PAGE", lambda: page(Aphone) and page(Alap) and not exc(Aphone) and not exc(Alap))
fill_own(Alap, OLD, NEW); submit(Alap)
os.environ["BZW_WORKSPACE_DATA"] = str(D7); Aphone.run()
check("AFTER A CHANGE FROM ONE SESSION THE OTHER IS SIGNED OUT ON ITS NEXT CLICK: it shows the sign-in form with 'Your password was changed: please sign in again.' and NOT the page, the sign-in log says 'session ended (password changed)'; the session that changed it is still signed in", lambda: not exc(Aphone) and not page(Aphone) and any("Your password was changed: please sign in again." in i.value for i in Aphone.info) and any(t.key == "bzw_pw" for t in Aphone.text_input) and "session ended (password changed)" in log_text(D7) and page(again(Alap, D7)))
D8 = make("nofp"); A8 = run(D8)
check("A SESSION FROM BEFORE THIS STEP (no fingerprint yet) IS NOT SIGNED OUT BY THE UPGRADE: it passes through, receives its fingerprint, and stays signed in", lambda: page(A8) and not exc(A8) and A8.session_state["_bzw_auth"]["fp"] == P.fingerprint(hash_of(D8)))
D8b = make("signout"); A8b = run(D8b); A8b.button(key="bzw_signout").click().run()
check("SIGN OUT STILL WORKS FROM THE NEW ROW: the page disappears, the sign-in form shows 'You are signed out.', and the log says 'signed out'", lambda: not page(A8b) and any("You are signed out." in i.value for i in A8b.info) and "signed out" in log_text(D8b))

# ================================================================ 5. the row never takes the page down
D9 = make("broken"); real_form = account._change_form
account._change_form = lambda cfg: (_ for _ in ()).throw(RuntimeError("boom in the form"))
try:
    A9 = run(D9)
finally:
    account._change_form = real_form
check("IF THE ACCOUNT MENU RAISES AN ERROR THE PAGE, THE 'PRICES TO ...' LINE AND SIGN OUT STILL WORK: no error on screen, a quiet 'Account menu unavailable.', the page and the Sign out button are there", lambda: not exc(A9) and page(A9) and any("Account menu unavailable." in c.value for c in A9.caption) and any(b.key == "bzw_signout" for b in A9.button) and any("Prices to" in m.value for m in A9.markdown))
src = (ROOT / "workspace" / "account.py").read_text(encoding="utf-8")
check("THE ROW ONLY DRAWS AND CALLS passwords.change_password: no network, no Breeze, no database, no printing, no file written by itself, the one write path is passwords.change_password, and the form never shows a typed password back (every password box is type=password except the passphrase the user is asked to read and retype)", lambda: all(w not in src for w in ("requests", "urllib", "http://", "https://", "breeze", "duckdb", "write_text", "write_bytes", "open(", "subprocess")) and not re.search(r"(?<![A-Za-z_])print\(", src) and src.count("passwords.change_password(") == 1 and src.count('type="password"') == 3)
check("THE ROW USES ONLY WHAT auth.py ALREADY OFFERS (settings, audit, visitor, data_dir, the shared lock, the clock, SESSION_KEY, sign_out_button, _clear_and_stop_with): nothing of auth.py had to change", lambda: set(re.findall(r"\bauth\.([A-Za-z_]+)", src)) <= {"settings", "audit", "visitor", "data_dir", "_THROTTLE", "_now", "SESSION_KEY", "sign_out_button", "_clear_and_stop_with"})
print(f"\nAll {passed} checks passed.")
