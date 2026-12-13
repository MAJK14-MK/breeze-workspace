"""Step 38: memorable passwords and changing the workspace password from a terminal. Makes no Breeze call, no network call and does not touch your database, your secrets file or your tokens.

  python scripts/password_tool.py suggest            show 5 memorable passphrases (4 random words each) and how strong they are; saves nothing
  python scripts/password_tool.py change             change the password: asks for the CURRENT one, then offers 3 suggestions or lets you type your own (twice)
  python scripts/password_tool.py reset              you forgot it: set a new one WITHOUT the current password (only possible here, on this computer, where the login file is)

Options: --words N (4 to 8 words per suggestion, default 4) | --count N (suggest: how many, default 5) | --yes (reset: do not ask to confirm) | --root FOLDER | --data FOLDER (default: <root>/data).

A suggestion is shown in plain text and you are asked to TYPE IT to confirm, so you have read it before it replaces your password. A password you type yourself is asked for twice, hidden, and must pass the same
rules as scripts/set_password.py (12 characters or more, not a common word, ...). The same change can be made inside the workspace (the Account menu at the top).
The login file (data/auth/login.json) is written atomically and read back; a failure leaves the old password in force. Every change is logged in data/auth/signins.log (never the password). After a change
every other open session of the workspace is signed out.
Exit codes: 0 done | 1 a problem the user must see (a wrong current password, a refused new one, cancelled).
"""
from __future__ import annotations

import argparse
import getpass
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from workspace import authcore as core                                # noqa: E402
from workspace import passwords                                       # noqa: E402

MAX_CURRENT_TRIES = 3
MAX_MENU_ROUNDS = 30


def choose_new(input_fn, getpass_fn, out, words: int, rng=None) -> tuple:
    """Let the user pick a suggestion (and type it to confirm) or type their own. Returns (new password, 'suggested' | 'own'), or (None, '') when they quit or give up."""
    cands = passwords.suggest(3, words, rng)
    for _ in range(MAX_MENU_ROUNDS):
        out("")
        out(f"Suggestions ({passwords.entropy_text(words)}):")
        for i, c in enumerate(cands, 1):
            out(f"  {i}. {c}")
        a = input_fn("Choose 1-3, m = more suggestions, o = type my own, q = quit: ").strip().lower()
        if a in ("1", "2", "3"):
            c = cands[int(a) - 1]
            if input_fn(f"Type {c} to confirm you have read it: ").strip() == c:
                return c, "suggested"
            out("That is not the same as the suggestion. Try again.")
        elif a == "m":
            cands = passwords.suggest(3, words, rng)
        elif a == "o":
            p1 = getpass_fn("New password: ")
            problems = core.check_strength(p1)
            if problems:
                out("That password is not strong enough: " + "; ".join(problems) + ".")
                continue
            if getpass_fn("Type it again: ") != p1:
                out("The two passwords are not the same.")
                continue
            return p1, "own"
        elif a == "q":
            return None, ""
        else:
            out("Type 1, 2, 3, m, o or q.")
    out("Too many tries.")
    return None, ""


def _audit(path: Path) -> core.AuditLog:
    return core.AuditLog(path.parent / "signins.log")


def cmd_suggest(words: int, count: int, out) -> int:
    out(f"{count} memorable passphrases ({passwords.entropy_text(words)} each). Nothing was saved.")
    for c in passwords.suggest(max(1, count), words):
        out("  " + c)
    out("Use one with:  python scripts/password_tool.py change   (or the Account menu in the workspace).")
    return 0


def cmd_change(path: Path, words: int, getpass_fn, input_fn, out, now_fn=time.time, rng=None) -> int:
    cfg = core.load_settings(path)
    ok, why = passwords.can_change(cfg)
    if not ok:
        out(why)
        return 1
    thr = core.Throttle()
    current = getpass_fn("Current password: ")
    new, how = choose_new(input_fn, getpass_fn, out, words, rng)
    if new is None:
        out("Cancelled. Nothing was changed.")
        return 1
    tries = 1
    while True:
        res = passwords.change_password(path, current, new, new, thr, now_fn(), _audit(path), "this computer")
        if res.ok:
            out(res.message)
            if how == "suggested":
                out(f"Your new passphrase (write it down now, it is not shown again): {new}")
            return 0
        out(res.message)
        if res.kind == "wrong_current" and tries < MAX_CURRENT_TRIES:
            tries += 1
            current = getpass_fn("Current password: ")
            continue
        out("Nothing was changed.")
        return 1


def cmd_reset(path: Path, words: int, yes: bool, getpass_fn, input_fn, out, now_fn=time.time, rng=None) -> int:
    cfg = core.load_settings(path)
    if cfg.source == "environment":
        out(f"Your password comes from the {core.ENV_HASH} environment variable, so the login file would be ignored. Change or remove that variable instead.")
        return 1
    out("This sets a new password WITHOUT asking for the current one. That is only possible here, on this computer, where the login file is." + (" The old password stops working." if cfg.present else ""))
    if not yes and input_fn("Type RESET to go on: ").strip() != "RESET":
        out("Cancelled. Nothing was changed.")
        return 1
    new, how = choose_new(input_fn, getpass_fn, out, words, rng)
    if new is None:
        out("Cancelled. Nothing was changed.")
        return 1
    res = passwords.reset_password(path, new, new, _audit(path), now_fn(), "this computer")
    out(res.message)
    if not res.ok:
        out("Nothing was changed.")
        return 1
    if how == "suggested":
        out(f"Your new passphrase (write it down now, it is not shown again): {new}")
    return 0


def main(argv=None, getpass_fn=getpass.getpass, input_fn=input, out=print, now_fn=time.time, rng=None) -> int:
    ap = argparse.ArgumentParser(description="Memorable passwords and changing the workspace password. See the top of this file.")
    ap.add_argument("command", choices=["suggest", "change", "reset"])
    ap.add_argument("--words", type=int, default=passwords.DEFAULT_WORDS)
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--root", default=str(HERE.parent))
    ap.add_argument("--data", default=None)
    args = ap.parse_args(argv)
    if not (passwords.MIN_WORDS <= args.words <= passwords.MAX_WORDS):
        out(f"STOP: --words must be from {passwords.MIN_WORDS} to {passwords.MAX_WORDS}.")
        return 1
    if not (1 <= args.count <= 50):
        out("STOP: --count must be from 1 to 50.")
        return 1
    data = Path(args.data) if args.data else Path(args.root) / "data"
    path = core.login_path(data)
    try:
        if args.command == "suggest":
            return cmd_suggest(args.words, args.count, out)
        if args.command == "change":
            return cmd_change(path, args.words, getpass_fn, input_fn, out, now_fn, rng)
        return cmd_reset(path, args.words, args.yes, getpass_fn, input_fn, out, now_fn, rng)
    except (KeyboardInterrupt, EOFError):
        out("\nCancelled. Nothing was changed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
