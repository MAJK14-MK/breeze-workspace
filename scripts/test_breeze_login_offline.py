"""Offline test of scripts/breeze_login.py. No network, no Breeze, no secrets; every project here is a small synthetic one in a temporary folder with FAKE core modules.

The fakes cover the shapes a BreezeClient class can plausibly have (the real constructor was not visible when this was written): keyword parameters filled from core/settings.py, from .streamlit/secrets.toml
or from the environment; a session key typed at a hidden prompt; a settings object passed in; a login method called after construction; a classmethod; and the cases that must STOP with a plain message
(two different settings that could both be the API key; a parameter nothing can fill; a client with no option_chain). A secret value must never appear in any message."""
import ast
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import breeze_login as BL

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

TMP = Path(tempfile.mkdtemp(prefix="bzw_s31a_"))
SECRET_A, SECRET_B, SESSION = "KEY-VALUE-aaa111", "SECRET-VALUE-bbb222", "SESSION-VALUE-ccc333"
class E(Exception): pass                                              # the caller's own error type (intraday.py's ClientError)
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
class Good:
    def __init__(self, **kw): self.kw = kw
    def option_chain(self, **k): return None
def asker(answers):
    calls = []
    def ask(prompt):
        calls.append(prompt)
        return answers.pop(0) if answers else ""
    ask.calls = calls
    return ask
def install(bc_attrs=None, settings_attrs=None):
    """Put fake core.breeze_client and core.settings into sys.modules; returns a restore function."""
    saved = {k: sys.modules.get(k) for k in ("core.breeze_client", "core.settings")}
    if bc_attrs is not None:
        m = types.ModuleType("core.breeze_client")
        for k, v in bc_attrs.items():
            if isinstance(v, type): v.__module__ = "core.breeze_client"
            setattr(m, k, v)
        sys.modules["core.breeze_client"] = m
    if settings_attrs is not None:
        sm = types.ModuleType("core.settings")
        for k, v in settings_attrs.items(): setattr(sm, k, v)
        sys.modules["core.settings"] = sm
    else:
        sys.modules.pop("core.settings", None)
    def restore():
        for k, v in saved.items():
            if v is None: sys.modules.pop(k, None)
            else: sys.modules[k] = v
    return restore
def run(spec=None, bc=None, settings=None, root=None, answers=(), env=None):
    restore = install(bc, settings)
    ask = asker(list(answers))
    try:
        try:
            return BL.resolve_client(spec, E, root=root or folder("empty_root"), ask=ask, env=env if env is not None else {}), ask, None
        except E as e:
            return None, ask, str(e)
    finally:
        restore()

# ---------------------------------------------------------------- 1. the paths that existed before (the poller's own tests depend on them)
class Client1(Good): pass
def mk_good(): return Client1()
mod_f = types.ModuleType("fakeclientmod"); mod_f.make = mk_good; mod_f.bad = lambda: object(); mod_f.needs_args = lambda key, secret: Client1()
sys.modules["fakeclientmod"] = mod_f
c, _, err = run("fakeclientmod:make")
check("--client-factory module:function: the function is called with no arguments and its client is returned", lambda: isinstance(c, Client1) and err is None)
check("a missing module, a missing function, and a spec without a colon each give the same plain messages as before", lambda: "could not be loaded" in (run("nosuchmodule_zz:f")[2] or "") and "could not be loaded" in (run("fakeclientmod:nosuchfn")[2] or "") and "--client-factory must look like module:function, for example core.breeze_client:connect" == run("fakeclientmod")[2])
e_bad, e_args = run("fakeclientmod:bad")[2], run("fakeclientmod:needs_args")[2]
check("what the login returns must be a Breeze client (an object without option_chain is refused and named); a login function that needs arguments is refused with its signature and the way out", lambda: "has no option_chain method, so it is not the Breeze client. Use --client-factory." in e_bad and "(object)" in e_bad and "(it is <lambda>(key, secret))" in e_args and "takes none" in e_args)
check("WITHOUT --client-factory the usual function names are tried in order: 'login' is found; 'connect' comes before 'login'", lambda: isinstance(run(None, {"login": lambda: Client1()})[0], Client1) and run(None, {"connect": lambda: Client1(), "login": lambda: object()})[2] is None)
e_none = run(None, {"helper_one": 1, "other_thing": 2})[2]
check("with nothing usable the error lists what the module offers ('It offers: helper_one, other_thing') and says to use --client-factory", lambda: "It offers: helper_one, other_thing" in e_none and "--client-factory core.breeze_client:<the function" in e_none)
check("core/breeze_client.py missing is the old plain message", lambda: (lambda r: "core/breeze_client.py could not be imported" in (r or "") and "Run this from the project" in (r or ""))((lambda: (sys.modules.pop("core.breeze_client", None), sys.modules.pop("core", None), run(None, None)[2])[2])()))

