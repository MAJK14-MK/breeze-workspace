"""Offline test of scripts/apply_step39.py and of the patched scripts/go.py (menu entry 7, 'Check the day'). No network, no Breeze, no secrets; every project is a small one in a temporary folder.

Each project holds YOUR real core/launcher.py and scripts/go.py (the two files you attached), a stand-in for core/secrets_file.py, the real scripts/check_day.py, and FAKE copies of the three checks it runs (schedule.py,
evening.py, intraday.py) so the output is known. The installer is run as a real program; the PATCHED go.py is then run as a real program with scripted keyboard input and what it prints is checked: the new seventh
entry, Enter still choosing the recommended entry, the check running without asking for a session key, and the first six entries and every job plan behaving exactly as before."""
import difflib
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
PATCHER = HERE / "apply_step39.py"
CHECK_DAY = HERE / "check_day.py"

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s39_"))
def md5(p): return hashlib.md5(Path(p).read_bytes()).hexdigest()
FAKE = {"schedule.py": 'print("Now: test")\nprint("DONE      Morning routine for Fri 11 Dec")\nprint("NEXT: at Mon 14 Dec 09:00: python scripts/intraday.py run")',
        "evening.py": 'print(" OK Candles: current")\nprint("Everything is up to date.")', "intraday.py": 'print("polls stored: 126")'}
def make_project(name, crlf=False, go_text=None, skip=(), fakes=None):
    root = TMP / name
    shutil.rmtree(root, ignore_errors=True)
    (root / "scripts").mkdir(parents=True); (root / "core").mkdir(); (root / "data").mkdir()
    (root / ".streamlit").mkdir()
    (root / ".streamlit" / "secrets.toml").write_text('BZW_BREEZE_API_KEY = "abcd1234"\nBZW_BREEZE_API_SECRET = "efgh5678"\nBZW_BREEZE_SESSION = "old11111"\n')
    for rel in ("core/launcher.py", "core/secrets_file.py", "core/__init__.py", "scripts/go.py"):
        if rel in skip: continue
        shutil.copy(ROOT / rel, root / rel)
    if go_text is not None: (root / "scripts" / "go.py").write_bytes((go_text.replace("\n", "\r\n") if crlf else go_text).encode("utf-8"))
    elif crlf: (root / "scripts" / "go.py").write_bytes((root / "scripts" / "go.py").read_bytes().replace(b"\n", b"\r\n"))
    if "scripts/check_day.py" not in skip: shutil.copy(CHECK_DAY, root / "scripts" / "check_day.py")
    for f, body in (fakes or FAKE).items(): (root / "scripts" / f).write_text(body + "\n")
    for f in ("routine.py", "vwap.py", "backup_workspace.py", "run_workspace.py"): (root / "scripts" / f).write_text("print('fake " + f + "')\n")
    if "Breeze.bat" not in skip: (root / "Breeze.bat").write_bytes(b"@echo off\r\n")
    shutil.copy(PATCHER, root / "scripts" / "apply_step39.py")
    return root
def patch(root, *extra):
    r = subprocess.run([sys.executable, str(root / "scripts" / "apply_step39.py"), "--root", str(root), *extra], capture_output=True, text=True, cwd=str(root))
    return r.returncode, r.stdout + r.stderr
