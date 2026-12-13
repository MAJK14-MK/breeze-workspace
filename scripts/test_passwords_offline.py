"""Offline test of workspace/passwords.py and workspace/wordlist.py (memorable passphrases and the safe password change). No network, no Breeze, no database, no secrets: every login file is a temporary one
with a made-up password. It runs against YOUR workspace/authcore.py (the real hashing, strength rules and lock), so it also checks that the new code agrees with it.

What matters most is tested hardest: that a password can NOT be changed without the current one, that a wrong current password counts against the same lock as the sign-in form, that a failed change leaves the
login file byte for byte as it was, and that no message, log line or file ever contains a password. The passphrase generator is checked for the properties that matter (the right words, no repeats, the right
strength figure, never the `random` module) and for fairness on a seeded run."""
import hashlib
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workspace import authcore as core
from workspace import passwords as P
from workspace.wordlist import WORDS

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
def safely(fn, default=None):
    try:
        return fn()
    except Exception:                                                # noqa: BLE001 - a broken module must FAIL a named check, not crash the test
        return default
TMP = Path(tempfile.mkdtemp(prefix="bzw_s38p_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
OLD, NEW = "old-password-for-tests-12345", "tiger-vivid-copper-lemon"
def make_login(name, password=OLD, idle=45, hours=8):
    path = core.login_path(folder(name))
    core.write_login(path, core.hash_password(password), idle, hours)
    return path
class Log:
    def __init__(self): self.lines = []
    def write(self, event, now=None): self.lines.append(event)

# ================================================================ 1. the word list
check("THE WORD LIST IS WHAT THE STRENGTH FIGURES ASSUME: 4,343 distinct words, every one 4 to 7 plain lower-case letters (so a hyphen can safely separate them), a tuple (not changeable), and none of the thirteen words that were left out on purpose (crude, violent or sensitive)",
      lambda: isinstance(WORDS, tuple) and len(WORDS) == len(set(WORDS)) == 4343 and all(re.fullmatch(r"[a-z]{4,7}", w) for w in WORDS) and not {"gonad", "handgun", "racism", "hate", "bully", "curse", "enslave", "graves", "undead", "lusty", "lustily", "whoopee", "abreast"} & set(WORDS))
check("THE LIST IS THE EFF LONG LIST NARROWED, NOT SOMETHING MADE UP: well-known members are there (abacus is 6 letters, zoom 4 letters) and a word that is not English is not; the file carries the EFF credit and licence line", lambda: {"abacus", "zoom", "tiger", "lemon", "copper"} <= set(WORDS) and "xkqzv" not in WORDS and "Electronic Frontier Foundation" in (ROOT / "workspace" / "wordlist.py").read_text(encoding="utf-8") and "CC BY 3.0" in (ROOT / "workspace" / "wordlist.py").read_text(encoding="utf-8"))
check("THE STRENGTH FIGURES ARE COMPUTED FROM THE REAL LIST, BY HAND: 4,343 words is log2 = 12.0838 bits a word, so 4 words are 48.3 bits, 5 words 60.4 and 6 words 72.5 (shown as 73); the text says 'about 48 bits' for 4 words; a different list size changes the figure (1,296 words: 10.34 bits a word)",
      lambda: abs(P.entropy_bits(1) - math.log2(4343)) < 1e-12 and abs(P.entropy_bits(4) - 48.335) < 0.01 and abs(P.entropy_bits(5) - 60.419) < 0.01 and abs(P.entropy_bits(6) - 72.503) < 0.01 and P.entropy_text(4) == "4 random words, about 48 bits" and abs(P.entropy_bits(1, 1296) - 10.3398) < 0.001)

# ================================================================ 2. generating
def err(fn):
    try:
        fn()
    except core.AuthError as e:
        return str(e)
c1 = safely(lambda: P.generate_memorable(), "")
check("A PASSPHRASE IS 4 HYPHEN-SEPARATED WORDS FROM THE LIST, ALL DIFFERENT, AND PASSES THE SAME STRENGTH RULES AS scripts/set_password.py: e.g. 'tiger-vivid-copper-lemon' (48 bits); 5 and 6 words are available", lambda: re.fullmatch(r"[a-z]+(-[a-z]+){3}", c1) and set(c1.split("-")) <= set(WORDS) and len(set(c1.split("-"))) == 4 and core.check_strength(c1) == [] and len(P.generate_memorable(5).split("-")) == 5 and len(P.generate_memorable(6).split("-")) == 6)

check("THE NUMBER OF WORDS IS LIMITED TO 4 TO 8 (fewer is too weak to be worth offering): 3, 9, 0, a negative number, a float, True, text and None are each refused with AuthError('A passphrase needs 4 to 8 words.'), and 8 is allowed", lambda: all(err(lambda w=w: P.generate_memorable(w)) == "A passphrase needs 4 to 8 words." for w in (3, 9, 0, -4, 4.0, True, "4", None)) and len(P.generate_memorable(8).split("-")) == 8)
check("SUGGESTIONS ARE DIFFERENT FROM EACH OTHER: asking for 5 gives 5 distinct passphrases of the right length; a zero count gives an empty list", lambda: (lambda s: len(s) == len(set(s)) == 5 and all(len(x.split("-")) == 4 for x in s))(P.suggest(5)) and P.suggest(0) == [] and all(len(x.split("-")) == 6 for x in P.suggest(3, words=6)))
src_pw = (ROOT / "workspace" / "passwords.py").read_text(encoding="utf-8")
check("THE SAME SEEDED RANDOM GIVES THE SAME PASSPHRASE (so the tests can pin it) AND A DIFFERENT SEED A DIFFERENT ONE; the default generator is the secure `secrets` module, not `random`: the module never imports random and its default chooser is secrets.choice",
      lambda: P.generate_memorable(4, rng=random.Random(7)) == P.generate_memorable(4, rng=random.Random(7)) != P.generate_memorable(4, rng=random.Random(8)) and "import random" not in src_pw and "pick = (rng or secrets).choice" in src_pw and "import secrets" in src_pw)
SMALL = ["alpha", "bravo", "cobalt", "delta", "ember"]
many = [P.generate_memorable(4, rng=random.Random(s), wordlist=SMALL) for s in range(300)]
check("A PASSPHRASE NEVER REPEATS A WORD, EVEN WHEN REPEATS ARE LIKELY: from a list of only 5 words (where a plain draw of 4 repeats a word about 3 times in 4), 300 seeded passphrases all have 4 DIFFERENT words from that list",
      lambda: all(len(set(m.split("-"))) == 4 and set(m.split("-")) <= set(SMALL) for m in many) and len(set(many)) > 20)
rs = random.Random(3)
counts = Counter(w for _ in range(20000) for w in P.generate_memorable(4, rng=rs).split("-"))
exp = 80000 / len(WORDS)
check("THE WORDS ARE CHOSEN FAIRLY (a seeded run of 20,000 passphrases, 80,000 words): every word is possible, the most common word appears less than 3 times as often as the average (expected count 18.4), and the number of distinct words used is above 4,300 of the 4,343", lambda: set(counts) <= set(WORDS) and len(counts) > 4300 and max(counts.values()) < 3 * exp and abs(sum(counts.values()) - 80000) == 0)
NO_PASS = "No passphrase that passes the strength rules could be made"
check("WHEN NO GOOD PASSPHRASE CAN BE MADE THE ERROR IS PLAIN AND THERE IS NO ENDLESS LOOP: a list of one repeated word can never give 4 DIFFERENT words, and a list whose phrases always fail the strength rules (only 5 different characters in all) is refused too - both give AuthError('No passphrase that passes the strength rules could be made ...')",
      lambda: NO_PASS in (err(lambda: P.generate_memorable(4, wordlist=["abcd", "abcd"])) or "") and NO_PASS in (err(lambda: P.generate_memorable(4, wordlist=["aaaaa", "bbbbb", "ccccc", "ddddd"])) or ""))

# ================================================================ 3. the fingerprint
H1, H2 = core.hash_password(OLD), core.hash_password(OLD)
check("THE SESSION FINGERPRINT IDENTIFIES THE STORED HASH: 16 hex characters, the same for the same hash, different for another hash (even of the same password: the salt differs), and it does not contain the hash", lambda: re.fullmatch(r"[0-9a-f]{16}", P.fingerprint(H1)) and P.fingerprint(H1) == P.fingerprint(H1) and P.fingerprint(H1) != P.fingerprint(H2) and P.fingerprint(H1) not in H1)

# ================================================================ 4. changing the password
def change(path, current, new, confirm=None, thr=None, now=1000.0, log=None, ip="", env=None):
    return P.change_password(path, current, new, new if confirm is None else confirm, thr or core.Throttle(), now, log, ip, env if env is not None else {})
LP = make_login("ok"); before = md5(LP); LOG = Log(); THR = core.Throttle()
res = safely(lambda: change(LP, OLD, NEW, thr=THR, log=LOG, ip="127.0.0.1"), P.Outcome(False, "(crashed)"))
cfg = core.load_settings(LP, {})
check("A CORRECT CHANGE: the file now holds the NEW password (and not the old one), the lock settings are kept (45 minutes idle, 8 hours), the result says 'Your password was changed' and that other sessions are signed out, and the sign-in log got one line 'password changed from 127.0.0.1'",
      lambda: res.ok and res.kind == "changed" and "Your password was changed" in res.message and "every other open session is signed out" in res.message and core.verify_password(NEW, cfg.password_hash) and not core.verify_password(OLD, cfg.password_hash) and cfg.idle_minutes == 45 and cfg.max_hours == 8 and cfg.source == "file" and LOG.lines == ["password changed from 127.0.0.1"] and md5(LP) != before)
check("THE FILE STILL HAS THE LOGIN FORMAT (version, hash, idle, max, created_at), THE HASH HAS THE SAME SCRYPT COST AS BEFORE, NO PASSWORD OR OLD HASH IS IN IT, AND NO TEMPORARY FILE IS LEFT", lambda: (lambda j: set(j) == {"version", "password_hash", "idle_minutes", "max_hours", "created_at"} and j["version"] == 1 and j["password_hash"].startswith("scrypt$32768$8$1$") and OLD not in LP.read_text() and NEW not in LP.read_text()) (json.loads(LP.read_text())) and not list(LP.parent.glob("*.tmp")) and core.hash_info(cfg.password_hash) == core.hash_info(H1))
check("THE MESSAGE AND THE LOG NEVER CONTAIN A PASSWORD (old or new) OR A HASH", lambda: OLD not in res.message and NEW not in res.message and all(OLD not in l and NEW not in l and "scrypt" not in l for l in LOG.lines))
def unchanged(name, current, new, confirm=None, **kw):
    path = make_login(name); snap = md5(path); log = Log(); thr = kw.pop("thr", None) or core.Throttle()
    r = safely(lambda: change(path, current, new, confirm, thr=thr, log=log, **kw), P.Outcome(True, "(crashed)"))
    return r, md5(path) == snap, log, thr, path
r1, same1, log1, thr1, p1 = unchanged("wrong", "not-the-password-0000", NEW)
check("A WRONG CURRENT PASSWORD CHANGES NOTHING: refused as 'The current password is not right.' (kind wrong_current), the file is byte for byte the same, the old password still works, one failure is counted against the lock, and the log says 'password change FAILED (wrong current password)'",
      lambda: not r1.ok and r1.kind == "wrong_current" and r1.message == "The current password is not right." and same1 and core.verify_password(OLD, core.load_settings(p1, {}).password_hash) and thr1.fails == 1 and log1.lines == ["password change FAILED (wrong current password)"])
thr_lock = core.Throttle(); LPL = make_login("lock"); snapl = md5(LPL); outs = []
for i in range(5): outs.append(change(LPL, "wrong-guess-number-%d-xyz" % i, NEW, thr=thr_lock, now=2000.0 + i))
after_lock = change(LPL, OLD, NEW, thr=thr_lock, now=2005.0)
check("THE SAME LOCK AS THE SIGN-IN FORM APPLIES: the first four wrong current passwords are just refused, the 5th locks it for 30 seconds ('Locked for 30 second(s)'), and while locked even the CORRECT current password is not checked or accepted ('Too many wrong passwords. Try again in ...') - nothing was changed",
      lambda: [o.kind for o in outs] == ["wrong_current"] * 5 and "Locked for 30 second(s)" in outs[4].message and outs[4].wait == 30 and not after_lock.ok and after_lock.kind == "locked" and "Too many wrong passwords. Try again in" in after_lock.message and after_lock.wait > 0 and md5(LPL) == snapl)
after_wait = change(LPL, OLD, NEW, thr=thr_lock, now=2000.0 + 4 + 31)
check("...AND AFTER THE LOCK HAS PASSED THE CORRECT CURRENT PASSWORD WORKS AGAIN, and the failures are forgotten (the lock counter is back to zero)", lambda: after_wait.ok and thr_lock.fails == 0 and core.verify_password(NEW, core.load_settings(LPL, {}).password_hash))
SHARED = core.Throttle()
for i in range(5): SHARED.failure(100.0 + i)                          # five wrong sign-in attempts made elsewhere (the login form uses the same object)
r_sh = change(make_login("shared"), OLD, NEW, thr=SHARED, now=105.0)
check("A LOCK CAUSED BY WRONG SIGN-IN PASSWORDS ALSO BLOCKS A PASSWORD CHANGE (one shared lock for the whole process: an attacker can not switch to the change form to keep guessing)", lambda: not r_sh.ok and r_sh.kind == "locked")
cases = {"empty": ("", "weak-one"), "short": ("short1", "short1"), "digits": ("1234567890123", "1234567890123"), "common": ("changeme", "changeme"), "repeat": ("abcabcabcabc", "abcabcabcabc"), "run": ("abcdefghijklmnop", "abcdefghijklmnop"), "none": (None, None), "number": (12345678901234, 12345678901234)}
bad = {k: unchanged("w_" + k, OLD, a, b) for k, (a, b) in cases.items()}
check("A NEW PASSWORD THAT IS TOO WEAK IS REFUSED WITH THE SAME REASONS AS scripts/set_password.py (empty, too short, only digits, a common word, one piece repeated, a simple run, not text), kind 'invalid', the file untouched, NO FAILURE COUNTED against the lock (no password was guessed), and the reasons are named", lambda: all(not v[0].ok and v[0].kind == "invalid" and v[1] and v[3].fails == 0 and v[2].lines == [] for v in bad.values()) and "shorter than 12 characters" in bad["short"][0].message and "only digits" in bad["digits"][0].message and "common word" in bad["common"][0].message and "repeated" in bad["repeat"][0].message and "simple run" in bad["run"][0].message and bad["empty"][0].message == "Type the new password.")
r_m, same_m, log_m, thr_m, _ = unchanged("mismatch", OLD, NEW, NEW + "x")
r_s, same_s, log_s, thr_s, _ = unchanged("same", OLD, OLD, OLD)
check("TWO NEW PASSWORDS THAT DIFFER ARE REFUSED ('The two new passwords are not the same.'), AND SO IS A NEW PASSWORD EQUAL TO THE CURRENT ONE ('must be different'); neither touches the file nor counts as a guess", lambda: not r_m.ok and r_m.message == "The two new passwords are not the same." and same_m and thr_m.fails == 0 and not r_s.ok and "must be different from the current one" in r_s.message and same_s and thr_s.fails == 0)
r_o, same_o, _, _, _ = unchanged("order", "not-the-password-0000", "weak")
check("THE NEW PASSWORD IS CHECKED BEFORE THE CURRENT ONE, SO A WRONG GUESS IS NEVER CONFIRMED OR DENIED FOR A REQUEST THAT IS INVALID ANYWAY: a weak new password with a wrong current password gets the strength message, not 'the current password is not right'", lambda: r_o.kind == "invalid" and "not strong enough" in r_o.message and same_o)
env_hash = core.hash_password("env-password-12345-xyz"); LPE = make_login("env"); snape = md5(LPE)
r_env = change(LPE, "env-password-12345-xyz", NEW, env={core.ENV_HASH: env_hash})
check("A PASSWORD THAT COMES FROM THE BZW_PASSWORD_HASH ENVIRONMENT VARIABLE CAN NOT BE CHANGED HERE (changing the file would change nothing): refused with the variable's name, kind 'unavailable', the file untouched", lambda: not r_env.ok and r_env.kind == "unavailable" and core.ENV_HASH in r_env.message and md5(LPE) == snape)
none_path = core.login_path(folder("nologin"))
damaged = folder("damaged") / "auth" / "login.json"; damaged.parent.mkdir(parents=True); damaged.write_text("{not json")
r_none, r_dam = change(none_path, "x", NEW), change(damaged, "x", NEW)
check("WITH NO LOGIN FILE, OR A DAMAGED ONE, NOTHING IS CHANGED OR CREATED: 'No usable password is set ... python scripts/set_password.py', kind 'unavailable', no login file appears, the damaged one is not repaired", lambda: not r_none.ok and r_none.kind == "unavailable" and "set_password.py" in r_none.message and not none_path.exists() and not r_dam.ok and r_dam.kind == "unavailable" and damaged.read_text() == "{not json")
can_ok, can_env, can_none = P.can_change(core.load_settings(LP, {})), P.can_change(core.load_settings(LP, {core.ENV_HASH: env_hash})), P.can_change(core.load_settings(none_path, {}))
check("can_change SAYS WHETHER THE FORM SHOULD BE OFFERED AND WHY NOT: yes for a file password; no for an environment password (with the variable's name) and for no password", lambda: can_ok == (True, "") and can_env[0] is False and core.ENV_HASH in can_env[1] and can_none[0] is False and "set_password.py" in can_none[1])

# ---- the safety nets of the write itself
LPW = make_login("fail_write"); snapw = md5(LPW)
real_write = core.write_login
core.write_login = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
try:
    r_w = safely(lambda: change(LPW, OLD, NEW), P.Outcome(True, "(crashed)"))
finally:
    core.write_login = real_write
check("A DISK ERROR WHILE WRITING LEAVES THE OLD PASSWORD IN FORCE: 'The password was not changed: the login file could not be written (OSError)', kind 'error', the file byte for byte as it was", lambda: not r_w.ok and r_w.kind == "error" and "could not be written (OSError)" in r_w.message and md5(LPW) == snapw and core.verify_password(OLD, core.load_settings(LPW, {}).password_hash))
LPR = make_login("readback"); snapr = md5(LPR)
real_hash = core.hash_password
core.write_login = lambda path, h, i, m: (Path(path).write_text(json.dumps({"version": 1, "password_hash": real_hash("a-different-password-123"), "idle_minutes": i, "max_hours": m, "created_at": "x"})), path)[1]
try:
    r_r = safely(lambda: change(LPR, OLD, NEW), P.Outcome(True, "(crashed)"))
finally:
    core.write_login = real_write
check("IF THE FILE DOES NOT READ BACK AS THE NEW PASSWORD (simulated: a faulty write stores another password) THE PREVIOUS LOGIN FILE IS PUT BACK BYTE FOR BYTE AND THE RESULT SAYS SO, so the old password keeps working", lambda: not r_r.ok and r_r.kind == "error" and "previous login file was put back" in r_r.message and md5(LPR) == snapr and core.verify_password(OLD, core.load_settings(LPR, {}).password_hash))
LPA = make_login("autherr"); snapa = md5(LPA)
real_hash = core.hash_password
core.hash_password = lambda *a, **k: (_ for _ in ()).throw(core.AuthError("This Python has no scrypt."))
try:
    r_a = safely(lambda: change(LPA, OLD, NEW), P.Outcome(True, "(crashed)"))
finally:
    core.hash_password = real_hash
check("A HASHING PROBLEM IS REPORTED IN WORDS AND CHANGES NOTHING ('The password was not changed: This Python has no scrypt.')", lambda: not r_a.ok and r_a.kind == "error" and r_a.message == "The password was not changed: This Python has no scrypt." and md5(LPA) == snapa)
LPU = make_login("unicode"); u = "pässwörd-☃-snowman-12345"
r_u = change(LPU, OLD, u)
check("ANY CHARACTERS ARE ALLOWED IN THE NEW PASSWORD (accents, symbols, a snowman): it is stored and the right text signs in, a different one does not", lambda: r_u.ok and core.verify_password(u, core.load_settings(LPU, {}).password_hash) and not core.verify_password("passwörd-☃-snowman-12345", core.load_settings(LPU, {}).password_hash))
LPG = make_login("generated"); gen = P.generate_memorable(5)
check("A SUGGESTED PASSPHRASE IS ACCEPTED AS A NEW PASSWORD (it always passes the rules), 4 words and 5 words alike", lambda: change(LPG, OLD, gen).ok and core.verify_password(gen, core.load_settings(LPG, {}).password_hash) and all(change(make_login("g%d" % i), OLD, p).ok for i, p in enumerate(P.suggest(3))))
LPT = make_login("twice"); change(LPT, OLD, NEW); r_twice = change(LPT, OLD, "another-fresh-phrase-xyz")
check("AFTER A CHANGE THE OLD PASSWORD IS NO LONGER ACCEPTED AS THE CURRENT ONE (a second change with the old password is refused as wrong), and the new one is", lambda: not r_twice.ok and r_twice.kind == "wrong_current" and change(LPT, NEW, "another-fresh-phrase-xyz").ok)
# ================================================================ 5. the local reset (the password is forgotten)
def reset(path, new, confirm=None, log=None, env=None):
    return P.reset_password(path, new, new if confirm is None else confirm, log, 5000.0, "this computer", env if env is not None else {})
RP = core.login_path(folder("reset_none")); RLOG = Log()
r_new = safely(lambda: reset(RP, NEW, log=RLOG), P.Outcome(False, "(crashed)"))
check("A RESET NEEDS NO CURRENT PASSWORD AND CAN CREATE THE LOGIN FILE (nothing is set yet): the file appears, the new password works, the lock times start from their defaults (60 minutes, 12 hours), and the log says 'password reset from this computer'", lambda: r_new.ok and r_new.kind == "changed" and core.verify_password(NEW, core.load_settings(RP, {}).password_hash) and core.load_settings(RP, {}).idle_minutes == 60 and core.load_settings(RP, {}).max_hours == 12 and RLOG.lines == ["password reset from this computer"] and not list(RP.parent.glob("*.tmp")))
RP2 = make_login("reset_over", OLD, idle=45, hours=8)
r_over = reset(RP2, NEW)
check("A RESET OVER AN EXISTING PASSWORD KEEPS ITS LOCK TIMES (45 minutes, 8 hours), STOPS THE OLD PASSWORD WORKING AND LOGS NOTHING WHEN NO LOG IS GIVEN", lambda: r_over.ok and core.verify_password(NEW, core.load_settings(RP2, {}).password_hash) and not core.verify_password(OLD, core.load_settings(RP2, {}).password_hash) and core.load_settings(RP2, {}).idle_minutes == 45 and core.load_settings(RP2, {}).max_hours == 8)
RP3 = folder("reset_damaged") / "auth" / "login.json"; RP3.parent.mkdir(parents=True); RP3.write_text("{broken")
r_dam = reset(RP3, NEW)
check("A DAMAGED LOGIN FILE IS REPLACED BY A GOOD ONE (that is what a reset is for): the new password works and the file is valid JSON with the login format", lambda: r_dam.ok and core.load_settings(RP3, {}).configured and core.verify_password(NEW, core.load_settings(RP3, {}).password_hash) and set(json.loads(RP3.read_text())) == {"version", "password_hash", "idle_minutes", "max_hours", "created_at"})
RP4 = make_login("reset_refuse"); snap_r4 = md5(RP4)
rr = {"weak": reset(RP4, "short1"), "mismatch": reset(RP4, NEW, NEW + "x"), "empty": reset(RP4, ""), "env": reset(RP4, NEW, env={core.ENV_HASH: H1})}
check("A RESET IS REFUSED, CHANGING NOTHING, FOR A WEAK PASSWORD, TWO THAT DIFFER, AN EMPTY ONE, AND WHEN THE PASSWORD COMES FROM THE ENVIRONMENT VARIABLE (the login file would be ignored): each with its reason, the file byte for byte the same", lambda: all(not v.ok for v in rr.values()) and "not strong enough" in rr["weak"].message and rr["mismatch"].message == "The two new passwords are not the same." and rr["empty"].message == "Type the new password." and rr["env"].kind == "unavailable" and core.ENV_HASH in rr["env"].message and md5(RP4) == snap_r4)
RP5 = make_login("reset_readback"); snap_r5 = md5(RP5)
core.write_login = lambda path, h, i, m: (Path(path).write_text(json.dumps({"version": 1, "password_hash": real_hash("a-different-password-123"), "idle_minutes": i, "max_hours": m, "created_at": "x"})), path)[1]
try:
    r_rb = safely(lambda: reset(RP5, NEW), P.Outcome(True, "(crashed)"))
finally:
    core.write_login = real_write
RP6 = core.login_path(folder("reset_readback_new")); core.write_login = lambda path, h, i, m: (Path(path).parent.mkdir(parents=True, exist_ok=True), Path(path).write_text(json.dumps({"version": 1, "password_hash": real_hash("a-different-password-123"), "idle_minutes": i, "max_hours": m, "created_at": "x"})), path)[2]
try:
    r_rb2 = safely(lambda: reset(RP6, NEW), P.Outcome(True, "(crashed)"))
finally:
    core.write_login = real_write
check("IF A RESET DOES NOT READ BACK AS THE NEW PASSWORD THE PREVIOUS FILE IS PUT BACK BYTE FOR BYTE (or, when there was none, the faulty one is removed) AND THE RESULT SAYS SO", lambda: not r_rb.ok and r_rb.kind == "error" and "previous login file was put back" in r_rb.message and md5(RP5) == snap_r5 and not r_rb2.ok and not RP6.exists())

src = (ROOT / "workspace" / "passwords.py").read_text(encoding="utf-8")
check("THE MODULE ONLY HASHES AND WRITES THE LOGIN FILE: no network, no Breeze, no database, no printing, no logging of values; it writes only through authcore.write_login (twice: change and reset) and puts the old bytes back on a failed read-back", lambda: all(w not in src for w in ("requests", "urllib", "http://", "https://", "breeze", "duckdb", "import random", "subprocess")) and not re.search(r"(?<![A-Za-z_])print\(", src) and src.count("core.write_login(") == 2 and src.count("write_bytes(") == 2)
print(f"\nAll {passed} checks passed.")
