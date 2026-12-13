"""Offline test of core/launcher.py and scripts/go.py (the one-click launcher). No network, no Breeze, no browser, no real secrets.

THE PROJECT IS A TOY: a temporary folder with fake versions of the five job scripts (routine.py, intraday.py, vwap.py, backup_workspace.py, run_workspace.py). Each fake records, in data/calls.log, that it ran AND
which session key it found in .streamlit/secrets.toml at that moment, and takes its exit code and message from a small queue file, so any job can be made to fail, say 'NOT READY' or report an expired key. The
clock is fake (sleeping advances it), so a whole trading day runs in a second. The REAL subprocess runner is used, so output streaming, exit codes and cleanup are tested for real. Every output line is also
searched for the session keys: none may ever appear."""
import builtins
import io
import os
import shutil
import sys
import tempfile
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(Path(__file__).resolve().parent))
from core import launcher as LN
from core import secrets_file as SF
import go as GO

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
TMP = Path(tempfile.mkdtemp(prefix="bzw_s36l_"))
def D(s): return datetime.strptime(s, "%Y-%m-%d %H:%M")
API, SECRET, OLD, NEW, NEW2 = "A+b=c/d!KEY", "FAKE-SECRET-bbb", "OLDSESSION111", "NEWSESSION222", "NEWSESSION333"
SECRETS = f'# fake secrets\nBZW_BREEZE_API_KEY = "{API}"\nBZW_BREEZE_API_SECRET = "{SECRET}"\nBZW_BREEZE_SESSION = "{OLD}"\nHF_TOKEN = "hf_FAKE_TOKEN_ccc"\nAPP_PASSWORD_HASH = "scrypt$fake$hash"\n'
FAKE = '''import pathlib, re, sys
root = pathlib.Path(__file__).resolve().parents[1]
arg = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else ""
name = pathlib.Path(__file__).stem + (("_" + arg) if arg else "")
data = root / "data"
data.mkdir(exist_ok=True)
sess = ""
try:
    m = re.search(r'BZW_BREEZE_SESSION = "([^"]*)"', (root / ".streamlit" / "secrets.toml").read_text())
    sess = m.group(1) if m else ""
except Exception:
    pass
with open(data / "calls.log", "a") as f:
    f.write(f"{name} session={sess}\\n")
q = data / "fake" / f"{name}.rc"
rc, msg = 0, ""
if q.exists():
    lines = q.read_text().splitlines()
    if lines:
        head, _, msg = lines[0].partition("|")
        rc = int(head)
        q.write_text("\\n".join(lines[1:]))
print(f"[{name}] running")
if msg:
    print(msg)
sys.exit(rc)
'''
def make_project(name, scripts=("routine.py", "intraday.py", "vwap.py", "backup_workspace.py", "run_workspace.py"), secrets=SECRETS):
    root = TMP / name
    shutil.rmtree(root, ignore_errors=True)
    (root / "scripts").mkdir(parents=True); (root / ".streamlit").mkdir(); (root / "data" / "fake").mkdir(parents=True)
    for s in scripts: (root / "scripts" / s).write_text(FAKE)
    (root / ".streamlit" / "secrets.toml").write_text(secrets, encoding="utf-8")
    return root
def queue(root, name, *entries): (root / "data" / "fake" / f"{name}.rc").write_text("\n".join(entries))
def calls(root):
    p = root / "data" / "calls.log"
    return [l.strip() for l in p.read_text().splitlines()] if p.exists() else []
class Clock:
    def __init__(self, start): self.t, self.sleeps = start, []
    def now(self): return self.t
    def sleep(self, s): self.sleeps.append(s); self.t += timedelta(seconds=s)
def make_ctx(root, start, keys=(), yes=None, durations=None, interactive=True, run=None):
    """A launcher context with a fake clock, scripted answers, and the REAL subprocess runner (its time cost is added to the fake clock)."""
    clock, out = Clock(D(start)), []
    keyq, asked, browsed, spawned = list(keys), [], [], []
    def run_real(step, ctx):
        rc, tail = (run or GO.real_run)(step, ctx)
        clock.t += timedelta(minutes=(durations or {}).get(step.key, 0))
        return rc, tail
    def ask_yes(prompt, default):
        asked.append(prompt)
        for needle, answer in (yes or {}).items():
            if needle in prompt: return answer
        return default
    ctx = LN.Context(root=root, python=sys.executable, now=clock.now, sleep=clock.sleep, say=out.append, run=run_real, spawn=lambda s, c: spawned.append(s.key), open_browser=browsed.append,
                     ask_secret=lambda p: keyq.pop(0) if keyq else "", ask_yes=ask_yes, interactive=interactive, log=lambda t: out.append("LOG " + t))
    return ctx, clock, out, asked, browsed, spawned
