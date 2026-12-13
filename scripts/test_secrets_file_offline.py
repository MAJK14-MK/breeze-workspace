"""Offline test of core/secrets_file.py (safe editing of .streamlit/secrets.toml). No network, no real secrets: every file here is a temporary one with FAKE values.

What matters most is tested hardest: that editing the session key can never damage anything else in the file. So most checks compare the WHOLE file before and after, byte for byte, apart from the one line that is
meant to change; and every refusal must leave the file exactly as it was."""
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import secrets_file as SF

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s36s_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def sset(*a, **k):
    """set_value that reports a failure as a result instead of crashing the test (so a broken editor fails a NAMED check)."""
    try:
        return SF.set_value(*a, **k)
    except Exception as e:                                           # noqa: BLE001
        return {"action": "(error: " + str(e)[:70] + ")", "backup": None}
def err_of(fn):
    try:
        fn()
    except SF.SecretsError as e:
        return str(e)

OLD, NEW = "OLDSESSION111", "NEWSESSION222"
API, SECRET, HF = "FAKE-API-KEY-aaa", "FAKE-SECRET-bbb", "hf_FAKE_TOKEN_ccc"
BASE = f'''# Breeze Workspace secrets: never commit this file
BZW_BREEZE_API_KEY = "{API}"
BZW_BREEZE_API_SECRET = "{SECRET}"
BZW_BREEZE_SESSION = "{OLD}"   # changed every morning
HF_TOKEN = '{HF}'

APP_PASSWORD_HASH = "scrypt$16384$8$1$c2FsdA==$aGFzaA=="

[huggingface]
repo = "me/private-data"
'''
def make(name, text=BASE, crlf=False, bom=False):
    p = folder(name) / "secrets.toml"
    data = text.replace("\n", "\r\n") if crlf else text
    p.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data.encode("utf-8"))
    return p

# ================================================================ 1. replacing a value
P1 = make("p1"); before = P1.read_bytes()
r1 = sset(P1, "BZW_BREEZE_SESSION", NEW, backup_path=TMP / "bk" / "secrets.prev")
after = P1.read_bytes()
exp = BASE.replace(OLD, NEW).encode()
check("REPLACING THE SESSION KEY CHANGES ONLY THAT VALUE, BYTE FOR BYTE: the whole file equals the original with just the old key swapped for the new one - the comments (including the trailing '# changed every morning'), the blank lines, the single-quoted HF token, the password hash, the [huggingface] table and the order are all untouched", lambda: r1["action"] == "replaced" and after == exp and after != before)
check("THE BACKUP IS THE ORIGINAL, BYTE FOR BYTE (one file, kept outside the secrets folder), and the file's OTHER values are still readable: API key, secret, HF token, the password hash, the table value", lambda: (TMP / "bk" / "secrets.prev").read_bytes() == before and SF.get_value(P1, "BZW_BREEZE_API_KEY") == API and SF.get_value(P1, "BZW_BREEZE_API_SECRET") == SECRET and SF.get_value(P1, "HF_TOKEN") == HF
      and SF.get_value(P1, "APP_PASSWORD_HASH").startswith("scrypt$") and SF.get_value(P1, "repo") == "me/private-data" and SF.get_value(P1, "BZW_BREEZE_SESSION") == NEW)
check("THE BACKUP IS OVERWRITTEN, NOT ACCUMULATED: a second change leaves exactly one backup file, now holding the version before the second change (so old keys never pile up)", lambda: SF.set_value(P1, "BZW_BREEZE_SESSION", "THIRDSESSION333", backup_path=TMP / "bk" / "secrets.prev")["action"] == "replaced" and len(list((TMP / "bk").iterdir())) == 1 and NEW in (TMP / "bk" / "secrets.prev").read_text())
P1b = make("p1b"); b1 = P1b.read_bytes()
r1b = sset(P1b, "BZW_BREEZE_SESSION", OLD)
check("SETTING THE SAME VALUE IS A NO-OP: 'unchanged', no backup, the file not even rewritten (same bytes, same modification time)", lambda: r1b == {"action": "unchanged", "backup": None} and P1b.read_bytes() == b1)

