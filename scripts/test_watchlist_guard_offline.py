"""Offline test of core/watchlist_guard.py and scripts/watchlist_tools.py (safety copies of the watchlists file). No network, no Breeze, no database; every file is a temporary one.

The guard works on bytes only, so the test needs no knowledge of the real file's layout: it uses a plausible one ({"active": ..., "lists": {name: [symbols]}}) and a deliberately odd one to prove the guard does not
depend on it. What matters most is that NOTHING can be lost: a copy is made before every change, the newest 40 are kept, a restore saves the current file first, and every failure leaves the file untouched."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(Path(__file__).resolve().parent))
from core import watchlist_guard as G
import watchlist_tools as T

_write_text_original = Path.write_text
def _write_text_lf(self, data, encoding="utf-8", errors=None, newline=None):
    """This test compares file sizes and bytes, so every file it writes uses plain \\n line ends on every system (Windows would otherwise turn each newline into two bytes)."""
    return _write_text_original(self, data, encoding=encoding, errors=errors, newline="\n")
Path.write_text = _write_text_lf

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s37g_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
def lists_json(**lists): return json.dumps({"active": next(iter(lists)), "lists": lists}, indent=1)
def err_of(fn):
    try:
        fn()
    except G.GuardError as e:
        return str(e)
    except Exception as e:                                           # noqa: BLE001 - a guard that crashes must FAIL a named check, not crash the test
        return f"(crashed: {type(e).__name__})"
def at(i): return datetime(2026, 12, 13, 10, 0, 0) + timedelta(minutes=i)
V1 = lists_json(Default=["NIFTY", "TCS"], Banks=["HDFCBANK", "SBIN"])
V2 = lists_json(Default=["NIFTY", "TCS", "INFY"], Banks=["HDFCBANK", "SBIN"])

# ================================================================ 1. making copies
D = folder("a"); P = D / "workspace" / "watchlists.json"; P.parent.mkdir(parents=True); P.write_text(V1)
c1 = G.backup(P, now=at(0))
check("A COPY IS MADE BEFORE A CHANGE: data/workspace/watchlist_backups/watchlists_<date>_<time>_<microseconds>.json, byte for byte the file as it was; the original is untouched", lambda: c1 is not None and c1.parent == P.parent / "watchlist_backups" and c1.name == "watchlists_20261213_100000_000000.json" and c1.read_bytes() == P.read_bytes() and P.read_text() == V1)
check("AN IDENTICAL COPY IS NOT MADE TWICE (the newest copy already is the file): None, and still one copy; after a real change another copy IS made", lambda: G.backup(P, now=at(1)) is None and len(G.list_backups(P)) == 1 and (P.write_text(V2), G.backup(P, now=at(2)) is not None)[1] and len(G.list_backups(P)) == 2)
check("COPIES ARE LISTED NEWEST FIRST and each one's content is the version it was taken from (the newest holds V2, the older V1)", lambda: [c.name for c in G.list_backups(P)] == sorted([c.name for c in G.list_backups(P)], reverse=True) and G.list_backups(P)[0].read_text() == V2 and G.list_backups(P)[1].read_text() == V1)
D2 = folder("b"); P2 = D2 / "watchlists.json"
check("NO FILE, AN EMPTY FILE AND A FILE OF ONLY SPACES GIVE NO COPY (nothing to protect) and create no folder", lambda: G.backup(P2) is None and (P2.write_text(""), G.backup(P2) is None)[1] and (P2.write_text("  \n "), G.backup(P2) is None)[1] and not (D2 / G.BACKUP_DIRNAME).exists())
D3 = folder("c"); P3 = D3 / "watchlists.json"
for i in range(45):
    P3.write_text(lists_json(Default=["NIFTY"] * (i % 3 + 1), Extra=[str(i)]))
    G.backup(P3, now=at(i))
copies3 = G.list_backups(P3)
check("ONLY THE NEWEST 40 COPIES ARE KEPT: after 45 different versions there are exactly 40, they are the 40 most recent (the oldest five are gone), and `keep` can be changed (keep 3 leaves 3)", lambda: len(copies3) == 40 and copies3[0].name.startswith("watchlists_20261213_104400") and copies3[-1].name.startswith("watchlists_20261213_100500") and (P3.write_text(lists_json(Default=["X"])), G.backup(P3, keep=3, now=at(60)), len(G.list_backups(P3)) == 3)[2])
check("THE GUARD DOES NOT DEPEND ON THE FILE'S LAYOUT: an odd file (a bare list, non-ASCII text, a BOM) is copied byte for byte all the same", lambda: (lambda p: (p.write_bytes(b"\xef\xbb\xbf" + json.dumps(["a", "\u00e9\u00fc"], ensure_ascii=False).encode("utf-8")), (lambda c: c is not None and c.read_bytes() == p.read_bytes())(G.backup(p)))[1])(folder("odd") / "watchlists.json"))

# ================================================================ 2. restoring
D4 = folder("d"); P4 = D4 / "watchlists.json"
P4.write_text(V1); G.backup(P4, now=at(0)); P4.write_text(V2); G.backup(P4, now=at(1)); P4.write_text(lists_json(Default=["NIFTY"]))        # the user's latest state: V3, never copied yet
oldest = G.list_backups(P4)[-1].name
src = G.restore(P4, oldest, now=at(2))
check("RESTORE PUTS A COPY BACK AND SAVES THE CURRENT FILE FIRST: the file is V1 again; the version that was about to be overwritten (V3) is now in a safety copy, so a restore can itself be undone", lambda: src.name == oldest and P4.read_text() == V1 and any(c.read_text() == lists_json(Default=["NIFTY"]) for c in G.list_backups(P4)))
check("...and the restore went through a temporary file (no .tmp is left behind)", lambda: not list(D4.rglob("*.tmp")))
snap4 = md5(P4)
bad = {"traversal": "../watchlists.json", "other": "notes.txt", "absolute": str(D4 / "watchlists.json"), "empty": "", "none": None, "pattern": "watchlists_2026.json"}
errs = {k: err_of(lambda v=v: G.restore(P4, v)) for k, v in bad.items()}
check("A NAME THAT IS NOT A COPY'S IS REFUSED (a path with .., another file, an absolute path, nothing, a near miss) WITH A PLAIN MESSAGE, AND THE FILE IS UNTOUCHED: nothing outside the copies folder can ever be read or written through a restore", lambda: all(v == "that is not the name of a saved version." for v in errs.values()) and md5(P4) == snap4)
check("A COPY THAT HAS GONE IS REFUSED ('no longer exists')", lambda: err_of(lambda: G.restore(P4, "watchlists_20200101_000000_000000.json")) == "that saved version no longer exists." and md5(P4) == snap4)
junk = G.backup_dir(P4) / "watchlists_20261213_235959_000000.json"; junk.write_bytes(b"this is not json {{{")
junk2 = G.backup_dir(P4) / "watchlists_20261213_235958_000000.json"; junk2.write_bytes(b'"\xff"')              # bytes that are not UTF-8 text but would be valid JSON if read as another encoding
n_before_junk = len(G.list_backups(P4))
check("A COPY THAT IS NOT READABLE JSON IS NEVER RESTORED (it would replace a good file with garbage): refused, the file untouched, and no copy of the current file was made for nothing - both for text that is not JSON and for bytes that are not valid UTF-8 text (which an encoding-blind reader would accept)", lambda: err_of(lambda: G.restore(P4, junk.name)) == "that saved version is not readable, so nothing was restored." and err_of(lambda: G.restore(P4, junk2.name)) == "that saved version is not readable, so nothing was restored." and md5(P4) == snap4 and len(G.list_backups(P4)) == n_before_junk)
D4d = folder("d2"); P4d = D4d / "watchlists.json"
P4d.write_text(V1); G.backup(P4d, now=at(0)); P4d.write_text(V2); G.backup(P4d, now=at(1))                    # the newest copy (V2) is identical to the file, so a restore skips its safety-copy step and ITS OWN write is the step that fails
oldest_d = G.list_backups(P4d)[-1].name
snap_d = md5(P4d)
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        G.restore(P4d, oldest_d); e_disk = None
    except OSError as e:
        e_disk = str(e)
finally:
    os.replace = real_replace
check("A DISK ERROR AT THE RESTORE'S OWN LAST STEP (the swap itself, the safety copy having been skipped as identical) LEAVES THE FILE EXACTLY AS IT WAS (still V2, not the older V1) AND NO .tmp BEHIND - a restore never writes over the file in place", lambda: e_disk == "disk full" and md5(P4d) == snap_d and P4d.read_text() == V2 and not list(D4d.rglob("*.tmp")))

# ================================================================ 3. what the file looks like
S = G.status(P4)
check("STATUS DESCRIBES THE FILE: exists, size, a modified time, valid JSON, each list with its symbol count (Default 2, Banks 2 in V1), and the number of copies (every file in the copies folder with a copy's name counts, the two junk ones included)", lambda: S["exists"] and S["valid_json"] is True and S["lists"] == {"Default": 2, "Banks": 2} and S["size"] == len(V1.encode()) and isinstance(S["modified"], datetime) and S["backups"] == len(G.list_backups(P4)) >= 5)
P5 = folder("e") / "watchlists.json"; P5.write_text("{broken")
S5 = G.status(P5)
check("A DAMAGED FILE IS REPORTED AS NOT READABLE (no lists shown, no crash); a missing file as not existing; a readable file with another layout has valid_json True and no itemised lists", lambda: S5["valid_json"] is False and S5["lists"] is None and G.status(folder("f") / "x.json")["exists"] is False and (lambda p: (p.write_text('["a", "b"]'), G.status(p)["valid_json"] is True and G.status(p)["lists"] is None)[1])(folder("g") / "w.json"))
check("A COPY'S NAME BECOMES A READABLE DATE: 'watchlists_20261213_101530_000123.json' is '13 Dec 2026 10:15:30'; anything else is returned as it is", lambda: G.label("watchlists_20261213_101530_000123.json") == "13 Dec 2026 10:15:30" and G.label("random.txt") == "random.txt" and G.label(None) == "None")

# ---- telling versions apart
D9 = folder("m"); P9 = D9 / "watchlists.json"
P9.write_text(V1); G.backup(P9, now=at(0)); P9.write_text(V2); G.backup(P9, now=at(0) + timedelta(microseconds=5))           # two versions in the very same second
P9.write_text(lists_json(Only=["A"])); G.backup(P9, now=at(0) + timedelta(microseconds=9))
(G.backup_dir(P9) / "watchlists_20261213_100001_000000.json").write_bytes(b"{{not json")
(G.backup_dir(P9) / "watchlists_20261213_100002_000000.json").write_bytes(b'["a", "b"]')
desc = G.describe_backups(P9)
check("EACH COPY IS DESCRIBED AS '<position>. <date and time> \u00b7 <what it holds>' NEWEST FIRST: the three real ones are '3 lists...'-style summaries by hand (V1: 2 lists, 4 symbols; V2: 2 lists, 5 symbols; the last: 1 list, 1 symbol), two versions made in the same second still read differently, a damaged copy says 'not readable', and a readable file of another layout says its size",
      lambda: [n for n, _ in desc] == [c.name for c in G.list_backups(P9)] and desc[0][1] == "1. 13 Dec 2026 10:00:02 \u00b7 " + f"{len(b'[\"a\", \"b\"]'):,} bytes" and desc[1][1] == "2. 13 Dec 2026 10:00:01 \u00b7 not readable" and desc[2][1] == "3. 13 Dec 2026 10:00:00 \u00b7 1 list, 1 symbol" and desc[3][1] == "4. 13 Dec 2026 10:00:00 \u00b7 2 lists, 5 symbols" and desc[4][1] == "5. 13 Dec 2026 10:00:00 \u00b7 2 lists, 4 symbols" and len({t for _, t in desc}) == 5)

# ================================================================ 4. the command line
def run(args, path=None):
    out = []
    code = T.main(list(args) + (["--path", str(path)] if path else []), out=out.append)
    return code, "\n".join(out)
P6 = folder("h") / "workspace" / "watchlists.json"; P6.parent.mkdir(parents=True); P6.write_text(V1)
cs, ts = run(["status"], P6)
check("STATUS SAYS WHERE THE FILE IS, ITS SIZE AND DATE, THAT IT IS READABLE, EACH LIST WITH ITS COUNT AND HOW MANY COPIES; exit 0", lambda: cs == 0 and f"File: {P6}" in ts and "readable" in ts and "NOT READABLE" not in ts and "list 'Default': 2 symbol(s)" in ts and "list 'Banks': 2 symbol(s)" in ts and "Safety copies: 0" in ts)
cb, tb = run(["backup"], P6); cb2, tb2 = run(["backup"], P6); cl, tl = run(["list"], P6)
check("BACKUP SAVES A COPY (named in the message); BACKING UP AGAIN WITHOUT A CHANGE SAYS NOTHING NEEDED DOING; LIST SHOWS THE COPY WITH ITS DATE AND SIZE; all exit 0", lambda: cb == 0 and "Saved a safety copy: watchlists_" in tb and cb2 == 0 and "already identical" in tb2 and cl == 0 and len(tl.splitlines()) == 1 and f"{len(V1.encode()):,} bytes" in tl)
P6.write_text(V2); name6 = tl.split()[0]
cr, tr = run(["restore", name6], P6)
check("RESTORE BY NAME PUTS THE COPY BACK, SAYS THE PREVIOUS FILE WAS SAVED FIRST AND TO RELOAD THE PAGE; the file is V1 again and V2 is now a copy of its own", lambda: cr == 0 and "Restored watchlists_" in tr and "saved as a safety copy first" in tr and P6.read_text() == V1 and any(c.read_text() == V2 for c in G.list_backups(P6)))
check("RESTORE WITHOUT A NAME, WITH A WRONG NAME, AND BACKUP WITH NO FILE ARE PLAIN STOPS (exit 1) THAT SAY WHAT TO DO; list with no copies says one is saved before every change", lambda: run(["restore"], P6)[0] == 1 and "say which copy to restore" in run(["restore"], P6)[1] and run(["restore", "../x"], P6)[0] == 1 and "STOP: that is not the name" in run(["restore", "../x"], P6)[1]
      and run(["backup"], folder("i") / "none.json")[0] == 1 and "no watchlists file" in run(["backup"], folder("i") / "none.json")[1] and "one is saved before every change" in run(["list"], folder("j") / "none.json")[1])
cd, td = run(["status"], P5)
check("A DAMAGED FILE MAKES 'status' EXIT 1 AND TELLS YOU HOW TO RESTORE; a missing file without copies is fine (exit 0) and says it will be created; a missing file WITH copies exits 1 (something deleted it)", lambda: cd == 1 and "NOT READABLE" in td and "restore NAME" in td and run(["status"], folder("k") / "none.json")[0] == 0 and "does not exist yet" in run(["status"], folder("k") / "none.json")[1]
      and (lambda p: (p.parent.mkdir(parents=True), p.write_text(V1), G.backup(p), p.unlink(), run(["status"], p)[0] == 1)[4])(folder("l") / "w" / "watchlists.json"))
os.environ["BZW_WORKSPACE_DATA"] = str(TMP / "envdata")
check("WITHOUT --path IT USES THE SAME FILE THE WORKSPACE USES: <BZW_WORKSPACE_DATA>/workspace/watchlists.json", lambda: T.default_path() == TMP / "envdata" / "workspace" / "watchlists.json")
os.environ.pop("BZW_WORKSPACE_DATA")
src_g = (ROOT / "core" / "watchlist_guard.py").read_text(encoding="utf-8") + (ROOT / "scripts" / "watchlist_tools.py").read_text(encoding="utf-8")
check("THE GUARD AND THE TOOL ONLY READ AND COPY FILES: no Breeze library, no network library, no database, no secrets; nothing is deleted except the oldest copies (one unlink in the pruning, one for the temporary file); every write goes through one atomic replace", lambda: all(w not in src_g for w in ("breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "secrets", "shutil.rmtree", "rmdir", "os.remove")) and src_g.count(".unlink(") == 2 and src_g.count("os.replace(") == 1)
print(f"\nAll {passed} checks passed.")