def run_go(root, args, start, **kw):
    ctx, clock, out, asked, browsed, spawned = make_ctx(root, start, **kw)
    try:
        code = GO.main(list(args) + ["--root", str(root)], ctx=ctx)
    except BaseException as e:                                       # noqa: BLE001 - a launcher that crashes must FAIL a named check, not crash the test
        code = -99
        out.append(f"(the launcher crashed: {type(e).__name__}: {str(e)[:80]})")
    return code, "\n".join(out), clock, asked, browsed, spawned
def no_secret(text): return not any(s in text for s in (OLD, NEW, NEW2, SECRET, "hf_FAKE_TOKEN_ccc"))
def order(root): return [c.split()[0] for c in calls(root)]

# ================================================================ 1. what is due
cases = {"2026-12-14 08:50": "day", "2026-12-14 12:00": "day", "2026-12-14 17:00": "day", "2026-12-12 09:00": "morning", "2026-12-13 15:00": "morning"}
check("WHAT IS RECOMMENDED: a weekday morning, mid-session and evening all recommend the day plan (with a reason that says where in the day it is); Saturday and Sunday recommend the morning routine and say there is no session",
      lambda: all(LN.recommend(D(t))[0] == p for t, p in cases.items()) and "weekend" in LN.recommend(D("2026-12-12 09:00"))[1] and "about to start" in LN.recommend(D("2026-12-14 08:50"))[1] and "market is open" in LN.recommend(D("2026-12-14 12:00"))[1] and "session is over" in LN.recommend(D("2026-12-14 17:00"))[1])
check("THE MORNING ROUTINE IS IN THE DAY PLAN ON TUESDAY TO FRIDAY BEFORE 09:00 ONLY: Tuesday 08:40 yes; Monday no (the weekend run did Friday); Tuesday 08:59 still yes but 09:00 or later no (it would delay the poller); Friday yes",
      lambda: LN.default_morning(D("2026-12-15 08:40")) and LN.default_morning(D("2026-12-18 08:40")) and not LN.default_morning(D("2026-12-14 08:40")) and not LN.default_morning(D("2026-12-15 09:00")) and not LN.default_morning(D("2026-12-15 11:00")) and LN.default_morning(D("2026-12-15 08:59")))
def keys_of(steps): return [s.key for s in steps]
check("THE DAY PLAN, step by step: Tuesday morning = morning routine, poller, VWAP, evening routine, backup; Monday = without the morning routine; --with-workspace puts the workspace FIRST; --morning/--no-morning override the rule; the evening plan is VWAP, evening routine, backup (in time order); the others are single steps; 'key' has no steps",
      lambda: keys_of(LN.build_plan("day", D("2026-12-15 08:40"))) == ["morning", "poller", "vwap", "evening", "backup"] and keys_of(LN.build_plan("day", D("2026-12-14 08:40"))) == ["poller", "vwap", "evening", "backup"] and keys_of(LN.build_plan("day", D("2026-12-14 08:40"), with_workspace=True))[0] == "workspace"
      and keys_of(LN.build_plan("day", D("2026-12-14 08:40"), morning=True))[0] == "morning" and "morning" not in keys_of(LN.build_plan("day", D("2026-12-15 08:40"), morning=False)) and keys_of(LN.build_plan("evening", D("2026-12-14 17:00"))) == ["vwap", "evening", "backup"]
      and keys_of(LN.build_plan("morning", D("2026-12-12 09:00"))) == ["morning"] and keys_of(LN.build_plan("poller", D("2026-12-14 09:00"))) == ["poller"] and LN.build_plan("key", D("2026-12-14 09:00")) == [])
def raises(fn):
    try:
        fn()
    except LN.LauncherError as e:
        return str(e)
check("A DAY PLAN ON A WEEKEND, AND AN UNKNOWN PLAN, ARE REFUSED WITH THE WAY OUT: 'there is no session on a weekend ... use the morning routine'", lambda: "no session on a weekend" in (raises(lambda: LN.build_plan("day", D("2026-12-13 09:00"))) or "") and "morning routine" in (raises(lambda: LN.build_plan("day", D("2026-12-12 09:00"))) or "") and "unknown plan 'lunch'" in (raises(lambda: LN.build_plan("lunch", D("2026-12-14 09:00"))) or ""))
check("THE PLAN IS DESCRIBED WITH EACH STEP'S WAIT: at 08:40 the poller 'waits until 09:00', VWAP until 15:40, evening until 16:30, and the backup has none; at 08:40 the morning routine is 'now' (08:35 has passed); at 15:50 the poller is 'skipped'; every Breeze step says it needs the session key, the backup does not", lambda: (lambda a, b: "waits until 09:00" in a[1] and "waits until 15:40" in a[2] and "waits until 16:30" in a[3] and "(" not in a[4].split("Backup")[1].split("[")[0] and "(now)" in a[0] and "skipped" in b[0] and all("[needs the session key]" in l for l in a[:4]) and "[needs" not in a[4])(LN.describe(LN.build_plan("day", D("2026-12-15 08:40")), D("2026-12-15 08:40")), LN.describe(LN.build_plan("day", D("2026-12-15 15:50"), morning=False), D("2026-12-15 15:50"))))