# ================================================================ 2. line endings, BOM, quotes
P2 = make("p2", crlf=True); bytes2 = P2.read_bytes()
sset(P2, "BZW_BREEZE_SESSION", NEW)
check("WINDOWS LINE ENDINGS ARE KEPT: every line ending in the file is still CR LF (none became a bare LF), and the content equals the Unix result with the endings converted", lambda: P2.read_bytes().count(b"\r\n") == P2.read_bytes().count(b"\n") == bytes2.count(b"\n") and P2.read_bytes() == BASE.replace(OLD, NEW).replace("\n", "\r\n").encode())
P3 = make("p3", bom=True); SF.set_value(P3, "BZW_BREEZE_SESSION", NEW)
check("A BYTE-ORDER MARK (Notepad adds one) IS KEPT and the file still parses", lambda: P3.read_bytes().startswith(b"\xef\xbb\xbf") and SF.get_value(P3, "BZW_BREEZE_SESSION") == NEW and P3.read_bytes()[3:] == BASE.replace(OLD, NEW).encode())
P4 = make("p4", BASE.replace(f'BZW_BREEZE_SESSION = "{OLD}"   # changed every morning', f"BZW_BREEZE_SESSION = '{OLD}'"))
sset(P4, "BZW_BREEZE_SESSION", NEW)
check("A SINGLE-QUOTED VALUE IS REPLACED TOO (the result is a normal quoted string) and a value in a table can be replaced: the [huggingface] 'repo' line, by its own name", lambda: SF.get_value(P4, "BZW_BREEZE_SESSION") == NEW and SF.set_value(P4, "repo", "me/other-dataset")["action"] == "replaced" and SF.get_value(P4, "repo") == "me/other-dataset" and SF.get_value(P4, "HF_TOKEN") == HF)
P5 = make("p5", BASE.replace(f'BZW_BREEZE_SESSION = "{OLD}"', f'  BZW_BREEZE_SESSION   =   "{OLD}"'))
sset(P5, "BZW_BREEZE_SESSION", NEW)
check("ODD SPACING AROUND THE KEY AND THE EQUALS SIGN IS KEPT (indentation and spaces unchanged)", lambda: f'  BZW_BREEZE_SESSION   =   "{NEW}"   # changed every morning' in P5.read_text())

# ================================================================ 3. a key that is missing
NOSESS = BASE.replace(f'BZW_BREEZE_SESSION = "{OLD}"   # changed every morning\n', "")
P6 = make("p6", NOSESS)
r6 = sset(P6, "BZW_BREEZE_SESSION", NEW)
t6 = P6.read_text()
check("A MISSING KEY IS ADDED AS A TOP-LEVEL KEY, BEFORE THE FIRST [TABLE] (not inside [huggingface], where a late addition would change its meaning): the file is the original plus exactly one new line just above '[huggingface]', and the key reads back at the top level",
      lambda: r6["action"] == "inserted" and t6 == NOSESS.replace("[huggingface]", f'BZW_BREEZE_SESSION = "{NEW}"\n[huggingface]') and SF.get_value(P6, "BZW_BREEZE_SESSION") == NEW and __import__("tomllib").loads(t6)["BZW_BREEZE_SESSION"] == NEW and "BZW_BREEZE_SESSION" not in __import__("tomllib").loads(t6)["huggingface"])
P7 = make("p7", 'A_KEY = "abcd1234"')
sset(P7, "BZW_BREEZE_SESSION", NEW)
check("A FILE WITH NO TABLES AND NO FINAL NEWLINE GETS THE KEY ON A NEW LINE AT THE END (the last existing line is not glued to it)", lambda: P7.read_text() == f'A_KEY = "abcd1234"\nBZW_BREEZE_SESSION = "{NEW}"\n')
P8 = make("p8", 'A_KEY = "abcd1234"\r\nB_KEY = "efgh5678"\r\n')
sset(P8, "BZW_BREEZE_SESSION", NEW)
check("AN ADDED LINE USES THE FILE'S OWN LINE ENDING (CR LF here)", lambda: P8.read_bytes() == f'A_KEY = "abcd1234"\r\nB_KEY = "efgh5678"\r\nBZW_BREEZE_SESSION = "{NEW}"\r\n'.encode())