# ---------------------------------------------------------------- 2. a BreezeClient CLASS
class A(Good):
    def __init__(self, api_key, api_secret, session_token): super().__init__(api_key=api_key, api_secret=api_secret, session_token=session_token)
S1 = {"BREEZE_API_KEY": SECRET_A, "BREEZE_API_SECRET": SECRET_B, "DB_PATH": "x.duckdb", "COUNT": 3}
c, ask, err = run(None, {"BreezeClient": A, "BreezeError": type("BreezeError", (Exception,), {})}, S1, answers=[SESSION])
check("THE CLASS, filled from core/settings.py: api_key and api_secret come from BREEZE_API_KEY and BREEZE_API_SECRET, the session_token from ONE hidden prompt ('Today's Breeze session key'); the client is created", lambda: err is None and c.kw == {"api_key": SECRET_A, "api_secret": SECRET_B, "session_token": SESSION} and len(ask.calls) == 1 and "session key" in ask.calls[0])
check("a typed key with surrounding spaces is trimmed; an empty answer stops with a plain message (no client is built with an empty key)", lambda: run(None, {"BreezeClient": A}, S1, answers=["  " + SESSION + "  "])[0].kw["session_token"] == SESSION and "no session key was typed" in (run(None, {"BreezeClient": A}, S1, answers=[""])[2] or ""))
c2, ask2, _ = run(None, {"BreezeClient": A}, S1, env={"BREEZE_SESSION_KEY": SESSION})
check("THE SESSION KEY FROM THE ENVIRONMENT (BREEZE_SESSION_KEY) is used without asking, for scheduled runs", lambda: c2.kw["session_token"] == SESSION and ask2.calls == [])
class B(Good):
    def __init__(self, apikey, secret_key, session_key="", pace=3): super().__init__(apikey=apikey, secret_key=secret_key, session_key=session_key, pace=pace)
c3, _, e3 = run(None, {"BreezeClient": B}, S1, answers=[SESSION])
check("OTHER SPELLINGS of the parameters are matched (apikey, secret_key, session_key) and a parameter with a default that is not a session (pace=3) is left alone; a session parameter WITH a default is still asked for", lambda: e3 is None and c3.kw == {"apikey": SECRET_A, "secret_key": SECRET_B, "session_key": SESSION, "pace": 3})
class C(Good):
    def __init__(self, settings): super().__init__(settings=settings)
c4, _, _ = run(None, {"BreezeClient": C}, S1)
check("a parameter called settings (or config, cfg) receives the core.settings MODULE itself, with no prompt", lambda: c4.kw["settings"] is sys.modules.get("core.settings") or hasattr(c4.kw["settings"], "BREEZE_API_KEY"))
class D(Good):
    def __init__(self, api_key, api_secret): super().__init__(api_key=api_key, api_secret=api_secret); self.session = None
    def set_session(self, session_token): self.session = session_token
c5, ask5, e5 = run(None, {"BreezeClient": D}, S1, answers=[SESSION])
check("A CLIENT THAT TAKES THE SESSION AFTER IT IS BUILT (set_session(session_token)) gets the typed key through that method", lambda: e5 is None and c5.session == SESSION and c5.kw["api_key"] == SECRET_A and len(ask5.calls) == 1)
class F(Good):
    def __init__(self, api_key, api_secret): super().__init__(api_key=api_key); self.logged_in = False
    def login(self): self.logged_in = True
c6, ask6, _ = run(None, {"BreezeClient": F}, S1)
check("a login() method with no arguments is simply called", lambda: c6.logged_in is True and ask6.calls == [])
class G(Good):
    def __init__(self, token): super().__init__(token=token)
    @classmethod
    def from_settings(cls, settings): return cls(token="from-settings")
