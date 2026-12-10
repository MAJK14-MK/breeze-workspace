"""Step 22: set, check or remove the workspace password. Makes no Breeze calls and does not touch your database, your secrets file or your tokens.

The password is typed into a hidden prompt (nothing is shown as you type, and it never appears in your command history). What is saved is NOT the password but a scrypt hash of it,
in data/auth/login.json. That folder is inside data/, which is not part of GitHub or of the backups. The password can not be recovered from the file: if you forget it, set a new one.

  python scripts/set_password.py                  type a new password twice (at least 12 characters; a long phrase of unrelated words is good)
  python scripts/set_password.py --generate       make a random one for you, show it ONCE, and save it: put it in a password manager at once
  python scripts/set_password.py --replace        change an existing password
  python scripts/set_password.py --status         is a password set? how long is a session? (never shows the password or the hash)
  python scripts/set_password.py --check          type a password to see whether it is the right one
  python scripts/set_password.py --remove --yes   go back to no password (the workspace then works only on this computer)
  python scripts/set_password.py --from-env NAME  read the new password from an environment variable (for scripts)

Options: --idle-minutes N (sign out after N minutes without activity, default 60) and --max-hours N (sign out N hours after signing in, default 12).
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from workspace import authcore as core                               # noqa: E402


def _data_dir(args) -> Path:
    root = Path(args.root)
    return Path(args.data) if args.data else root / "data"


def cmd_status(path: Path, out=print) -> int:
    cfg = core.load_settings(path)
    if not cfg.present:
        out("No password is set. The workspace works only on this computer (run_workspace.py), and refuses to start for other devices.")
        out("Set one with:  python scripts/set_password.py")
        return 0
    if cfg.problem:
        out(f"A login setting exists but it is damaged: {cfg.problem}. The workspace stays locked until you run:  python scripts/set_password.py --replace")
        return 1
    out(f"A password is set (from the {cfg.source}). It is stored as {core.hash_info(cfg.password_hash)}; the password itself is not stored.")
    out(f"Signing out: after {cfg.idle_minutes} minutes without activity, or {cfg.max_hours} hours after signing in.")
    for n in cfg.notes:
        out("  note: " + n)
    return 0


def cmd_check(path: Path, getpass_fn, out=print) -> int:
    cfg = core.load_settings(path)
    if not cfg.configured:
        out("There is no usable password to check." + (f" ({cfg.problem})" if cfg.problem else ""))
        return 1
    ok = core.verify_password(getpass_fn("Password to check: "), cfg.password_hash)
    out("Yes: that is the right password." if ok else "No: that is not the password.")
    return 0 if ok else 1


def cmd_remove(path: Path, yes: bool, out=print) -> int:
    if not path.exists():
        out("There is no login file, so nothing was removed.")
        return 0
    if not yes:
        out("This removes the password, so the workspace would open without a login on this computer. Add --yes to do it.")
        return 1
    path.unlink()
    out(f"Removed {path}. The workspace has no password now: it works only on this computer.")
    return 0


def cmd_set(path: Path, args, getpass_fn, out=print, env=None) -> int:
    env = os.environ if env is None else env
    if path.exists() and not args.replace:
        out(f"A login file already exists ({path.name}). To change the password run:  python scripts/set_password.py --replace")
        return 1
    generated = False
    if args.generate:
        pw, generated = core.generate_passphrase(), True
    elif args.from_env:
        pw = env.get(args.from_env, "")
        if not pw:
            out(f"The environment variable {args.from_env} is empty or not set.")
            return 1
    else:
        pw = getpass_fn("New password: ")
        problems = core.check_strength(pw)
        if problems:
            out("That password is not strong enough: " + "; ".join(problems) + ". Nothing was changed.")
            out("Tip: --generate makes a good one for you, or use a phrase of four unrelated words.")
            return 1
        if getpass_fn("Type it again: ") != pw:
            out("The two passwords are not the same. Nothing was changed.")
            return 1
    problems = core.check_strength(pw)
    if problems:
        out("That password is not strong enough: " + "; ".join(problems) + ". Nothing was changed.")
        return 1
    try:
        h = core.hash_password(pw)
        core.write_login(path, h, args.idle_minutes, args.max_hours)
    except core.AuthError as e:
        out(f"STOP: {e}")
        return 1
    check = core.load_settings(path, {})
    if not (check.configured and core.verify_password(pw, check.password_hash)):
        out("STOP: the password was saved but could not be read back correctly. Run the command again.")
        return 1
    if generated:
        out("")
        out("  YOUR NEW PASSWORD (shown only now; copy it into a password manager):")
        out("")
        out(f"      {pw}")
        out("")
    out(f"Saved: {path}")
    out("Checked: the saved login accepts this password.")
    out(f"Sessions end after {check.idle_minutes} minutes without activity, or {check.max_hours} hours after signing in. Wrong guesses lock the login (5 free, then 30 seconds and doubling).")
    out("Next: python scripts/run_workspace.py   (it will ask for the password). For your phone, see:  python scripts/run_workspace.py --help")
    return 0


def main(argv=None, getpass_fn=getpass.getpass, out=print, env=None) -> int:
    ap = argparse.ArgumentParser(description="Set, check or remove the workspace password. See the top of this file.")
    ap.add_argument("--root", default=str(HERE.parent), help="the project folder")
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--remove", action="store_true")
    ap.add_argument("--yes", action="store_true", help="with --remove: do not ask")
    ap.add_argument("--replace", action="store_true", help="change an existing password")
    ap.add_argument("--generate", action="store_true", help="make a random password and show it once")
    ap.add_argument("--from-env", default=None, metavar="NAME", help="read the new password from this environment variable")
    ap.add_argument("--idle-minutes", type=int, default=core.DEFAULT_IDLE_MINUTES)
    ap.add_argument("--max-hours", type=int, default=core.DEFAULT_MAX_HOURS)
    args = ap.parse_args(argv)
    path = core.login_path(_data_dir(args))
    try:
        if args.status:
            return cmd_status(path, out)
        if args.check:
            return cmd_check(path, getpass_fn, out)
        if args.remove:
            return cmd_remove(path, args.yes, out)
        return cmd_set(path, args, getpass_fn, out, env)
    except (KeyboardInterrupt, EOFError):
        out("\nCancelled. Nothing was changed.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
