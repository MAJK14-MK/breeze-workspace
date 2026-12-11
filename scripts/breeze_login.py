"""Step 31: create the logged-in Breeze client the way YOUR project does, for tools that need one (the intraday poller, the probe).

WHY. scripts/intraday.py looked for a login FUNCTION in core/breeze_client.py. Yours has a CLASS, BreezeClient (the error listed: BreezeClient, BreezeError, DailyLimitReached, SessionExpired, settings ...).
This module reads that class's constructor and fills it in from what your project already knows, never guessing between two possibilities:
  1. an explicit  --client-factory module:function   (a function taking no arguments that returns the logged-in client)
  2. a login function in core/breeze_client.py named connect, login, get_client, create_client, make_client or new_client
  3. the BreezeClient class (any class in core/breeze_client.py that has an option_chain method). Each constructor parameter is filled from, in this order:
       - a parameter called settings, config or cfg: the core.settings module itself
       - a parameter whose name has 'session' or 'token' in it: your typed session key (hidden while you type), or the environment variable BREEZE_SESSION_KEY / BREEZE_SESSION_TOKEN
       - the API key and the API secret: a setting of core/settings.py, else a key in .streamlit/secrets.toml, else an environment variable (BREEZE_API_KEY, BREEZE_API_SECRET, or the parameter's own name in capitals)
       - any other parameter that has a default is left at its default
     If two different settings could equally be the API key it STOPS and lists their NAMES (never the values). Secrets are never printed.
     A constructor that needs the session after it is built is also handled: a method called login, connect, set_session, set_session_key, set_session_token, generate_session or authenticate is called with the key.
  4. a classmethod of that class named from_settings, from_env, from_session, login, connect or create, tried only if it can be filled the same way.
When none of that works it prints, for you to paste to me, the constructor's signature and every place your scripts and core call BreezeClient(...) (found by READING the files, never by running them).

  python scripts/breeze_login.py show     what this module found: the constructor, the settings NAMES it could use, candidate login functions, and the call sites. Makes no call.
  python scripts/breeze_login.py check    build the client now (asks for your session key; your class may contact Breeze while building) and say what came back. Places no order.
"""
from __future__ import annotations

import ast
import getpass
import importlib
import inspect
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_NAMES = ("connect", "login", "get_client", "create_client", "make_client", "new_client")
CLASSMETHOD_NAMES = ("from_settings", "from_env", "from_session", "login", "connect", "create")
POST_LOGIN_NAMES = ("login", "connect", "set_session", "set_session_key", "set_session_token", "generate_session", "authenticate")
SETTINGS_PARAMS = ("settings", "config", "cfg")
SESSION_ENV = ("BREEZE_SESSION_KEY", "BREEZE_SESSION_TOKEN", "BREEZE_SESSION")
PROMPT = "Today's Breeze session key (typing is hidden): "
MAX_SITES = 12


class LoginError(Exception):
    """The client could not be created. The message says why and what to do."""


class _Unresolved(Exception):
    """A constructor parameter could not be filled; carries the reason."""


def norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# ================================================================ where the values may come from
def _settings_module():
    try:
        return importlib.import_module("core.settings")
    except Exception:                                                # noqa: BLE001 - no settings module: the other sources are still tried
        return None


def settings_values(mod) -> dict:
    """{name: value} for the public text settings of core/settings.py (names are shown to the user, values never)."""
    out = {}
    for n in dir(mod) if mod is not None else []:
        if n.startswith("_"):
            continue
        v = getattr(mod, n, None)
        if isinstance(v, str) and v.strip():
            out[n] = v
    return out


def _flat_toml(path: Path) -> dict:
    if not path or not Path(path).is_file():
        return {}
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    for modname in ("tomllib", "tomli"):
        try:
            data = importlib.import_module(modname).loads(text)
        except ImportError:
            continue
        except Exception:                                            # noqa: BLE001 - a file the library rejects: use the simple reader
            break
        flat = {}

        def walk(d, pre=""):
            for k, v in d.items():
                if isinstance(v, dict):
                    walk(v, pre + k + ".")
                elif isinstance(v, str) and v.strip():
                    flat[pre + k] = v
        walk(data)
        return flat
    flat, section = {}, ""
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\[([^\]]+)\]$", s)
        if m:
            section = m.group(1).strip() + "."
            continue
        m = re.match(r"^([A-Za-z0-9_.\-\"]+)\s*=\s*(.+)$", s)
        if m and not s.startswith("#"):
            v = m.group(2).strip()
            if v[:1] in "\"'" and v[-1:] == v[:1] and len(v) >= 2:
                v = v[1:-1]
            flat[section + m.group(1).strip('"')] = v
    return flat


