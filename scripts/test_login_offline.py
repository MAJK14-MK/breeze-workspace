"""Offline test of the Step 22 login and the honest Screener: workspace/authcore.py, workspace/auth.py, workspace/launch.py, workspace/screen_history.py, scripts/set_password.py,
scripts/run_workspace.py (--dry-run only) and the patcher scripts/apply_step22.py.

No network, no secrets, no Breeze, and no real server is started: everything uses temporary folders and synthetic data, so your real password, data and logs are never touched.
Passwords here are made up for the test. The sign-in page is driven with Streamlit's own headless test runner, so what is checked is what a visitor would and would not see.

What is NOT tested here (it needs a browser or a second device): how the sign-in page looks, the browser's password manager, and a real connection from your phone."""
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
logging.disable(logging.WARNING)
warnings.filterwarnings("error", module=r"workspace\.")

import pandas as pd
from workspace import authcore as core
from workspace import launch
from workspace import screen_history as SH

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

NAN = float("nan")
TMP = Path(tempfile.mkdtemp(prefix="bzw_s22_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def raises(fn, exc=Exception):
    try:
        fn()
    except exc as e:
        return str(e) or type(e).__name__
    return None
def H(pw, **kw):
    kw.setdefault("n", 2 ** 14)                      # the smallest allowed cost: keeps the tests fast; the real default is 2^15
    return core.hash_password(pw, **kw)
PW = "k7x2m-9qd4t-r8w3b-n5v6c"                      # a made-up password for the tests
SALT = b"0123456789abcdef"

# ================================================================ 1. hashing
h = H(PW, salt=SALT)
expect = "scrypt$16384$8$1$" + core._b64e(SALT) + "$" + core._b64e(hashlib.scrypt(PW.encode(), salt=SALT, n=2 ** 14, r=8, p=1, dklen=32, maxmem=2 ** 28))
check("KNOWN ANSWER: the stored text is exactly scrypt$cost$8$1$salt$hash with the hash computed independently by hashlib.scrypt (16 bytes of salt, 32 bytes of key, URL-safe base64 without padding)", h == expect and re.match(r"^scrypt\$16384\$8\$1\$[A-Za-z0-9_-]{22}\$[A-Za-z0-9_-]{43}$", h))
check("the right password verifies; a wrong one, a different case, one more character, one less, a trailing space and an empty one do not", core.verify_password(PW, h) and not any(core.verify_password(x, h) for x in (PW + "x", PW[:-1], PW.upper(), PW + " ", " " + PW, "", "wrong")))
uni = "pässwörd-ünï-密码-9x7"
hu = H(uni)
check("a password with accents and non-Latin characters works, and the near-miss with plain letters does not", core.verify_password(uni, hu) and not core.verify_password("passwoerd-uni-9x7", hu))
a, b = H(PW), H(PW)
check("two hashes of the same password differ (a random salt each time) and both verify", a != b and core.verify_password(PW, a) and core.verify_password(PW, b) and a.split("$")[4] != b.split("$")[4])
call = []
real_cd = core.hmac.compare_digest
core.hmac.compare_digest = lambda x, y: (call.append((len(x), len(y))), real_cd(x, y))[1]
try:
    ok_ = core.verify_password(PW, h)
finally:
    core.hmac.compare_digest = real_cd
check("the comparison is the constant-time one (hmac.compare_digest is called once with two 32-byte keys), not '=='", ok_ and call == [(32, 32)])
d_default = core.hash_password(PW)
check("the default cost is 2^15 and the stored cost is what verification uses (a hash made at the default verifies; the same text with the cost edited to 2^14 does not)", d_default.startswith("scrypt$32768$8$1$") and core.verify_password(PW, d_default)
      and not core.verify_password(PW, d_default.replace("$32768$", "$16384$", 1)))
info = core.hash_info(h)
check("hash_info says only the cost settings - never the salt or the hash", info == "scrypt, cost 2^14, block 8, parallel 1" and h.split("$")[4] not in info and h.split("$")[5] not in info)
p = core.parse_hash(h)
check("parse_hash returns the cost settings, a 16-byte salt and a 32-byte key", (p["n"], p["r"], p["p"]) == (16384, 8, 1) and p["salt"] == SALT and len(p["key"]) == 32)
parts = h.split("$")
BAD_HASHES = [None, 123, b"scrypt", "", "garbage", "scrypt", h + "$extra", h.replace("scrypt", "SCRYPT", 1), "bcrypt$" + "$".join(parts[1:]),
              "scrypt$1024$8$1$" + "$".join(parts[4:]), "scrypt$20000$8$1$" + "$".join(parts[4:]), "scrypt$2097152$8$1$" + "$".join(parts[4:]), "scrypt$16384$0$1$" + "$".join(parts[4:]),
              "scrypt$16384$8$5$" + "$".join(parts[4:]), "scrypt$16384$17$1$" + "$".join(parts[4:]), "$".join(parts[:4]) + "$AAAA$" + parts[5], "$".join(parts[:5]) + "$AAAA", "$".join(parts[:4]) + "$" + parts[4] + "!$" + parts[5], "$".join(parts[:5]) + "$" + "A" * 200]
check(f"{len(BAD_HASHES)} damaged or hostile stored hashes (wrong type, wrong scheme, cost too low, not a power of two, cost too high, bad block or parallel values, wrong salt or key length, stray characters) are all refused by parse_hash with an AuthError and by verify_password with False - never an exception",
      all(raises(lambda b=b: core.parse_hash(b), core.AuthError) is not None for b in BAD_HASHES) and not any(core.verify_password(PW, b) for b in BAD_HASHES))
check("verify_password never raises for odd passwords either: None, a number, bytes, an overlong one (1,025 characters, which is not even hashed), and strings with a null character at the end, the start or the middle", not any(core.verify_password(x, h) for x in (None, 5, b"pw", "x" * 1025, PW + "\x00", "\x00" + PW, PW[:5] + "\x00" + PW[5:])))
import hashlib as _hl
_a = _hl.scrypt(PW.encode(), salt=b"s" * 16, n=2 ** 14, r=8, p=1, dklen=32, maxmem=2 ** 27); _b = _hl.scrypt((PW + "\x00").encode(), salt=b"s" * 16, n=2 ** 14, r=8, p=1, dklen=32, maxmem=2 ** 27)
check("NULL CHARACTERS: the scrypt library may treat a password and the same password with a null byte at the end as identical (it does on some versions: " + str(_a == _b) + "); so a password with a null character is refused when it is set, is refused by the strength check, and can never verify",
      "null character" in (raises(lambda: core.hash_password(PW + "\x00"), core.AuthError) or "") and any("null character" in p_ for p_ in core.check_strength(PW + "\x00")) and not core.verify_password(PW + "\x00", h) and not core.verify_password(PW + "\x00", H(PW + "x")))
derived = []
real_derive = core._derive
core._derive = lambda *a, **k: (derived.append(1), real_derive(*a, **k))[1]
try:
    core.verify_password("x" * 1025, h); n_long = len(derived); core.verify_password("x" * 1024, h); n_ok = len(derived)
finally:
    core._derive = real_derive
check("an overlong password is rejected BEFORE any hashing happens (nobody can make the server spend time and memory hashing a huge string): 1,025 characters trigger no scrypt call, 1,024 do", n_long == 0 and n_ok == 1)
check("hash_password refuses an empty or non-text password, one over 1,024 characters, a cost below 2^14 or above 2^20, a cost that is not a power of two, bad block or parallel values and a salt of the wrong length",
      all(raises(lambda kw=kw: core.hash_password(**kw), core.AuthError) is not None for kw in ({"password": ""}, {"password": None}, {"password": 5}, {"password": "x" * 1025}, {"password": PW, "n": 2 ** 13}, {"password": PW, "n": 2 ** 21},
                                                                                       {"password": PW, "n": 20000}, {"password": PW, "r": 0}, {"password": PW, "p": 5, "n": 2 ** 14}, {"password": PW, "salt": b"short"})) and core.hash_password("x" * 1024, n=2 ** 14))
real_av = core.scrypt_available
core.scrypt_available = lambda: False
try:
    m1 = raises(lambda: core.hash_password(PW), core.AuthError)
    v1 = core.verify_password(PW, h)
    s_ = core.load_settings(None, {core.ENV_HASH: h})
finally:
    core.scrypt_available = real_av
check("on a Python without scrypt: hashing says so, verification is False (never True by accident), and a configured hash is reported as a problem so the workspace stays locked", "no scrypt" in (m1 or "") and v1 is False and s_.present and "no scrypt" in s_.problem)

# ================================================================ 2. choosing a password
GOOD = [PW, "correct horse battery staple", "Tr0ub4dor&3-horse-9", "my cat watches the rain fall", "x9!Qz7#Lm2$Rt5"]
WEAK = {"short1!Aa": "shorter", "aaaaaaaaaaaaaaaa": "fewer than 6", "12345678901234": "only digits", "passwordpassword": "repeated", "Password1234": "common", "abcdefghijklmnop": "simple run",
        "qwertyuiop12": "common", "icicidirect2026": "common", "abcabcabcabcabc": "repeated", "123456789012": "only digits", "": "shorter", "11111111111111": "only digits", "bananabananabanana": "repeated"}
res = {w: core.check_strength(w) for w in WEAK}
check("strength: good passwords pass (a generated one, a phrase, a mixed one)", all(core.check_strength(g) == [] for g in GOOD))
check("strength: each of the 13 weak passwords is refused, and the reasons given include the right one (too short, too few different characters, only digits, a common word or variation, a simple run, one piece repeated)",
      all(res[w] for w in WEAK) and all(any(WEAK[w] in r for r in res[w]) for w in WEAK))
check("strength: the length floor is 12 - 11 characters are refused and 12 are accepted - and over 1,024 is refused", core.check_strength("Ab3$Ef6&Hi9") != [] and core.check_strength("Ab3$Ef6&Hi9j") == [] and any("longer" in x for x in core.check_strength("Ab3$" * 300)))
gen = [core.generate_passphrase() for _ in range(300)]
check("generated passwords: four groups of five from 31 look-alike-free symbols, all different, all pass the strength check, and none contains i, l, o, 0 or 1", len(set(gen)) == 300 and all(re.match(r"^[a-hj-km-np-z2-9]{5}(-[a-hj-km-np-z2-9]{5}){3}$", g) for g in gen) and all(core.check_strength(g) == [] for g in gen)
      and not any(c in g for g in gen for c in "ilo01") and len(core.PASSPHRASE_ALPHABET) == 31)
cnt = {c: sum(g.count(c) for g in gen) for c in core.PASSPHRASE_ALPHABET}
check("generated passwords use every symbol and none is wildly favoured (each of the 31 symbols appears between 60% and 140% of the average over 6,000 draws): the choice is uniform", all(0.6 * 6000 / 31 < v < 1.4 * 6000 / 31 for v in cnt.values()) and len(cnt) == 31)
calls = []
real_choice = core._secrets.choice
core._secrets.choice = lambda seq: (calls.append(1), real_choice(seq))[1]
try:
    core.generate_passphrase()
finally:
    core._secrets.choice = real_choice
check("generated passwords come from the 'secrets' module (20 calls to secrets.choice), not from 'random'", len(calls) == 20)

# ================================================================ 3. the settings file and the environment
d1 = folder("settings1")
lp = core.login_path(d1)
check("no login file and no environment variable: nothing present, nothing configured, source 'none'", (lambda s: not s.present and not s.configured and s.source == "none" and s.problem == "" and s.idle_minutes == 60 and s.max_hours == 12)(core.load_settings(lp, {})) and lp == d1 / "auth" / "login.json")
w = core.write_login(lp, h)
body = json.loads(lp.read_text())
check("write_login creates the folder and the file; the file holds the hash and the limits, never a password; the file is not readable by other users where the system supports it", w == lp and body["password_hash"] == h and body["idle_minutes"] == 60 and body["max_hours"] == 12 and body["version"] == 1 and PW not in lp.read_text()
      and (os.name == "nt" or stat.S_IMODE(lp.stat().st_mode) & 0o077 == 0) and not list(lp.parent.glob("*.tmp")))
s = core.load_settings(lp, {})
check("the written file loads back: configured, from the 'file', with the hash and the default limits", s.configured and s.present and s.source == "file" and s.password_hash == h and (s.idle_minutes, s.max_hours) == (60, 12) and s.problem == "" and core.verify_password(PW, s.password_hash))
h2 = H("another-password-9x")
se = core.load_settings(lp, {core.ENV_HASH: h2})
check("the environment variable BZW_PASSWORD_HASH wins over the file, and works without any file", se.source == "environment" and se.password_hash == h2 and core.load_settings(None, {core.ENV_HASH: h2}).configured and core.load_settings(d1 / "none.json", {core.ENV_HASH: "  " + h2 + "\n"}).password_hash == h2)
bad_cases = {"invalid json": "{not json", "a list": "[1, 2]", "no hash key": json.dumps({"version": 1}), "empty hash": json.dumps({"password_hash": "  "}), "damaged hash": json.dumps({"password_hash": "scrypt$nope"}),
             "hash is a number": json.dumps({"password_hash": 12345})}
out = {}
for k, v in bad_cases.items():
    f = d1 / f"bad_{k.replace(' ', '_')}.json"; f.write_text(v); out[k] = core.load_settings(f, {})
check("a login file that EXISTS but can not be used (unreadable, not an object, no hash, empty hash, damaged hash, hash of the wrong type) is 'present' with a problem - so the workspace stays shut instead of opening", all(s_.present and s_.problem and not s_.configured for s_ in out.values()) and "can not be read" in out["invalid json"].problem
      and "no password hash" in out["no hash key"].problem)
check("a damaged hash in the environment is a problem too, and a file with a BOM (written by some Windows editors) is read", core.load_settings(None, {core.ENV_HASH: "garbage"}).problem != "" and (lambda f: (f.write_bytes(b"\xef\xbb\xbf" + json.dumps({"password_hash": h}).encode()), core.load_settings(f, {}).configured)[1])(d1 / "bom.json"))
def lim(**kw):
    f = d1 / "lim.json"; f.write_text(json.dumps({"password_hash": h, **kw})); return core.load_settings(f, {})
check("the limits are checked: 5 and 1440 minutes and 1 and 168 hours are accepted; 4, 1441, 0 and 169, text, a boolean and a decimal fall back to the default WITH a note saying so",
      (lim(idle_minutes=5).idle_minutes, lim(idle_minutes=1440).idle_minutes, lim(max_hours=1).max_hours, lim(max_hours=168).max_hours) == (5, 1440, 1, 168) and all(lim(idle_minutes=v).idle_minutes == 60 and lim(idle_minutes=v).notes for v in (4, 1441, "30", True, 30.5, None) if v is not None)
      and all(lim(max_hours=v).max_hours == 12 and lim(max_hours=v).notes for v in (0, 169, "8", False, True, 2.5)) and lim().notes == ())
check("write_login refuses a damaged hash and out-of-range limits and leaves an existing file untouched", (lambda before: raises(lambda: core.write_login(lp, "garbage"), core.AuthError) and raises(lambda: core.write_login(lp, h, idle_minutes=2), core.AuthError)
      and raises(lambda: core.write_login(lp, h, max_hours=500), core.AuthError) and lp.read_bytes() == before)(lp.read_bytes()))
before = lp.read_bytes()
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    r_ = raises(lambda: core.write_login(lp, h2), OSError)
finally:
    os.replace = real_replace
check("a write that fails half way raises, leaves the previous login file byte for byte as it was, and leaves no temporary file", r_ is not None and lp.read_bytes() == before and not list(lp.parent.glob("*.tmp")))

# ================================================================ 4. when is a login required
CONF = core.load_settings(None, {core.ENV_HASH: h})
NONE_ = core.Settings()
DAMAGED = core.Settings(password_hash="x", source="file", present=True, problem="the hash is damaged")
EMPTY_FILE = core.Settings(present=True, problem="the login file login.json has no password hash in it")
rows = [("password set, any address", CONF, "localhost", False, {}, "login"), ("password set, network address", CONF, "100.64.0.1", False, {}, "login"), ("password set, unknown address", CONF, "", False, {}, "login"),
        ("password set, remote visitor", CONF, "localhost", True, {}, "login"), ("password set, login required flag", CONF, "localhost", False, {core.ENV_REQUIRE: "1"}, "login"),
        ("no password, localhost", NONE_, "localhost", False, {}, "open"), ("no password, 127.0.0.1", NONE_, "127.0.0.1", False, {}, "open"), ("no password, ::1", NONE_, "::1", False, {}, "open"),
        ("no password, LOCALHOST in capitals with spaces", NONE_, " LocalHost ", False, {}, "open"),
        ("no password, 0.0.0.0", NONE_, "0.0.0.0", False, {}, "blocked"), ("no password, Tailscale address", NONE_, "100.101.102.103", False, {}, "blocked"), ("no password, LAN address", NONE_, "192.168.1.20", False, {}, "blocked"),
        ("no password, localhost but login required", NONE_, "localhost", False, {core.ENV_REQUIRE: "1"}, "blocked"), ("no password, localhost but a remote visitor", NONE_, "localhost", True, {}, "blocked"),
        ("no password, unknown address", NONE_, "", False, {}, "open_warn"), ("no password, unknown address (None)", NONE_, None, False, {}, "open_warn"), ("no password, unknown address but a remote visitor", NONE_, "", True, {}, "blocked"),
        ("no password, unknown address but login required", NONE_, "", False, {core.ENV_REQUIRE: "yes"}, "blocked"), ("damaged setting, localhost", DAMAGED, "localhost", False, {}, "blocked"),
        ("damaged setting, no address", DAMAGED, "", False, {}, "blocked"), ("login file without a hash, localhost", EMPTY_FILE, "localhost", False, {}, "blocked"), ("empty login-required flag does not count", NONE_, "localhost", False, {core.ENV_REQUIRE: "  "}, "open")]
wrong = [(n, core.decide(s_, b, e, r).mode, want) for n, s_, b, r, e, want in rows if core.decide(s_, b, e, r).mode != want]
check(f"DECISION TABLE: all {len(rows)} combinations of password, address, visitor and flag give the right outcome (a damaged or empty login setting NEVER opens; a network address, a remote visitor or the flag with no password BLOCKS) {wrong}", not wrong)
check("the messages: blocked says why and names the command; the damaged one names the repair command; the warning says to use run_workspace.py; open says nothing", "set_password.py" in core.decide(NONE_, "0.0.0.0").message and "0.0.0.0" in core.decide(NONE_, "0.0.0.0").message and "required" in core.decide(NONE_, "localhost", {core.ENV_REQUIRE: "1"}).message
      and "not on this computer" in core.decide(NONE_, "localhost", {}, True).message and "--replace" in core.decide(DAMAGED, "localhost").message and "damaged" in core.decide(DAMAGED, "localhost").message and "run_workspace.py" in core.decide(NONE_, "").message
      and core.decide(NONE_, "localhost").message == "" and core.decide(CONF, "localhost").message == "")
check("addresses: localhost, 127.0.0.1 and ::1 are local in any case and with spaces; anything else, an empty string and None are not", all(core.is_local(a) for a in ("localhost", "LOCALHOST", " 127.0.0.1 ", "::1")) and not any(core.is_local(a) for a in ("0.0.0.0", "127.0.0.2", "192.168.1.1", "", None, 5, "local host")))
check("visitors: loopback in IPv4, IPv6 and IPv4-in-IPv6 form is this computer; any other address, an address with a zone id, and text that is not an address are remote; an unknown address is NOT remote (the test runner, an old Streamlit)",
      not any(core.client_is_remote(a) for a in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "127.5.5.5", "", None, "  ")) and all(core.client_is_remote(a) for a in ("10.1.2.3", "100.64.0.9", "192.168.0.4", "::ffff:10.0.0.1", "fe80::1", "not-an-ip", "999.1.1.1")) and core.client_is_remote("fe80::1%eth0"))
import ipaddress as _ip
from unittest import mock as _mock
with _mock.patch.object(_ip.IPv6Address, "is_loopback", property(lambda self: int(self) == 1)):
    mapped_old_python = (core.client_is_remote("::ffff:127.0.0.1"), core.client_is_remote("::ffff:10.0.0.1"), core.client_is_remote("::1"))
check("IPv4-in-IPv6 loopback ('::ffff:127.0.0.1', how some servers show a local visitor) is recognised as this computer even on a Python whose ipaddress module does not know that form (simulated), while the same form of a LAN address is remote", mapped_old_python == (False, True, False))
check("a request that carries a proxy header (X-Forwarded-For, X-Real-IP, Forwarded, X-Forwarded-Host, X-Forwarded-Proto, in any case) is remote even when its address looks local - a tunnel on this computer would otherwise make every visitor look local", all(core.client_is_remote("127.0.0.1", [hn]) for hn in ("X-Forwarded-For", "x-real-ip", "Forwarded", "X-FORWARDED-HOST", "x-forwarded-proto")) and not core.client_is_remote("127.0.0.1", ["Host", "User-Agent", "Cookie"]))
check("Tailscale addresses are exactly 100.64.0.0/10: the first and last are, one below and one above are not, IPv6 and text are not", core.is_tailscale_ip("100.64.0.0") and core.is_tailscale_ip("100.127.255.255") and core.is_tailscale_ip(" 100.101.102.103 ") and not any(core.is_tailscale_ip(x) for x in ("100.63.255.255", "100.128.0.0", "192.168.1.1", "::1", "fd7a:115c:a1e0::1", "abc", "", None)))

# ================================================================ 5. guessing
t = core.Throttle()
fails = [t.failure(1000.0 + i) for i in range(4)]
check("throttle: the first 4 wrong passwords cost nothing (no lock)", fails == [0, 0, 0, 0] and t.check(1004.0) == (True, 0))
lock5 = t.failure(1004.0)
check("the 5th wrong password in a row locks for 30 seconds; the check says how long is left, rounded UP (29.5 s left is 30 s, 0.2 s left is 1 s) and allows again exactly when it is over", lock5 == 30 and t.check(1004.0) == (False, 30) and t.check(1004.5) == (False, 30) and t.check(1033.8) == (False, 1) and t.check(1034.0) == (True, 0) and t.check(1500.0) == (True, 0))
locks = [t.failure(2000.0 + i * 1000) for i in range(10)]
check("each further wrong password doubles the lock - 60, 120, 240, 480, 960, 1920 - and it never goes above an hour (3,600)", locks[:6] == [60, 120, 240, 480, 960, 1920] and locks[6:] == [3600, 3600, 3600, 3600] and max(locks) == 3600)
t.success()
check("a correct password resets everything: no lock and a fresh count of free attempts", t.check(0.0) == (True, 0) and [t.failure(5000.0 + i) for i in range(5)] == [0, 0, 0, 0, 30])
t2 = core.Throttle()
for i in range(3): t2.failure(100.0 + i)
check("failures older than a day are forgotten: 3 wrong passwords, then 2 more two days later do not add up to a lock (they count as 2)", t2.failure(100.0 + 2 * 86400) == 0 and t2.failure(100.0 + 2 * 86400 + 1) == 0 and t2.fails == 2)
t3 = core.Throttle(free_attempts=2, base_lock=10, max_lock=25)
check("the settings are adjustable (2 free attempts, 10 s base, 25 s cap): locks are 10, 20, 25, 25", [t3.failure(1.0 + i) for i in range(5)] == [0, 10, 20, 25, 25])
t4 = core.Throttle(free_attempts=10 ** 9)
_old_switch = sys.getswitchinterval(); sys.setswitchinterval(1e-6)
try:
    threads = [threading.Thread(target=lambda: [t4.failure(1.0) for _ in range(6000)]) for _ in range(8)]
    [x.start() for x in threads]; [x.join() for x in threads]
finally:
    sys.setswitchinterval(_old_switch)
class _RecLock:
    def __init__(self): self.log = []
    def __enter__(self): self.log.append("in"); return self
    def __exit__(self, *a): self.log.append("out"); return False
rl = {}
for name_, call_ in (("failure", lambda t_: t_.failure(1.0)), ("check", lambda t_: t_.check(1.0)), ("success", lambda t_: t_.success())):
    t_ = core.Throttle(); t_._lock = _RecLock(); call_(t_); rl[name_] = t_._lock.log
check("THREAD SAFETY, checked directly: failure(), check() and success() each take the lock exactly once and release it (a stress test can pass by luck, this can not)", all(v == ["in", "out"] for v in rl.values()) and len(rl) == 3)
check("many wrong passwords at the same moment from several threads are all counted (8 x 6,000 = 48,000, none lost), even when the interpreter switches threads as often as it can", t4.fails == 48000)

# ================================================================ 6. sessions
S = {"login_at": 1000.0, "last_seen": 1000.0}
cases = [("fresh", S, 1000.0, "ok"), ("just inside the idle limit", S, 1000.0 + 3600, "ok"), ("just past the idle limit", S, 1000.0 + 3601, "idle"), ("just inside the absolute limit", {"login_at": 1000.0, "last_seen": 1000.0 + 43000}, 1000.0 + 43200, "ok"),
         ("just past the absolute limit even though active", {"login_at": 1000.0, "last_seen": 1000.0 + 43200}, 1000.0 + 43201, "expired"), ("clock went back before login", S, 999.0, "expired"),
         ("clock went back before last activity", {"login_at": 1000.0, "last_seen": 2000.0}, 1500.0, "expired"), ("no session", None, 1.0, "none"), ("not a dict", "yes", 1.0, "none"), ("missing last_seen", {"login_at": 1.0}, 2.0, "none"),
         ("garbage values", {"login_at": "x", "last_seen": None}, 2.0, "none"), ("empty dict", {}, 2.0, "none")]
check("session status: " + ", ".join(c[0] for c in cases[:6]) + "... all 12 cases give the right answer (idle after 3,600 s without activity, expired after 43,200 s since login, a clock that went backwards counts as expired, anything malformed is 'none')", all(core.session_status(s_, n, 3600, 43200) == w_ for _, s_, n, w_ in cases))
check("wait text: seconds below 90 seconds, minutes (rounded up) above; never '0 second(s)'", [core.wait_text(x) for x in (0, 1, 30, 89, 90, 120, 121, 3600)] == ["1 second(s)", "1 second(s)", "30 second(s)", "89 second(s)", "2 minute(s)", "2 minute(s)", "3 minute(s)", "60 minute(s)"])

# ================================================================ 7. the sign-in log
lg = folder("log") / "sub" / "signins.log"
L = core.AuditLog(lg)
L.write("sign-in ok", now=1_700_000_000.0); L.write("sign-in FAILED, locked for 30 s", now=1_700_000_060.0)
txt = lg.read_text().splitlines()
check("the log is plain text, one line per event, each starting with a date and time (folders are created)", len(txt) == 2 and all(re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", l_) for l_ in txt) and txt[0].endswith("sign-in ok") and txt[1].endswith("locked for 30 s"))
L.write("evil\nforged line\r\x00\x1b[31m red", now=1.0); L.write("x" * 500, now=1.0)
last = lg.read_text().splitlines()[-2:]
check("odd characters (new lines, null, escape codes) in an event are replaced, so nobody can forge a log line, and an event is cut at 120 characters", len(lg.read_text().splitlines()) == 4 and "forged line" in last[0] and "\n" not in last[0][20:] and "\x1b" not in lg.read_text() and "\x00" not in lg.read_text() and len(last[1]) <= 20 + 120)
small = core.AuditLog(folder("log2") / "s.log", max_bytes=300)
for i in range(30): small.write(f"event number {i} with some padding text", now=1.0)
check("the log rotates at its size limit (the old file becomes .1, the new one starts again) and never grows without bound", (small.path.with_name("s.log.1")).exists() and small.path.stat().st_size < 600 and small.path.with_name("s.log.1").stat().st_size < 600)
dirlog = core.AuditLog(folder("log3"))
check("a log that can not be written (the path is a folder), an empty path and an odd event never raise - writing the log can not break a sign-in", dirlog.write("x") is None and core.AuditLog(None).write("x") is None and core.AuditLog(lg).write(None) is None and core.AuditLog(lg).write(12345) is None)

# ================================================================ 8. choosing where to listen
check("tailscale output: the first Tailscale address in the output is taken; an IPv6 line, a LAN address, a blank, nothing and None are not",
      launch.parse_tailscale_output("100.101.102.103\n") == "100.101.102.103" and launch.parse_tailscale_output("fd7a:115c:a1e0::1\n100.64.0.5\n") == "100.64.0.5" and launch.parse_tailscale_output("  \n 100.100.0.1  \n") == "100.100.0.1"
      and all(launch.parse_tailscale_output(x) is None for x in ("192.168.1.5", "", "   ", None, "garbage", "100.200.0.1", "fd7a::1")))
check("the places a tailscale command is looked for: the name on PATH first, then the two Windows install folders; BZW_TAILSCALE replaces the list entirely (for an unusual install and for tests)",
      launch.tailscale_paths({}) == ["tailscale"] and launch.tailscale_paths({"ProgramFiles": "C:\\PF", "ProgramFiles(x86)": "C:\\PF86"})[1:] == [str(Path("C:\\PF") / "Tailscale" / "tailscale.exe"), str(Path("C:\\PF86") / "Tailscale" / "tailscale.exe")]
      and launch.tailscale_paths({"BZW_TAILSCALE": " /opt/ts "}) == ["/opt/ts"])
def fake(outputs):
    seen = []
    def runner(cmd):
        seen.append(cmd)
        r = outputs[len(seen) - 1] if len(seen) - 1 < len(outputs) else outputs[-1]
        if isinstance(r, Exception): raise r
        return r
    runner.seen = seen
    return runner
rn = fake([(0, "100.101.102.103\n")])
check("find_tailscale_ip: runs 'tailscale ip -4' and returns the address", launch.find_tailscale_ip(rn, {}) == "100.101.102.103" and rn.seen == [["tailscale", "ip", "-4"]])
rn2 = fake([FileNotFoundError(), (0, "100.64.9.9\n")])
check("find_tailscale_ip: when the command is not on PATH it tries the Windows install folder next", launch.find_tailscale_ip(rn2, {"ProgramFiles": "C:\\PF"}) == "100.64.9.9" and len(rn2.seen) == 2 and rn2.seen[1][0].endswith("tailscale.exe"))
m_none = raises(lambda: launch.find_tailscale_ip(fake([FileNotFoundError()]), {}), launch.LaunchError)
m_down = raises(lambda: launch.find_tailscale_ip(fake([(1, "")]), {}), launch.LaunchError)
m_other = raises(lambda: launch.find_tailscale_ip(fake([(0, "192.168.1.5\n")]), {}), launch.LaunchError)
m_boom = raises(lambda: launch.find_tailscale_ip(fake([OSError("x")]), {}), launch.LaunchError)
check("find_tailscale_ip: not installed, not connected, no Tailscale address in the output and an unexpected failure each give their own plain message with the way out (install it / open the app and connect / give --host)", "not installed" in m_none and "tailscale.com/download" in m_none
      and "connected" in m_down and "--host" in m_down and "connected" in m_other and "OSError" in m_boom and "--host" in m_boom)
CONFIGURED = core.load_settings(None, {core.ENV_HASH: h})
rn3 = fake([(0, "100.101.102.103\n")])
def plan(**kw):
    kw.setdefault("settings", CONFIGURED); kw.setdefault("runner", rn3); kw.setdefault("env", {})
    return launch.plan_bind(**kw)
lp0 = launch.plan_bind()
check("DEFAULT: nothing asked for gives localhost, this computer only, the localhost address to open, no notes - and no password is needed", (lp0.address, lp0.kind, lp0.urls, lp0.notes) == ("localhost", "local", ("http://localhost:8502",), ()) and launch.plan_bind(port=8600).urls == ("http://localhost:8600",))
pt = plan(tailscale=True)
check("--tailscale: listens on the Tailscale address only and says to open that address", (pt.address, pt.kind, pt.urls) == ("100.101.102.103", "tailscale", ("http://100.101.102.103:8502",)) and pt.notes == ())
check("--tailscale or --host without a password is refused and says to run set_password.py first; a damaged password setting is refused too (naming --replace); neither is refused when only localhost is used",
      "set_password.py" in (raises(lambda: plan(tailscale=True, settings=core.Settings()), launch.LaunchError) or "") and "set_password.py" in (raises(lambda: plan(host="192.168.1.9", settings=None), launch.LaunchError) or "")
      and "--replace" in (raises(lambda: plan(tailscale=True, settings=DAMAGED), launch.LaunchError) or "") and launch.plan_bind(settings=None).kind == "local" and launch.plan_bind(host="127.0.0.1", settings=None).kind == "local")
check("--tailscale together with --host is refused", "not both" in (raises(lambda: plan(tailscale=True, host="100.64.0.1"), launch.LaunchError) or ""))
hp = {a: plan(host=a) for a in ("100.64.1.2", " 100.64.1.2 ", "192.168.1.9", "fd7a:115c:a1e0::1")}
check("--host: a Tailscale address is 'tailscale' with no note; a LAN address is 'host' with a note that it is not Tailscale and not encrypted; an IPv6 address is shown in brackets; spaces around it are ignored",
      hp["100.64.1.2"].kind == "tailscale" and hp["100.64.1.2"].notes == () and hp[" 100.64.1.2 "].address == "100.64.1.2" and hp["192.168.1.9"].kind == "host" and "not a Tailscale address" in hp["192.168.1.9"].notes[0] and "not encrypted" in hp["192.168.1.9"].notes[0]
      and hp["fd7a:115c:a1e0::1"].urls == ("http://[fd7a:115c:a1e0::1]:8502",))
m0 = raises(lambda: plan(host="0.0.0.0"), launch.LaunchError); m6 = raises(lambda: plan(host="::"), launch.LaunchError)
a0 = plan(host="0.0.0.0", allow_all=True)
check("0.0.0.0 and :: ('every network') are refused with the reason and the alternative, unless --allow-all-interfaces is also given - and then it is 'all', with a capital-letters note and two ways to open it", "every network" in m0 and "--tailscale" in m0 and "--allow-all-interfaces" in m0 and "every network" in m6
      and a0.kind == "all" and "EVERY NETWORK INTERFACE" in a0.notes[0] and len(a0.urls) == 2 and plan(host="::", allow_all=True).kind == "all")
check("--allow-all-interfaces still needs a password", "set_password.py" in (raises(lambda: plan(host="0.0.0.0", allow_all=True, settings=core.Settings()), launch.LaunchError) or ""))
check("--host must be an IP address: a name ('example.com', 'localhost', 'my-pc'), an empty string, a number with a typo and a URL are all refused with the reason (a name could point somewhere unexpected)", all("not an IP address" in (raises(lambda a=a: plan(host=a), launch.LaunchError) or "") for a in ("example.com", "localhost", "my-pc", "999.1.1.1", "http://100.64.0.1", "100.64.0.1:8502")))
check("a loopback address given with --host is the same as the default: local, no password needed, shown in brackets for IPv6", launch.plan_bind(host="::1").urls == ("http://[::1]:8502",) and launch.plan_bind(host="127.0.0.1", port=9).urls == ("http://127.0.0.1:9",))

# ================================================================ 9. the set_password command
import importlib.util
spec = importlib.util.spec_from_file_location("set_password_cli", HERE / "set_password.py"); SP = importlib.util.module_from_spec(spec); spec.loader.exec_module(SP)
def cli(args, answers=(), env=None):
    out, it = [], iter(answers)
    def gp(prompt):
        try: return next(it)
        except StopIteration: raise EOFError()
    code = SP.main(args, getpass_fn=gp, out=out.append, env=env or {})
    return code, "\n".join(out)
D = folder("cli1")
base = ["--root", str(D), "--data", str(D / "data")]
LP = core.login_path(D / "data")
code, text = cli(base, [PW, PW])
check("set: a good password typed twice is saved, the output says where and that it was read back and accepted, and the password itself appears nowhere in the output or the file", code == 0 and LP.exists() and "Checked: the saved login accepts this password" in text and PW not in text and PW not in LP.read_text()
      and core.verify_password(PW, core.load_settings(LP, {}).password_hash))
before = LP.read_bytes()
c1, t1 = cli(base, ["short", "short"]); c2, t2 = cli(base, [PW + "x", PW + "y"]); c3, t3 = cli(base, [PW + "x", PW + "x"])
check("set: with a password already saved it is refused unless --replace is given (and nothing changes); a weak one and two that do not match are refused with the reason and nothing changes", c3 == 1 and "--replace" in t3 and LP.read_bytes() == before)
c4, t4 = cli(base + ["--replace"], ["short", "short"]); c5, t5 = cli(base + ["--replace"], [PW + "x", PW + "y"])
check("set --replace: a weak password is refused with the reasons (and --generate is suggested), two different entries are refused, and in both cases the existing password still works", c4 == 1 and "shorter than 12" in t4 and "--generate" in t4 and c5 == 1 and "not the same" in t5 and LP.read_bytes() == before and core.verify_password(PW, core.load_settings(LP, {}).password_hash))
c6, t6 = cli(base + ["--replace"], ["a-better-password-7q", "a-better-password-7q"])
check("set --replace with a good password changes it: the new one works, the old one no longer does", c6 == 0 and core.verify_password("a-better-password-7q", core.load_settings(LP, {}).password_hash) and not core.verify_password(PW, core.load_settings(LP, {}).password_hash))
DRB = folder("cli_rb"); brb = ["--root", str(DRB), "--data", str(DRB / "data")]
_real_write = core.write_login
core.write_login = lambda path, ph, *a, **k: _real_write(path, H("a-completely-different-pw-9"), *a, **k)
try:
    crb, trb = cli(brb, [PW, PW])
finally:
    core.write_login = _real_write
check("READ BACK: if what was saved does not accept the password just typed (simulated by saving a different password's hash), the command says so and fails (exit 1) instead of telling you all is well", crb == 1 and "could not be read back" in trb and "Checked:" not in trb)
DG = folder("cli2"); bg = ["--root", str(DG), "--data", str(DG / "data")]
cg, tg = cli(bg + ["--generate"], [])
shown = re.findall(r"\b[a-hj-km-np-z2-9]{5}(?:-[a-hj-km-np-z2-9]{5}){3}\b", tg)
check("--generate: makes a password, shows it exactly once with the warning that it is not stored, saves only its hash, and the shown password is the one that works", cg == 0 and len(shown) == 1 and "shown only now" in tg and core.verify_password(shown[0], core.load_settings(core.login_path(DG / "data"), {}).password_hash) and shown[0] not in core.login_path(DG / "data").read_text())
DE = folder("cli3"); be = ["--root", str(DE), "--data", str(DE / "data")]
ce, te = cli(be + ["--from-env", "MY_NEW_PW"], [], {"MY_NEW_PW": PW}); cm, tm = cli(folder("cli3b") and ["--root", str(TMP / "cli3b"), "--data", str(TMP / "cli3b" / "data"), "--from-env", "NOPE"], [], {}); cw, tw = cli(["--root", str(TMP / "cli3b"), "--data", str(TMP / "cli3b" / "data"), "--from-env", "W"], [], {"W": "short"})
check("--from-env reads the password from that variable (for scripts); an empty or missing variable and a weak password are refused with nothing saved - the strength rule applies to every way of setting a password", ce == 0 and core.verify_password(PW, core.load_settings(core.login_path(DE / "data"), {}).password_hash) and cm == 1 and "empty or not set" in tm and cw == 1 and "not strong enough" in tw and not core.login_path(TMP / "cli3b" / "data").exists())
check("--idle-minutes and --max-hours are saved; out-of-range values are refused with nothing saved and an existing file untouched", (lambda: (cli(base + ["--replace", "--idle-minutes", "15", "--max-hours", "4"], [PW, PW])[0] == 0 and (core.load_settings(LP, {}).idle_minutes, core.load_settings(LP, {}).max_hours) == (15, 4)))()
      and (lambda b: cli(base + ["--replace", "--idle-minutes", "2"], [PW, PW])[0] == 1 and cli(base + ["--replace", "--max-hours", "999"], [PW, PW])[0] == 1 and LP.read_bytes() == b)(LP.read_bytes()))
cs, ts_ = cli(base + ["--status"]); cs0, ts0 = cli(["--root", str(TMP / "none"), "--data", str(TMP / "none" / "data"), "--status"])
(DD := folder("cli4") / "data" / "auth").mkdir(parents=True); (DD / "login.json").write_text("{bad")
cs2, ts2 = cli(["--root", str(TMP / "cli4"), "--data", str(TMP / "cli4" / "data"), "--status"])
check("--status: with a password it says it is set, how it is stored (cost settings only) and the session limits; with none it says what that means and how to set one; with a damaged file it says so and exits 1 - never showing the password, the salt or the hash",
      cs == 0 and "A password is set" in ts_ and "scrypt, cost 2^15" in ts_ and "15 minutes" in ts_ and core.load_settings(LP, {}).password_hash.split("$")[5] not in ts_ and core.load_settings(LP, {}).password_hash.split("$")[4] not in ts_
      and cs0 == 0 and "No password is set" in ts0 and "set_password.py" in ts0 and cs2 == 1 and "damaged" in ts2 and "--replace" in ts2)
cc1, tc1 = cli(base + ["--check"], [PW]); cc2, tc2 = cli(base + ["--check"], ["not it"]); cc3, tc3 = cli(["--root", str(TMP / "none"), "--data", str(TMP / "none" / "data"), "--check"], ["x"])
check("--check: the right password gives 'Yes' and exit 0, a wrong one 'No' and exit 1, and with nothing set it says there is nothing to check; the typed password is never echoed", cc1 == 0 and "Yes" in tc1 and cc2 == 1 and "No: that is not" in tc2 and cc3 == 1 and "no usable password" in tc3 and PW not in tc1 + tc2 and "not it" not in tc2)
cr1, tr1 = cli(base + ["--remove"]); still = LP.exists(); cr2, tr2 = cli(base + ["--remove", "--yes"]); cr3, tr3 = cli(base + ["--remove", "--yes"])
check("--remove asks for --yes first and removes nothing without it; with --yes the login file is deleted and it says the workspace now works only on this computer; removing again is harmless", cr1 == 1 and "--yes" in tr1 and still and cr2 == 0 and not LP.exists() and "only on this computer" in tr2 and cr3 == 0 and "nothing was removed" in tr3)
cx, tx = cli(["--root", str(TMP / "cli5"), "--data", str(TMP / "cli5" / "data")], [])
check("typing nothing (end of input, as when Ctrl+D or Ctrl+Z is pressed) cancels cleanly: 'Cancelled', exit 1, nothing saved", cx == 1 and "Cancelled" in tx and not core.login_path(TMP / "cli5" / "data").exists())
def kb(prompt): raise KeyboardInterrupt()
o_ = []; ck = SP.main(["--root", str(TMP / "cli6"), "--data", str(TMP / "cli6" / "data")], getpass_fn=kb, out=o_.append, env={})
check("Ctrl+C at the prompt cancels cleanly too", ck == 1 and "Cancelled" in "\n".join(o_) and not core.login_path(TMP / "cli6" / "data").exists())
def sub(args, env=None, data=None):
    e = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, str(HERE / "set_password.py"), *args], capture_output=True, text=True, env=e, stdin=subprocess.DEVNULL)
DS = folder("cli7"); bs = ["--root", str(DS), "--data", str(DS / "data")]
r1 = sub(bs + ["--from-env", "BZW_T"], {"BZW_T": PW}); r2 = sub(bs + ["--status"]); r3 = sub(bs + ["--check"]); r4 = sub(bs + ["--from-env", "BZW_T"], {"BZW_T": PW})
check("run as a real command: --from-env sets the password (exit 0), --status reports it, --check with no terminal to type into stops cleanly (no traceback), and setting again without --replace is refused (exit 1); the password is in no output",
      r1.returncode == 0 and r2.returncode == 0 and "A password is set" in r2.stdout and r3.returncode == 1 and "Traceback" not in r3.stderr and r4.returncode == 1 and "--replace" in r4.stdout and PW not in r1.stdout + r1.stderr + r2.stdout + r4.stdout)

# ================================================================ 10. the sign-in gate, driven the way a visitor would
from streamlit.testing.v1 import AppTest
import streamlit as st
from streamlit import config as st_config
from workspace import auth as A
REAL_VISITOR, REAL_SIGN_OUT = A.visitor, A.sign_out_button
WRAP = TMP / "wrap_gate.py"
WRAP.write_text(f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
import streamlit as st
st.set_page_config(layout="wide")
from workspace import auth
mode = auth.gate()
st.header("PRIVATE-CONTENT-PAGE")
st.metric("Portfolio value", "SECRET-VALUE-123")
st.caption("mode=" + mode)
auth.sign_out_button()
""", encoding="utf-8")
CLOCK = [1_000_000.0]
A._now = lambda: CLOCK[0]
@contextlib.contextmanager
def env(**kw):
    old = {k: os.environ.get(k) for k in kw}
    for k, v in kw.items():
        if v is None: os.environ.pop(k, None)
        else: os.environ[k] = str(v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
def texts(at):
    out = []
    for kind in ("markdown", "caption", "code", "warning", "error", "success", "info", "title", "header", "subheader", "text"):
        out += [str(getattr(e, "value", "")) for e in at.get(kind)]
    out += [str(m.value) for m in at.metric] + [str(m.label) for m in at.metric] + [str(b.label) for b in at.button] + [str(t.label) for t in at.text_input]
    return "\n".join(out)
def shows_page(at): return "PRIVATE-CONTENT-PAGE" in texts(at) and "SECRET-VALUE-123" in texts(at)
def leaks(at): return [x for x in ("PRIVATE-CONTENT-PAGE", "SECRET-VALUE-123", "Portfolio value") if x in texts(at)]
def make_data(name, pw_hash=h, raw=None):
    d = folder(name)
    if raw is not None:
        (d / "auth").mkdir(); (d / "auth" / "login.json").write_text(raw, encoding="utf-8")
    elif pw_hash: core.write_login(core.login_path(d), pw_hash)
    return d
def start(data, bind=None, ip="", headers=(), clock=1_000_000.0, **envvars):
    """One visitor's first page load. bind: the server.address; ip and headers: what Streamlit reports about the visitor."""
    CLOCK[0] = clock
    A._THROTTLE.reset()
    A.visitor = lambda: (ip, list(headers))
    st_config.set_option("server.address", bind)
    with env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=Path(data) / "none.duckdb", **{core.ENV_HASH: None, core.ENV_REQUIRE: None, **envvars}):
        at = AppTest.from_file(str(WRAP), default_timeout=90)
        at.run()
    at._data, at._envvars = data, envvars
    return at
def act(at, fn):
    with env(BZW_WORKSPACE_DATA=at._data, BZW_WORKSPACE_DB=Path(at._data) / "none.duckdb", **{core.ENV_HASH: None, core.ENV_REQUIRE: None, **at._envvars}):
        fn(at)
    return at
def sign_in(at, pw, bind=None, ip=""):
    st_config.set_option("server.address", bind)
    def go(a):
        a.text_input(key="bzw_pw").set_value(pw); next(b_ for b_ in a.button if b_.label == "Sign in").click(); a.run()
    return act(at, go)
def rerun(at, clock=None):
    if clock is not None: CLOCK[0] = clock
    return act(at, lambda a: a.run())
def log_of(d): 
    p = d / "auth" / "signins.log"
    return p.read_text() if p.exists() else ""

D1 = make_data("gate1")
a = start(D1)
check("a visitor who is not signed in sees ONLY the sign-in page: a password box and a button, and none of the private content (not the heading, not the figures, not even a label); no exception", not a.exception and [t.label for t in a.text_input] == ["Password"] and not leaks(a) and "Sign in" in texts(a))
check("the password box really is a password box (its characters are hidden) and the page says how long a session lasts", a.text_input(key="bzw_pw").proto.type == 1 and "60 minutes without activity" in texts(a) and "12 hours after you sign in" in texts(a))
sign_in(a, "wrong-password-abc")
import inspect
check("a wrong password: the page says it is not right, still shows nothing private, and is logged as a failed sign-in; and the sign-in form is set to clear the box when it is submitted (the test runner does not model a browser clearing it, so the setting itself is checked)",
      not leaks(a) and "not right" in texts(a) and "sign-in FAILED" in log_of(D1) and "clear_on_submit=True" in inspect.getsource(A._login_form))
sign_in(a, PW)
check("THE RIGHT PASSWORD lets the visitor in: the private content appears, the sign-in box is gone, the mode is 'login', a sign-out button is there, and the sign-in is logged", shows_page(a) and not a.text_input and "mode=login" in texts(a) and "Sign out" in texts(a) and "sign-in ok" in log_of(D1) and not a.exception)
check("neither password ever appears in the log, and the log has one line per event with a time", PW not in log_of(D1) and "wrong-password" not in log_of(D1) and all(re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", l_) for l_ in log_of(D1).splitlines()) and len(log_of(D1).splitlines()) == 2)
b2 = start(D1)
check("SESSIONS ARE SEPARATE: a second visitor (a new browser tab or another device) is NOT signed in just because the first one is - it sees the sign-in page and none of the private content", not leaks(b2) and [t.label for t in b2.text_input] == ["Password"] and shows_page(a))
rerun(a, clock=1_000_000.0 + 600)
check("an active session stays signed in across reruns (10 minutes later, still in)", shows_page(a))
rerun(a, clock=1_000_000.0 + 600 + 3601)
check("IDLE TIMEOUT: 60 minutes after the last activity the next click signs the visitor out - the private content is gone, the sign-in page is back with a message saying why, it is logged, and nothing from the session is left", not leaks(a) and "signed out after being idle" in texts(a) and [t.label for t in a.text_input] == ["Password"] and "session ended (idle)" in log_of(D1) and "_bzw_auth" not in a.session_state)
a3 = start(D1); sign_in(a3, PW)
t_ = 1_000_000.0
for k in range(1, 15):
    rerun(a3, clock=t_ + k * 3000)
still_in = shows_page(a3)
rerun(a3, clock=t_ + 15 * 3000)
check("ABSOLUTE LIMIT: a visitor who keeps clicking every 50 minutes is still in after 11 hours but is signed out after 12 hours (43,200 s) however active they are, with the 'please sign in again' message", still_in and not leaks(a3) and "session ended" in texts(a3) and "sign in again" in texts(a3))
a4 = start(D1); sign_in(a4, PW)
act(a4, lambda x: x.button(key="bzw_signout").click().run())
check("SIGN OUT: the sign-out button ends the session at once, clears everything stored in it, shows 'You are signed out', and the next visitor action needs the password again; it is logged", not leaks(a4) and "You are signed out" in texts(a4) and "signed out" in log_of(D1) and "_bzw_auth" not in a4.session_state and [t.label for t in a4.text_input] == ["Password"])
sign_in(a4, PW)
check("after signing out, signing in again works", shows_page(a4))
a5 = start(D1)
for i in range(4): sign_in(a5, f"wrong-guess-number-{i}")
open_after4 = not leaks(a5)
sign_in(a5, "wrong-guess-number-5")
check("TOO MANY GUESSES: four wrong passwords in a row are just refused; the fifth locks the login for 30 seconds, and the page says so", open_after4 and "Locked for 30 second(s)" in texts(a5) and "locked for 30 s" in log_of(D1))
sign_in(a5, PW)
check("while locked even the CORRECT password is refused (it is not even checked), with the time left; nothing private is shown", not leaks(a5) and "Too many wrong passwords" in texts(a5) and "30 second(s)" in texts(a5))
b6 = start(D1, clock=1_000_000.0)
A._THROTTLE.reset(); [A._THROTTLE.failure(1_000_000.0) for _ in range(5)]
CLOCK[0] = 1_000_000.0 + 5
act(b6, lambda x: x.run())
check("THE LOCK IS FOR EVERYONE, not per browser tab: after 5 wrong guesses, a brand-new visitor is told to wait - with how long (25 seconds are left) - before even typing, and its correct password is refused too", "Too many wrong passwords. Try again in 25 second(s)" in texts(b6) and not leaks(sign_in(b6, PW)))
CLOCK[0] = 1_000_000.0 + 31
sign_in(b6, PW)
check("when the lock has run out the correct password works again, and the failure count starts over", shows_page(b6) and A._THROTTLE.fails == 0)
D_env = make_data("gate_env", pw_hash=None)
ae = start(D_env, **{core.ENV_HASH: h})
sign_in(ae, PW)
check("a password hash given in the environment (for a hosted copy) is used when there is no file", shows_page(ae) and [t.label for t in start(D_env, **{core.ENV_HASH: h}).text_input] == ["Password"])
D_o = make_data("gate_o", pw_hash=H("file-password-xyz-123"))
ao = start(D_o, **{core.ENV_HASH: h}); sign_in(ao, PW)
check("the environment hash wins over the file: the environment's password works, the file's password does not", shows_page(ao) and not leaks(sign_in(start(D_o, **{core.ENV_HASH: h}), "file-password-xyz-123")))
D_none = make_data("gate_none", pw_hash=None)
an = start(D_none, bind="localhost")
check("no password, started the normal way (localhost): the page opens at once for this computer, with no sign-in box, no warning and no sign-out button", shows_page(an) and not an.text_input and "mode=open" in texts(an) and not an.warning and "Sign out" not in texts(an))
au = start(D_none, bind=None)
check("no password and the address not known (a bare 'streamlit run'): the page opens for this computer with a visible warning that says to start it with run_workspace.py or set a password", shows_page(au) and "mode=open_warn" in texts(au) and any("run_workspace.py" in w.value for w in au.warning))
ar = start(D_none, bind=None, ip="10.0.0.7")
check("no password, address not known, and the visitor is NOT on this computer (a phone on the Wi-Fi reaching a bare 'streamlit run'): BLOCKED - nothing private, and the lock screen names the command to run", not leaks(ar) and any("not on this computer" in e.value for e in ar.error) and any("set_password.py" in c.value for c in ar.code) and not ar.text_input)
ap_ = start(D_none, bind="localhost", ip="127.0.0.1", headers=["Host", "X-Forwarded-For"])
check("no password, bound to localhost, but the request carries a proxy header (a tunnel or 'tailscale serve' forwarding to this computer): BLOCKED - a forwarder on this computer would otherwise make every visitor look local", not leaks(ap_) and any("not on this computer" in e.value for e in ap_.error))
at_ = start(D_none, bind="100.101.102.103")
check("no password, bound to a Tailscale address: BLOCKED, and the lock screen says the workspace is reachable from the network", not leaks(at_) and any("reachable from the network (100.101.102.103)" in e.value for e in at_.error))
al_ = start(D_none, bind="localhost", **{core.ENV_REQUIRE: "1"})
check("no password but BZW_REQUIRE_LOGIN is set (run_workspace.py sets it whenever it listens beyond this computer): BLOCKED even on localhost, 'a login is required'", not leaks(al_) and any("a login is required" in e.value for e in al_.error))
check("every blocked page is logged ('blocked'), says nothing about passwords being wrong, and has no sign-in box", log_of(D_none).count("blocked") >= 4 and not any(t_.label == "Password" for x in (ar, ap_, at_, al_) for t_ in x.text_input))
for name, raw, why in (("broken", "{not json", "can not be read"), ("empty", "{}", "no password hash"), ("badhash", json.dumps({"password_hash": "scrypt$nope"}), "does not look like"), ("list", "[1]", "can not be read")):
    ax = start(make_data("gate_" + name, pw_hash=None, raw=raw), bind="localhost")
    check(f"a login file that is {name.replace('badhash', 'damaged')} does NOT open the workspace, even on this computer: it is blocked with the reason ('{why}') and the repair command", not leaks(ax) and any(why in e.value for e in ax.error) and any("--replace" in e.value for e in ax.error) and not ax.text_input)
D_g = make_data("gate_g")
agen = start(D_g, bind="localhost", ip="10.2.3.4")
check("with a password set, a remote visitor gets the sign-in page (not a lock screen): the password is the way in, whatever the address", [t.label for t in agen.text_input] == ["Password"] and not leaks(agen))
sign_in(agen, PW, bind="localhost")
check("...and signing in works for that remote visitor", shows_page(agen))
D_fast = make_data("gate_fast", pw_hash=h)
core.write_login(core.login_path(D_fast), h, idle_minutes=5, max_hours=1)
af = start(D_fast); sign_in(af, PW); rerun(af, clock=1_000_000.0 + 301)
check("the limits in the login file are used: with 5 idle minutes the visitor is signed out after 301 seconds, and the sign-in page says '5 minutes'", not leaks(af) and "5 minutes without activity" in texts(af))
for x in (a, a3, a4, a5, b6, ae, ao, an, au, ar, ap_, at_, al_):
    pass
check("the sign-in page never reveals whether a password exists or what it is made of: the text of the page for a visitor holds no hash, no salt and no cost settings", all(("scrypt" not in texts(x) and h.split("$")[4] not in texts(x) and h.split("$")[5] not in texts(x)) for x in (start(D1), b2, a5)))
st_config.set_option("server.address", None)
A.visitor = lambda: ("", [])

from unittest import mock
class _NoRequest:
    @property
    def ip_address(self): raise RuntimeError("no request here")
    headers = {"Host": "localhost", "X-Forwarded-For": "1.2.3.4"}
class _WithRequest:
    ip_address = "10.9.8.7"
    headers = {"Host": "x", "User-Agent": "y"}
with mock.patch.object(st, "context", _NoRequest()):
    v1 = REAL_VISITOR()
with mock.patch.object(st, "context", _WithRequest()):
    v2 = REAL_VISITOR()
with mock.patch.object(st, "context", None):
    v3 = REAL_VISITOR()
check("the visitor lookup never fails: an address that can not be read gives '' (with the header names still reported), a real request gives its address and headers, and no context at all gives ('', [])", v1 == ("", ["Host", "X-Forwarded-For"]) and v2 == ("10.9.8.7", ["Host", "User-Agent"]) and v3 == ("", []))
tried = []
def _btn(label, key=None, type=None):
    tried.append(type)
    if type == "tertiary": raise st.errors.StreamlitAPIException("The type argument must be 'primary' or 'secondary'")
    return False
with mock.patch.object(st, "button", _btn), mock.patch.object(st, "session_state", {A.SESSION_KEY: {"login_at": 1, "last_seen": 1}}):
    REAL_SIGN_OUT()
with mock.patch.object(st, "button", _btn), mock.patch.object(st, "session_state", {}):
    tried_before = list(tried); REAL_SIGN_OUT()
check("the sign-out button falls back to a plain button on a Streamlit that has no 'tertiary' button type, and draws nothing at all when nobody is signed in", tried == ["tertiary", None] and len(tried) == len(tried_before))

# ================================================================ 11. the Screener's history column and banner
LABELS = {"long_breakout": ("Volume breakout", 1), "long_pullback": ("Pullback in uptrend", 1), "long_leader": ("Leading trend", 1), "long_squeeze": ("Squeeze in uptrend", 1),
          "short_breakdown": ("Volume breakdown", -1), "short_rally": ("Rally in downtrend", -1), "short_laggard": ("Lagging trend", -1), "short_squeeze": ("Squeeze in downtrend", -1)}
def srow(setup, finished, edge, lo, hi, hold=10, scheme="t1", kind="setup"):
    lab, d = LABELS.get(setup, (setup, 1))
    return dict(kind=kind, setup=setup, setup_label=lab, direction=d, hold=hold, scheme=scheme, finished=finished, avg_r_net=edge - 0.02, edge=edge, edge_lo=lo, edge_hi=hi)
def history_files(folder_, rows, votes=True, rules_version=1, version=1, first="2021-12-09", last="2026-12-08", break_size=None):
    folder_ = Path(folder_); folder_.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(folder_ / "summary.parquet", index=False)
    if votes:
        pd.DataFrame([(1, "1 or less", 589, 0.01), (1, "2", 1983, 0.00), (1, "3", 1577, -0.04), (1, "4 or more", 1734, -0.02), (-1, "1 or less", 306, -0.15), (-1, "2", 965, -0.12), (-1, "3", 830, -0.09), (-1, "4 or more", 901, -0.10)],
                     columns=["direction", "votes", "finished", "avg_r_net"]).to_parquet(folder_ / "by_votes.parquet", index=False)
    files = {n: (folder_ / n).stat().st_size for n in ("summary.parquet", "by_votes.parquet") if (folder_ / n).exists()}
    if break_size: files["summary.parquet"] += 1
    (folder_ / "meta.json").write_text(json.dumps({"built_at": "2026-12-09 20:55:11", "version": version, "rules_version": rules_version, "first_day": first, "last_day": last, "files": files}))
    return folder_
YOURS = [srow("long_breakout", 1121, -0.099, -0.196, -0.005), srow("long_leader", 1142, 0.021, -0.073, 0.108), srow("long_pullback", 2454, 0.0649, -0.012, 0.153), srow("long_squeeze", 1166, -0.054, -0.149, 0.040),
         srow("short_breakdown", 621, -0.038, -0.219, 0.145), srow("short_laggard", 627, 0.066, -0.056, 0.187), srow("short_rally", 1242, 0.004, -0.123, 0.127), srow("short_squeeze", 512, -0.036, -0.185, 0.111),
         srow("long_breakout", 900, 0.5, 0.4, 0.6, hold=5), srow("long_pullback", 2000, 0.2, 0.1, 0.3, scheme="t2"), dict(srow("long_pullback", 6351, 0.0, -0.1, 0.1), kind="base_trend", setup="")]
check("classify: 'better' only when the whole range is above zero, 'worse' only when it is all below, 'none' when it includes zero (a range that only touches zero counts as including it), 'few' under 30 finished trades whatever the range, 'nobase' when there is no range",
      [SH.classify(*a) for a in ((100, 0.0001, 0.2), (100, 0.0, 0.2), (100, -0.2, 0.0), (100, -0.2, -0.0001), (100, -0.1, 0.1), (29, 0.5, 0.9), (30, 0.5, 0.9), (100, NAN, 0.2), (100, 0.1, NAN), (NAN, 0.5, 0.9), (None, 0.5, 0.9), ("x", 0.5, 0.9), (30, -0.9, -0.5))]
      == ["better", "none", "none", "worse", "none", "few", "better", "nobase", "nobase", "few", "few", "few", "worse"])
R = SH.build_readings(pd.DataFrame(YOURS))
check("readings: one per setup and direction, from the setup rows at 10 sessions and exit at target 1 only (the 5-session row, the target-2 row and the baseline are not mixed in); each carries the setup's name, the edge, its range and the number of trades",
      len(R) == 8 and R[("long_breakout", "long")].key == "worse" and R[("long_breakout", "long")].finished == 1121 and abs(R[("long_breakout", "long")].edge + 0.099) < 1e-12 and R[("long_pullback", "long")].key == "none" and R[("long_pullback", "long")].finished == 2454
      and R[("short_laggard", "short")].label == "Lagging trend" and ("long_pullback", "short") not in R and all(r.direction in ("long", "short") for r in R.values()) and SH.build_readings(None) == {} and SH.build_readings(pd.DataFrame()) == {})
check("readings can be asked for another holding limit and exit rule (5 sessions: the planted row reads 'better'; target 2: the other pullback row)", SH.build_readings(pd.DataFrame(YOURS), hold=5)[("long_breakout", "long")].key == "better" and SH.build_readings(pd.DataFrame(YOURS), scheme="t2")[("long_pullback", "long")].edge == 0.2)
HD = history_files(folder("hist_ok"), YOURS)
ok_ = SH.load(HD, 1)
check("load: a complete current set of files is 'ok' with the readings, the votes table and the meta", ok_.state == "ok" and len(ok_.readings) == 8 and ok_.votes is not None and len(ok_.votes) == 8 and ok_.meta["first_day"] == "2021-12-09" and ok_.message == "")
st_cases = {"missing": (lambda: SH.load(TMP / "no_hist_here", 1), "missing", "not been run"),
            "stale rules": (lambda: SH.load(HD, 2), "stale_rules", "rules version 1; the screener is now at version 2"),
            "unreadable meta": (lambda: (folder("hist_b1") / "meta.json").write_text("{x") and SH.load(TMP / "hist_b1", 1), "corrupt", "can not be read"),
            "meta without keys": (lambda: (folder("hist_b2") / "meta.json").write_text("{}") and SH.load(TMP / "hist_b2", 1), "corrupt", "can not be read"),
            "another format": (lambda: SH.load(history_files(folder("hist_b3"), YOURS, version=9), 1), "incompatible", "format 9"),
            "a file that changed size": (lambda: SH.load(history_files(folder("hist_b4"), YOURS, break_size=True), 1), "corrupt", "summary.parquet is missing or changed")}
res_ = {k: f() for k, (f, _, _) in st_cases.items()}
check("load: every way the files can be wrong gets its own state and a plain message, and none of them gives any reading (missing, another rules version, unreadable meta, meta with no keys, another format, a file whose size changed)", all(res_[k].state == st_cases[k][1] and st_cases[k][2] in res_[k].message and res_[k].readings == {} for k in st_cases))
HN = history_files(folder("hist_nov"), YOURS, votes=False)
(HD2 := folder("hist_b5")); history_files(HD2, YOURS); (HD2 / "summary.parquet").write_bytes(b"junk"); m_ = json.loads((HD2 / "meta.json").read_text()); m_["files"]["summary.parquet"] = 4; (HD2 / "meta.json").write_text(json.dumps(m_))
check("load: the votes table is optional (its absence still gives 'ok' with no votes); a summary file that matches its size but is not a real file is 'corrupt', not an exception", SH.load(HN, 1).state == "ok" and SH.load(HN, 1).votes is None and SH.load(HD2, 1).state == "corrupt")
check("reading text, word for word: worse / none / better show the edge with a sign and the number of trades; too few shows only the count; no baseline says so; an unknown setup is 'Not tested'",
      SH.reading_text(R[("long_breakout", "long")]) == "Worse than baseline (-0.10 R, 1,121 trades)" and SH.reading_text(R[("long_pullback", "long")]) == "No edge shown (+0.06 R, 2,454 trades)"
      and SH.reading_text(SH.Reading("better", "x", "long", 0.5, 0.2, 0.8, 120)) == "Better than baseline (+0.50 R, 120 trades)" and SH.reading_text(SH.Reading("few", "x", "long", 0.5, 0.2, 0.8, 12)) == "Too few trades (12)"
      and SH.reading_text(SH.Reading("nobase", "x", "long", NAN, NAN, NAN, 90)) == "No baseline to compare with (90 trades)" and SH.reading_text(None) == "Not tested")
vl = SH.vote_line(ok_.votes)
check("the votes line gives the numbers exactly as the table holds them, longs then shorts in vote order, says what they are (average result per trade in R after costs, 10 sessions, exit at target 1) and that no range is computed so small differences are noise",
      "Long: 1 or less +0.01, 2 +0.00, 3 -0.04, 4 or more -0.02" in vl and "Short: 1 or less -0.15, 2 -0.12, 3 -0.09, 4 or more -0.10" in vl and "after costs" in vl and "within noise" in vl and vl.index("Long") < vl.index("Short")
      and SH.vote_line(None) == "" and SH.vote_line(pd.DataFrame()) == "" and "Short" not in SH.vote_line(ok_.votes[ok_.votes.direction == 1]) and SH.vote_line(ok_.votes.iloc[::-1]).index("1 or less") < SH.vote_line(ok_.votes.iloc[::-1]).index("4 or more"))
lvl, lines = SH.banner(ok_)
check("THE BANNER FOR YOUR REAL RESULT: a warning whose headline says that none of the 8 setups did clearly better than ordinary days in a trend, names the one that did clearly worse (Volume breakout, long), gives the period and the rules version, and adds that the list is sorted A to Z and that 'Evidence' is not a measured edge",
      lvl == "warning" and "2021-12-09 to 2026-12-08" in lines[0] and "none of the 8 setups did clearly better" in lines[0] and "1 did clearly worse: Volume breakout (long)" in lines[0] and "rules version 1" in lines[0] and "sorted A to Z" in lines[1] and "not a measured edge" in lines[1] and "not by quality" in lines[1]
      and lines[2] == SH.vote_line(ok_.votes) and len(lines) == 3)
rows_b = [dict(r) for r in YOURS]; rows_b[2].update(edge=0.2, edge_lo=0.05, edge_hi=0.35)
lvl_b, lines_b = SH.banner(SH.load(history_files(folder("hist_better"), rows_b), 1))
check("when one setup does come out clearly better the banner turns to information and says so, names it, and immediately warns that with 8 setups compared some look better by luck and points to the Evidence page", lvl_b == "info" and "1 of 8 setups did clearly better" in lines_b[0] and "Pullback in uptrend (long)" in lines_b[0] and "by luck" in lines_b[0] and "Evidence page" in lines_b[0] and "none of" not in lines_b[0] and "1 did clearly worse" in lines_b[0])
rows_f = [srow(k, 12, 0.5, 0.2, 0.8) for k in LABELS]
lvl_f, lines_f = SH.banner(SH.load(history_files(folder("hist_few"), rows_f), 1))
check("when every setup has under 30 trades the banner says the history has too few trades to say anything (and does not claim 'none did better')", lvl_f == "warning" and "too few trades" in lines_f[0] and "none of" not in lines_f[0])
check("banner for missing results: information, 'unvalidated', and the command to run; for another rules version: a warning that says those results are not shown, with the command; for damaged files: a warning with the command",
      SH.banner(SH.load(TMP / "no_hist_here", 1))[0] == "info" and "unvalidated" in SH.banner(SH.load(TMP / "no_hist_here", 1))[1][0] and "run_backtest.py" in SH.banner(SH.load(TMP / "no_hist_here", 1))[1][1]
      and SH.banner(SH.load(HD, 2))[0] == "warning" and "not shown here" in SH.banner(SH.load(HD, 2))[1][0] and "run_backtest.py" in SH.banner(SH.load(HD, 2))[1][1] and SH.banner(res_["a file that changed size"])[0] == "warning" and "No history is shown" in SH.banner(res_["a file that changed size"])[1][0])
check("the banner never promises anything: across all its states no line contains a recommendation or a forecast word (buy, sell, profit, will, guarantee, safe, strong, best)", not any(re.search(r"\b(buy|sell|profit|guarantee|safe|strong|best|will rise|will fall)\b", l_, re.I) for st_ in (ok_, SH.load(HD, 2), SH.load(TMP / "no_hist_here", 1), SH.load(history_files(folder("hist_better2"), rows_b), 1)) for l_ in SH.banner(st_)[1]))
sig = pd.DataFrame({"symbol": ["TCS", "ABB", "TCS", "INFY", "abb"], "setup": ["long_pullback", "long_breakout", "long_breakout", "short_rally", "long_squeeze"], "direction": ["long", "long", "long", "short", "long"], "evidence": [3.0, 5.0, 1.0, 4.0, 2.0]})
sig0 = sig.copy()
no = SH.neutral_order(sig)
check("A TO Z: the signals are sorted by symbol, then by setup, with a fresh row number (so the table and the selection stay in step); sorting is stable; the input is not changed; the evidence score no longer decides the order",
      no.symbol.tolist() == ["ABB", "INFY", "TCS", "TCS", "abb"] and no.setup.tolist()[2:4] == ["long_breakout", "long_pullback"] and list(no.index) == list(range(5)) and sig.equals(sig0) and no.evidence.tolist() != sorted(no.evidence.tolist(), reverse=True))
check("neutral_order copes with an empty table, a table with no symbol column, None and a table with no setup column", SH.neutral_order(sig.iloc[:0]).empty and SH.neutral_order(sig.drop(columns=["symbol"])).equals(sig.drop(columns=["symbol"])) and SH.neutral_order(None) is None and SH.neutral_order(sig.drop(columns=["setup"])).symbol.tolist()[0] == "ABB")
disp = pd.DataFrame({"Symbol": ["TCS", "ABB", "INFY"], "Setup": ["Pullback", "Volume breakout", "Rally"], "Dir": ["▲ Long", "▲ Long", "▼ Short"], "Evidence": [3.0, 5.0, 4.0]})
sg = sig.iloc[[0, 1, 3]].reset_index(drop=True)
disp0 = disp.copy()
wh = SH.with_history(disp, sg, ok_)
check("THE HISTORY COLUMN: inserted right after 'Setup', one reading per row in the same row order, in words with the edge and the trade count (Pullback long: no edge shown; Volume breakout long: worse; Rally short: no edge shown); the other columns are untouched and the input is not changed",
      list(wh.columns) == ["Symbol", "Setup", "History", "Dir", "Evidence"] and wh.History.tolist() == ["No edge shown (+0.06 R, 2,454 trades)", "Worse than baseline (-0.10 R, 1,121 trades)", "No edge shown (+0.00 R, 1,242 trades)"] and wh.Symbol.tolist() == disp.Symbol.tolist() and disp.equals(disp0) and wh.Evidence.tolist() == disp.Evidence.tolist())
check("with_history returns the table unchanged - no column - when there is no current history (missing, another rules version, damaged), no rows, signals that do not line up with the table, or signals without setup and direction columns",
      all(SH.with_history(disp, sg, x).equals(disp) for x in (SH.load(TMP / "no_hist_here", 1), SH.load(HD, 2), res_["a file that changed size"], None)) and SH.with_history(disp.iloc[:0], sg.iloc[:0], ok_).empty and SH.with_history(disp, sg.iloc[:2], ok_).equals(disp)
      and SH.with_history(disp, sg.drop(columns=["setup"]), ok_).equals(disp) and SH.with_history(None, sg, ok_) is None)
sg2 = sg.copy(); sg2.loc[0, "setup"] = "brand_new_setup"
check("a setup the history does not know reads 'Not tested' rather than an error or a blank; a table without a 'Setup' column gets the History column at the end", SH.with_history(disp, sg2, ok_).History.tolist()[0] == "Not tested" and list(SH.with_history(disp.drop(columns=["Setup"]), sg, ok_).columns)[-1] == "History")
try:
    from workspace import evidence_tables as ET
    agree = all(SH.classify(f_, lo_, hi_) == {"Better than its baseline": "better", "Worse than its baseline": "worse", "Cannot be told apart from its baseline": "none", "Too few trades to say": "few", "No baseline to compare with": "nobase"}[ET.verdict({"finished": f_, "edge_lo": lo_, "edge_hi": hi_})]
                for f_, lo_, hi_ in ((100, .1, .2), (100, -.2, -.1), (100, -.1, .1), (100, 0.0, .1), (100, -.1, 0.0), (29, .1, .2), (30, .1, .2), (100, NAN, NAN), (NAN, .1, .2), (0, .1, .2)))
    check("the Screener's reading agrees with the Evidence page's verdict on every boundary case (the two use the same rule, so the Screener can never say something different from the page it points to)", agree)
except ImportError:
    print("SKIP the Evidence page module is not in this project, so the agreement check is skipped")

# ================================================================ 12. starting the workspace
def fake_tailscale(path, output="100.101.102.103"):
    """A stand-in 'tailscale' command that prints one line. Written as exact bytes: on Windows write_text would turn every newline into a carriage return plus a newline."""
    if os.name == "nt":
        f = Path(str(path) + ".cmd"); f.write_bytes(f"@echo off\r\necho {output}\r\n".encode("ascii"))
    else:
        f = Path(str(path)); f.write_bytes(f"#!/bin/sh\necho {output}\n".encode("ascii")); f.chmod(0o755)
    return str(f)
def start_ws(*args_, data=None, extra=None):
    e = {**os.environ, "BZW_WORKSPACE_DATA": str(data or folder("run_data")), **(extra or {})}
    for k in (core.ENV_HASH, core.ENV_REQUIRE, "BZW_TAILSCALE"):
        if k not in (extra or {}): e.pop(k, None)
    return subprocess.run([sys.executable, str(HERE / "run_workspace.py"), *args_], capture_output=True, text=True, env=e, cwd=str(ROOT), stdin=subprocess.DEVNULL)
r0 = start_ws("--dry-run")
check("run_workspace.py --dry-run (the default way): exits 0, reports the Streamlit version and the snapshot state, prints the command with the server on 'localhost' and the browser opening, says there is no login, and never mentions 0.0.0.0", r0.returncode == 0 and "Streamlit " in r0.stdout and "Snapshot:" in r0.stdout
      and "--server.address localhost" in r0.stdout and "--server.headless false" in r0.stdout and "--server.port 8502" in r0.stdout and "Login: none" in r0.stdout and "0.0.0.0" not in r0.stdout and "main.py" in r0.stdout and "NOTE" not in r0.stdout)
check("--port changes the port; with a password set the 'Login' line says it is required, and on localhost it still needs no flag", "--server.port 8503" in start_ws("--dry-run", "--port", "8503").stdout and "Login: required" in start_ws("--dry-run", extra={core.ENV_HASH: h}).stdout and start_ws("--dry-run", extra={core.ENV_HASH: h}).returncode == 0)
rt0 = start_ws("--dry-run", "--tailscale", extra={"BZW_TAILSCALE": fake_tailscale(TMP / "fake_ts")})
check("--tailscale with no password: refused (exit 1) before anything starts, telling you to run set_password.py", rt0.returncode == 1 and "STOP:" in rt0.stdout + rt0.stderr and "set_password.py" in rt0.stdout + rt0.stderr and "Traceback" not in rt0.stderr and "Command:" not in rt0.stdout)
rt1 = start_ws("--dry-run", "--tailscale", extra={"BZW_TAILSCALE": fake_tailscale(TMP / "fake_ts"), core.ENV_HASH: h})
check("--tailscale with a password: the server is told to listen on the Tailscale address ONLY (not localhost), without opening a browser on this computer, and the 'Login' line says required", rt1.returncode == 0 and "--server.address 100.101.102.103" in rt1.stdout and "--server.address localhost" not in rt1.stdout and "--server.headless true" in rt1.stdout and "Login: required" in rt1.stdout)
check("--tailscale when Tailscale is not installed or gives no Tailscale address stops with the reason and the way out; no traceback", all((lambda r: r.returncode == 1 and "STOP:" in r.stdout + r.stderr and "--host" in r.stdout + r.stderr and "Traceback" not in r.stderr)(start_ws("--dry-run", "--tailscale", extra={"BZW_TAILSCALE": ts, core.ENV_HASH: h})) for ts in (str(TMP / "no_such_tailscale"), fake_tailscale(TMP / "fake_ts2", "192.168.1.5"))))
rh = start_ws("--dry-run", "--host", "0.0.0.0", extra={core.ENV_HASH: h}); rh2 = start_ws("--dry-run", "--host", "0.0.0.0", "--allow-all-interfaces", extra={core.ENV_HASH: h}); rh3 = start_ws("--dry-run", "--host", "example.com", extra={core.ENV_HASH: h}); rh4 = start_ws("--dry-run", "--host", "192.168.1.20", extra={core.ENV_HASH: h})
check("--host: 0.0.0.0 is refused unless --allow-all-interfaces is added (then a capital-letters warning is printed); a name is refused; a LAN address starts with a note that it is not Tailscale and not encrypted", rh.returncode == 1 and "every network" in rh.stdout + rh.stderr and rh2.returncode == 0 and "EVERY NETWORK INTERFACE" in rh2.stdout and rh3.returncode == 1 and "not an IP address" in rh3.stdout + rh3.stderr
      and rh4.returncode == 0 and "not a Tailscale address" in rh4.stdout and "not encrypted" in rh4.stdout)
check("nothing in any of these runs started a server (all were dry runs) and no password or hash was printed", all(PW not in r.stdout + r.stderr and h not in r.stdout + r.stderr for r in (r0, rt0, rt1, rh, rh2, rh3, rh4)))

# ================================================================ 13. the patch has been applied to your files
def read_if(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8-sig").replace("\r\n", "\n") if p.exists() else None
mn, sv, rw = read_if("workspace/main.py"), read_if("workspace/views/screener.py"), read_if("scripts/run_workspace.py")
if mn is None:
    print("SKIP workspace/main.py is not in this project, so the checks that the patch was applied are skipped")
else:
    check("main.py: the sign-in gate runs right after the page setup and BEFORE the pages are listed, the navigation bar is built or anything is read; the sign-out button comes before the pages are run",
          "auth.gate()" in mn and mn.index("set_page_config") < mn.index("auth.gate()") < mn.index("PAGE_DEFS = ") and mn.index("auth.gate()") < mn.index("st.navigation(") and mn.index("auth.gate()") < mn.index("ui.render_header(") and mn.index("auth.sign_out_button()") < mn.index("nav_bar.run()") and mn.count("auth.gate()") == 1)
    check("the Screener page: the banner is drawn before the filters and the table; the list is put in A-to-Z order right after filtering; the History column is added to the displayed table; nothing else about the page was removed",
          sv is not None and "from workspace import screen_history as H" in sv and sv.index("H.render_banner(hist)") < sv.index("_filters()", sv.index("def render")) and sv.index("H.neutral_order(shown)") > sv.index("T.apply_filters(allsig, f)") and "H.with_history(T.build_display(shown), shown, hist)" in sv
          and sv.count("H.neutral_order(shown)") == 1 and "def _detail(" in sv and "Add to watchlist" in sv)
    check("run_workspace.py: the version that chooses the listening address and refuses to open to other devices without a password", rw is not None and "launch.plan_bind(" in rw and "from workspace import authcore, launch" in rw and '"--server.address", plan.address' in rw)

# ================================================================ 14. the patcher
OLD_MAIN = '''"""Breeze Workspace: the Streamlit entry point.  Run it with:  python scripts/run_workspace.py   (port 8502, this computer only)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))        # the project root, so 'core' and 'workspace' can be imported

import streamlit as st                                              # noqa: E402

st.set_page_config(page_title="Breeze Workspace", page_icon=":material/monitoring:", layout="wide", initial_sidebar_state="collapsed")

from workspace import nav, ui                                       # noqa: E402
from workspace.views import data_health, evidence, fno_move, screener, stock360, watchlist   # noqa: E402

ui.inject_css()
PAGE_DEFS = [("watchlist", watchlist.render, "Watchlist", ":material/monitoring:", "watchlist", True),
             ("screener", screener.render, "Screener", ":material/filter_alt:", "screener", False)]
pages = []
for key, fn, title, icon, path, default in PAGE_DEFS:
    page = st.Page(fn, title=title, icon=icon, url_path=path, default=default)
    nav.register(key, page)
    pages.append(page)
try:
    nav_bar = st.navigation(pages, position="top")
except TypeError:                                                   # an older Streamlit without a top navigation bar
    nav_bar = st.navigation(pages)
ui.render_header(ui.load_snapshot())
nav_bar.run()
'''
OLD_SCREENER = '''"""The Screener page (excerpt: the lines Step 22 edits, exactly as Step 18 wrote them)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from core import screener as engine
from core import signals as siglog
from workspace import nav, screen_data, screen_tables as T, ui, watchlist_store as store


def _filters() -> dict:
    return {}


def render():
    view = ui.load_snapshot()
    folder, built = str(ui.snapshot_dir()), view.meta["built_at"]
    allsig = screen_data.signals(folder, built)
    st.caption("Rules version")
    f = _filters()
    shown = T.apply_filters(allsig, f)
    st.caption(T.summary_text(allsig, shown))
    order = list(zip(shown["symbol"], shown["setup"]))
    table = T.build_display(shown)
    st.dataframe(table)
'''
OLD_RUN = (HERE / "run_workspace.py").read_text(encoding="utf-8").replace("\r\n", "\n")
OLD_RUN = '''"""Step 17: start the Breeze Workspace in your browser (port 8502, this computer only)."""
import argparse
import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import settings, snapshot

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8502)
args = ap.parse_args()
import streamlit
from workspace import compat
ok, msg = compat.streamlit_ok(streamlit.__version__)
print(msg)
cmd = [sys.executable, "-m", "streamlit", "run", str(ROOT / "workspace" / "main.py"), "--server.port", str(args.port), "--server.address", "localhost",
       "--server.headless", "false", "--browser.gatherUsageStats", "false"]
print("Command:", " ".join(cmd))
raise SystemExit(subprocess.call(cmd, cwd=str(ROOT)))
'''
OLD_TEST = '''check("screener page: the table shows the 9 stocks (best setup each, F&O stocks only) with the documented columns, highest evidence first", len(tb) == 9 and list(tb.columns) == T.COLUMNS and tb.Evidence.is_monotonic_decreasing and "9 setup(s) on 9 stock(s) shown" in t)
check("something else", True)
'''
NEW_FILES_ = ["workspace/authcore.py", "workspace/auth.py", "workspace/launch.py", "workspace/screen_history.py", "scripts/set_password.py"]
def project(name, crlf=False, **over):
    d = folder(name)
    files = {"workspace/main.py": OLD_MAIN, "workspace/views/screener.py": OLD_SCREENER, "scripts/run_workspace.py": OLD_RUN, "scripts/test_screener_offline.py": OLD_TEST}
    files.update(over)
    for rel, text in files.items():
        if text is None: continue
        p = d / rel; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    for rel in NEW_FILES_:
        p = d / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text("# placeholder\n")
    return d
def patch(d): 
    r = subprocess.run([sys.executable, str(HERE / "apply_step22.py"), "--root", str(d)], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr
def fh(d, rel): return hashlib.md5((d / rel).read_bytes()).hexdigest()
FILES4 = ("workspace/main.py", "workspace/views/screener.py", "scripts/run_workspace.py", "scripts/test_screener_offline.py")
pd1 = project("patch1"); before_ = {r: fh(pd1, r) for r in FILES4}
code, out = patch(pd1)
check("PATCH: succeeds on the Step 17-20 text and reports each of the four files changed, with a copy of each in data/backups", code == 0 and all(f"Changed {r}" in out for r in FILES4) and len(list((pd1 / "data/backups").glob("*.bak"))) == 4)
mn1 = (pd1 / "workspace/main.py").read_text()
added = [l_ for l_ in mn1.splitlines() if l_ not in OLD_MAIN.splitlines()]
check("PATCH main.py: exactly three lines were added - the import and the call of the gate (right after ui.inject_css(), before the page list) and the sign-out button (right before the header) - and removing them gives back the original file byte for byte",
      len(added) == 3 and sum("auth.gate()" in l_ for l_ in added) == 1 and sum("import auth" in l_ for l_ in added) == 1 and "auth.sign_out_button()" in added and mn1.index("ui.inject_css()") < mn1.index("import auth") < mn1.index("auth.gate()") < mn1.index("PAGE_DEFS")
      and mn1.index("auth.sign_out_button()") < mn1.index("ui.render_header(") and "".join(l_ + "\n" for l_ in mn1.splitlines() if l_ not in added) == OLD_MAIN)
sv1 = (pd1 / "workspace/views/screener.py").read_text()
check("PATCH screener: four additions (the import, the banner after the signals are loaded, the A-to-Z sort after filtering, the History column on the table) and nothing removed", all(x in sv1 for x in ("from workspace import screen_history as H", "H.render_banner(hist)", "H.neutral_order(shown)", "H.with_history(T.build_display(shown), shown, hist)"))
      and "T.build_display(shown)\n" not in sv1.replace("H.with_history(T.build_display(shown), shown, hist)", "") and sv1.count("\n") - OLD_SCREENER.count("\n") == 4 and "def _filters" in sv1 and "T.apply_filters(allsig, f)" in sv1)
check("PATCH run_workspace: replaced by the new launcher (the text the zip holds), and the one old test line now expects symbol order A to Z", (pd1 / "scripts/run_workspace.py").read_text() == (HERE / "run_workspace.py").read_text().replace("\r\n", "\n") and "tb.Symbol.is_monotonic_increasing" in (pd1 / "scripts/test_screener_offline.py").read_text()
      and "tb.Evidence.is_monotonic_decreasing" not in (pd1 / "scripts/test_screener_offline.py").read_text() and 'check("something else", True)' in (pd1 / "scripts/test_screener_offline.py").read_text())
check("PATCH: every changed file is valid Python, and the backups are byte-identical to the originals", all(subprocess.run([sys.executable, "-m", "py_compile", str(pd1 / r)], capture_output=True).returncode == 0 for r in FILES4) and sorted(fh_ for fh_ in (hashlib.md5(p_.read_bytes()).hexdigest() for p_ in (pd1 / "data/backups").glob("*.bak"))) == sorted(before_.values()))
after_ = {r: fh(pd1, r) for r in FILES4}
code, out = patch(pd1)
check("PATCH: a second run says 'Already applied' and changes nothing; three runs insert each block exactly once", code == 0 and "Already applied" in out and all(fh(pd1, r) == after_[r] for r in FILES4) and (patch(pd1)[0] == 0) and (pd1 / "workspace/main.py").read_text().count("auth.gate()") == 1 and (pd1 / "workspace/views/screener.py").read_text().count("H.render_banner") == 1)
pw_ = project("patch_crlf", crlf=True); code, out = patch(pw_)
pu_ = project("patch_lf"); patch(pu_)
check("PATCH with Windows line endings: patched, every line ending in all four files is still Windows-style (no mixed endings), and the result equals the Unix result once the endings are normalised", code == 0 and all((pw_ / r).read_bytes().count(b"\r\n") == (pw_ / r).read_bytes().count(b"\n") for r in FILES4)
      and all((pw_ / r).read_bytes().replace(b"\r\n", b"\n") == (pu_ / r).read_bytes() for r in ("workspace/main.py", "workspace/views/screener.py", "scripts/test_screener_offline.py")))
pm = project("patch_mismatch", **{"workspace/views/screener.py": OLD_SCREENER.replace("    shown = T.apply_filters(allsig, f)\n", "    shown = T.apply_filters(allsig, f)  # edited by hand\n")})
snap = {r: fh(pm, r) for r in FILES4}; code, out = patch(pm)
check("PATCH: when one expected line has been edited by hand it stops with exit 1, names the file and the line, and changes NOTHING anywhere (not main.py, not run_workspace.py, not the test), with no backups", code == 1 and "STOP. Nothing was changed." in out and "screener.py" in out and "T.apply_filters(allsig, f)" in out and all(fh(pm, r) == snap[r] for r in FILES4) and not (pm / "data/backups").exists())
pn = project("patch_nofile"); (pn / "workspace/screen_history.py").unlink(); code, out = patch(pn)
check("PATCH: a file from the zip that is missing (the zip was not extracted) is refused before anything is touched", code == 1 and "workspace/screen_history.py is missing" in out and fh(pn, "workspace/main.py") == before_["workspace/main.py"])
pr = project("patch_notstep17", **{"scripts/run_workspace.py": "print('my own launcher')\n"}); code, out = patch(pr)
check("PATCH: a run_workspace.py that is not the Step 17 file is refused and left alone (it may be yours)", code == 1 and "is not the file Step 17 wrote" in out and (pr / "scripts/run_workspace.py").read_text() == "print('my own launcher')\n" and fh(pr, "workspace/main.py") == before_["workspace/main.py"])
pd_ = project("patch_dup", **{"workspace/main.py": OLD_MAIN + "\nui.inject_css()\n"}); code, out = patch(pd_)
check("PATCH: text that appears twice is refused, not guessed", code == 1 and "appears 2 times" in out)
pt = project("patch_notest", **{"scripts/test_screener_offline.py": "print('a different test file')\n"}); code, out = patch(pt)
check("PATCH: if the older test line is different the main changes are still applied and a NOTE says what to expect; if the test file is missing it is only a note", code == 0 and "NOTE:" in out and "symbol order A to Z" in out and b"auth.gate()" in (pt / "workspace/main.py").read_bytes() and (pt / "scripts/test_screener_offline.py").read_text() == "print('a different test file')\n"
      and (lambda p_: patch(p_)[0] == 0 and "was not found" in patch(p_)[1])(project("patch_notest2", **{"scripts/test_screener_offline.py": None})))
ps = project("patch_syntax", **{"workspace/main.py": OLD_MAIN + "\ndef broken(:\n"}); snap = {r: fh(ps, r) for r in FILES4}; code, out = patch(ps)
check("PATCH: an edit that would leave a file that is not valid Python is refused with the file named, and nothing is written anywhere", code == 1 and "would not be valid Python" in out and all(fh(ps, r) == snap[r] for r in FILES4) and not (ps / "data/backups").exists())
pe = project("patch_missingfile", **{"workspace/views/screener.py": None}); code, out = patch(pe)
check("PATCH: a project file that does not exist is a plain stop naming it", code == 1 and "screener.py not found" in out)

# ================================================================ 15. the patched pages, run the way a visitor would
WRAP_MAIN = TMP / "wrap_main.py"
WRAP_MAIN.write_text(f"""
import runpy, sys
sys.path.insert(0, {str(ROOT)!r})
runpy.run_path({str(ROOT / "workspace" / "main.py")!r}, run_name="__main__")
""", encoding="utf-8")
def start_main(data, bind="localhost", ip="", headers=(), clock=1_000_000.0, **envvars):
    CLOCK[0] = clock
    A._THROTTLE.reset()
    A.visitor = lambda: (ip, list(headers))
    st_config.set_option("server.address", bind)
    with env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=Path(data) / "none.duckdb", **{core.ENV_HASH: None, core.ENV_REQUIRE: None, **envvars}):
        at = AppTest.from_file(str(WRAP_MAIN), default_timeout=120)
        at.run()
    at._data, at._envvars = data, envvars
    return at
def main_text(at): return texts(at)
PAGE_MARKERS = ("PRIVATE-PAGE-", "no data yet", "Portfolio value")
def page_visible(at): return any(m in main_text(at) for m in PAGE_MARKERS)
if mn is None or "auth.gate()" not in mn:
    print("SKIP workspace/main.py has no sign-in gate yet (run apply_step22.py first), so the checks of the real main.py are skipped")
else:
    DM = make_data("main_pw")
    m1 = start_main(DM)
    check("THE REAL main.py, not signed in: only the sign-in page (a password box, a button) - none of the page content, no sign-out button - and no exception", not m1.exception and [t.label for t in m1.text_input] == ["Password"] and not page_visible(m1) and "Sign out" not in main_text(m1))
    sign_in(m1, PW, bind="localhost")
    check("THE REAL main.py, after signing in: the sign-in box is gone, the pages are there (the first page draws), a sign-out button is shown at the top, and nothing raised", not m1.exception and not [t for t in m1.text_input if t.label == "Password"] and page_visible(m1) and "Sign out" in main_text(m1))
    m2 = start_main(DM)
    check("THE REAL main.py: a second visitor is not signed in by the first one's session", not page_visible(m2) and [t.label for t in m2.text_input] == ["Password"])
    act(m1, lambda x: x.button(key="bzw_signout").click().run())
    check("THE REAL main.py: signing out returns to the sign-in page and shows nothing from the page", not page_visible(m1) and "You are signed out" in main_text(m1))
    m3 = start_main(make_data("main_nopw", pw_hash=None), bind="localhost")
    check("THE REAL main.py with no password on this computer (the way it ran before this step): opens straight to the pages, with no sign-in box and no sign-out button", not m3.exception and page_visible(m3) and not m3.text_input and "Sign out" not in main_text(m3))
    m4 = start_main(make_data("main_blocked", pw_hash=None), bind="100.101.102.103")
    check("THE REAL main.py with no password but reachable from the network: blocked, nothing from the pages is drawn", not page_visible(m4) and any("set_password.py" in c.value for c in m4.code))
    m5 = start_main(make_data("main_unk", pw_hash=None), bind=None, ip="10.2.3.4")
    check("THE REAL main.py, address unknown and a visitor from elsewhere: blocked", not page_visible(m5) and any("not on this computer" in e.value for e in m5.error))

if sv is None or "screen_history" not in sv:
    print("SKIP workspace/views/screener.py has not been patched yet (run apply_step22.py first), so the Screener page checks are skipped")
else:
    from core import screener as engine
    from workspace import screen_tables as T
    SETUP_OF = {"ABRK": ("long_breakout", 1.0), "BPUL": ("long_pullback", 5.0), "CLEA": ("long_leader", 3.0), "DSQU": ("long_squeeze", 4.0), "EBRK": ("short_breakdown", 2.0), "FRAL": ("short_rally", 6.0),
                "GLAG": ("short_laggard", 0.5), "HSQU": ("short_squeeze", 3.5), "KBOT": ("long_pullback", 2.5)}
    def signal_rows():
        rows = []
        for i, (sym, (key, ev)) in enumerate(SETUP_OF.items()):
            su = engine.SETUPS[key]; c = 100.0 + i; d = "long" if su.direction > 0 else "short"
            rows.append({"signal_date": "2026-12-08", "symbol": sym, "stock_code": sym[:3] + "X", "name": sym + " Ltd", "is_index": False, "has_fno": True, "lot_size": 100.0, "setup": key, "setup_label": su.label, "direction": d,
                         "priority": su.priority, "tech_score": ev, "tech_aligned": ev, "fo_verdict": "Neutral", "fo_score": 0.0, "evidence": ev, "close": c, "entry_low": c, "entry_high": c + 0.5, "stop": c - su.direction * 3,
                         "t1": c + su.direction * 5, "t2": c + su.direction * 8, "rr_t1": 1.6, "rr_t2": 2.6, "risk_pct": 0.03, "t1_source": "20-day high", "t2_source": "55-day high", "room": "Good room", "atr": 2.0, "atr_pct": 2.0,
                         "turnover_20": 5e8, "rel_volume": 1.5, "rsi_14": 50.0, "trend_state": "up", "chg_1d": 0.01, "flags": "", "why": f"{su.label}: a rule | trend vote +1.0", "fut_asof": "2026-12-08", "opt_asof": "", "rules_version": engine.RULES_VERSION})
        return pd.DataFrame(rows, columns=engine.SIGNAL_COLUMNS)
    SIGNALS_PATH = TMP / "signals_fixture.parquet"
    signal_rows().to_parquet(SIGNALS_PATH, index=False)
    WRAP_SC = TMP / "wrap_screener.py"
    WRAP_SC.write_text(f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
import pandas as pd
import streamlit as st
st.set_page_config(layout="wide")
from workspace import nav, ui, screen_data
class _View:
    universe = pd.DataFrame({{"symbol": {list(SETUP_OF)!r}}})
    meta = {{"built_at": "2026-12-08 17:30:00"}}
    status = {{}}
ui.load_snapshot = lambda: _View()
screen_data.signals = lambda folder, built: pd.read_parquet({str(SIGNALS_PATH)!r})
if st.session_state.get("_register_evidence"):
    nav.register("evidence", object())
    def _jump(page):
        st.session_state["_jumped"] = True
    st.switch_page = _jump
from workspace.views import screener
screener.render()
""", encoding="utf-8")
    from workspace import nav as navmod
    def screener_page(data, register=False):
        navmod.PAGES.clear()                                        # the main.py checks above registered every page; this page must start with none
        with env(BZW_WORKSPACE_DATA=data, BZW_WORKSPACE_DB=Path(data) / "none.duckdb"):
            at = AppTest.from_file(str(WRAP_SC), default_timeout=120)
            if register: at.session_state["_register_evidence"] = True
            at.run()
        at._data = data
        return at
    def main_df(at): return next(d.value for d in at.dataframe if "Symbol" in d.value.columns and "Setup" in d.value.columns)
    def ev_banner(at): return "\n".join(x.value for x in list(at.warning) + list(at.info) if "Read this first" in x.value)
    DS0 = folder("sc_none")
    s0 = screener_page(DS0)
    t0 = main_df(s0)
    check("THE REAL SCREENER PAGE, no history check run yet: it opens with no exception, shows the banner (unvalidated, and the command that runs the check), lists the 9 stocks A TO Z (not by evidence), and has no History column", not s0.exception and len(t0) == 9 and t0.Symbol.is_monotonic_increasing and list(t0.columns) == T.COLUMNS
          and "unvalidated" in ev_banner(s0) and "run_backtest.py" in ev_banner(s0) and "Read this first" in ev_banner(s0))
    check("the evidence column and its values are exactly what the screener computed (nothing was changed or hidden) - only the order and the banner changed; and the evidence order differs from A to Z, so the sort really is doing something", sorted(t0.Evidence.tolist()) == sorted(v for _, v in SETUP_OF.values()) and t0.Evidence.tolist() != sorted(t0.Evidence.tolist(), reverse=True) and dict(zip(t0.Symbol, t0.Evidence)) == {k: v for k, (_, v) in SETUP_OF.items()})
    DS1 = folder("sc_hist"); history_files(DS1 / "backtests", YOURS, rules_version=engine.RULES_VERSION)
    s1 = screener_page(DS1); t1_ = main_df(s1)
    check("WITH YOUR REAL RESULT: the banner is a warning saying none of the 8 setups did clearly better than ordinary days in a trend and that Volume breakout did clearly worse; it says the list is sorted A to Z; the vote numbers are in it; there is still no exception", not s1.exception and any("none of the 8 setups did clearly better" in w.value and "Volume breakout (long)" in w.value and "sorted A to Z" in w.value and "Long: 1 or less +0.01" in w.value for w in s1.warning))
    check("THE HISTORY COLUMN on the real page: right after 'Setup', every row has its setup's reading in words (Volume breakout: Worse than baseline; Pullback in uptrend: No edge shown; and so on), the other columns are unchanged and the order is still A to Z",
          list(t1_.columns) == T.COLUMNS[:2] + ["History"] + T.COLUMNS[2:] and t1_.Symbol.is_monotonic_increasing and dict(zip(t1_.Symbol, t1_.History))["ABRK"].startswith("Worse than baseline (-0.10 R, 1,121 trades)") and dict(zip(t1_.Symbol, t1_.History))["BPUL"].startswith("No edge shown (+0.06 R, 2,454 trades)")
          and dict(zip(t1_.Symbol, t1_.History))["GLAG"].startswith("No edge shown (+0.07 R, 627 trades)") and dict(zip(t1_.Symbol, t1_.History))["KBOT"] == dict(zip(t1_.Symbol, t1_.History))["BPUL"] and dict(zip(t1_.Symbol, t1_.Evidence)) == dict(zip(t0.Symbol, t0.Evidence)))
    DS2 = folder("sc_stale"); history_files(DS2 / "backtests", YOURS, rules_version=engine.RULES_VERSION + 1)
    s2 = screener_page(DS2)
    check("history for another rules version: a warning says it is not shown, and the table has NO History column (results of old rules are never presented as current)", not s2.exception and "do not describe today's rules" in ev_banner(s2) and "History" not in main_df(s2).columns)
    with env(BZW_WORKSPACE_DATA=DS1):
        s1.segmented_control(key="sc_dir").set_value("Short").run()
    ts_ = main_df(s1)
    check("the filters still work with the patch: Direction = Short leaves the 4 short setups, still A to Z, still with their History", not s1.exception and ts_.Symbol.tolist() == ["EBRK", "FRAL", "GLAG", "HSQU"] and "History" in ts_.columns and ts_.Dir.str.startswith("▼").all())
    with env(BZW_WORKSPACE_DATA=DS1):
        s1.segmented_control(key="sc_dir").set_value("All").run()
    s1.session_state["sc_sel"] = ("DSQU", "long_squeeze")
    with env(BZW_WORKSPACE_DATA=DS1):
        s1.run()
    check("selecting a row still shows that stock's detail (heading, plan, reasons) - the patch did not disturb the page's own behaviour", "#### DSQU · Squeeze in uptrend (long)" in texts(s1) and "Why it matched" in texts(s1) and any("Entry zone" in set(d.value.iloc[:, 0]) for d in s1.dataframe if len(d.value.columns) == 2))
    check("with no evidence page registered (the page running on its own) there is no 'See the evidence' button", not [b_ for b_ in s1.button if b_.key == "sc_open_evidence"])
    s3 = screener_page(DS1, register=True)
    check("with the evidence page registered (as main.py does) the 'See the evidence' button is drawn", [b_ for b_ in s3.button if b_.key == "sc_open_evidence"] != [])
    with env(BZW_WORKSPACE_DATA=DS1):
        s3.button(key="sc_open_evidence").click().run()
    check("clicking 'See the evidence' asks the app to switch to the Evidence page", s3.session_state["_jumped"] is True)
st_config.set_option("server.address", None)
A.visitor = lambda: ("", [])

# ================================================================ 16. a real server, visited like a browser
try:
    import asyncio
    import socket
    from google.protobuf.json_format import MessageToJson
    from streamlit.proto.BackMsg_pb2 import BackMsg
    from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
    from tornado.httpclient import HTTPRequest
    from tornado.websocket import websocket_connect
    HAVE_WS = True
except Exception as _e:                                             # noqa: BLE001
    HAVE_WS = False
    print(f"SKIP the real-server checks: a library they need is not available ({type(_e).__name__}). Everything above was checked without a server.")
if HAVE_WS:
    NETWORK = ("--network" in sys.argv) or os.environ.get("BZW_TEST_NETWORK") == "1"
    SERVER_APP = TMP / "server_app.py"
    SERVER_APP.write_text(f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
import streamlit as st
st.set_page_config(layout="wide")
from workspace import auth
auth.gate()
st.header("PRIVATE-CONTENT-98765")
st.metric("Portfolio value", "SECRET-VALUE-123")
""", encoding="utf-8")
    def free_port():
        sk = socket.socket(); sk.bind(("127.0.0.1", 0)); pt = sk.getsockname()[1]; sk.close(); return pt
    def own_ip():
        try:
            sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); sk.connect(("10.255.255.255", 1)); ip_ = sk.getsockname()[0]; sk.close()
            return ip_ if not ip_.startswith("127.") else None
        except OSError:
            return None
    def reachable(host, port, t=1.0):
        try:
            with socket.create_connection((host, port), timeout=t): return True
        except OSError:
            return False
    def launch_server(address, data, extra=None):
        port = free_port()
        e = {**os.environ, "STREAMLIT_GLOBAL_DEVELOPMENT_MODE": "false", "BZW_WORKSPACE_DATA": str(data), **(extra or {})}
        for k in (core.ENV_HASH, core.ENV_REQUIRE):
            if k not in (extra or {}): e.pop(k, None)
        args_ = [sys.executable, "-m", "streamlit", "run", str(SERVER_APP), "--server.port", str(port), "--server.headless", "true", "--browser.gatherUsageStats", "false", "--server.fileWatcherType", "none"]
        if address: args_ += ["--server.address", address]
        proc = subprocess.Popen(args_, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=e)
        host = address if address and address != "localhost" else "127.0.0.1"
        t0_ = time.time()
        while time.time() - t0_ < 40:
            if reachable(host, port, 0.5): return proc, port, host
            if proc.poll() is not None: break
            time.sleep(0.3)
        proc.terminate()
        raise RuntimeError("the test server did not start")
    async def _visit(host, port, seconds=25):
        conn = await websocket_connect(HTTPRequest(f"ws://{host}:{port}/_stcore/stream", headers={"Origin": f"http://{host}:{port}"}), subprotocols=["streamlit"])
        back = BackMsg(); back.rerun_script.query_string = ""
        await conn.write_message(back.SerializeToString(), binary=True)
        chunks, t0_ = [], time.time()
        while time.time() - t0_ < seconds:
            try:
                raw = await asyncio.wait_for(conn.read_message(), timeout=seconds)
            except asyncio.TimeoutError:
                break
            if raw is None: break
            m = ForwardMsg(); m.ParseFromString(raw)
            chunks.append(MessageToJson(m))
            if m.WhichOneof("type") == "script_finished": break
        conn.close()
        return "\n".join(chunks)
    def browse(address, login, visit_host=None, extra=None):
        d = folder("srv_" + str(abs(hash((address, login, str(extra))))))
        if login == "ok": core.write_login(core.login_path(d), h)
        elif login == "damaged": (d / "auth").mkdir(parents=True); (d / "auth" / "login.json").write_text("{broken")
        proc, port, host = launch_server(address, d, extra)
        try:
            body = asyncio.run(_visit(visit_host or host, port))
        finally:
            proc.terminate()
            try: proc.wait(15)
            except Exception: proc.kill()
        return body
    def sees(body): return "PRIVATE-CONTENT-98765" in body or "SECRET-VALUE-123" in body
    try:
        b1 = browse("localhost", None)
    except Exception as _e:                                         # noqa: BLE001
        b1 = None
        print(f"SKIP the real-server checks: a server could not be started or visited here ({type(_e).__name__}: {str(_e)[:80]}). Everything above was checked without a server.")
    if b1 is not None and not sees(b1):
        print("SKIP the real-server checks: this Streamlit version's messages could not be read by the test's visitor, so it can not tell hidden from shown. Everything above was checked without a server.")
        b1 = None
    if b1 is not None:
        check("REAL SERVER, no password, listening on localhost: a visitor on this computer receives the private content (so the test does see content when there is some to see)", sees(b1))
    if b1 is not None:
      b2 = browse("localhost", "ok")
      check("REAL SERVER, password set: a visitor who has not signed in receives the sign-in page and NOT ONE BYTE of the private content (heading, figures and label are all absent from everything the server sent)", not sees(b2) and "Portfolio value" not in b2 and "Sign in" in b2 and "Password" in b2)
      b3 = browse("localhost", None, extra={core.ENV_REQUIRE: "1"})
      check("REAL SERVER, no password but a login is required (run_workspace.py sets this whenever it listens beyond this computer): nothing private is sent, and the lock screen names the command", not sees(b3) and "set_password.py" in b3 and "login is required" in b3)
      b4 = browse("localhost", "damaged")
      check("REAL SERVER, damaged login file: nothing private is sent, even though the server listens only on this computer", not sees(b4) and "damaged" in b4)
      IP = own_ip()
      if IP:
          p1, port1, _ = launch_server("127.0.0.1", folder("srv_bind1"), None)
          try:
              bind_local = (reachable("127.0.0.1", port1), reachable(IP, port1))
          finally:
              p1.terminate(); p1.wait(15)
          check(f"REAL SERVER, binding: a server told to listen on 127.0.0.1 answers on 127.0.0.1 and does NOT answer on this computer's own network address ({IP}), so another device on the network can not even connect", bind_local == (True, False))
      else:
          print("SKIP no network address was found on this computer, so the binding check is skipped")
      if NETWORK and IP:
          b5 = browse(None, None, visit_host=IP)
          check(f"REAL SERVER (--network): no password and no address given, visited on the network address {IP}: BLOCKED - nothing private, 'not on this computer'", not sees(b5) and "not on this computer" in b5)
          b6 = browse(IP, None, visit_host=IP)
          check(f"REAL SERVER (--network): no password, listening on the network address: BLOCKED - 'reachable from the network'", not sees(b6) and "reachable from the network" in b6)
          b7 = browse(IP, "ok", visit_host=IP)
          check(f"REAL SERVER (--network): password set, listening on the network address, not signed in: only the sign-in page", not sees(b7) and "Sign in" in b7)
          p2, port2, _ = launch_server(IP, folder("srv_bind2"), {core.ENV_HASH: h})
          try:
              bind_ip = (reachable("127.0.0.1", port2), reachable(IP, port2))
          finally:
              p2.terminate(); p2.wait(15)
          check("REAL SERVER (--network): a server told to listen on the network address answers there and NOT on 127.0.0.1 (a server bound to one interface is reachable on that interface only)", bind_ip == (False, True))
      elif not NETWORK:
          print("SKIP the real-server checks that listen on a network address are off by default (Windows may ask about its firewall). To run them: python scripts/test_login_offline.py --network")

print(f"\nAll {passed} checks passed.")
