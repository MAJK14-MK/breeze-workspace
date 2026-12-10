"""The workspace login, without any Streamlit in it, so every rule can be tested on its own. The Streamlit side is workspace/auth.py.

WHAT IT PROTECTS AGAINST (and what it does not)
  Protects: someone who can reach the workspace over a network (your Wi-Fi, a tunnel, a hosting service) and does not know the password.
  Does not protect: someone sitting at your unlocked computer, malware on it, or a weak password. It is one password for one person, not a user system. It does not encrypt the
  connection: use Tailscale or a tunnel for that (see scripts/run_workspace.py).

THE PASSWORD IS NEVER STORED. Only a scrypt hash of it: "scrypt$<cost>$8$1$<salt>$<hash>" (a random salt per password; the cost is part of the text so it can be raised later).
It is kept in data/auth/login.json (made by scripts/set_password.py), not in .streamlit/secrets.toml, so your other secrets are never edited. data/ is not part of GitHub or of the backups.
The environment variable BZW_PASSWORD_HASH overrides the file (for a hosted copy).

WHEN THE LOGIN IS REQUIRED (decide)
  a password is set                                  -> login form, always
  a login file exists but is damaged                 -> BLOCKED (it never opens by accident)
  no password, started with run_workspace.py (this computer only) -> open
  no password, reachable from the network, or BZW_REQUIRE_LOGIN set -> BLOCKED until a password is set
  no password, address not known (a bare 'streamlit run')        -> open with a warning, and BLOCKED for any visitor who is not this computer
                                                                  (a bare 'streamlit run' listens on every network interface)

GUESSING. After 5 wrong passwords in a row the login locks for 30 seconds, then 60, 120 ... up to an hour for each further wrong password, for everyone (the lock is not per browser tab:
an attacker opens new tabs). A correct password resets it. While locked the password is not even checked.

SESSION. A login lasts until you sign out, until 60 minutes pass without you doing anything, or 12 hours after you signed in, whichever is first (both limits can be set).
A browser refresh starts a new session, so you sign in again: Streamlit has no safe way to remember you across refreshes without extra components.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets as _secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

SCHEME = "scrypt"
DEFAULT_N, DEFAULT_R, DEFAULT_P = 2 ** 15, 8, 1
MIN_N, MAX_N, MAX_R, MAX_P = 2 ** 14, 2 ** 20, 16, 4
SALT_BYTES, KEY_BYTES = 16, 32
MIN_PASSWORD_CHARS, MAX_PASSWORD_CHARS = 12, 1024
LOGIN_FILE = "login.json"
FORMAT = 1
ENV_HASH, ENV_REQUIRE = "BZW_PASSWORD_HASH", "BZW_REQUIRE_LOGIN"
LOCAL_ADDRESSES = ("localhost", "127.0.0.1", "::1")
FORWARD_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "x-forwarded-host", "x-forwarded-proto", "tailscale-user-login")
DEFAULT_IDLE_MINUTES, DEFAULT_MAX_HOURS = 60, 12
IDLE_RANGE, MAX_RANGE = (5, 1440), (1, 168)
PASSPHRASE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"        # no i, l, o, 0 or 1: nothing that looks like another character
COMMON = {"password", "passw0rd", "letmein", "welcome", "qwerty", "qwertyuiop", "iloveyou", "administrator", "changeme", "trustno1", "dragon", "monkey", "football", "baseball",
          "abc123", "breeze", "icicidirect", "streamlit", "workspace", "tradingapp", "stockmarket", "banknifty", "sensex", "admin", "nifty", "icici"}
_HASH_RE = re.compile(r"^scrypt\$(\d+)\$(\d+)\$(\d+)\$([A-Za-z0-9_-]+)\$([A-Za-z0-9_-]+)$")


class AuthError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


# ================================================================ hashing
def scrypt_available() -> bool:
    return hasattr(hashlib, "scrypt")


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=KEY_BYTES, maxmem=128 * n * r * p * 2 + (1 << 20))


def _cost_ok(n: int, r: int, p: int) -> bool:
    return MIN_N <= n <= MAX_N and n & (n - 1) == 0 and 1 <= r <= MAX_R and 1 <= p <= MAX_P


def hash_password(password: str, salt: bytes | None = None, n: int = DEFAULT_N, r: int = DEFAULT_R, p: int = DEFAULT_P) -> str:
    """The text to store for a password. A random salt is made unless one is given (tests give one to get a repeatable answer)."""
    if not scrypt_available():
        raise AuthError("This Python has no scrypt, so a password can not be hashed safely. Install a current Python from python.org.")
    if not isinstance(password, str) or not password:
        raise AuthError("The password is empty.")
    if len(password) > MAX_PASSWORD_CHARS:
        raise AuthError(f"The password is longer than {MAX_PASSWORD_CHARS} characters.")
    if "\x00" in password:
        raise AuthError("The password contains a null character, which the hashing library would silently ignore at the end.")
    if not _cost_ok(n, r, p):
        raise AuthError("The cost settings are outside the allowed range.")
    salt = _secrets.token_bytes(SALT_BYTES) if salt is None else salt
    if len(salt) != SALT_BYTES:
        raise AuthError(f"The salt must be {SALT_BYTES} bytes.")
    return f"{SCHEME}${n}${r}${p}${_b64e(salt)}${_b64e(_derive(password, salt, n, r, p))}"


def parse_hash(text) -> dict:
    """The parts of a stored hash. Raises AuthError (with the reason) for anything that is not a well-formed hash with sane cost settings."""
    if not isinstance(text, str):
        raise AuthError("The stored password hash is not text.")
    m = _HASH_RE.match(text.strip())
    if not m:
        raise AuthError("The stored password hash does not look like one made by scripts/set_password.py.")
    n, r, p = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not _cost_ok(n, r, p):
        raise AuthError("The stored password hash has cost settings outside the allowed range.")
    try:
        salt, key = _b64d(m.group(4)), _b64d(m.group(5))
    except Exception:                                               # noqa: BLE001
        raise AuthError("The stored password hash is damaged (it can not be decoded).")
    if len(salt) != SALT_BYTES or len(key) != KEY_BYTES:
        raise AuthError("The stored password hash has the wrong length.")
    return {"n": n, "r": r, "p": p, "salt": salt, "key": key}


def verify_password(password, stored_hash) -> bool:
    """True only for the right password. Never raises: a wrong type, an overlong password or a damaged hash is simply False."""
    try:
        parts = parse_hash(stored_hash)
        if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD_CHARS or "\x00" in password or not scrypt_available():
            return False
        return hmac.compare_digest(_derive(password, parts["salt"], parts["n"], parts["r"], parts["p"]), parts["key"])
    except Exception:                                               # noqa: BLE001
        return False


def hash_info(stored_hash: str) -> str:
    """A description of a hash that is safe to print (the cost settings only, never the salt or the hash)."""
    p = parse_hash(stored_hash)
    return f"scrypt, cost 2^{p['n'].bit_length() - 1}, block {p['r']}, parallel {p['p']}"


# ================================================================ choosing a password
def check_strength(password: str) -> list:
    """The reasons a password is not good enough (empty list = fine). A floor, not a guarantee: a generated password or a long phrase of unrelated words is better."""
    problems = []
    pw = password or ""
    if len(pw) < MIN_PASSWORD_CHARS:
        problems.append(f"it is shorter than {MIN_PASSWORD_CHARS} characters")
    if len(pw) > MAX_PASSWORD_CHARS:
        problems.append(f"it is longer than {MAX_PASSWORD_CHARS} characters")
    if pw and len(set(pw)) < 6:
        problems.append("it uses fewer than 6 different characters")
    if pw and pw.isdigit():
        problems.append("it is only digits")
    if "\x00" in pw:
        problems.append("it contains a null character")
    low = pw.lower()
    letters = re.sub(r"[^a-z]", "", low)
    if low in COMMON or letters in COMMON or any(w in low and len(w) >= 6 and len(pw) <= len(w) + 4 for w in COMMON):
        problems.append("it is a common word or a trivial variation of one")
    if len(pw) >= 4:
        codes = [ord(c) for c in pw]
        if len({b - a for a, b in zip(codes, codes[1:])}) == 1:
            problems.append("it is a simple run of characters (like abcdef or 123456)")
        for k in range(1, len(pw) // 2 + 1):
            if len(pw) % k == 0 and pw[:k] * (len(pw) // k) == pw:
                problems.append("it is one short piece repeated")
                break
    return problems


def generate_passphrase(groups: int = 4, size: int = 5) -> str:
    """A random password like 'k7x2m-9qd4t-r8w3b-n5v6c': 20 symbols from 31, about 99 bits. Easy to type into a phone because nothing in it looks like anything else."""
    return "-".join("".join(_secrets.choice(PASSPHRASE_ALPHABET) for _ in range(size)) for _ in range(groups))


# ================================================================ the settings file
@dataclass(frozen=True)
class Settings:
    password_hash: str = ""
    idle_minutes: int = DEFAULT_IDLE_MINUTES
    max_hours: int = DEFAULT_MAX_HOURS
    source: str = "none"                    # 'environment' | 'file' | 'none'
    present: bool = False                   # a login setting exists (even if it is damaged)
    problem: str = ""                       # why it can not be used ('' = fine)
    notes: tuple = ()

    @property
    def configured(self) -> bool:
        return self.present and not self.problem


def login_path(data_dir) -> Path:
    return Path(data_dir) / "auth" / LOGIN_FILE


def _int_in(value, rng, default, name, notes):
    if value is None:
        return default
    ok = isinstance(value, int) and not isinstance(value, bool) and rng[0] <= value <= rng[1]
    if not ok:
        notes.append(f"{name} must be a whole number from {rng[0]} to {rng[1]}; the default {default} is used")
        return default
    return value


def load_settings(path=None, env=None) -> Settings:
    """The login settings: BZW_PASSWORD_HASH from the environment first, otherwise the login file. A setting that EXISTS but can not be used (unreadable, no hash, a damaged hash) is reported
    as present with a problem, so the workspace stays shut instead of opening."""
    env = os.environ if env is None else env
    notes, data, file_problem, exists = [], {}, "", False
    if path is not None and Path(path).exists():
        exists = True
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("not an object")
            data = raw
        except Exception as e:                                      # noqa: BLE001
            file_problem = f"the login file {Path(path).name} can not be read ({type(e).__name__})"
    h = (env.get(ENV_HASH) or "").strip()
    source = "environment" if h else ""
    if not h and isinstance(data.get("password_hash"), str) and data["password_hash"].strip():
        h, source = data["password_hash"].strip(), "file"
    problem = ""
    if h:
        try:
            parse_hash(h)
        except AuthError as e:
            problem = str(e)
        if not problem and not scrypt_available():
            problem = "this Python has no scrypt, so the password can not be checked"
    elif exists:
        problem = file_problem or f"the login file {Path(path).name} has no password hash in it"
    present = bool(h) or exists
    return Settings(h, _int_in(data.get("idle_minutes"), IDLE_RANGE, DEFAULT_IDLE_MINUTES, "idle_minutes", notes),
                    _int_in(data.get("max_hours"), MAX_RANGE, DEFAULT_MAX_HOURS, "max_hours", notes), source or "none", present, problem, tuple(notes))


def write_login(path, password_hash: str, idle_minutes: int = DEFAULT_IDLE_MINUTES, max_hours: int = DEFAULT_MAX_HOURS, now: float | None = None) -> Path:
    """Write the login file atomically (a failure leaves the old one untouched) and, where the system allows it, make it readable by this user only."""
    parse_hash(password_hash)
    idle = _int_in(idle_minutes, IDLE_RANGE, None, "idle_minutes", [])
    maxh = _int_in(max_hours, MAX_RANGE, None, "max_hours", [])
    if idle is None or maxh is None:
        raise AuthError(f"idle_minutes must be a whole number from {IDLE_RANGE[0]} to {IDLE_RANGE[1]} and max_hours from {MAX_RANGE[0]} to {MAX_RANGE[1]}.")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"version": FORMAT, "password_hash": password_hash, "idle_minutes": idle, "max_hours": maxh, "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if now is None else now))}
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(body, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


# ================================================================ when is a login required
def is_local(address) -> bool:
    return isinstance(address, str) and address.strip().lower() in LOCAL_ADDRESSES


def client_is_remote(ip, header_names=()) -> bool:
    """True when a visitor is clearly not this computer: its address is not a loopback address, or the request carries a header that only a proxy adds (a proxy on this computer
    would otherwise make every visitor look local). An unknown address (the test runner, an old Streamlit) is not 'remote' here."""
    if any(str(h).lower() in FORWARD_HEADERS for h in (header_names or ())):
        return True
    if not isinstance(ip, str) or not ip.strip():
        return False
    try:
        addr = ipaddress.ip_address(ip.strip().split("%")[0])
    except ValueError:
        return True
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return not addr.is_loopback


def is_tailscale_ip(text) -> bool:
    """True for an address in Tailscale's range, 100.64.0.0/10 (the 'CGNAT' block it uses for its own network). Nothing outside that range is a Tailscale address."""
    try:
        a = ipaddress.ip_address(str(text).strip())
    except ValueError:
        return False
    return a.version == 4 and a in ipaddress.ip_network("100.64.0.0/10")


