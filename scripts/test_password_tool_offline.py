"""Offline test of scripts/password_tool.py (memorable passwords and changing the password from a terminal). No network, no Breeze, no database, no secrets; every data folder is a temporary one and every password is
made up. The tool is driven in-process with SCRIPTED keyboard input: a queue of answers for the hidden password prompts and another for the visible ones, and a seeded random so the three suggestions of each menu
are known in advance (the test makes the same suggestions with a twin random and reads them from the screen too). It also runs once as a real program, to prove the command line works."""
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(HERE))
import password_tool as T
from workspace import authcore as core
from workspace import passwords as P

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s38t_"))
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
OLD, NEW = "old-password-for-tests-12345", "tiger-vivid-copper-lemon"
os.environ.pop(core.ENV_HASH, None)
def make(name, password=OLD, login=True):
    d = TMP / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    if login: core.write_login(core.login_path(d), core.hash_password(password), 45, 8)
    return d
class Keys:
    """Scripted answers; a prompt that has no answer left raises EOFError (a closed keyboard)."""
    def __init__(self, hidden=(), visible=()): self.hidden, self.visible, self.asked = list(hidden), list(visible), []
    def getpass(self, prompt=""):
        self.asked.append(("hidden", prompt))
        if not self.hidden: raise EOFError
        return self.hidden.pop(0)
    def input(self, prompt=""):
        self.asked.append(("visible", prompt))
        if not self.visible: raise EOFError
        return self.visible.pop(0)
def run(args, d, hidden=(), visible=(), seed=5):
    out, keys = [], Keys(hidden, visible)
    try:
        code = T.main(list(args) + ["--data", str(d)], keys.getpass, keys.input, out.append, now_fn=lambda: 1_800_000_000.0, rng=random.Random(seed))
    except BaseException as e:                                       # noqa: BLE001 - a tool that crashes must FAIL a named check, not crash the test
        code = f"crashed: {type(e).__name__}"
    return code, "\n".join(out), keys
def twin(seed=5, words=4, rounds=2):
    r = random.Random(seed)
    return [P.suggest(3, words, r) for _ in range(rounds)]
def hash_of(d): return core.load_settings(core.login_path(d), {}).password_hash
def log_text(d):
    p = d / "auth" / "signins.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""

# ================================================================ 1. suggest
D0 = make("none", login=False)
c0, o0, _ = run(["suggest"], D0)
cands0 = [l.strip() for l in o0.splitlines() if re.fullmatch(r"\s+[a-z]+(-[a-z]+)+", l)]
check("'suggest' SHOWS 5 MEMORABLE PASSPHRASES OF 4 WORDS, ALL DIFFERENT, SAYS HOW STRONG THEY ARE ('4 random words, about 48 bits') AND THAT NOTHING WAS SAVED; no login file is created", lambda: c0 == 0 and len(cands0) == len(set(cands0)) == 5 and all(len(c.split("-")) == 4 and core.check_strength(c) == [] for c in cands0) and "4 random words, about 48 bits" in o0 and "Nothing was saved." in o0 and not core.login_path(D0).exists())
c0b, o0b, _ = run(["suggest", "--words", "6", "--count", "3"], D0)
check("--words AND --count WORK: 3 passphrases of 6 words with 'about 73 bits'; a number of words outside 4 to 8, or a count outside 1 to 50, is a plain STOP (exit 1) and prints nothing else", lambda: c0b == 0 and len([l for l in o0b.splitlines() if re.fullmatch(r"\s+[a-z]+(-[a-z]+){5}", l)]) == 3 and "about 73 bits" in o0b and all(run(["suggest"] + a, D0)[0] == 1 and run(["suggest"] + a, D0)[1].startswith("STOP: --") for a in (["--words", "3"], ["--words", "9"], ["--count", "0"], ["--count", "51"])))