class G2(Good):
    def __init__(self, a, b, c): pass
    @classmethod
    def from_settings(cls, settings): inst = cls.__new__(cls); inst.how = "classmethod"; return inst
c7, _, e7 = run(None, {"BreezeClient": G2}, S1)
check("A CLASSMETHOD is used when the constructor itself can not be filled (G2(a, b, c) has nothing to fill a, b, c from, but from_settings(settings) works)", lambda: e7 is None and c7.how == "classmethod")

# ---------------------------------------------------------------- 3. the cases that must STOP
S_two = {"BREEZE_API_KEY": SECRET_A, "ICICI_API_KEY": "OTHER-KEY-VALUE-zzz999", "BREEZE_API_SECRET": SECRET_B}
c8, _, e8 = run(None, {"BreezeClient": A}, S_two, answers=[SESSION])
check("TWO DIFFERENT SETTINGS THAT COULD BOTH BE THE API KEY stop it: the message lists both NAMES, and no value appears in it", lambda: c8 is None and "BREEZE_API_KEY" in e8 and "ICICI_API_KEY" in e8 and SECRET_A not in e8 and "OTHER-KEY-VALUE" not in e8 and "--client-factory" in e8)
S_same = {"BREEZE_API_KEY": SECRET_A, "API_KEY": SECRET_A, "BREEZE_API_SECRET": SECRET_B}
check("two names holding the SAME value are not ambiguous", lambda: run(None, {"BreezeClient": A}, S_same, answers=[SESSION])[2] is None)
class H(Good):
    def __init__(self, api_key, account_number): pass
e9 = run(None, {"BreezeClient": H}, S1)[2]
check("A PARAMETER NOTHING CAN FILL (account_number) stops it with the class's signature and the reason; secrets are not in the message", lambda: "account_number" in e9 and "class BreezeClient(api_key, account_number)" in e9 and SECRET_A not in e9 and SECRET_B not in e9)
check("with no settings module at all and no environment, the missing API key is named as the reason", lambda: "no key was found" in (run(None, {"BreezeClient": A}, None, answers=[SESSION])[2] or ""))
class NoChain:
    def __init__(self): pass
e_nochain = run(None, {"BreezeClient": NoChain})[2] or ""
check("a class WITHOUT option_chain is never tried as the client class: the error says what the module offers but has no 'could not be built' part and no constructor line", lambda: "It offers: BreezeClient" in e_nochain and "could not be built" not in e_nochain and "class BreezeClient(" not in e_nochain)
class WrongBuild(Good):
    def __init__(self, api_key, api_secret, session_token): raise TypeError("unexpected keyword")
check("a constructor that rejects the arguments is reported (not a traceback), with its message", lambda: "unexpected keyword" in (run(None, {"BreezeClient": WrongBuild}, S1, answers=[SESSION])[2] or ""))
# ---------------------------------------------------------------- 4. secrets.toml and the environment
ROOT1 = folder("root_toml"); (ROOT1 / ".streamlit").mkdir()
(ROOT1 / ".streamlit" / "secrets.toml").write_text(f'[breeze]\napi_key = "{SECRET_A}"\napi_secret = "{SECRET_B}"\n\n[huggingface]\nhf_token = "hf_not_for_breeze"\n', encoding="utf-8")
c10, _, e10 = run(None, {"BreezeClient": A}, {"DB_PATH": "x"}, root=ROOT1, answers=[SESSION])
check("WHEN core/settings.py has no credentials, .streamlit/secrets.toml is used ([breeze] api_key and api_secret), and an hf_token in another section is never mistaken for the Breeze session or key", lambda: e10 is None and c10.kw["api_key"] == SECRET_A and c10.kw["api_secret"] == SECRET_B and c10.kw["session_token"] == SESSION)
c11, _, e11 = run(None, {"BreezeClient": A}, {"DB_PATH": "x"}, env={"BREEZE_API_KEY": SECRET_A, "BREEZE_API_SECRET": SECRET_B}, answers=[SESSION])
check("or the environment (BREEZE_API_KEY, BREEZE_API_SECRET)", lambda: e11 is None and c11.kw["api_key"] == SECRET_A and c11.kw["api_secret"] == SECRET_B)
check("settings win over the secrets file, which wins over the environment", lambda: run(None, {"BreezeClient": A}, {"BREEZE_API_KEY": "S-key", "BREEZE_API_SECRET": "S-sec"}, root=ROOT1, env={"BREEZE_API_KEY": "E-key"}, answers=[SESSION])[0].kw["api_key"] == "S-key"
      and run(None, {"BreezeClient": A}, {"DB_PATH": "x"}, root=ROOT1, env={"BREEZE_API_KEY": "E-key", "BREEZE_API_SECRET": "E-sec"}, answers=[SESSION])[0].kw["api_key"] == SECRET_A)