def _family(pname: str):
    """'secret', 'key' or None: which kind of credential a constructor parameter asks for."""
    n = norm(pname)
    if "secret" in n:
        return "secret"
    if "session" in n or "token" in n:
        return None
    if n in ("apikey", "appkey", "key", "apiid", "clientid") or n.endswith("apikey"):
        return "key"
    return None


def _score(sname: str, family: str) -> int:
    n = norm(sname.split(".")[-1])
    if family == "secret":
        return 0 if "secret" not in n else (3 if ("api" in n or "breeze" in n) else 2)
    if "secret" in n or "session" in n or "token" in n or "key" not in n:
        return 0
    return 3 if ("api" in n or "breeze" in n) else 2


def find_credential(pname: str, settings: dict, secrets: dict, env: dict):
    """(value, where) for an API key or secret, or raises _Unresolved. Looks at settings, then the secrets file, then the environment; two different candidates at the best level is an error."""
    fam = _family(pname)
    if fam is None:
        raise _Unresolved(f"'{pname}' is not something this tool can fill in")
    for label, source in (("core/settings.py", settings), (".streamlit/secrets.toml", secrets)):
        scored = [(_score(k, fam), k, v) for k, v in source.items()]
        scored = [t for t in scored if t[0] > 0]
        if not scored:
            continue
        best = max(t[0] for t in scored)
        top = [t for t in scored if t[0] == best]
        if len({t[2] for t in top}) > 1:
            raise _Unresolved(f"more than one {label} entry could be the {fam} for '{pname}' ({', '.join(sorted(t[1] for t in top))}); use --client-factory to say which")
        return top[0][2], f"{label}: {top[0][1]}"
    for name in (f"BREEZE_{norm(pname).upper()}", str(pname).upper(), f"BREEZE_API_{'SECRET' if fam == 'secret' else 'KEY'}"):
        if env.get(name):
            return env[name], f"environment: {name}"
    raise _Unresolved(f"no {fam} was found for '{pname}' in core/settings.py, .streamlit/secrets.toml or the environment")


def _session_key(ask, env):
    for n in SESSION_ENV:
        if env.get(n):
            return env[n].strip()
    return (ask(PROMPT) or "").strip()