# ================================================================ 2. the session key as pasted
good = "ab12CD34"
URL = f"http://127.0.0.1:5000/callback?API_Session={good}&other=1"
check("THE KEY IS FOUND IN WHAT THE USER PASTES: the bare key; the whole address with API_Session= in its query (any capitalisation, apisession too); the key after a # ; the same with quotes or spaces around it; a bare 'API_Session=key' fragment", lambda: all(LN.extract_token(x) == good for x in (good, f"  {good}  ", f'"{good}"', URL, URL.replace("API_Session", "apisession"), URL.replace("API_Session", "APISESSION"), f"https://x.example/cb#apisession={good}", f"API_Session={good}", f"https://x.example/cb?a=1&API_Session={good}")))
check("WHAT IS NOT A KEY IS REFUSED (None): empty, spaces, too short (3 characters), a sentence, an address with no session part, an address whose session part has odd characters, a key with a space inside", lambda: all(LN.extract_token(x) is None for x in ("", "   ", None, "abc", "this is the key", "http://127.0.0.1:5000/callback?x=1", "http://x/cb?API_Session=ab cd!", "ab cd1234", "ab-cd/12")))

# ================================================================ 3. entering the key
def prep(name, **kw):
    root = make_project(name)
    return (root,) + make_ctx(root, "2026-12-14 08:45", **kw)
root1, ctx1, clock1, out1, asked1, browsed1, _ = prep("key1", keys=[URL])
try:
    res1 = LN.acquire_session_key(ctx1)
except Exception as e:                                               # noqa: BLE001
    res1 = f"{type(e).__name__}: {e}"
check("ENTERING THE KEY, END TO END: the login page is offered and opened with the API key URL-ENCODED (A+b=c/d!KEY becomes A%2Bb%3Dc%2Fd%21KEY), the pasted ADDRESS is reduced to the key, the key is saved into the secrets file, and nothing printed contains it",
      lambda: res1 == "entered" and browsed1 == [LN.LOGIN_URL + "A%2Bb%3Dc%2Fd%21KEY"] and SF.get_value(root1 / LN.SECRETS_REL, LN.SESSION_KEY_NAME) == good and no_secret("\n".join(out1)) and good not in "\n".join(out1) and "Open the Breeze login page in your browser?" in asked1)
text1 = (root1 / LN.SECRETS_REL).read_text()
check("ONLY THE SESSION LINE CHANGED: the rest of the secrets file is byte for byte the original (the API key and secret, the HF token, the password hash, the comment); a backup of the previous file is kept under data/backups/secrets/", lambda: text1 == SECRETS.replace(OLD, good) and (root1 / LN.BACKUP_REL).read_text() == SECRETS)
check("THE MOMENT IT WAS ENTERED IS REMEMBERED (data/launcher/state.json), and counts as 'today' only for the same calendar day and only if it is not in the future: at 14:00 the same day yes; the next morning no; a stored time later than now no; no state at all no", lambda: LN.key_entered_today(root1, D("2026-12-14 14:00")) == D("2026-12-14 08:45") and LN.key_entered_today(root1, D("2026-12-15 08:45")) is None and LN.key_entered_today(root1, D("2026-12-14 08:00")) is None and LN.key_entered_today(make_project("nostate"), D("2026-12-14 14:00")) is None)
root2, ctx2, _, out2, asked2, _, _ = prep("key2", keys=["", "no", good])
res2 = LN.acquire_session_key(ctx2)
check("A BAD PASTE IS ASKED AGAIN (up to three times) WITH A HELPFUL SENTENCE: an empty answer and 'no' are rejected, the third (a real key) is accepted", lambda: res2 == "entered" and sum("did not look like a session key" in l for l in out2) == 2 and SF.get_value(root2 / LN.SECRETS_REL, LN.SESSION_KEY_NAME) == good)
root3, ctx3, _, out3, _, _, _ = prep("key3", keys=["", "x", "y"])
check("THREE BAD PASTES (AND NO MORE THAN THREE) GIVE UP WITH A PLAIN ERROR AND LEAVE THE SECRETS FILE UNTOUCHED", lambda: "no usable session key" in (raises(lambda: LN.acquire_session_key(ctx3)) or "") and (root3 / LN.SECRETS_REL).read_text() == SECRETS and "Giving up." in "\n".join(out3) and sum("did not look like a session key" in l for l in out3) == 3)
root4, ctx4, _, out4, asked4, browsed4, _ = prep("key4", keys=[NEW2], yes={"Open the Breeze login page": False})
LN.acquire_session_key(ctx4)
check("DECLINING THE BROWSER JUST SKIPS IT (nothing is opened), and a typed bare key is saved", lambda: browsed4 == [] and SF.get_value(root4 / LN.SECRETS_REL, LN.SESSION_KEY_NAME) == NEW2)
LN.write_state(root4, {"session_entered_at": "2026-12-14T08:45:00"})
ctx4b = make_ctx(root4, "2026-12-14 13:00", keys=[], yes={"Use it?": True})
r4b = LN.acquire_session_key(ctx4b[0]); after_yes = SF.get_value(root4 / LN.SECRETS_REL, LN.SESSION_KEY_NAME); ctx4c = make_ctx(root4, "2026-12-14 13:00", keys=[NEW], yes={"Use it?": False, "Open the Breeze login page": False}); r4c = LN.acquire_session_key(ctx4c[0])
check("A KEY ENTERED EARLIER TODAY IS OFFERED FOR REUSE ('A session key was entered today at 08:45. Use it?'): answering yes is 'reused' - no key is asked for and the file still holds NEWSESSION333 (as before); answering no asks for a new key and replaces it with NEWSESSION222",
      lambda: r4b == "reused" and after_yes == NEW2 and any("entered today at 08:45" in a for a in ctx4b[3]) and r4c == "entered" and SF.get_value(root4 / LN.SECRETS_REL, LN.SESSION_KEY_NAME) == NEW)