ROOT_BAD = folder("root_badtoml"); (ROOT_BAD / ".streamlit").mkdir(); (ROOT_BAD / ".streamlit" / "secrets.toml").write_text("this is [not valid toml\n= = =\nbreeze_api_key = 'abc'\n", encoding="utf-8")
check("a secrets file that is not valid TOML is read by the simple line reader as far as possible, never an error", lambda: BL._flat_toml(ROOT_BAD / ".streamlit" / "secrets.toml").get("breeze_api_key") == "abc" and BL._flat_toml(TMP / "nowhere.toml") == {})
check("which settings can fill a parameter (the matching rules): 'api_key' matches BREEZE_API_KEY and not a secret, session or token; 'api_secret' matches only names with 'secret'; names without 'key' never match a key", lambda: BL._family("api_key") == "key" and BL._family("secret_key") == "secret" and BL._family("session_token") is None and BL._family("pace") is None
      and BL._score("BREEZE_API_KEY", "key") == 3 and BL._score("BREEZE_API_SECRET", "key") == 0 and BL._score("SESSION_KEY", "key") == 0 and BL._score("DB_PATH", "key") == 0 and BL._score("BREEZE_API_SECRET", "secret") == 3 and BL._score("OTHER_KEY", "secret") == 0)

# ---------------------------------------------------------------- 5. reading the project's files without running them
ROOT2 = folder("root_scan")
for sub in ("scripts", "core", "workspace"): (ROOT2 / sub).mkdir()
(ROOT2 / "scripts" / "download_history.py").write_text('import sys\nfrom core.breeze_client import BreezeClient\nopen("ran.txt", "w").write("the script was RUN")\nclient = BreezeClient(api_key="a",\n                      api_secret="b", session_token=ask())\n', encoding="utf-8")
(ROOT2 / "scripts" / "test_something.py").write_text("BreezeClient(x)\n", encoding="utf-8")
(ROOT2 / "scripts" / "intraday.py").write_text("BreezeClient(skipped)\n", encoding="utf-8")
(ROOT2 / "scripts" / "broken.py").write_text("def (:\n", encoding="utf-8")
(ROOT2 / "core" / "session.py").write_text("from core.breeze_client import BreezeClient\ndef login():\n    return BreezeClient(settings=1)\ndef login_with(arg):\n    return BreezeClient(arg)\ndef _private():\n    return BreezeClient(1)\n", encoding="utf-8")
def safely(fn, default):
    try:
        return fn()
    except Exception as e:                                           # noqa: BLE001 - a broken scanner must FAIL a named check, not crash the test
        return default
sites = safely(lambda: BL.find_call_sites(ROOT2), ["(the scanner crashed)"])
check("THE CALL SITES ARE FOUND BY READING THE FILES: the script's two-line BreezeClient(...) call (file, line number, and its text on one line) comes first, then the three in core/session.py (every call site is listed, including helpers that need arguments); tests, intraday.py itself and files that do not parse are skipped; and the script was NOT run (no ran.txt)",
      lambda: sites == ['scripts/download_history.py:4  client = BreezeClient(api_key="a", api_secret="b", session_token=ask())', "core/session.py:3  return BreezeClient(settings=1)", "core/session.py:5  return BreezeClient(arg)", "core/session.py:7  return BreezeClient(1)"] and not (ROOT2 / "ran.txt").exists() and not Path("ran.txt").exists())