# ================================================================ a class
def _params(fn) -> list:
    """[(name, has_default)] of a callable's parameters, without self/cls and without *args/**kwargs."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return []
    out = []
    for p in sig.parameters.values():
        if p.name in ("self", "cls") or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        out.append((p.name, p.default is not p.empty))
    return out


def _fill(params, settings_mod, settings, secrets, env, ask):
    """Keyword arguments for a call, or raises _Unresolved. A session key is asked for last and only once."""
    kwargs, used, need_session = {}, [], []
    for name, has_default in params:
        n = norm(name)
        if n in SETTINGS_PARAMS and settings_mod is not None:
            kwargs[name] = settings_mod
            used.append(f"{name}: core.settings")
        elif "session" in n or "token" in n:
            need_session.append(name)
        elif has_default:
            continue
        else:
            value, where = find_credential(name, settings, secrets, env)
            kwargs[name] = value
            used.append(f"{name}: {where}")
    if need_session:
        key = _session_key(ask, env)
        if not key:
            raise _Unresolved("no session key was typed")
        for name in need_session:
            kwargs[name] = key
            used.append(f"{name}: typed session key")
    return kwargs, used


def build_from_class(cls, settings_mod, secrets: dict, env: dict, ask):
    """Construct `cls` from what the project knows. Returns (client, how). Raises _Unresolved when a required parameter can not be filled."""
    settings = settings_values(settings_mod)
    errors = []
    attempts = [("the constructor", cls)]
    for name in CLASSMETHOD_NAMES:
        m = getattr(cls, name, None)
        if callable(m) and inspect.ismethod(m):                      # a classmethod: bound to the class
            attempts.append((f"{cls.__name__}.{name}()", m))
    for label, target in attempts:
        params = _params(target.__init__ if target is cls else target)
        try:
            kwargs, used = _fill(params, settings_mod, settings, secrets, env, ask)
        except _Unresolved as e:
            errors.append(f"{label}: {e}")
            continue
        try:
            client = target(**kwargs)
        except TypeError as e:
            errors.append(f"{label}: {str(e)[:100]}")
            continue
        post = []
        if not any("session" in norm(n) or "token" in norm(n) for n, _ in params):
            for mname in POST_LOGIN_NAMES:
                meth = getattr(client, mname, None)
                if not callable(meth) or mname.startswith("_"):
                    continue
                ps = [p for p in _params(meth) if not p[1]]
                if len(ps) == 0 and mname in ("login", "connect", "authenticate"):
                    meth()
                    post.append(f"{mname}()")
                    break
                if len(ps) == 1 and ("session" in norm(ps[0][0]) or "token" in norm(ps[0][0]) or "session" in norm(mname)):
                    meth(_session_key(ask, env))
                    post.append(f"{mname}(session key)")
                    break
        return client, f"{label}" + (f" ({'; '.join(used)})" if used else "") + (f", then {', '.join(post)}" if post else "")
    raise _Unresolved("; ".join(errors) or "nothing to try")


# ================================================================ reading the project's files (never running them)
def _skip_file(p: Path) -> bool:
    n = p.name.lower()
    return n.startswith("test_") or n in ("breeze_login.py", "intraday.py") or "__pycache__" in p.parts


def find_call_sites(root: Path) -> list:
    """['scripts/x.py:12  client = BreezeClient(...)'] for every place the project's own files call BreezeClient(...). The files are PARSED, never imported or run (the scripts do their work at the top level)."""
    out = []
    root = Path(root)
    for folder in ("scripts", "core", "workspace"):
        base = root / folder
        for p in sorted(base.rglob("*.py")) if base.is_dir() else []:
            if _skip_file(p):
                continue
            try:
                src = p.read_text(encoding="utf-8-sig", errors="replace")
                tree = ast.parse(src)
            except (OSError, SyntaxError, ValueError):
                continue
            lines = src.splitlines()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    f = node.func
                    name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
                    if name == "BreezeClient":
                        text = " ".join(l.strip() for l in lines[node.lineno - 1: getattr(node, "end_lineno", node.lineno)])
                        out.append(f"{p.relative_to(root).as_posix()}:{node.lineno}  {text[:200]}")
    return out[:MAX_SITES]


def find_factory_functions(root: Path) -> list:
    """Functions in core/ that build a BreezeClient and need no arguments: ['core.session:login']. Read from the source, so nothing is run."""
    out = []
    base = Path(root) / "core"
    for p in sorted(base.glob("*.py")) if base.is_dir() else []:
        if p.name == "breeze_client.py" or _skip_file(p):
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            continue
        for fn in tree.body:
            if isinstance(fn, ast.FunctionDef) and not fn.name.startswith("_"):
                req = fn.args.args[: len(fn.args.args) - len(fn.args.defaults)]
                calls = any(isinstance(n, ast.Call) and ((isinstance(n.func, ast.Name) and n.func.id == "BreezeClient") or (isinstance(n.func, ast.Attribute) and n.func.attr == "BreezeClient")) for n in ast.walk(fn))
                if calls and not req:
                    out.append(f"core.{p.stem}:{fn.name}")
    return out


def describe(root: Path, module=None) -> list:
    """Lines that say what this project offers, for the error message and for the 'show' command."""
    lines = []
    if module is not None:
        for n, obj in inspect.getmembers(module, inspect.isclass):
            if getattr(obj, "__module__", None) == getattr(module, "__name__", None) and hasattr(obj, "option_chain"):
                try:
                    lines.append(f"class {n}{inspect.signature(obj.__init__)}".replace("(self, ", "(").replace("(self)", "()"))
                except (TypeError, ValueError):
                    lines.append(f"class {n} (its signature can not be read)")
    for f in find_factory_functions(root):
        lines.append(f"login function that takes no arguments: --client-factory {f}")
    sites = find_call_sites(root)
    lines += [f"called at {s}" for s in sites]
    return lines


# ================================================================ the entry point used by the tools
def _validate(client, error_cls):
    if not hasattr(client, "option_chain"):
        raise error_cls(f"what the login returned ({type(client).__name__}) has no option_chain method, so it is not the Breeze client. Use --client-factory.")
    return client