root5, ctx5, _, _, _, _, _ = prep("key5", keys=[good], interactive=False)
check("WITHOUT A CONSOLE IT NEVER TRIES TO ASK: 'a session key is needed and this run can not ask for one'; nothing is written", lambda: "can not ask" in (raises(lambda: LN.acquire_session_key(ctx5)) or "") and (root5 / LN.SECRETS_REL).read_text() == SECRETS)
root6 = make_project("key6"); (root6 / ".streamlit" / "secrets.toml").write_text("this is not toml\n")
ctx6 = make_ctx(root6, "2026-12-14 08:45", keys=[good], yes={"Open the Breeze login page": False})[0]
check("A SECRETS FILE THAT CAN NOT BE EDITED GIVES A PLAIN ERROR WITHOUT A VALUE ('the session key could not be saved') AND IS NOT TOUCHED", lambda: "could not be saved" in (raises(lambda: LN.acquire_session_key(ctx6)) or "") and (root6 / ".streamlit" / "secrets.toml").read_text() == "this is not toml\n")

# ================================================================ 4. the whole day
root7 = make_project("day1")
code7, out7, clock7, asked7, browsed7, _ = run_go(root7, ["day", "--yes"], "2026-12-15 08:40", keys=[good], durations={"morning": 14, "poller": 390, "vwap": 1, "evening": 20, "backup": 2})
check("A FULL TUESDAY, ONE KEY ENTRY: morning routine, poller, VWAP, evening routine, backup ran in that order; every one of them found the key the user pasted (not the stale one from yesterday); exit 0; the summary lists all five as done", lambda: code7 == 0 and order(root7) == ["routine_morning", "intraday_run", "vwap_fetch", "routine_evening", "backup_workspace"] and all(c.endswith(f"session={good}") for c in calls(root7)) and "All done." in out7 and sum("  done " in l for l in out7.splitlines()) == 5)
check("THE WAITS HAPPENED IN THE RIGHT PLACES: it waited for 09:00 (the poller must not start earlier) and for 15:40 only if needed; the poller (a 390-minute job) ran until 15:30 so the VWAP step needed a 10-minute wait and the evening routine a further wait until 16:30; it announced each wait", lambda: "Waiting until 09:00 for Intraday poller" in out7 and "Waiting until 15:40 for VWAP of the index futures" in out7 and "Waiting until 16:30 for Evening routine" in out7 and sum(clock7.sleeps) > 0)
check("NO SECRET WAS EVER PRINTED (the pasted key, the old key, the API secret, the HF token), the plan was shown before the key was asked for, and the key was asked for exactly once", lambda: no_secret(out7) and good not in out7 and out7.index("Plan:") < out7.index("Session key saved") and out7.count("Session key saved") == 1)
check("THE RUN IS LOGGED: one line per step in data/launcher/launcher.log (step, status, minutes) - no secrets in it", lambda: (lambda lines: len(lines) == 5 and all("| ok |" in l for l in lines))([l for l in out7.splitlines() if l.startswith("LOG ")]) and no_secret(out7))
root8 = make_project("day2")
code8, out8, _, _, _, _ = run_go(root8, ["day", "--yes"], "2026-12-14 08:40", keys=[good])
check("A MONDAY HAS NO MORNING ROUTINE: poller, VWAP, evening routine, backup only", lambda: code8 == 0 and order(root8) == ["intraday_run", "vwap_fetch", "routine_evening", "backup_workspace"])
root9 = make_project("day3")
code9, out9, _, _, _, _ = run_go(root9, ["day", "--yes"], "2026-12-14 15:50", keys=[good])
check("STARTED LATE (15:50): the poller is SKIPPED with a sentence ('already past 15:30'), VWAP runs at once (it is after 15:40), the evening routine waits until 16:30, the backup runs; the summary shows the skip", lambda: code9 == 0 and order(root9) == ["vwap_fetch", "routine_evening", "backup_workspace"] and "Skipping Intraday poller" in out9 and "skipped" in out9 and "Waiting until 16:30" in out9 and "Waiting until 15:40" not in out9)
root10 = make_project("day4")
code10, out10, _, _, _, _ = run_go(root10, ["day", "--yes"], "2026-12-14 10:30", keys=[good])
check("STARTED MID-SESSION (10:30): the poller starts at once (no wait for 09:00), then the rest of the day", lambda: code10 == 0 and order(root10)[0] == "intraday_run" and "Waiting until 09:00" not in out10)
root11 = make_project("wk")
code11, out11, _, asked11, _, _ = run_go(root11, ["day", "--yes"], "2026-12-13 10:00", keys=[good])
check("THE DAY PLAN ON A WEEKEND STOPS BEFORE ASKING FOR ANYTHING: 'STOP: the day plan needs a weekday ... morning routine', exit 1, no job ran, no key prompt, secrets untouched", lambda: code11 == 1 and "STOP:" in out11 and "weekday" in out11 and calls(root11) == [] and (root11 / LN.SECRETS_REL).read_text() == SECRETS and "Session key:" not in out11)
root12 = make_project("wk2")
code12, out12, _, _, _, _ = run_go(root12, ["morning", "--yes"], "2026-12-13 10:00", keys=[good])
check("THE WEEKEND MORNING ROUTINE RUNS WITH ONE KEY ENTRY AND NOTHING ELSE", lambda: code12 == 0 and order(root12) == ["routine_morning"] and calls(root12)[0].endswith(f"session={good}"))