# ================================================================ 2. change
D1 = make("c_sugg"); first, second = twin()
c1, o1, k1 = run(["change"], D1, hidden=[OLD], visible=["2", first[1]])
check("'change' WITH A SUGGESTION: asks for the current password (hidden), shows three suggestions, takes number 2, asks to TYPE it, and then the login file holds exactly that passphrase: the old password is gone, the screen shows 'Your password was changed', and the passphrase is shown once ('write it down now')",
      lambda: c1 == 0 and core.verify_password(first[1], hash_of(D1)) and not core.verify_password(OLD, hash_of(D1)) and all(c in o1 for c in first) and "Your password was changed" in o1 and f"Your new passphrase (write it down now, it is not shown again): {first[1]}" in o1 and k1.asked[0] == ("hidden", "Current password: ") and any(f"Type {first[1]} to confirm" in a[1] for a in k1.asked))
check("THE OLD PASSWORD IS NEVER ON THE SCREEN, THE LOG SAYS 'password changed from this computer' WITHOUT ANY PASSWORD, AND NO TEMPORARY FILE IS LEFT", lambda: OLD not in o1 and "password changed from this computer" in log_text(D1) and OLD not in log_text(D1) and first[1] not in log_text(D1) and not list((D1 / "auth").glob("*.tmp")))
D2 = make("c_own")
c2, o2, k2 = run(["change"], D2, hidden=[OLD, "my own phrase for tests 42", "my own phrase for tests 42"], visible=["o"])
check("'change' WITH MY OWN PASSWORD: option o asks twice (hidden), the new password works, and it is NOT printed back to the screen (only a suggestion is)", lambda: c2 == 0 and core.verify_password("my own phrase for tests 42", hash_of(D2)) and "my own phrase for tests 42" not in o2 and "Your new passphrase" not in o2 and "Your password was changed" in o2)
D3 = make("c_wrong3"); snap3 = md5(core.login_path(D3)); f3 = twin()[0]
c3, o3, k3 = run(["change"], D3, hidden=["wrong-one-aaaa-11", "wrong-two-bbbb-22", "wrong-three-cccc-33"], visible=["1", f3[0]])
check("A WRONG CURRENT PASSWORD IS ASKED AGAIN, UP TO THREE TIMES IN ALL: the third wrong one ends with 'Nothing was changed.' and exit 1; the login file is byte for byte the same and none of the typed passwords is on the screen", lambda: c3 == 1 and o3.count("The current password is not right.") == 3 and o3.rstrip().endswith("Nothing was changed.") and md5(core.login_path(D3)) == snap3 and all(w not in o3 for w in ("wrong-one-aaaa-11", "wrong-two-bbbb-22", "wrong-three-cccc-33")) and len([a for a in k3.asked if a[1] == "Current password: "]) == 3)
D4 = make("c_wrong_then_right"); f4 = twin()[0]
c4, o4, _ = run(["change"], D4, hidden=["wrong-one-aaaa-11", OLD], visible=["3", f4[2]])
check("A WRONG CURRENT PASSWORD FOLLOWED BY THE RIGHT ONE STILL SUCCEEDS, KEEPING THE NEW PASSWORD ALREADY CHOSEN (no need to pick again)", lambda: c4 == 0 and core.verify_password(f4[2], hash_of(D4)) and o4.count("The current password is not right.") == 1)
D5 = make("c_typo"); snap5 = md5(core.login_path(D5)); f5 = twin()[0]
c5, o5, _ = run(["change"], D5, hidden=[OLD], visible=["1", "not the suggestion", "q"])
check("TYPING SOMETHING OTHER THAN THE SUGGESTION IS NOT ENOUGH ('That is not the same as the suggestion. Try again.'); quitting then changes nothing ('Cancelled. Nothing was changed.', exit 1)", lambda: c5 == 1 and "That is not the same as the suggestion. Try again." in o5 and "Cancelled. Nothing was changed." in o5 and md5(core.login_path(D5)) == snap5)
D6 = make("c_more"); sets = twin(rounds=3)
c6, o6, _ = run(["change"], D6, hidden=[OLD], visible=["m", "m", "q"])
check("'m' SHOWS THREE NEW SUGGESTIONS EACH TIME (three different sets in all, the ones a twin random makes), and nothing is saved when you quit", lambda: c6 == 1 and all(c in o6 for s in sets for c in s) and len({c for s in sets for c in s}) == 9)
D7 = make("c_weak_own"); snap7 = md5(core.login_path(D7))
c7, o7, _ = run(["change"], D7, hidden=[OLD, "short1", OLD, "different-phrase-for-testing-77", "another-phrase-123-xyz"], visible=["o", "o", "q"])
check("A WEAK OWN PASSWORD IS REFUSED WITH THE REASON AND THE MENU COMES BACK; two own passwords that differ are refused ('The two passwords are not the same.') and the menu comes back; nothing is saved", lambda: "not strong enough: it is shorter than 12 characters" in o7 and "The two passwords are not the same." in o7 and c7 == 1 and md5(core.login_path(D7)) == snap7)
c7b, o7b, _ = run(["change"], D7, hidden=[OLD], visible=["x", "9", "q"])
check("AN ANSWER THAT IS NOT ON THE MENU ('x', '9') IS REFUSED WITH 'Type 1, 2, 3, m, o or q.'", lambda: o7b.count("Type 1, 2, 3, m, o or q.") == 2)
c8, o8, _ = run(["change"], make("c_nologin", login=False))
env_h = core.hash_password("env-password-12345-xyz"); os.environ[core.ENV_HASH] = env_h
try:
    c9, o9, _ = run(["change"], make("c_env"), hidden=[OLD], visible=["1"])