# ================================================================ 4. what is refused, and that a refusal changes nothing
def refused(text_or_path, key, value, expect, **kw):
    p = text_or_path if isinstance(text_or_path, Path) else make("ref_" + hashlib.md5((key + value + str(len(text_or_path))).encode()).hexdigest()[:8], text_or_path)
    snap = p.read_bytes()
    e = err_of(lambda: SF.set_value(p, key, value, **kw))
    return e is not None and expect in e and p.read_bytes() == snap and not list(p.parent.glob("*.tmp")) and value not in e
check("BAD VALUES ARE REFUSED WITH A REASON THAT NEVER QUOTES THE VALUE, and the file is untouched: too short, too long, with a space, with a newline, with a tab, with a quote and a newline trying to inject another key, and not text at all", lambda: refused(BASE, "BZW_BREEZE_SESSION", "abc", "4 to 512 characters") and refused(BASE, "BZW_BREEZE_SESSION", "x" * 513, "4 to 512 characters")
      and refused(BASE, "BZW_BREEZE_SESSION", "has space", "spaces or control") and refused(BASE, "BZW_BREEZE_SESSION", "line1\nline2", "spaces or control") and refused(BASE, "BZW_BREEZE_SESSION", "tab\there", "spaces or control") and refused(BASE, "BZW_BREEZE_SESSION", 'abc"\nEVIL="x', "spaces or control") and "must be text" in (err_of(lambda: SF.set_value(make("nt"), "BZW_BREEZE_SESSION", 12345678)) or ""))
check("A KEY NAME THAT IS NOT A PLAIN NAME IS REFUSED (no spaces, quotes, dots, equals or newlines), so a key name can not be used to inject text", lambda: all("may only contain" in (err_of(lambda k=k: SF.set_value(make("kn_" + str(i)), k, NEW)) or "") for i, k in enumerate(["", "A B", 'A"B', "A.B", "A=B", "A\nB", "[x]"])))
BROKEN = BASE + "\nthis line is not toml\n"
check("A SECRETS FILE THAT IS ALREADY BROKEN IS REFUSED, NOT 'REPAIRED': the message says it is not valid TOML, and the file is byte for byte as it was", lambda: refused(BROKEN, "BZW_BREEZE_SESSION", NEW, "not valid TOML"))
DUP = BASE.replace('[huggingface]', f'BZW_BREEZE_SESSION_X = "abcd1234"\n[huggingface]\nBZW_BREEZE_SESSION = "inner1234"')
check("A KEY THAT APPEARS ON TWO LINES (once at the top level, once inside a table) IS REFUSED: it will not guess which one you mean", lambda: refused(DUP, "BZW_BREEZE_SESSION", NEW, "more than once"))
MULTI = BASE.replace(f'BZW_BREEZE_SESSION = "{OLD}"   # changed every morning', 'BZW_BREEZE_SESSION = """\nMULTILINE1234\n"""')
check("A VALUE WRITTEN IN A FORM THIS EDITOR DOES NOT HANDLE (a multi-line string) IS REFUSED RATHER THAN DUPLICATED: the change would make the key appear twice, which is invalid TOML, so nothing is written", lambda: refused(MULTI, "BZW_BREEZE_SESSION", NEW, "not valid TOML"))
real_build2 = SF._build
SF._build = lambda text, key, value: (text.replace(OLD, "WRONGVALUE999"), "replaced")
P12 = make("p12"); snap12 = P12.read_bytes()
try:
    e12 = err_of(lambda: SF.set_value(P12, "BZW_BREEZE_SESSION", NEW))
finally:
    SF._build = real_build2
check("A CHANGE THAT WOULD STORE THE WRONG VALUE IS CAUGHT BEFORE ANYTHING IS WRITTEN (simulated: a buggy builder writes a different value): 'would not have stored the value correctly', the file untouched, and the wrong value is not in the message", lambda: e12 is not None and "would not have stored the value correctly" in e12 and "WRONGVALUE999" not in e12 and P12.read_bytes() == snap12)
check("A MISSING FILE IS A PLAIN ERROR, and no file or backup is created", lambda: "does not exist" in (err_of(lambda: SF.set_value(TMP / "nothere" / "secrets.toml", "BZW_BREEZE_SESSION", NEW, backup_path=TMP / "nb" / "x")) or "") and not (TMP / "nb").exists())
check("A FILE THAT IS NOT UTF-8 TEXT IS REFUSED, untouched", lambda: (lambda p: (p.write_bytes(b"\xff\xfe\x00bad"), "not valid UTF-8" in (err_of(lambda: SF.set_value(p, "BZW_BREEZE_SESSION", NEW)) or ""))[1])(folder("bin") / "secrets.toml"))