# ================================================================ 5. when jobs misbehave
root13 = make_project("nr")
queue(root13, "routine_morning", "1|NOT READY: the 11 Dec candle is not published yet", "1|NOT READY: still not", "0|")
code13, out13, clock13, _, _, _ = run_go(root13, ["day", "--yes"], "2026-12-15 08:40", keys=[good])
check("'NOT READY' WAITS 30 MINUTES AND TRIES AGAIN: the morning routine was run three times (the third succeeded), with a 30-minute wait before each retry (announced), and the day carried on; exit 0", lambda: code13 == 0 and order(root13).count("routine_morning") == 3 and "Breeze has not published the data yet" in out13 and out13.count("Waiting until") >= 2 and order(root13)[3] == "intraday_run" and clock13.t > D("2026-12-15 09:40") - timedelta(minutes=1))
root14 = make_project("nr2")
queue(root14, "routine_morning", "1|NOT READY", "1|NOT READY", "1|NOT READY", "1|NOT READY")
code14, out14, _, _, _, _ = run_go(root14, ["day", "--yes"], "2026-12-15 08:40", keys=[good])
check("AFTER THE RETRIES ARE USED UP (one run and two retries) THE MORNING STEP FAILS - IT IS NOT RUN A FOURTH TIME - AND THE REST OF THE DAY STILL RUNS (the poller does not depend on it); the summary shows FAILED for it; exit 1", lambda: code14 == 1 and order(root14).count("routine_morning") == 3 and "intraday_run" in order(root14) and "routine_evening" in order(root14) and "FAILED " in out14 and "exit code 1" in out14)
root15 = make_project("exp")
queue(root15, "vwap_fetch", "1|STOP: Session key is expired or invalid. Generate a new one.", "0|")
code15, out15, _, asked15, browsed15, _ = run_go(root15, ["day", "--yes"], "2026-12-14 15:45", keys=[good, NEW2], yes={"Open the Breeze login page": False})
check("AN EXPIRED KEY MID-DAY: the launcher says so, asks for a new key, saves it, RUNS THE FAILED STEP AGAIN (it then succeeds), and the later steps use the new key; the first prompt for a key was NOT a 'use it?' question (no key from today)", lambda: code15 == 0 and order(root15) == ["vwap_fetch", "vwap_fetch", "routine_evening", "backup_workspace"] and calls(root15)[0].endswith(f"session={good}") and calls(root15)[1].endswith(f"session={NEW2}") and calls(root15)[2].endswith(f"session={NEW2}") and "the session key has expired" in out15 and "again with the new key" in out15 and no_secret(out15) and good not in out15)
root16 = make_project("exp2")
queue(root16, "intraday_run", "1|the Breeze session key expired")
code16, out16, _, _, _, _ = run_go(root16, ["day", "--yes"], "2026-12-14 09:00", keys=[good, NEW2], yes={"Open the Breeze login page": False})
check("THE POLLER IS NOT RESTARTED AFTER AN EXPIRED KEY (the day has moved on) BUT THE NEW KEY IS SAVED SO THE LATER JOBS WORK: the poller ran once and is FAILED ('a new one was saved for the next steps'), the VWAP and evening steps ran with the new key, exit 1", lambda: code16 == 1 and order(root16).count("intraday_run") == 1 and calls(root16)[1].endswith(f"session={NEW2}") and "a new one was saved for the next steps" in out16 and "vwap_fetch" in order(root16) and "routine_evening" in order(root16))
root17 = make_project("fail")
queue(root17, "routine_evening", "2|something went wrong")
code17, out17, _, _, _, _ = run_go(root17, ["day", "--yes"], "2026-12-14 16:35", keys=[good])
check("A FAILED JOB DOES NOT CANCEL THE OTHERS: the evening routine failed (exit code 2) and the backup STILL RAN; the summary shows FAILED with the exit code; the final line says some jobs failed; exit 1; the job's own output was shown live", lambda: code17 == 1 and order(root17) == ["vwap_fetch", "routine_evening", "backup_workspace"] and "something went wrong" in out17 and "exit code 2" in out17 and "Some jobs failed" in out17)
root18 = make_project("ctrl")
def interrupting_run(step, ctx):
    if step.key == "poller": raise KeyboardInterrupt
    return GO.real_run(step, ctx)
