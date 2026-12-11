"""Offline test of scripts/breeze_factory.py and scripts/apply_step32.py. No network, no Breeze, no secrets.

THE BREEZE CLASS UNDER TEST IS YOUR OWN core/breeze_client.py, unchanged. Only two things around it are replaced: the Breeze SDK (a fake `breeze_connect` module that records what it is asked and can accept
the login, refuse it, or say the session expired) and the secrets reader (core.settings as the class sees it, so the test never reads your secrets.toml and never needs a real key). The first check
reproduces the failure you saw (a client built without connect() has no connection) so the fix is proved against the real cause, not an assumption."""
import builtins
import getpass
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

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

try:
    import core.breeze_client as BC
except Exception as e:                                               # noqa: BLE001
    raise SystemExit(f"STOP: core/breeze_client.py could not be imported ({type(e).__name__}: {e}). Run this from the project, in the environment your other scripts use.")
if not (hasattr(BC.BreezeClient, "from_secrets") and hasattr(BC.BreezeClient, "connect")):
    raise SystemExit("STOP: this test expects BreezeClient.from_secrets() and BreezeClient.connect() (as in the file you attached). Paste the class's method list to the chat.")
import breeze_factory as BF

KEY, SECRET, SESSION = "API-KEY-VALUE-aaa111", "API-SECRET-VALUE-bbb222", "SESSION-VALUE-ccc333"
TMP = Path(tempfile.mkdtemp(prefix="bzw_s32_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p

# ---------------------------------------------------------------- the fakes
class FakeSettings:
    def __init__(self, values): self.values = dict(values)
    def has_secret(self, name): return name in self.values
    def get_secret(self, name): return self.values[name]
GOOD = {"BZW_BREEZE_API_KEY": KEY, "BZW_BREEZE_API_SECRET": SECRET, "BZW_BREEZE_SESSION": SESSION}
class Sdk:
    """What the fake Breeze SDK does: mode is 'ok', 'expired' (the session is refused) or 'leak' (an error message that contains the session key)."""
    mode, instances = "ok", []
    def __init__(self, api_key):
        self.api_key, self.logins, self.queries = api_key, [], []
        Sdk.instances.append(self)
    def generate_session(self, api_secret, session_token):
        self.logins.append((api_secret, session_token))
        if Sdk.mode == "expired": raise Exception("Session expired: please log in again")
        if Sdk.mode == "leak": raise Exception(f"bad token {session_token} for {api_secret}")
    def get_option_chain_quotes(self, **kw):
        self.queries.append(kw)
        return {"Status": 200, "Error": None, "Success": [{"strike_price": "25800", "right": "Call", "open_interest": "1200", "ltp": "10.5"}, {"strike_price": "25850", "right": "Call", "open_interest": "900", "ltp": "6.0"}]}
sdk_mod = types.ModuleType("breeze_connect"); sdk_mod.BreezeConnect = Sdk
sys.modules["breeze_connect"] = sdk_mod
def setup(values=GOOD, mode="ok"):
    BC.settings = FakeSettings(values)
    Sdk.mode, Sdk.instances = mode, []
def err_of(fn):
    """The function's result, or the exception it raised (returned, not raised)."""
    try:
        return fn()
    except BaseException as e:                                       # noqa: BLE001
        return e
def pd_empty():
    import pandas as pd
    return pd.DataFrame()

# ---------------------------------------------------------------- 1. the failure you saw, reproduced on your own class
setup()
bare = BC.BreezeClient(KEY, SECRET, SESSION)
e0 = err_of(lambda: bare.option_chain(stock_code="NIFTY", expiry_date="2026-12-22", right="call"))
check("THE FAILURE YOU SAW, REPRODUCED: a BreezeClient built from its constructor WITHOUT connect() has no connection, and asking it for an option chain raises exactly your error - AttributeError: 'NoneType' object has no attribute 'get_option_chain_quotes'",
      lambda: isinstance(e0, AttributeError) and "'NoneType' object has no attribute 'get_option_chain_quotes'" in str(e0) and bare._api is None)

# ---------------------------------------------------------------- 2. the fix
setup()
real_input, real_getpass = builtins.input, getpass.getpass
builtins.input = getpass.getpass = lambda *a, **k: (_ for _ in ()).throw(AssertionError("something asked the user to type"))
try:
    client = err_of(BF.make)
    if isinstance(client, BaseException):                           # a failure here must FAIL the named checks below, not crash the test
        client = type("Failed", (), {"_api": None, "_con": "failed", "calls_this_run": -1, "calls_today": -1, "option_chain": lambda self, **k: pd_empty()})()
finally:
    builtins.input, getpass.getpass = real_input, real_getpass
check("make() RETURNS A CONNECTED CLIENT using the three values from the secrets (API key, API secret, session key), and NOTHING IS TYPED (any prompt would have failed this check): the SDK was created with the key and logged in with the secret and the session key, once", lambda: isinstance(client, BC.BreezeClient) and Sdk.instances and client._api is Sdk.instances[0] and Sdk.instances[0].api_key == KEY
      and Sdk.instances[0].logins == [(SECRET, SESSION)] and len(Sdk.instances) == 1)
check("IT HOLDS NO DATABASE: the client has no connection (the poller must not lock the database all day), and the login counted as one call this run in the client's own counter only (the stand-in database would have raised if it had been touched)", lambda: client._con is None and client.calls_this_run == 1 and client.calls_today == 1)
df = err_of(lambda: client.option_chain(stock_code="NIFTY", expiry_date="2026-12-22", right="call"))
q = Sdk.instances[0].queries[0] if Sdk.instances and Sdk.instances[0].queries else {}
check("THE CLIENT NOW ANSWERS THE POLLER'S CALL: option_chain(stock_code, expiry_date, right) returns a DataFrame of the SDK's rows (2 strikes) and the SDK was asked for exchange NFO, product options, the expiry in Breeze's format (06:00), the side and an empty strike", lambda: len(df) == 2 and list(df["strike_price"]) == ["25800", "25850"] and q == {"stock_code": "NIFTY", "exchange_code": "NFO", "product_type": "options", "expiry_date": "2026-12-22T06:00:00.000Z", "right": "call", "strike_price": ""})
from datetime import date
err_of(lambda: client.option_chain(stock_code="CNXBAN", expiry_date=date(2026, 12, 29), right="put"))
check("the poller passes expiries as DATES (not text): a date object is formatted the same way; both sides and the Bank Nifty code work", lambda: len(Sdk.instances[0].queries) == 2 and Sdk.instances[0].queries[1]["expiry_date"] == "2026-12-29T06:00:00.000Z" and Sdk.instances[0].queries[1]["right"] == "put" and Sdk.instances[0].queries[1]["stock_code"] == "CNXBAN" and client.calls_this_run == 3)

# ---------------------------------------------------------------- 3. what goes wrong, and what the user is told
setup({k: v for k, v in GOOD.items() if k != "BZW_BREEZE_SESSION"})
e1 = err_of(BF.make)
check("A SECRET MISSING from secrets.toml stops with your class's own message naming the missing NAME (BZW_BREEZE_SESSION) and no value", lambda: isinstance(e1, BC.BreezeError) and "Missing in secrets.toml: ['BZW_BREEZE_SESSION']" in str(e1) and KEY not in str(e1) and SECRET not in str(e1))
setup(mode="expired")
e2 = err_of(BF.make)
check("AN EXPIRED SESSION KEY raises SessionExpired with the instruction to update BZW_BREEZE_SESSION in secrets.toml - the exception the poller already knows how to stop on", lambda: isinstance(e2, BC.SessionExpired) and "BZW_BREEZE_SESSION" in str(e2) and "secrets.toml" in str(e2))
setup(mode="leak")
e3 = err_of(BF.make)
check("A LOGIN ERROR THAT CONTAINS THE SECRETS comes out with them replaced by *** (your class cleans it): neither the session key nor the API secret is in the message", lambda: isinstance(e3, BC.BreezeError) and SESSION not in str(e3) and SECRET not in str(e3) and "***" in str(e3))
class NoChain:
    def __init__(self, *a, **k): pass
    def connect(self): return self
    @classmethod
    def from_secrets(cls, **k): return cls()
real_cls = BC.BreezeClient
BC.BreezeClient = NoChain
try:
    e4 = err_of(BF.make)
finally:
    BC.BreezeClient = real_cls
check("an object without option_chain is refused with a plain message naming its type", lambda: isinstance(e4, RuntimeError) and "has no option_chain method" in str(e4) and "NoChain" in str(e4))

# ---------------------------------------------------------------- 4. the command line
def run_main(args, values=GOOD, mode="ok"):
    setup(values, mode)
    out = []
    code = BF.main(args, out=out.append)
    return code, "\n".join(out)
c_ok, t_ok = run_main(["check"])
check("'check' logs in and says so, including the client's own call counter, that the session key came from secrets.toml, and that no order was placed; exit 0; no secret in the output", lambda: c_ok == 0 and t_ok.startswith("OK: logged in with the session key from .streamlit/secrets.toml.") and "Calls this run: 1" in t_ok and "No order was placed." in t_ok and KEY not in t_ok and SESSION not in t_ok and SECRET not in t_ok)
c_m, t_m = run_main(["check"], {k: v for k, v in GOOD.items() if k != "BZW_BREEZE_API_KEY"})
c_e, t_e = run_main(["check"], mode="expired")
c_l, t_l = run_main(["check"], mode="leak")
check("'check' with a missing secret, an expired session and a leaking error each stop with 'STOP:' and exit 1, the message is your class's own, and no secret value is ever printed", lambda: c_m == 1 and t_m.startswith("STOP: Missing in secrets.toml: ['BZW_BREEZE_API_KEY']") and c_e == 1 and "STOP: Session key is expired or invalid." in t_e and c_l == 1 and t_l.startswith("STOP: Login failed:")
      and all(s not in t_m + t_e + t_l for s in (KEY, SECRET, SESSION)))
real_make = BF.make
BF.make = lambda: (_ for _ in ()).throw(ValueError(f"surprise containing {SESSION}"))
try:
    c_s, t_s = run_main(["check"])
finally:
    BF.make = real_make
check("AN ERROR THAT IS NOT YOUR CLASS'S OWN (a surprise) is named by its TYPE only, never by its text (the text could hold a secret): 'STOP: ValueError'", lambda: c_s == 1 and t_s == "STOP: ValueError" and SESSION not in t_s)
check("an unknown or missing command prints the usage and exits 1", lambda: run_main([])[0] == 1 and run_main(["bogus"])[0] == 1 and "usage: python scripts/breeze_factory.py check" in run_main([])[1])
r = subprocess.run([sys.executable, str(HERE / "breeze_factory.py")], capture_output=True, text=True, cwd=str(TMP))
check("RUN AS A REAL PROGRAM from another folder: the project root is found by itself (core is importable), the usage is printed and the exit code is 1 - not an import error", lambda: r.returncode == 1 and "usage: python scripts/breeze_factory.py check" in r.stdout and "Traceback" not in r.stderr)
probe_code = "import sys, importlib.util; import breeze_factory; print(importlib.util.find_spec('core') is not None, " + repr(str(ROOT)) + " in sys.path)"
r2 = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True, cwd=str(TMP), env={**os.environ, "PYTHONPATH": str(HERE)})
check("THE FACTORY FINDS THE PROJECT BY ITSELF: imported from another folder with only scripts/ on the path, it puts the project root on the path so that 'core' can be imported (without that, the first login would fail with 'No module named core')", lambda: r2.stdout.strip() == "True True" and "Traceback" not in r2.stderr)
src = (HERE / "breeze_factory.py").read_text(encoding="utf-8")
check("THE FACTORY PLACES NO ORDER, TYPES NOTHING AND PRINTS NO SECRET: no order call, no prompt, no password read, no network library, no print of a secret value, and no database", lambda: all(w not in src for w in ("place_order", "square_off", "input(", "getpass", "requests", "urllib", "http://", "https://", "duckdb", "get_secret", "api_secret", "session_token", "print(client._", "._key", "._secret", "._session")) and [l.strip() for l in src.splitlines() if l.strip().startswith("client = ") and "BreezeClient" in l] == ["client = BreezeClient.from_secrets().connect()"] and "from_secrets(con" not in src)

# ---------------------------------------------------------------- 5. the one-line patcher
PATCHER = HERE / "apply_step32.py"
MINI = '"""mini intraday.py"""\nimport argparse\n\ndef main(argv=None):\n    ap = argparse.ArgumentParser()\n    ap.add_argument("command")\n    ap.add_argument("--client-factory", default=None)\n    ap.add_argument("--force", action="store_true")\n    return ap.parse_args(argv)\n'
def make_project(name, text=MINI, crlf=False, factory=True, intraday=True):
    root = folder(name)
    (root / "scripts").mkdir()
    if intraday: (root / "scripts" / "intraday.py").write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    if factory: (root / "scripts" / "breeze_factory.py").write_text("def make(): pass\n")
    return root
def patch(root):
    p = subprocess.run([sys.executable, str(PATCHER), "--root", str(root)], capture_output=True, text=True, cwd=str(root))
    return p.returncode, p.stdout + p.stderr
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
P1 = make_project("p1"); before = md5(P1 / "scripts/intraday.py")
code1, out1 = patch(P1)
new = (P1 / "scripts/intraday.py").read_text().splitlines(); old = MINI.splitlines()
diff = [(a, b) for a, b in zip(old, new) if a != b]
check("THE PATCH CHANGES EXACTLY ONE LINE: the default of --client-factory becomes breeze_factory:make; every other line is byte for byte the same and the line count is unchanged; the result compiles; exit 0", lambda: code1 == 0 and "Changed scripts/intraday.py" in out1 and len(new) == len(old) and diff == [('    ap.add_argument("--client-factory", default=None)', '    ap.add_argument("--client-factory", default="breeze_factory:make")')] and compile("\n".join(new), "x", "exec") is not None)
check("THE BACKUP IS BYTE-IDENTICAL to the original", lambda: [md5(b) for b in (P1 / "data/backups/step32").glob("intraday.py.*.bak")] == [before])
after = md5(P1 / "scripts/intraday.py")
code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', nothing changed, no second backup", lambda: code2 == 0 and "Already applied" in out2 and md5(P1 / "scripts/intraday.py") == after and len(list((P1 / "data/backups/step32").glob("*.bak"))) == 1)
P2 = make_project("p2", crlf=True); code3, _ = patch(P2)
P2u = make_project("p2u"); patch(P2u)
check("WINDOWS LINE ENDINGS: patched, every line ending still CR LF (none bare), and equal to the Unix result once normalised", lambda: code3 == 0 and (P2 / "scripts/intraday.py").read_bytes().count(b"\r\n") == (P2 / "scripts/intraday.py").read_bytes().count(b"\n") and (P2 / "scripts/intraday.py").read_bytes().replace(b"\r\n", b"\n") == (P2u / "scripts/intraday.py").read_bytes())
def refused(name, expect, **kw):
    root = make_project(name, **kw)
    snap = md5(root / "scripts/intraday.py") if (root / "scripts/intraday.py").exists() else None
    code, out = patch(root)
    same = snap is None or md5(root / "scripts/intraday.py") == snap
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and same and not (root / "data/backups/step32").exists()
check("THE REFUSALS CHANGE NOTHING: the line edited by hand, the line twice, a missing scripts/breeze_factory.py and a missing scripts/intraday.py each stop with the reason (and, for the edited line, the way out: --client-factory breeze_factory:make)",
      lambda: refused("r1", "breeze_factory:make", text=MINI.replace('default=None', 'default=""')) and refused("r2", "found 2 times", text=MINI + '    ap.add_argument("--client-factory", default=None)\n') and refused("r3", "breeze_factory.py is not there", factory=False) and refused("r4", "intraday.py was not found", intraday=False))
check("a file that would not compile after the change is refused (an intraday.py that is already broken is not 'repaired' by it)", lambda: refused("r5", "would not be valid Python", text=MINI + "\ndef broken(:\n"))
psrc = PATCHER.read_text(encoding="utf-8")
check("THE PATCHER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets, no database", lambda: all(w not in psrc for w in ("breeze_connect", "BreezeClient", "requests", "urllib", "http://", "https://", "secrets.toml", "duckdb", "place_order")))
print(f"\nAll {passed} checks passed.")