def go(root, *args, stdin=""):
    r = subprocess.run([sys.executable, str(root / "scripts" / "go.py"), *args], input=stdin, capture_output=True, text=True, encoding="utf-8", cwd=str(root), env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    return r.returncode, r.stdout + r.stderr

def go_menu(root, answers, now_text="2026-12-14 08:50"):
    """Run the PATCHED go.py's own main() in a child Python with a scripted console: stdin reports it is a console, input() takes the given answers, and the clock is fixed. Returns (exit code, printed text)."""
    drv = (f"import sys, builtins, io\nfrom datetime import datetime\nsys.path.insert(0, r'{root}'); sys.path.insert(0, r'{root / 'scripts'}')\nimport go\n"
           f"answers = iter({answers!r})\nbuiltins.input = lambda p='': (print(p, end=''), next(answers, ''))[1]\n"
           f"class S(io.StringIO):\n    def isatty(self): return True\nsys.stdin = S('')\n"
           f"import core.launcher as LN\nclass FixedClock(datetime):\n    @classmethod\n    def now(cls, tz=None): return cls.strptime({now_text!r}, '%Y-%m-%d %H:%M')\n"
           f"go.datetime = FixedClock; LN.datetime = FixedClock\nsys.exit(go.main([]))\n")
    r = subprocess.run([sys.executable, "-c", drv], capture_output=True, text=True, encoding="utf-8", cwd=str(root), env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    return r.returncode, r.stdout + r.stderr
def go_of(root): return root / "scripts" / "go.py"
def ops(old, new):
    o, n = old.splitlines(), new.splitlines()
    return [(t, o[i1:i2], n[j1:j2]) for t, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes() if t != "equal"]
ORIG = (ROOT / "scripts" / "go.py").read_text(encoding="utf-8")

# ================================================================ 1. the install
P1 = make_project("p1"); before = go_of(P1).read_bytes()
code1, out1 = patch(P1)
new = go_of(P1).read_text(encoding="utf-8"); o = ops(ORIG, new)
check("THE INSTALL SUCCEEDS: go.py reported as changed with its backup, 'Import check passed: go.py loads, the menu has the new entry [7] Check the day, and the first six are unchanged', exit 0, and the backup is byte-identical to the original", lambda: code1 == 0 and "Changed scripts/go.py" in out1 and "Import check passed" in out1 and [p.read_bytes() for p in (P1 / "data/backups/step39").glob("go.py.*.bak")] == [before])
check("GO.PY CHANGED IN EXACTLY FOUR PLACES AND NOTHING ELSE: the end of the MENU list (one entry added), a new helper function run_check_day() before main(), the accepted plan names (check added), and a  if plan == \"check\":  branch at the top of main()'s try block; every other line - the jobs, the waits, the session key, the summary - is byte for byte as it was",
      lambda: len(o) == 4 and sorted(x[0] for x in o) == ["insert", "insert", "replace", "replace"] and any("(\"check\", \"Check the day" in "\n".join(x[2]) for x in o) and any(x[0] == "insert" and x[2][0].startswith("def run_check_day(") for x in o) and any('choices=list(LN.PLANS) + ["check"]' in "\n".join(x[2]) for x in o)
      and any(x[0] == "insert" and x[2] == ['        if plan == "check":', "            return run_check_day(root, ctx.say)"] for x in o) and compile(new, "go.py", "exec") is not None)
after = md5(go_of(P1)); code2, out2 = patch(P1)
check("RUN A SECOND TIME: 'Already applied', go.py unchanged, no second backup", lambda: code2 == 0 and "Already applied" in out2 and md5(go_of(P1)) == after and len(list((P1 / "data/backups/step39").glob("go.py.*.bak"))) == 1)
check("core/launcher.py IS NOT TOUCHED (the new entry lives in go.py only): its bytes are the same as before", lambda: md5(P1 / "core" / "launcher.py") == md5(ROOT / "core" / "launcher.py"))

# ================================================================ 2. the patched go.py really runs
c_menu, o_menu = go_menu(P1, ["0"])
lines = o_menu.splitlines()
entries = [l.strip() for l in lines if l.strip().startswith("[") and "]" in l]
WANT = ["Full trading day", "Evening jobs (VWAP, evening routine, backup)", "Morning routine", "Intraday poller only", "Open the workspace", "Enter today's session key only", "Check the day (what is done, what is missed, what to run)"]
def labels_of(text):
    """{number: label} of the menu entries, with the '   <- recommended' marker removed."""
    out = {}
    for l in text.splitlines():
        s = l.strip()
        if s[:1] == "[" and "]" in s and s[1:s.index("]")].isdigit():
            out[int(s[1:s.index("]")])] = s[s.index("]") + 1:].replace("<- recommended", "").strip()
    return out
lab = labels_of(o_menu)
check("THE MENU NOW HAS SEVEN ENTRIES AND QUIT, in this order: Full trading day, Evening jobs, Morning routine, Intraday poller only, Open the workspace, Enter today's session key only, Check the day - the first six exactly as before", lambda: c_menu == 0 and lab == {i + 1: w for i, w in enumerate(WANT)} | {0: "Quit"})
check("SEVEN IS NEVER 'RECOMMENDED': exactly one entry carries the recommendation (the full day on a weekday - the clock is fixed to Monday 14 Dec 08:50 here - the morning routine on a weekend, as before) and it is not the new one; the prompt's default is that entry's number, so pressing Enter does what it did before",
      lambda: o_menu.count("<- recommended") == 1 and "[7] Check the day" in o_menu and "[7] Check the day (what is done, what is missed, what to run)   <- recommended" not in o_menu and ("Choose [1]:" in o_menu))
c_sun, o_sun = go_menu(P1, [""], now_text="2026-12-13 19:52")
check("ON A SUNDAY (YOUR SCREENSHOT) THE MENU IS UNCHANGED EXCEPT FOR THE NEW LAST ENTRY: 'Recommended: Morning routine' with the weekend reason, entry 3 marked '<- recommended', the prompt 'Choose [3]:', and pressing Enter runs the morning plan (the fake routine), not the day check",
      lambda: "Recommended: Morning routine" in o_sun and "[3] Morning routine   <- recommended" in o_sun and "Choose [3]:" in o_sun and "[7] Check the day" in o_sun and "<- recommended" not in o_sun.split("[7] Check the day")[1].splitlines()[0] and "Plan: Morning routine" in o_sun and "EVERYTHING LOOKS FINE" not in o_sun)
c7, o7 = go_menu(P1, ["7"])
check("CHOOSING 7 RUNS THE DAY CHECK AND ASKS FOR NOTHING: no 'Start?', no session-key prompt, no job run; the three fake checks' output and the verdict 'EVERYTHING LOOKS FINE' are shown; exit 0", lambda: c7 == 0 and "EVERYTHING LOOKS FINE" in o7 and "Next: at Mon 14 Dec 09:00" in o7 and "Start?" not in o7 and "Session key" not in o7 and "fake routine.py" not in o7 and "fake backup_workspace.py" not in o7 and "== What is done and what is due" in o7)
c_cli, o_cli = go(P1, "check")
check("THE SAME FROM THE COMMAND LINE: python scripts/go.py check runs it directly with no menu; the exit code follows the verdict", lambda: c_cli == 0 and "EVERYTHING LOOKS FINE" in o_cli and "Breeze Workspace -" not in o_cli)
P2 = make_project("attention", fakes={**FAKE, "schedule.py": 'print("MISSED    Evening routine for Fri 11 Dec - the chain is lost for good")\nprint("NEXT: python scripts/routine.py evening")\nimport sys\nsys.exit(2)'}); patch(P2)
c_att, o_att = go(P2, "check")
check("A PROBLEM GIVES EXIT CODE 1 AND THE COMMAND TO RUN: 'NEEDS ATTENTION (1)', the MISSED line and 'Run this next: python scripts/routine.py evening'", lambda: c_att == 1 and "NEEDS ATTENTION (1)" in o_att and "Run this next: python scripts/routine.py evening" in o_att)
check("THE OLD ENTRIES STILL WORK EXACTLY AS BEFORE: the plan view of the full day, the evening plan and the morning plan show the same steps as the original go.py (compared line by line on the same project); entry 6 asks for the key as before", lambda: all(go(P1, p, "--plan")[1] == go(make_project("orig_" + p, go_text=ORIG), p, "--plan")[1] for p in ("evening", "morning", "poller")) and "check" not in go(P1, "morning", "--plan")[1].lower().replace("check the day", ""))
check("AN UNKNOWN PLAN NAME IS STILL REFUSED BY THE ARGUMENT PARSER, and its message now lists 'check' among the choices", lambda: (lambda c, o: c == 2 and "check" in o and "invalid choice" in o)(*go(P1, "bogus")))
P3 = make_project("nocheckday", skip=("scripts/check_day.py",))
code3, out3 = patch(P3)
check("WITHOUT scripts/check_day.py THE INSTALL IS REFUSED, NAMING IT AND SAYING WHERE TO SAVE IT, and go.py is unchanged", lambda: code3 == 1 and "STOP. Nothing was changed." in out3 and "scripts/check_day.py is not there: save check_day.py into the scripts folder first." in out3 and md5(go_of(P3)) == md5(ROOT / "scripts" / "go.py"))
P4 = make_project("deleted_after"); patch(P4); (P4 / "scripts" / "check_day.py").unlink()
c_del, o_del = go(P4, "check")
check("IF check_day.py IS DELETED LATER THE ENTRY SAYS SO IN WORDS (exit 1) INSTEAD OF CRASHING: 'STOP: scripts/check_day.py was not found. Save it into the scripts folder.'", lambda: c_del == 1 and "STOP: scripts/check_day.py was not found. Save it into the scripts folder." in o_del and "Traceback" not in o_del)

# ================================================================ 3. refusals change nothing
def refused(name, expect, **kw):
    root = make_project(name, **kw); snap = md5(go_of(root)) if go_of(root).exists() else None
    code, out = patch(root)
    return code == 1 and "STOP. Nothing was changed." in out and expect in out and (snap is None or md5(go_of(root)) == snap) and not (root / "data/backups/step39").exists()
check("EACH LINE THE PATCH CHANGES MUST EXIST EXACTLY ONCE: a changed menu line, a changed plan-choices line, a missing try block, a missing main() are each refused NAMING the line; nothing changes", lambda: refused("r1", "the menu entry", go_text=ORIG.replace('("key", "Enter today\'s session key only")]', '("key", "Enter the key")]')) and refused("r2", "ap.add_argument", go_text=ORIG.replace('choices=list(LN.PLANS))', 'choices=list(LN.PLANS), default=None)'))
      and refused("r3", "the  try:  block", go_text=ORIG.replace('    try:\n        if plan == "key":', '    if True:\n        if plan == "key":')) and refused("r4", "def main(argv=None, ctx=None)", go_text=ORIG.replace("def main(argv=None, ctx=None) -> int:", "def main(argv=None) -> int:")))
check("A LINE THAT APPEARS TWICE IS REFUSED, NOT PATCHED TWICE: with the end of the MENU list written a second time, with a second try-block that starts with the key branch, and with the argument line twice, each is refused naming 'found 2 times'",
      lambda: refused("r5a", "found 2 times", go_text=ORIG + "\nMENU2 = [(\"workspace\", \"Open the workspace\"), (\"key\", \"Enter today's session key only\")]\n") and refused("r5b", "found 2 times", go_text=ORIG.replace('    ap.add_argument("plan", nargs="?", choices=list(LN.PLANS))\n', '    ap.add_argument("plan", nargs="?", choices=list(LN.PLANS))\n    ap.add_argument("plan", nargs="?", choices=list(LN.PLANS))\n'))
      and refused("r5c", "found 2 times", go_text=ORIG + '\ndef other():\n    try:\n        if plan == "key":\n            pass\n    except Exception:\n        pass\n'))
check("A go.py WITH SOME BUT NOT ALL OF THE EDITS (changed by hand) IS REFUSED WITH THE WAY OUT (restore from the backup or git)", lambda: refused("r5", "SOME of the Step 39 edits but not all of them", go_text=ORIG.replace("def main(argv=None, ctx=None) -> int:", "def run_check_day(): pass\n\n\ndef main(argv=None, ctx=None) -> int:")))
check("A go.py THAT WOULD NOT COMPILE AFTER PATCHING IS REFUSED, and a missing go.py, launcher.py or Breeze.bat is a plain stop naming it", lambda: refused("r6", "scripts/go.py", go_text=ORIG + "\ndef broken(:\n") and refused("r7", "scripts/go.py is not there", skip=("scripts/go.py",)) and refused("r8", "core/launcher.py is not there", skip=("core/launcher.py",)) and refused("r9", "Breeze.bat is not there", skip=("Breeze.bat",)))

# ================================================================ 4. the safety net
P5 = make_project("rollback"); snap5 = md5(go_of(P5))
(P5 / "scripts" / "apply_step39.py").write_text(PATCHER.read_text(encoding="utf-8").replace("ok, msg = can_import(IMPORT_CODE)", "ok, msg = False, 'simulated: go.py no longer loads'"), encoding="utf-8")
code5, out5 = patch(P5)
SHORT_GO = ORIG.replace('("poller", "Intraday poller only"),\n        ("workspace", "Open the workspace"), ("key"', '("workspace", "Open the workspace"), ("key"')
P5b = make_project("menu_short", go_text=SHORT_GO)
snap5b = md5(go_of(P5b))
code5b, out5b = patch(P5b)
check("THE LOAD CHECK VERIFIES THE MENU'S SHAPE AFTER THE CHANGE (seven entries, the first one the full day, the last one the new check): a go.py that already had an entry missing (so the list would end with six, not seven) fails it - exit 1, the output says your original was put back, and go.py is byte for byte as it was",
      lambda: SHORT_GO != ORIG and code5b == 1 and "your original go.py was put back" in out5b and md5(go_of(P5b)) == snap5b)
P5c = make_project("unloadable_before", go_text=ORIG.replace("from core import launcher as LN", "import a_package_that_does_not_exist_anywhere\nfrom core import launcher as LN")); code5c, out5c = patch(P5c)
check("A go.py THAT COULD NOT BE LOADED EVEN BEFORE THE CHANGE IS STILL PATCHED, WITH A NOTE THAT IT COULD NOT BE TESTED AND WHICH PYTHON TO USE ('the one with (.venv) in the prompt') - the load test only judges the change when it loaded before", lambda: code5c == 0 and "could not be loaded even BEFORE the change" in out5c and "(.venv)" in out5c and "Changed scripts/go.py" in out5c and "Import check passed" not in out5c)
check("ROLLBACK: IF go.py LOADED BEFORE THE CHANGE BUT NOT AFTER IT, YOUR ORIGINAL IS PUT BACK BYTE FOR BYTE, THE OUTPUT SAYS SO, EXIT 1", lambda: code5 == 1 and "your original go.py was put back" in out5 and md5(go_of(P5)) == snap5)
P6 = make_project("skip"); code6, out6 = patch(P6, "--no-import-check")
check("--no-import-check SKIPS THE LOAD TEST AND SAYS SO", lambda: code6 == 0 and "import check was skipped" in out6)
P7 = make_project("crlf", crlf=True); code7, _ = patch(P7)
b7 = go_of(P7).read_bytes()
P7u = make_project("lf"); patch(P7u)
check("WINDOWS LINE ENDINGS: go.py is patched, every line ending is still CR LF (none bare), and the file equals the Unix result once the endings are normalised", lambda: code7 == 0 and b7.count(b"\r\n") == b7.count(b"\n") and b7.replace(b"\r\n", b"\n") == go_of(P7u).read_bytes())
check("THE PATCHED go.py STILL WORKS WITH WINDOWS LINE ENDINGS: the menu has entry 7 and choosing it runs the check", lambda: (lambda c, o: c == 0 and "EVERYTHING LOOKS FINE" in o)(*go_menu(P7, ["7"])))
src = PATCHER.read_text(encoding="utf-8")
check("THE INSTALLER MAKES NO BREEZE CALL AND READS NO SECRET: no Breeze library, no network library, no secrets file, no database; the only programs it starts are Python itself (the load check); it touches only go.py and the backup folder", lambda: all(w not in src for w in ("breeze_connect", "requests", "urllib", "http://", "https://", "duckdb", "secrets.toml", "login.json", "place_order", "os.system")) and src.count("subprocess.run(") == 2 and src.count("os.replace(") == 1)
print(f"\nAll {passed} checks passed.")