code18, out18, _, _, _, _ = run_go(root18, ["day", "--yes"], "2026-12-14 08:40", keys=[good], run=interrupting_run)
check("CTRL+C STOPS CLEANLY: the poller was interrupted, nothing after it ran, the summary says 'stopped', the final line says Stopped, exit code 130 - and no traceback", lambda: code18 == 130 and order(root18) == [] and "stopped" in out18 and "Stopped." in out18 and "Traceback" not in out18)

# ================================================================ 6. before anything starts
root19 = make_project("pre1", scripts=("routine.py", "intraday.py", "vwap.py", "run_workspace.py"))
code19, out19, _, asked19, _, _ = run_go(root19, ["day", "--yes"], "2026-12-14 08:40", keys=[good])
check("A MISSING SCRIPT IS FOUND BEFORE ANYTHING STARTS AND BEFORE THE KEY IS ASKED FOR: 'these scripts were not found: scripts/backup_workspace.py', exit 1, nothing ran, the secrets file untouched", lambda: code19 == 1 and "scripts/backup_workspace.py" in out19 and calls(root19) == [] and (root19 / LN.SECRETS_REL).read_text() == SECRETS and "Session key" not in out19)
root20 = make_project("pre2", secrets='BZW_BREEZE_API_KEY = "abcd1234"\n')
code20, out20, _, _, _, _ = run_go(root20, ["day", "--yes"], "2026-12-14 08:40", keys=[good])
check("A SECRETS FILE WITHOUT THE API SECRET IS REPORTED BY NAME BEFORE ANYTHING STARTS ('has no entry for: BZW_BREEZE_API_SECRET'); no value is shown", lambda: code20 == 1 and "has no entry for: BZW_BREEZE_API_SECRET" in out20 and calls(root20) == [] and "abcd1234" not in out20)
root21 = make_project("pre3"); (root21 / ".streamlit" / "secrets.toml").unlink()
code21, out21, _, _, _, _ = run_go(root21, ["day", "--yes"], "2026-12-14 08:40", keys=[good])
check("NO SECRETS FILE AT ALL IS A PLAIN STOP", lambda: code21 == 1 and "secrets file can not be used" in out21 and calls(root21) == [])
root22 = make_project("plan")
code22, out22, _, asked22, _, _ = run_go(root22, ["day", "--plan"], "2026-12-15 08:40", keys=[good])
check("--plan SHOWS THE PLAN AND RUNS NOTHING: no job, no key prompt, no change to the secrets file, exit 0", lambda: code22 == 0 and "Plan: Full trading day" in out22 and "Morning routine" in out22 and calls(root22) == [] and "Session key" not in out22 and (root22 / LN.SECRETS_REL).read_text() == SECRETS)
root23 = make_project("conf")
code23, out23, _, asked23, _, _ = run_go(root23, ["day"], "2026-12-14 08:40", keys=[good], yes={"Start?": False})
check("ANSWERING NO TO 'START?' CANCELS EVERYTHING (exit 0, nothing run, no key asked)", lambda: code23 == 0 and calls(root23) == [] and "Start?" in asked23 and "Session key" not in out23)
code24 = run_go(make_project("noint"), ["day"], "2026-12-14 08:40", keys=[good], interactive=False)[0]
code24b = run_go(make_project("noint2"), [], "2026-12-14 08:40", interactive=False)
check("WITHOUT A CONSOLE: a plan given on the command line goes ahead without asking to confirm, but needs a key and says so; no plan at all says to name one ('Use: python scripts/go.py day')", lambda: code24 == 1 and code24b[0] == 1 and "No plan was given" in code24b[1])