@dataclass(frozen=True)
class Decision:
    mode: str                  # 'open' | 'open_warn' | 'login' | 'blocked'
    message: str = ""


def decide(settings: Settings, bind, env=None, client_remote: bool = False) -> Decision:
    """What the workspace must do before showing anything (see the module notes). `bind` is the address it listens on, or ''/None when that is not known."""
    env = os.environ if env is None else env
    required = bool((env.get(ENV_REQUIRE) or "").strip())
    if settings.present:
        if settings.problem:
            return Decision("blocked", f"The workspace is locked because the password setting is damaged: {settings.problem}. Run  python scripts/set_password.py --replace  to set it again.")
        return Decision("login")
    known = isinstance(bind, str) and bind.strip() != ""
    if required or (known and not is_local(bind)) or client_remote:
        why = "a login is required" if required else (f"it is reachable from the network ({bind})" if known and not is_local(bind) else "this visitor is not on this computer")
        return Decision("blocked", f"The workspace is locked: {why}, but no password is set. Run  python scripts/set_password.py  and start it again.")
    if not known:
        return Decision("open_warn", "No password is set and the workspace was not started with scripts/run_workspace.py, so it may be listening on every network interface (only visitors on "
                                     "this computer are let in). Start it with run_workspace.py, or set a password with  python scripts/set_password.py.")
    return Decision("open")