def resolve_client(spec=None, error_cls=LoginError, root=None, ask=None, env=None):
    """The logged-in client. `spec` is --client-factory module:function. `error_cls` is the caller's own error type, so its messages and handling stay the same."""
    root = Path(root) if root else ROOT
    ask = ask or getpass.getpass
    env = os.environ if env is None else env
    if spec:
        if ":" not in spec:
            raise error_cls("--client-factory must look like module:function, for example core.breeze_client:connect")
        mod, fn = spec.split(":", 1)
        try:
            fn_obj = getattr(importlib.import_module(mod), fn)
        except (ImportError, AttributeError) as e:
            raise error_cls(f"--client-factory {spec} could not be loaded ({type(e).__name__}: {str(e)[:100]}).")
        return _validate(_call_plain(fn_obj, error_cls), error_cls)
    try:
        bc = importlib.import_module("core.breeze_client")
    except ImportError as e:
        raise error_cls(f"core/breeze_client.py could not be imported ({e}). Run this from the project, in the environment your other scripts use.")
    fn_obj = next((getattr(bc, n) for n in CLIENT_NAMES if callable(getattr(bc, n, None))), None)
    if fn_obj is not None:
        return _validate(_call_plain(fn_obj, error_cls), error_cls)
    classes = [obj for _, obj in inspect.getmembers(bc, inspect.isclass) if getattr(obj, "__module__", None) == bc.__name__ and hasattr(obj, "option_chain")]
    classes.sort(key=lambda c: (c.__name__ != "BreezeClient", c.__name__))
    problems = []
    for cls in classes:
        try:
            client, how = build_from_class(cls, _settings_module(), _flat_toml(root / ".streamlit" / "secrets.toml"), env, ask)
        except _Unresolved as e:
            problems.append(f"{cls.__name__}: {e}")
            continue
        return _validate(client, error_cls)
    names = ", ".join(n for n in dir(bc) if not n.startswith("_")) or "(nothing)"
    msg = "this tool could not find your login in core/breeze_client.py. It offers: " + names + ". Run it again with  --client-factory core.breeze_client:<the function that logs in and returns the client>"
    if problems:
        msg += "\nThe class could not be built by itself: " + " | ".join(problems)
    found = describe(root, bc)
    if found:
        msg += "\nHow your project is set up (paste this to me):\n  " + "\n  ".join(found)
    raise error_cls(msg)


def _call_plain(fn_obj, error_cls):
    try:
        return fn_obj()
    except TypeError as e:
        sig = ""
        try:
            sig = " (it is " + fn_obj.__name__ + str(inspect.signature(fn_obj)) + ")"
        except (TypeError, ValueError):
            pass
        raise error_cls(f"the login function needs arguments this tool does not know{sig}: {str(e)[:100]}. Point --client-factory at a function that takes none.")


# ================================================================ the command line
def main(argv=None, out=print, ask=None, env=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else "show"
    root = ROOT
    if cmd == "show":
        try:
            bc = importlib.import_module("core.breeze_client")
        except ImportError as e:
            out(f"core/breeze_client.py could not be imported ({e}). Run this from the project, in the environment your other scripts use.")
            return 1
        out("What this project offers for creating the client:")
        for l in describe(root, bc) or ["(nothing found)"]:
            out("  " + l)
        sv = settings_values(_settings_module())
        out("\ncore/settings.py text settings (NAMES only, never values): " + (", ".join(sorted(sv)) or "(none)"))
        flat = _flat_toml(root / ".streamlit" / "secrets.toml")
        out(".streamlit/secrets.toml keys (names only): " + (", ".join(sorted(flat)) or "(none or no file)"))
        return 0
    if cmd == "check":
        try:
            client = resolve_client(None, LoginError, root=root, ask=ask, env=env)
        except LoginError as e:
            out("STOP: " + str(e))
            return 1
        except Exception as e:                                       # noqa: BLE001 - the project's own login failed (wrong key, no network)
            out(f"STOP: the login failed ({type(e).__name__}: {str(e)[:120]}).")
            return 1
        out(f"OK: a {type(client).__name__} was created and has option_chain. No order was placed.")
        return 0
    out("usage: python scripts/breeze_login.py show | check")
    return 1


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
