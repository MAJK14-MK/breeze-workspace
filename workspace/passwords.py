"""Memorable passphrases and changing the workspace password safely (Step 38). Pure logic on top of workspace/authcore.py: no Streamlit, no printing, no network. The pages are workspace/account.py (in the
workspace) and scripts/password_tool.py (in a terminal).

MEMORABLE PASSPHRASES. A few random, unrelated words joined by hyphens, for example  tiger-vivid-copper-lemon.  The words come from a list of 4,343 plain words (workspace/wordlist.py), chosen with Python's
`secrets` module (the operating system's random numbers), never with the `random` module. Each word adds log2(4343) = 12.08 bits; 4 words are about 48 bits, 5 about 60, 6 about 73. Against someone who can only
try passwords through the sign-in form, 5 wrong guesses in a row lock it for 30 seconds, then 60, 120 ... up to an hour, so 48 bits is far more than enough; more words only matter if the login file itself
were stolen. A passphrase you make up yourself from a phrase or a song line is NOT random and is much weaker than these figures: use the suggestions or at least 5 unrelated words.

CHANGING THE PASSWORD. change_password() needs the CURRENT password (a stolen unlocked tab can not set a new password without it), counts a wrong current password with the same lock as the sign-in form, checks
the new one with the same strength rules as scripts/set_password.py, writes the login file atomically, reads it back, puts the old file back if the read-back is wrong, and writes a line to the sign-in log (never
a password). The hash is made with the same scrypt settings as scripts/set_password.py. A password that comes from the BZW_PASSWORD_HASH environment variable can not be changed here.
reset_password() is the terminal's way back in when the password is forgotten: no current password needed (the person at this computer already holds the login file).

SESSIONS. fingerprint() is a short fingerprint of the stored hash. workspace/account.py remembers it in each signed-in session and signs a session out when it no longer matches, so after a password change every
OTHER open session (another tab, your phone) has to sign in again.
"""
from __future__ import annotations

import hashlib
import math
import secrets
from dataclasses import dataclass
from pathlib import Path

from workspace import authcore as core
from workspace.wordlist import WORDS

MIN_WORDS, MAX_WORDS, DEFAULT_WORDS = 4, 8, 4
SEPARATOR = "-"


@dataclass(frozen=True)
class Outcome:
    """What a password change did. kind: 'changed' | 'locked' | 'wrong_current' | 'invalid' | 'unavailable' | 'error'."""
    ok: bool
    message: str
    wait: int = 0                    # seconds the user must wait (when locked), else 0
    kind: str = ""


# ================================================================ memorable passphrases
def entropy_bits(words: int = DEFAULT_WORDS, size: int | None = None) -> float:
    """The strength of a passphrase of `words` random words from a list of `size` (default: the real list), in bits."""
    return float(words) * math.log2(size if size else len(WORDS))


def entropy_text(words: int = DEFAULT_WORDS) -> str:
    return f"{words} random words, about {entropy_bits(words):.0f} bits"


def generate_memorable(words: int = DEFAULT_WORDS, rng=None, wordlist=None) -> str:
    """One passphrase of `words` distinct random words, hyphen-separated (see the module text). `rng` is anything with .choice (the tests give a seeded one); the default is the secure `secrets` module.
    Raises core.AuthError for a number of words outside MIN_WORDS..MAX_WORDS. A candidate that the strength rules of scripts/set_password.py would refuse is thrown away and another is made."""
    if not isinstance(words, int) or isinstance(words, bool) or not (MIN_WORDS <= words <= MAX_WORDS):
        raise core.AuthError(f"A passphrase needs {MIN_WORDS} to {MAX_WORDS} words.")
    pool = tuple(wordlist) if wordlist is not None else WORDS
    pick = (rng or secrets).choice
    for _ in range(1000):
        chosen = [pick(pool) for _ in range(words)]
        if len(set(chosen)) < words:
            continue
        text = SEPARATOR.join(chosen)
        if not core.check_strength(text):
            return text
    raise core.AuthError("No passphrase that passes the strength rules could be made (the word list is too small or too repetitive).")


def suggest(n: int = 3, words: int = DEFAULT_WORDS, rng=None, wordlist=None) -> list:
    """`n` different passphrases."""
    out = []
    while len(out) < n:
        p = generate_memorable(words, rng, wordlist)
        if p not in out:
            out.append(p)
    return out


# ================================================================ sessions
def fingerprint(password_hash) -> str:
    """16 hex characters that identify the stored hash (so a session knows which password it signed in with). Not a secret and not usable to guess the password."""
    return hashlib.sha256(str(password_hash).encode("utf-8")).hexdigest()[:16]


# ================================================================ changing the password
def can_change(settings) -> tuple:
    """(True, '') when the password can be changed here, else (False, why)."""
    if not settings.configured:
        return False, "No usable password is set. Run  python scripts/set_password.py  from this computer."
    if settings.source != "file":
        return False, f"Your password comes from the {core.ENV_HASH} environment variable, not from the login file, so it can not be changed here. Change that variable instead."
    return True, ""