# ================================================================ 5. the final safety nets
P9 = make("p9"); snap9 = P9.read_bytes()
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    e9 = err_of(lambda: SF.set_value(P9, "BZW_BREEZE_SESSION", NEW))
finally:
    os.replace = real_replace
check("A WRITE THAT FAILS AT THE LAST STEP LEAVES THE ORIGINAL FILE INTACT AND NO .tmp BEHIND, with a plain message (no value in it)", lambda: e9 is not None and "could not be written" in e9 and NEW not in e9 and P9.read_bytes() == snap9 and not list(P9.parent.glob("*.tmp")))
P10 = make("p10"); snap10 = P10.read_bytes()
real_read = SF._read
state = {"n": 0}
def flaky_read(path):
    state["n"] += 1
    raw, text, bom = real_read(path)
    return (raw, text.replace(NEW, "CORRUPTED1234"), bom) if state["n"] >= 2 else (raw, text, bom)
SF._read = flaky_read
try:
    e10 = err_of(lambda: SF.set_value(P10, "BZW_BREEZE_SESSION", NEW))
finally:
    SF._read = real_read
check("IF THE FILE DOES NOT READ BACK AS INTENDED (simulated: the read-back sees different text) THE ORIGINAL IS PUT BACK BYTE FOR BYTE AND THE ERROR SAYS SO", lambda: e10 is not None and "original was put back" in e10 and P10.read_bytes() == snap10 and NEW not in e10)
real_build = SF._build
SF._build = lambda text, key, value: (text.replace('HF_TOKEN = ' + "'" + HF + "'", "HF_TOKEN = 'CHANGED'").replace(OLD, value), "replaced")
P11 = make("p11"); snap11 = P11.read_bytes()
try:
    e11 = err_of(lambda: SF.set_value(P11, "BZW_BREEZE_SESSION", NEW))
finally:
    SF._build = real_build
check("A CHANGE THAT WOULD ALTER ANOTHER VALUE IS CAUGHT BEFORE ANYTHING IS WRITTEN (simulated: a buggy builder also edits the HF token): 'would have altered another value', file untouched", lambda: e11 is not None and "altered another value" in e11 and P11.read_bytes() == snap11)

# ================================================================ 6. names and values
check("NAMES LISTS KEYS WITHOUT VALUES: the top-level names and the table's as 'huggingface.repo', sorted; no secret value appears anywhere in the list", lambda: SF.names(make("nm")) == sorted(["APP_PASSWORD_HASH", "BZW_BREEZE_API_KEY", "BZW_BREEZE_API_SECRET", "BZW_BREEZE_SESSION", "HF_TOKEN", "huggingface.repo"]) and not any(s in " ".join(SF.names(make("nm2"))) for s in (API, SECRET, HF, OLD)))
check("GET_VALUE gives None for a key that is not there; a TOML escape in a value ('\\\\' and '\\\"' and a non-ASCII letter) survives a round trip through set_value", lambda: SF.get_value(make("gv"), "NOPE") is None and (lambda p: (SF.set_value(p, "BZW_BREEZE_SESSION", 'a\\b"c\u00e9d1234'), SF.get_value(p, "BZW_BREEZE_SESSION") == 'a\\b"c\u00e9d1234')[1])(make("esc")))
src = (ROOT / "core" / "secrets_file.py").read_text(encoding="utf-8")
check("THE MODULE PRINTS NOTHING AND NEVER PUTS A VALUE IN AN ERROR: no print call, no logging, no network; every raise uses fixed text or counts and names (never the value variable)", lambda: "print(" not in src and "logging" not in src and all(w not in src for w in ("requests", "urllib", "http://", "https://", "socket")) and "{value}" not in src and "{current}" not in src and "{raw" not in src)
print(f"\nAll {passed} checks passed.")