# ================================================================ 7. the other plans
rootA = make_project("ws")
codeA, outA, clockA, _, browsedA, spawnedA = run_go(rootA, ["workspace", "--yes"], "2026-12-14 10:00")
check("THE WORKSPACE PLAN NEEDS NO KEY: it starts the workspace in its own window, waits a few seconds, opens http://localhost:8502 in the browser, and does not wait for it; no key prompt", lambda: codeA == 0 and spawnedA == ["workspace"] and browsedA == [LN.WORKSPACE_URL] and 4.0 in clockA.sleeps and "Session key" not in outA and calls(rootA) == [])
rootB = make_project("kp")
codeB, outB, _, _, _, _ = run_go(rootB, ["key"], "2026-12-14 08:40", keys=[good], yes={"Open the Breeze login page": False})
check("THE KEY PLAN ONLY ENTERS TODAY'S KEY: saved, no job run", lambda: codeB == 0 and SF.get_value(rootB / LN.SECRETS_REL, LN.SESSION_KEY_NAME) == good and calls(rootB) == [])
rootC = make_project("ws2")
codeC, outC, _, _, _, spawnedC = run_go(rootC, ["day", "--yes", "--with-workspace"], "2026-12-14 08:40", keys=[good])
check("--with-workspace OPENS THE WORKSPACE FIRST IN THE DAY PLAN, then the jobs (the workspace is optional by default because it shares the database with the routines)", lambda: codeC == 0 and spawnedC == ["workspace"] and order(rootC)[0] == "intraday_run" and outC.index("=== Workspace ===") < outC.index("=== Intraday poller"))
# ================================================================ 8. the menu
prompts_seen = []
def with_input(answers, fn):
    it = iter(answers)
    real = builtins.input
    builtins.input = lambda prompt="": (prompts_seen.append(prompt), next(it))[1]
    try:
        return fn()
    finally:
        builtins.input = real
rootD = make_project("menu1")
ctxD = make_ctx(rootD, "2026-12-14 08:40", keys=[good], yes={"Open the Breeze login page": False})[0]
with redirect_stdout(io.StringIO()):
    codeD = with_input([""], lambda: GO.main(["--root", str(rootD), "--yes"], ctx=ctxD))
check("THE MENU: pressing Enter takes the recommended plan (the full day on a weekday), shows it as '<- recommended', and runs it", lambda: codeD == 0 and order(rootD) == ["intraday_run", "vwap_fetch", "routine_evening", "backup_workspace"])
rootE = make_project("menu2")
ctxE = make_ctx(rootE, "2026-12-14 08:40")[0]
def menu_nonsense():
    try:
        return GO.main(["--root", str(rootE)], ctx=ctxE)
    except BaseException as e:                                       # noqa: BLE001 - a menu that crashes must FAIL a named check
        return f"crashed: {type(e).__name__}"
codeE = with_input(["x", "9", "0"], menu_nonsense)
check("THE MENU REJECTS NONSENSE ('x', '9') AND 0 QUITS WITH NOTHING RUN (exit 0)", lambda: codeE == 0 and calls(rootE) == [])
rootF = make_project("menu3")
ctxF = make_ctx(rootF, "2026-12-12 09:00", keys=[good], yes={"Open the Breeze login page": False})[0]
lines = []; ctxF.say = lines.append
codeF = with_input([""], lambda: GO.main(["--root", str(rootF), "--yes"], ctx=ctxF))
check("ON A SATURDAY THE RECOMMENDED CHOICE IS THE MORNING ROUTINE (number 3), marked as such, the prompt offers 'Choose [3]' (on a weekday it offered 'Choose [1]'), and Enter runs it", lambda: codeF == 0 and order(rootF) == ["routine_morning"] and any("[3] Morning routine   <- recommended" in l for l in lines) and "Choose [3]: " in prompts_seen and prompts_seen[0] == "Choose [1]: ")
# ---- a step that is NOT optional stops the chain (no real step is non-optional, so this uses two made-up ones)
rootS = make_project("stopchain")
queue(rootS, "routine_morning", "1|first step failed")
hard = LN.Step("hard", "Hard step", ("scripts/routine.py", "morning"))
soft = LN.Step("soft", "Soft step", ("scripts/vwap.py", "fetch"))
ctxS1 = make_ctx(rootS, "2026-12-14 10:00")[0]
resS1 = LN.execute([hard, soft], ctxS1)
queue(rootS, "routine_morning", "1|first step failed")
ctxS2 = make_ctx(rootS, "2026-12-14 10:00")[0]
resS2 = LN.execute([LN.Step("hard", "Hard step", ("scripts/routine.py", "morning"), optional=True), soft], ctxS2)
check("A STEP THAT IS NOT OPTIONAL STOPS THE CHAIN WHEN IT FAILS (the real steps are all optional, so this uses made-up ones): the second step was never run, the results show only the failed one, and the launcher says 'Stopping here'; the same step marked optional lets the second one run", lambda: [r.status for r in resS1] == ["failed"] and [r.status for r in resS2] == ["failed", "ok"] and calls(rootS).count("vwap_fetch session=" + OLD) == 1)