# ================================================================ guessing and sessions
class Throttle:
    """Counts wrong passwords in a row, for everyone, and says how long to wait. check(now) -> (allowed, seconds to wait); failure(now) records a wrong password and returns the lock
    it caused in seconds (0 while attempts are free); success() resets."""

    def __init__(self, free_attempts: int = 5, base_lock: int = 30, max_lock: int = 3600, forget_after: int = 86400):
        self.free, self.base, self.max, self.forget = free_attempts, base_lock, max_lock, forget_after
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        self.fails, self.locked_until, self.last = 0, 0.0, None

    def check(self, now: float) -> tuple:
        with self._lock:
            wait = self.locked_until - now
            return (wait <= 0, max(0, math.ceil(wait)))

    def failure(self, now: float) -> int:
        with self._lock:
            if self.last is not None and now - self.last > self.forget:
                self.fails = 0
            self.last = now
            self.fails += 1
            if self.fails < self.free:
                return 0
            lock = min(self.base * 2 ** (self.fails - self.free), self.max)
            self.locked_until = now + lock
            return int(lock)

    def success(self):
        with self._lock:
            self.reset()


def session_status(sess, now: float, idle_seconds: float, max_seconds: float) -> str:
    """'ok', 'idle' (nothing done for too long), 'expired' (signed in for too long, or the clock went backwards), or 'none' (not signed in)."""
    if not isinstance(sess, dict) or "login_at" not in sess or "last_seen" not in sess:
        return "none"
    try:
        login_at, last = float(sess["login_at"]), float(sess["last_seen"])
    except (TypeError, ValueError):
        return "none"
    if now < login_at or now < last or now - login_at > max_seconds:
        return "expired"
    if now - last > idle_seconds:
        return "idle"
    return "ok"


def wait_text(seconds: int) -> str:
    if seconds < 90:
        return f"{max(1, seconds)} second(s)"
    return f"{(seconds + 59) // 60} minute(s)"


# ================================================================ the log
_SAFE = re.compile(r"[^A-Za-z0-9 _:.,()=/-]")


class AuditLog:
    """A plain text log of sign-ins (when, and what happened). It never contains a password or a hash, anything odd in an event is replaced, and writing to it never makes the login fail.
    It rotates at 1 MB."""

    def __init__(self, path, max_bytes: int = 1 << 20):
        self.path, self.max_bytes = (Path(path) if path else None), max_bytes

    def write(self, event: str, now: float | None = None):
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if now is None else now))
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(f"{stamp} {_SAFE.sub('?', str(event))[:120]}\n")
        except Exception:                                           # noqa: BLE001 - the log must never break the login
            pass