def change_password(path, current, new, confirm, throttle, now: float, audit=None, ip: str = "", env=None) -> Outcome:
    """Change the password in the login file `path`. See the module text. Never raises for a bad input; the returned Outcome says what happened and its message is safe to show (it never contains a password)."""
    who = f" from {ip}" if ip else ""

    def log(event):
        if audit is not None:
            audit.write(event + who, now)

    cfg = core.load_settings(path, env)
    ok, why = can_change(cfg)
    if not ok:
        return Outcome(False, why, kind="unavailable")
    allowed, wait = throttle.check(now)
    if not allowed:
        return Outcome(False, f"Too many wrong passwords. Try again in {core.wait_text(wait)}.", wait=wait, kind="locked")
    if not isinstance(new, str) or not new:
        return Outcome(False, "Type the new password.", kind="invalid")
    problems = core.check_strength(new)
    if problems:
        return Outcome(False, "The new password is not strong enough: " + "; ".join(problems) + ". Tip: use one of the memorable suggestions, or several unrelated words.", kind="invalid")
    if new != confirm:
        return Outcome(False, "The two new passwords are not the same.", kind="invalid")
    if new == current:
        return Outcome(False, "The new password must be different from the current one.", kind="invalid")
    if not core.verify_password(current, cfg.password_hash):
        lock = throttle.failure(now)
        log("password change FAILED (wrong current password)" + (f", locked for {lock} s" if lock else ""))
        return Outcome(False, "The current password is not right." + (f" Locked for {core.wait_text(lock)}." if lock else ""), wait=lock, kind="wrong_current")
    path = Path(path)
    try:
        previous = path.read_bytes()
    except OSError:
        previous = None
    try:
        core.write_login(path, core.hash_password(new), cfg.idle_minutes, cfg.max_hours)
    except core.AuthError as e:
        return Outcome(False, f"The password was not changed: {e}", kind="error")
    except OSError as e:
        return Outcome(False, f"The password was not changed: the login file could not be written ({type(e).__name__}).", kind="error")
    check = core.load_settings(path, {})
    if not (check.configured and core.verify_password(new, check.password_hash)):
        if previous is not None:
            try:
                path.write_bytes(previous)
            except OSError:
                pass
        return Outcome(False, "The new password was saved but did not read back correctly, so the previous login file was put back. Nothing has changed.", kind="error")
    throttle.success()
    log("password changed")
    return Outcome(True, "Your password was changed. Use the new one the next time you sign in; every other open session is signed out.", kind="changed")


def reset_password(path, new, confirm, audit=None, now: float = 0.0, ip: str = "this computer", env=None) -> Outcome:
    """Set a new password WITHOUT the current one, for when it is forgotten. It is meant for the terminal (scripts/password_tool.py reset): whoever can run it already has the login file on this computer, which is
    the same trust as  python scripts/set_password.py --replace . The new password is checked, written atomically, read back (the previous file is put back if the read-back is wrong) and logged. It also works
    when there is no login file yet or the file is damaged (the idle and maximum times then start from their defaults). A password that comes from the BZW_PASSWORD_HASH variable is refused."""
    cfg = core.load_settings(path, env)
    if cfg.source == "environment":
        return Outcome(False, f"Your password comes from the {core.ENV_HASH} environment variable, so the login file would be ignored. Change or remove that variable instead.", kind="unavailable")
    if not isinstance(new, str) or not new:
        return Outcome(False, "Type the new password.", kind="invalid")
    problems = core.check_strength(new)
    if problems:
        return Outcome(False, "The new password is not strong enough: " + "; ".join(problems) + ". Tip: use one of the memorable suggestions, or several unrelated words.", kind="invalid")
    if new != confirm:
        return Outcome(False, "The two new passwords are not the same.", kind="invalid")
    path = Path(path)
    try:
        previous = path.read_bytes()
    except OSError:
        previous = None
    idle, hours = (cfg.idle_minutes, cfg.max_hours) if cfg.configured else (core.DEFAULT_IDLE_MINUTES, core.DEFAULT_MAX_HOURS)
    try:
        core.write_login(path, core.hash_password(new), idle, hours)
    except core.AuthError as e:
        return Outcome(False, f"The password was not set: {e}", kind="error")
    except OSError as e:
        return Outcome(False, f"The password was not set: the login file could not be written ({type(e).__name__}).", kind="error")
    check = core.load_settings(path, {})
    if not (check.configured and core.verify_password(new, check.password_hash)):
        try:
            if previous is not None:
                path.write_bytes(previous)
            else:
                path.unlink()
        except OSError:
            pass
        return Outcome(False, "The new password was saved but did not read back correctly, so the previous login file was put back. Nothing has changed.", kind="error")
    if audit is not None:
        audit.write("password reset" + (f" from {ip}" if ip else ""), now)
    return Outcome(True, "The password was set. Every open session is signed out the next time it does anything.", kind="changed")