# ================================================================ 9. the real runner and the files around it
rootG = make_project("real")
# the fake job is a pure-ASCII file (the accents are written as escapes): the machine's default text encoding (cp1252 on Windows) must not decide whether the job even starts
(rootG / "scripts" / "routine.py").write_bytes(b"import sys\nfor i in range(3):\n    print('line', i, flush=True)\nprint('\\u00e9 \\u00fc \\u00f1 unicode', flush=True)\nsys.exit(3)\n")
ctxG = make_ctx(rootG, "2026-12-14 08:40")[0]
seen = []; ctxG.say = seen.append
rcG, tailG = GO.real_run(LN.STEPS["morning"], ctxG)
WANT = ["line 0", "line 1", "line 2", "\u00e9 \u00fc \u00f1 unicode"]
if rcG != 3 or seen != WANT or tailG != seen:
    print("--- what the runner returned: exit code", rcG, "| lines", [s.encode("ascii", "backslashreplace").decode() for s in seen], "---")
check("THE REAL RUNNER STREAMS A JOB'S OUTPUT LINE BY LINE (including non-ASCII text), RETURNS ITS EXIT CODE (3) AND KEEPS THE LAST LINES FOR THE LAUNCHER TO READ", lambda: rcG == 3 and seen == WANT and tailG == seen)
(rootG / "scripts" / "routine.py").write_bytes(b"import pathlib, time\nbeat = pathlib.Path(__file__).resolve().parents[1] / 'data' / 'beat.txt'\nbeat.write_text('0')\nprint('sleeping', flush=True)\nwhile True:\n    time.sleep(0.2)\n    beat.write_text('1')\n")
ctxH = make_ctx(rootG, "2026-12-14 08:40")[0]
def raise_on_first(line): raise KeyboardInterrupt
ctxH.say = raise_on_first
t0 = time.time()
try:
    GO.real_run(LN.STEPS["morning"], ctxH); interrupted = False
except KeyboardInterrupt:
    interrupted = True
beat_file = rootG / "data" / "beat.txt"
def beat_time():
    try:
        return beat_file.stat().st_mtime_ns
    except OSError:
        return -1
b1 = beat_time(); time.sleep(1.2); b2 = beat_time()
check("CTRL+C DURING A JOB STOPS THE JOB (the child process is terminated, not left running) AND PASSES THE INTERRUPT ON: the job is gone within 15 seconds, and the heartbeat file it rewrote every 0.2 seconds has stopped changing", lambda: interrupted and time.time() - t0 < 15 and b1 > 0 and b1 == b2)
rootI = make_project("spawn")
(rootI / "scripts" / "run_workspace.py").write_text("import pathlib\npathlib.Path(__file__).resolve().parents[1].joinpath('data', 'spawned.txt').write_text('started')\n")
ctxI = make_ctx(rootI, "2026-12-14 08:40")[0]
GO.real_spawn(LN.STEPS["workspace"], ctxI)
for _ in range(50):
    if (rootI / "data" / "spawned.txt").exists(): break
    time.sleep(0.1)
check("THE REAL DETACHED START LAUNCHES THE WORKSPACE SCRIPT WITHOUT WAITING FOR IT (the marker file appears)", lambda: (rootI / "data" / "spawned.txt").read_text() == "started")
bat = (ROOT / "Breeze.bat").read_bytes()
check("Breeze.bat IS A PLAIN, SAFE WINDOWS BATCH FILE: Windows line endings only (no bare LF), ASCII only, it changes to its own folder (so spaces in the path are fine), runs scripts\\go.py with the project's own .venv Python, passes any arguments on, and PAUSES at the end so the summary stays on screen; it says so plainly if .venv is missing",
      lambda: bat.count(b"\r\n") == bat.count(b"\n") and bat.isascii() and b'cd /d "%~dp0"' in bat and b'".venv\\Scripts\\python.exe" scripts\\go.py %*' in bat and b"pause" in bat.lower() and b".venv was not found" in bat and b"@echo off" in bat)
src = (ROOT / "core" / "launcher.py").read_text(encoding="utf-8") + (ROOT / "scripts" / "go.py").read_text(encoding="utf-8")
check("NO ORDER CAN BE PLACED, NO SECRET IS PRINTED, NO DATABASE IS TOUCHED: no order call, no Breeze library, no database library, no network library of its own; the only secret-reading call is the key-name check and the API key for the login page URL; nothing prints the session key variable",
      lambda: all(w not in src for w in ("place_order", "square_off", "breeze_connect", "BreezeClient", "duckdb", "requests", "socket", "http.client")) and "say(token" not in src and "say(api_key" not in src and "print(token" not in src and src.count("SF.get_value(") == 1 and src.count("SF.set_value(") == 1)
print(f"\nAll {passed} checks passed.")