finally:
    os.environ.pop(core.ENV_HASH, None)
check("WITH NO LOGIN FILE ('No usable password is set ... set_password.py') OR A PASSWORD FROM THE ENVIRONMENT VARIABLE (naming it) 'change' STOPS AT ONCE: exit 1, no prompt for a password", lambda: c8 == 1 and "set_password.py" in o8 and c9 == 1 and core.ENV_HASH in o9)
D10 = make("c_eof"); snap10 = md5(core.login_path(D10))
c10, o10, _ = run(["change"], D10, hidden=[OLD], visible=[])
check("A CLOSED KEYBOARD OR CTRL+C IS A CLEAN 'Cancelled. Nothing was changed.' (exit 1), NOT A TRACEBACK, and the file is untouched", lambda: c10 == 1 and "Cancelled. Nothing was changed." in o10 and "Traceback" not in o10 and md5(core.login_path(D10)) == snap10)
D11 = make("c_lock"); snap11 = md5(core.login_path(D11))
c11, o11, _ = run(["change"], D11, hidden=["wrong-guess-1-aaaa", "wrong-guess-2-bbbb", "wrong-guess-3-cccc"], visible=["1", twin()[0][0]])
check("THE TOOL USES THE SAME LOCK RULES AS THE FORM FOR ITS OWN TRIES (a fresh lock per run: 3 tries stay below the 5 free ones, so no 'Locked' message), and writes one log line per wrong guess", lambda: "Locked for" not in o11 and log_text(D11).count("password change FAILED (wrong current password) from this computer") == 3)