check("FACTORY FUNCTIONS in core/ that build the client and need no arguments are listed (login), but not one that needs an argument (login_with) or a private one (_private)", lambda: safely(lambda: BL.find_factory_functions(ROOT2), []) == ["core.session:login"])
lines = safely(lambda: BL.describe(ROOT2, sys.modules.get("core.breeze_client") or types.ModuleType("x")), [])
check("the description lines carry the factory hint and the call sites, ready to paste", lambda: any("--client-factory core.session:login" in l for l in lines) and any(l.startswith("called at scripts/download_history.py:4") for l in lines))
e12 = run(None, {"BreezeClient": H}, S1, root=ROOT2)[2]
check("THE STOP MESSAGE GIVES EVERYTHING NEEDED to fix it by hand: the 'It offers' list, the reason the class could not be built, the constructor signature and the call sites, in one paste", lambda: "It offers: BreezeClient" in e12 and "The class could not be built by itself:" in e12 and "class BreezeClient(api_key, account_number)" in e12 and "called at scripts/download_history.py:4" in e12 and "How your project is set up (paste this to me)" in e12)
many = folder("root_many"); (many / "scripts").mkdir()
for i in range(20): (many / "scripts" / f"s{i:02d}.py").write_text("c = BreezeClient(1)\n", encoding="utf-8")
check("at most 12 call sites are listed", lambda: len(BL.find_call_sites(many)) == 12)

# ---------------------------------------------------------------- 6. the command line
def cmd(args, bc=None, settings=None, root=None, answers=(), env=None):
    restore = install(bc, settings)
    out = []
    try:
        BL_root = BL.ROOT
        BL.ROOT = root or folder("cmd_root")
        code = BL.main(args, out=out.append, ask=asker(list(answers)), env=env if env is not None else {})
    finally:
        BL.ROOT = BL_root
        restore()
    return code, "\n".join(out)
cs, ts = cmd(["show"], {"BreezeClient": A}, S1, ROOT2)
check("'show' prints the constructor, the call sites, the settings NAMES (never the values) and the secrets keys' names; exit 0", lambda: cs == 0 and "class BreezeClient(api_key, api_secret, session_token)" in ts and "BREEZE_API_KEY" in ts and SECRET_A not in ts and SECRET_B not in ts and "called at scripts/download_history.py:4" in ts)
cc, tc = cmd(["check"], {"BreezeClient": A}, S1, answers=[SESSION])
check("'check' builds the client, says what came back and that no order was placed (exit 0); the session key never appears in the output", lambda: cc == 0 and "OK: a A was created and has option_chain. No order was placed." in tc and SESSION not in tc)
cc2, tc2 = cmd(["check"], {"BreezeClient": H}, S1)
cc3, tc3 = cmd(["check"], {"BreezeClient": WrongBuild}, S1, answers=[SESSION])
class Boom(Good):
    def __init__(self, api_key, api_secret, session_token): raise RuntimeError("invalid session key")
cc4, tc4 = cmd(["check"], {"BreezeClient": Boom}, S1, answers=[SESSION])
check("'check' with an unfillable class, a refusing constructor, or a login that fails (wrong key) each stop with 'STOP:' and exit 1, never a traceback and never a secret", lambda: cc2 == 1 and tc2.startswith("STOP:") and cc3 == 1 and "STOP:" in tc3 and cc4 == 1 and "the login failed (RuntimeError: invalid session key)" in tc4 and SECRET_A not in tc2 + tc3 + tc4 and SESSION not in tc4)
check("an unknown command prints the usage and exits 1; 'show' without core/breeze_client.py says so plainly", lambda: cmd(["bogus"])[0] == 1 and "usage:" in cmd(["bogus"])[1] and (lambda r: r[0] == 1 and "could not be imported" in r[1])((lambda: (sys.modules.pop("core.breeze_client", None), sys.modules.pop("core", None), cmd(["show"]))[2])()))
src = (HERE / "breeze_login.py").read_text(encoding="utf-8")
check("THE MODULE PLACES NO ORDER AND PRINTS NO SECRET: no order call, no network library, and no print or output of a settings VALUE (only names are ever formatted into a message)", lambda: all(w not in src for w in ("place_order", "square_off", "requests", "urllib", "http://", "https://", "breeze_connect", "BreezeConnect")) and "settings.values()" not in src)
print(f"\nAll {passed} checks passed.")