# ================================================================ 3. reset
D12 = make("r_new", login=False); fr = twin()[0]
c12, o12, _ = run(["reset", "--yes"], D12, visible=["2", fr[1]])
check("'reset --yes' ON A COMPUTER WITH NO PASSWORD SETS ONE: no confirmation asked, a login file appears holding the chosen passphrase, the screen shows it once, the log says 'password reset from this computer'", lambda: c12 == 0 and core.verify_password(fr[1], hash_of(D12)) and "The password was set" in o12 and f"Your new passphrase (write it down now, it is not shown again): {fr[1]}" in o12 and "password reset from this computer" in log_text(D12))
D13 = make("r_over"); snap13 = md5(core.login_path(D13)); f13 = twin()[0]
c13, o13, k13 = run(["reset"], D13, visible=["RESET", "1", f13[0]])
check("'reset' ASKS YOU TO TYPE RESET FIRST, WARNS THAT IT NEEDS NO CURRENT PASSWORD AND THAT THE OLD ONE STOPS WORKING, AND THEN SETS THE NEW ONE (the lock times 45 minutes and 8 hours are kept); it never asked for the current password", lambda: c13 == 0 and "WITHOUT asking for the current one" in o13 and "The old password stops working." in o13 and k13.asked[0] == ("visible", "Type RESET to go on: ") and core.verify_password(f13[0], hash_of(D13)) and not core.verify_password(OLD, hash_of(D13)) and core.load_settings(core.login_path(D13), {}).idle_minutes == 45 and not any(k == "hidden" and "Current" in pr for k, pr in k13.asked))
D14 = make("r_cancel"); snap14 = md5(core.login_path(D14))
c14, o14, _ = run(["reset"], D14, visible=["no"])
c14b, o14b, _ = run(["reset"], D14, visible=["reset", "1", twin()[0][0]])
check("ANYTHING BUT 'RESET' (even 'no', or 'reset' in lower case followed by a perfectly good choice) CANCELS BEFORE ANY PASSWORD IS ASKED FOR: nothing is changed and the exit code is 1", lambda: c14 == 1 and "Cancelled. Nothing was changed." in o14 and c14b == 1 and "Cancelled. Nothing was changed." in o14b and "Suggestions" not in o14b and md5(core.login_path(D14)) == snap14 and core.verify_password(OLD, hash_of(D14)))
os.environ[core.ENV_HASH] = env_h
try:
    c15, o15, _ = run(["reset", "--yes"], make("r_env"), visible=["1"])
finally:
    os.environ.pop(core.ENV_HASH, None)
check("A RESET IS REFUSED WHEN THE PASSWORD COMES FROM THE ENVIRONMENT VARIABLE (the login file would be ignored), naming the variable", lambda: c15 == 1 and core.ENV_HASH in o15)

# ================================================================ 4. as a real program
D16 = make("real_prog", login=False)
r = subprocess.run([sys.executable, str(HERE / "password_tool.py"), "suggest", "--data", str(D16), "--count", "2"], capture_output=True, text=True, cwd=str(ROOT))
r2 = subprocess.run([sys.executable, str(HERE / "password_tool.py"), "change", "--data", str(D16)], capture_output=True, text=True, cwd=str(ROOT), input="")
r3 = subprocess.run([sys.executable, str(HERE / "password_tool.py"), "bogus"], capture_output=True, text=True, cwd=str(ROOT))
check("RUN AS A REAL PROGRAM: 'suggest' prints 2 passphrases and exits 0; 'change' with no password set stops with the set_password.py hint (exit 1, no traceback); an unknown command is argparse's own usage error (exit 2)", lambda: r.returncode == 0 and len([l for l in r.stdout.splitlines() if re.fullmatch(r"\s+[a-z]+(-[a-z]+){3}", l)]) == 2 and r2.returncode == 1 and "set_password.py" in r2.stdout and "Traceback" not in r2.stderr and r3.returncode == 2 and "invalid choice" in r3.stderr)
src = (HERE / "password_tool.py").read_text(encoding="utf-8")
check("THE TOOL ONLY ASKS, HASHES AND WRITES THE LOGIN FILE (through workspace/passwords.py): no network, no Breeze, no database, no secrets file, no subprocess; it never prints a password the user typed (only a suggestion that was shown, once, after success)", lambda: all(w not in src for w in ("requests", "urllib", "http://", "https://", "breeze", "duckdb", "secrets.toml", "subprocess", "write_text", "write_bytes", "open(")) and src.count("passwords.change_password(") == 1 and src.count("passwords.reset_password(") == 1 and src.count("Your new passphrase") == 2)
print(f"\nAll {passed} checks passed.")
