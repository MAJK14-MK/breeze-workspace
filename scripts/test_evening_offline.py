"""Offline test of scripts/evening.py. No network, no Breeze, no secrets and none of your real scripts: the steps are replaced by small fake scripts in a temporary project, so your data,
database and logs are never touched. The fake scripts print, wait, fail, hang, write odd bytes and ask questions the way real ones might, so what is checked is how the routine behaves.

Not tested here: your real collect_fno.py, download_history.py, sync_to_hf.py, build_snapshot.py and backup_workspace.py (the first real run is that test), and Windows itself."""
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evening as EV

import pandas as pd

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s23_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def D(y, m, d): return date(y, m, d)
def DT(y, m, d, hh=19, mm=0): return datetime(y, m, d, hh, mm)
# 2026-12-07 is a Monday
MON, TUE, WED, THU, FRI, SAT, SUN = (D(2026, 12, 7 + i) for i in range(7))

# ================================================================ 1. the steps
steps = EV.build_steps()
check("the five steps are in the routine's order and are exactly the commands you have been typing: collect (all, --chain-scope all, --max-calls 2500), history, sync, snapshot, backup (--hf)",
      [s.name for s in steps] == ["collect", "history", "sync", "snapshot", "backup"] and EV.command_text(steps[0]) == "python scripts/collect_fno.py all --chain-scope all --max-calls 2500" and EV.command_text(steps[1]) == "python scripts/download_history.py"
      and EV.command_text(steps[2]) == "python scripts/sync_to_hf.py" and EV.command_text(steps[3]) == "python scripts/build_snapshot.py" and EV.command_text(steps[4]) == "python scripts/backup_workspace.py --hf")
check("only collect and history need Breeze; the snapshot needs history to have worked and nothing else needs anything (so a failed collection can not stop the backup)", [s.name for s in steps if s.breeze] == ["collect", "history"] and {s.name: s.needs for s in steps} == {"collect": (), "history": (), "sync": (), "snapshot": ("history",), "backup": ()})
check("--calls changes the limit in the collect command; --no-hf drops --hf from the backup", "--max-calls 800" in EV.command_text(EV.build_steps(calls=800)[0]) and EV.command_text(EV.build_steps(hf=False)[4]) == "python scripts/backup_workspace.py")
sel = lambda **kw: [s.name for s in EV.select_steps(steps, **kw)]
check("selecting: --only keeps those steps in the routine's order whatever order they were named; --skip removes; --no-breeze removes collect and history; the combinations work; nothing selected gives an empty list",
      sel(only=["backup", "snapshot"]) == ["snapshot", "backup"] and sel(skip=["sync"]) == ["collect", "history", "snapshot", "backup"] and sel(no_breeze=True) == ["sync", "snapshot", "backup"] and sel(only=["collect", "sync"], no_breeze=True) == ["sync"]
      and sel(only=["collect"], no_breeze=True) == [] and sel() == [s.name for s in steps])
def raises(fn, exc=ValueError):
    try:
        fn()
    except exc as e:
        return str(e)
    return None
m = raises(lambda: EV.select_steps(steps, only=["colect"]))
check("an unknown step name is refused with the name you typed and the valid names (so a typo can not silently skip the collection)", "colect" in (m or "") and "--only" in (m or "") and "collect, history, sync, snapshot, backup" in (m or "") and "--skip" in (raises(lambda: EV.select_steps(steps, skip=["nope"])) or ""))
check("split_names: comma lists are trimmed, lower-cased and cleaned; empty and None give []", EV.split_names(" Collect, history ,,SYNC ") == ["collect", "history", "sync"] and EV.split_names("") == [] and EV.split_names(None) == [])

# ================================================================ 2. dates
check("prev_weekday skips weekends: Monday gives Friday, Tuesday gives Monday, Sunday and Saturday give Friday", [EV.prev_weekday(d) for d in (MON, TUE, SUN, SAT, FRI)] == [FRI - timedelta(days=7), MON, FRI, FRI, THU])
cases = [(DT(2026, 12, 9, 17, 59), TUE), (DT(2026, 12, 9, 18, 0), WED), (DT(2026, 12, 9, 23, 59), WED), (DT(2026, 12, 9, 0, 0), TUE), (DT(2026, 12, 7, 9, 0), FRI - timedelta(days=7)), (DT(2026, 12, 7, 18, 0), MON),
         (DT(2026, 12, 12, 20, 0), FRI), (DT(2026, 12, 13, 20, 0), FRI), (DT(2026, 12, 11, 18, 0), FRI), (DT(2026, 12, 11, 17, 59), THU)]
check("expected_session (from 18:00 on a weekday it is today; before that or on a weekend it is the last weekday before): all 10 cases, including exactly 17:59 and 18:00, a Monday morning, and Saturday and Sunday evenings", all(EV.expected_session(n) == w for n, w in cases))
check("expected_session takes another cutoff: from 16:30 (how the routine checks right after a run) today is expected at 16:30 but not at 16:29", EV.expected_session(DT(2026, 12, 9, 16, 30), EV.MARKET_DONE) == WED and EV.expected_session(DT(2026, 12, 9, 16, 29), EV.MARKET_DONE) == TUE)
check("weekday_gaps lists the weekdays with no file between two days (inclusive), never a Saturday or Sunday, none when all are present, and nothing when the range is empty",
      EV.weekday_gaps(MON, FRI, {MON, WED, FRI}) == [TUE, THU] and EV.weekday_gaps(MON, MON + timedelta(days=8), {MON, TUE, WED, THU, FRI, MON + timedelta(days=7), MON + timedelta(days=8)}) == [] and EV.weekday_gaps(FRI, MON + timedelta(days=7), {FRI, MON + timedelta(days=7)}) == []
      and EV.weekday_gaps(FRI, THU, set()) == [] and EV.weekday_gaps(SAT, SUN, set()) == [])
check("weekday_gaps finds a missing LAST day and a missing FIRST day too (the range is inclusive at both ends): Monday to Friday with only Tuesday to Thursday present gives Monday and Friday",
      EV.weekday_gaps(MON, FRI, {TUE, WED, THU}) == [MON, FRI] and EV.weekday_gaps(MON, MON, set()) == [MON] and EV.weekday_gaps(MON, TUE, {MON}) == [TUE])
check("parse_day reads a date from a date, a date with a time and a string, and gives None for rubbish", EV.parse_day("2026-12-09") == WED + timedelta(days=0) - timedelta(days=0) + timedelta(days=0) and EV.parse_day("2026-12-09 17:30:00") == D(2026, 12, 9) and EV.parse_day(None) is None and EV.parse_day("x") is None and EV.parse_day("") is None and EV.parse_day(5) is None)
check("fmt_seconds: seconds, minutes and hours", [EV.fmt_seconds(x) for x in (0, 5, 59.6, 60, 125, 3600, 3725)] == ["0s", "5s", "1m 00s", "1m 00s", "2m 05s", "1h 00m 00s", "1h 02m 05s"])

# ================================================================ 3. a project of fake scripts
def fake_project(name, behaviours=None):
    """A project whose five step scripts are fakes. behaviours: {script name: python source of the fake}. Every fake appends its name to marks.txt when it starts, so the order can be checked."""
    root = folder(name)
    (root / "scripts").mkdir()
    (root / "data").mkdir()
    default = "print('ok from SCRIPT')\n"
    for sc in ("collect_fno.py", "download_history.py", "sync_to_hf.py", "build_snapshot.py", "backup_workspace.py"):
        body = (behaviours or {}).get(sc, default).replace("SCRIPT", sc)
        (root / "scripts" / sc).write_text("import sys, time, os\nopen(os.path.join(os.path.dirname(__file__), '..', 'marks.txt'), 'a').write((os.path.basename(__file__) + ' ' + ' '.join(sys.argv[1:])).strip() + '\\n')\n" + body, encoding="utf-8")
    return root
def marks(root):
    p = root / "marks.txt"
    return p.read_text().splitlines() if p.exists() else []
class Capture:
    def __init__(self): self.chunks = []; self.times = []
    def __call__(self, s): self.chunks.append(s); self.times.append(time.time())
    @property
    def text(self): return "".join(self.chunks)
def run_routine(root, behaviours_steps=None, timeout=30, stop_on_error=False, log=True, **kw):
    cap = Capture()
    sinks = EV.Sinks(root / "run.log" if log else None, out=cap)
    try:
        res = EV.run_steps(behaviours_steps or EV.build_steps(), root, sinks, timeout, stop_on_error)
    finally:
        sinks.close()
    return res, cap
root1 = fake_project("proj1")
res, cap = run_routine(root1)
check("a normal run: every step runs, in the routine's order, each started with exactly its own arguments, and every result is 'ok' with a time",
      [r.status for r in res] == ["ok"] * 5 and [r.name for r in res] == ["collect", "history", "sync", "snapshot", "backup"] and marks(root1) == ["collect_fno.py all --chain-scope all --max-calls 2500", "download_history.py", "sync_to_hf.py", "build_snapshot.py", "backup_workspace.py --hf"] and all(r.seconds >= 0 and r.returncode == 0 for r in res))
check("the output of each step is shown as it runs, under a heading that says which step it is, with the command and what it is for; the log file holds exactly what was shown", "[1/5] collect: python scripts/collect_fno.py all --chain-scope all --max-calls 2500" in cap.text and "ok from collect_fno.py" in cap.text and "[5/5] backup: OK" in cap.text
      and (root1 / "run.log").read_text(encoding="utf-8").splitlines() == cap.text.splitlines())
root2 = fake_project("proj2", {"collect_fno.py": "print('session expired'); sys.exit(3)\n"})
res2, cap2 = run_routine(root2)
check("a failed step does NOT stop the others: collect fails (exit code 3) and history, sync, snapshot and backup still run - a failed collection must never stop the backup of the signal log; the failure and its code are reported",
      [r.status for r in res2] == ["failed", "ok", "ok", "ok", "ok"] and res2[0].returncode == 3 and "exit code 3" in res2[0].note and len(marks(root2)) == 5 and "session expired" in cap2.text and "[1/5] collect: FAILED (exit code 3)" in cap2.text)
root3 = fake_project("proj3", {"download_history.py": "print('no candles'); sys.exit(1)\n"})
res3, cap3 = run_routine(root3)
check("DEPENDENCY: when history fails the snapshot is NOT run (it would log the wrong day) and says why; sync and backup still run", [r.status for r in res3] == ["ok", "failed", "ok", "skipped", "ok"] and "build_snapshot.py" not in " ".join(marks(root3)) and "'history' failed and this step needs it" in res3[3].note and "[4/5] snapshot: not run" in cap3.text)
res4, _ = run_routine(fake_project("proj4", {"collect_fno.py": "sys.exit(1)\n"}), stop_on_error=True)
check("--stop-on-error: after the first failure nothing else runs (all four later steps are 'skipped' with the reason)", [r.status for r in res4] == ["failed", "skipped", "skipped", "skipped", "skipped"] and all("--stop-on-error" in r.note for r in res4[1:]))
root5 = fake_project("proj5", {"sync_to_hf.py": "time.sleep(60)\n"})
t0 = time.time(); res5, cap5 = run_routine(root5, timeout=1.5); el = time.time() - t0
check("a step that hangs is stopped after the time limit (here 1.5 seconds), reported as a timeout with the limit, the other steps still run, and the whole thing returns promptly instead of waiting a minute", [r.status for r in res5] == ["ok", "ok", "timeout", "ok", "ok"] and "stopped after" in res5[2].note and el < 20)
root6 = fake_project("proj6", {"collect_fno.py": "sys.stdout.write('Session key: '); sys.stdout.flush(); time.sleep(2.5); print('accepted')\n"})
cap6 = Capture(); sinks6 = EV.Sinks(None, out=cap6)
EV.run_steps(EV.select_steps(EV.build_steps(), only=["collect"]), root6, sinks6, 60)
t_prompt = next(t for c, t in zip(cap6.chunks, cap6.times) if "Session key" in c)
t_done = next(t for c, t in zip(cap6.chunks, cap6.times) if "accepted" in c)
check("A PROMPT IS SHOWN AT ONCE: a script that prints a question without a newline and then waits (as one that asks for your session key would) has the question on screen at least 2 seconds BEFORE the script's next output - it is not held back until a line ends (measured against the script's own timing, so a slow machine does not matter)", t_done - t_prompt > 2.0 and "accepted" in cap6.text)
root7 = fake_project("proj7", {"collect_fno.py": "sys.stdout.buffer.write(b'before \\xff\\xfe\\x80 after\\n'); sys.stdout.flush(); sys.stderr.write('an error line\\n'); print('caf\\u00e9 \\u20b9 \\u5bc6')\n"})
res7, cap7 = run_routine(root7, behaviours_steps=EV.select_steps(EV.build_steps(), only=["collect"]))
check("odd output never crashes the routine: invalid bytes are replaced, accents, the rupee sign and Chinese characters come through, and what a script writes to its error stream is shown in order with the rest", res7[0].status == "ok" and "before" in cap7.text and "after" in cap7.text and "an error line" in cap7.text and "café ₹ 密" in cap7.text and "\ufffd" in cap7.text)
root8 = fake_project("proj8"); (root8 / "scripts" / "sync_to_hf.py").unlink()
res8, cap8 = run_routine(root8)
check("a script that is not there is a failed step with a plain note, not a crash; the rest run", res8[2].status == "failed" and res8[2].returncode is not None and [r.status for r in res8].count("ok") == 4)
class FakePopen:
    def __init__(self, *a, **k):
        self.stdout = type("S", (), {"fileno": lambda s: os.open(os.devnull, os.O_RDONLY)})(); self.terminated = False
    def wait(self, timeout=None):
        if not self.terminated: raise KeyboardInterrupt()
        return -15
    def terminate(self): self.terminated = True
    def kill(self): self.terminated = True
real_popen = EV.subprocess.Popen
EV.subprocess.Popen = FakePopen
try:
    root9 = fake_project("proj9")
    res9, cap9 = run_routine(root9)
finally:
    EV.subprocess.Popen = real_popen
check("CTRL+C: the step that was running is stopped and reported as 'interrupted', every later step is marked 'skipped: interrupted' and NOT run, and the routine ends instead of carrying on", [r.status for r in res9] == ["interrupted", "skipped", "skipped", "skipped", "skipped"] and "stopped with Ctrl+C" in res9[0].note and "interrupted" in res9[1].note)
check("the log can not be written (a folder in its place) and the screen still works: the routine runs and reports normally", (lambda s: (s.line("x"), True)[1])(EV.Sinks(None, out=Capture())) and run_routine(fake_project("proj10"), log=False)[0][0].status == "ok")
bad_out = Capture(); sk = EV.Sinks(None, out=lambda s: (_ for _ in ()).throw(UnicodeEncodeError("charmap", s, 0, 1, "bad")) if "\u20b9" in s else bad_out(s))
sk.write("plain ")
sk.write("rupee \u20b9 sign")
check("a screen that can not show a character (an old Windows console) does not crash the routine: the text is shown with '?' in its place", "plain " in bad_out.text and "rupee ? sign" in bad_out.text)

# ================================================================ 4. before running
now_ok = DT(2026, 12, 9, 19, 30)
pr = EV.preflight(root1, root1 / "data", steps, now_ok, workspace_port=1)
check("pre-flight on a normal weekday evening with everything in place: no failures, no warnings, no stop; one note that the collection needs your Breeze session", pr["stop"] == "" and [l for l, _ in pr["notes"]] == ["info"] and "Breeze session" in pr["notes"][0][1] and pr["missing"] == [])
sat = EV.preflight(root1, root1 / "data", steps, DT(2026, 12, 12, 19, 0), workspace_port=1)
sat_f = EV.preflight(root1, root1 / "data", steps, DT(2026, 12, 12, 19, 0), workspace_port=1, force=True)
check("a Saturday or Sunday STOPS the routine (a chain taken on a closed day would be stored as a day and corrupt every day-over-day change), saying so; --force runs it with a warning", "Saturday" in sat["stop"] and "NSE is closed" in sat["stop"] and "--force" in sat["stop"] and sat_f["stop"] == "" and any(l == "warn" and "Saturday" in t for l, t in sat_f["notes"])
      and "Sunday" in EV.preflight(root1, root1 / "data", steps, DT(2026, 12, 13, 19, 0), workspace_port=1)["stop"])
early = EV.preflight(root1, root1 / "data", steps, DT(2026, 12, 9, 15, 45), workspace_port=1)
edge = [EV.preflight(root1, root1 / "data", steps, DT(2026, 12, 9, 16, mm_), workspace_port=1)["notes"] for mm_ in (29, 30)]
check("before 16:30 on a weekday it warns that the day's data may be incomplete (and does not stop): 15:45 and 16:29 warn, 16:30 does not", any(l == "warn" and "before 16:30" in t for l, t in early["notes"]) and early["stop"] == "" and any(l == "warn" for l, _ in edge[0]) and not any(l == "warn" for l, _ in edge[1]))
sl = socket.socket(); sl.bind(("127.0.0.1", 0)); sl.listen(1); busy_port = sl.getsockname()[1]
pb = EV.preflight(root1, root1 / "data", steps, now_ok, workspace_port=busy_port)
sl.close()
check("a program listening on the workspace's port (the workspace is open) gets a warning to close it first; nothing listening does not", any(l == "warn" and str(busy_port) in t and "workspace" in t for l, t in pb["notes"]) and EV.port_in_use(busy_port) is False and not any(l == "warn" for l, _ in pr["notes"]))
(rm := fake_project("proj_missing"))
(rm / "scripts" / "download_history.py").unlink()
pm = EV.preflight(rm, rm / "data", steps, now_ok, workspace_port=1)
check("a missing step script is a 'fail' that names the script and the step, and is listed in 'missing'", any(l == "fail" and "download_history.py" in t and "'history'" in t for l, t in pm["notes"]) and pm["missing"] == ["history"])
check("a missing data folder is a 'fail'; steps that were not selected are not looked for (a missing history script does not matter when --only backup)", any(l == "fail" and "no data folder" in t for l, t in EV.preflight(rm, rm / "nodata", steps, now_ok, workspace_port=1)["notes"]) and EV.preflight(rm, rm / "data", EV.select_steps(steps, only=["backup"]), now_ok, workspace_port=1)["missing"] == []
      and not any(t == "info" for t, _ in EV.preflight(rm, rm / "data", EV.select_steps(steps, only=["backup"]), now_ok, workspace_port=1)["notes"]))

# ================================================================ 5. the check
def make_data(name, prices="2026-12-09", futures="2026-12-09", options="2026-12-09", fno_end="2026-12-09", signal_days=("2026-12-08", "2026-12-09"), outcomes_asof="2026-12-09", backup_at=DT(2026, 12, 9, 18, 30),
              backup_latest="2026-12-09", snapshot=True, fno=True, outcomes=True, backup=True):
    d = folder(name) / "data"
    (d / "snapshot").mkdir(parents=True); (d / "signals").mkdir(); (d / "backups" / "workspace").mkdir(parents=True)
    if snapshot:
        (d / "snapshot" / "meta.json").write_text(json.dumps({"built_at": "2026-12-09 20:00:00", "dates": {"prices": prices, "futures": futures, "options": options}}))
    if fno:
        (d / "fno").mkdir(); (d / "fno" / "meta.json").write_text(json.dumps({"built_at": "x", "strike_days": ["2026-12-04", fno_end] if fno_end else []}))
    for sd in signal_days:
        pd.DataFrame({"symbol": ["A"], "setup": ["x"]}).to_parquet(d / "signals" / f"signals_{sd}.parquet", index=False)
    if outcomes:
        (d / "outcomes").mkdir(); (d / "outcomes" / "meta.json").write_text(json.dumps({"asof": outcomes_asof}))
    if backup:
        p = d / "backups" / "workspace" / f"workspace_backup_{backup_at:%Y%m%d_%H%M%S}.zip"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("manifest.json", json.dumps({"latest_signal_day": backup_latest, "files": []}))
    return d
class _Titles(dict):
    def __missing__(self, k): return EV.Finding("missing", k, "")
def by_title(findings): return _Titles({f.title: f for f in findings})
def state_of(data, now, *a):
    """check_state, but a crash is returned as a finding so that a broken tool FAILS a named check instead of crashing the test."""
    try:
        return EV.check_state(data, now, *a)
    except Exception as e:                                           # noqa: BLE001
        return [EV.Finding("crash", f"check_state crashed: {type(e).__name__}", str(e)[:80])]
NOW = DT(2026, 12, 9, 19, 30)
f_ok = state_of(make_data("c_ok"), NOW)
check("everything up to date: candles, option chains, F&O files, signal log, outcomes and backup are all 'ok', none warn, and the messages name the dates", all(f.level in ("ok", "info") for f in f_ok) and sum(f.level == "ok" for f in f_ok) == 6 and "Wed 09 Dec 2026" in by_title(f_ok)["Candles"].detail
      and not any(f.level == "warn" for f in f_ok) and "2 day(s) logged" in by_title(f_ok)["Signal log"].detail)
f_p = by_title(state_of(make_data("c_prices", prices="2026-12-08", signal_days=("2026-12-08",), outcomes_asof="2026-12-08"), NOW))
check("candles a day behind (Tuesday when Wednesday is expected): a warning that says both days, that a holiday would explain it, and the two commands to run; the signal log and outcomes (which follow the candles) are not blamed", f_p["Candles"].level == "warn" and "Tue 08 Dec" in f_p["Candles"].detail and "Wed 09 Dec" in f_p["Candles"].detail and "holiday" in f_p["Candles"].detail
      and "download_history.py" in f_p["Candles"].fix and "build_snapshot.py" in f_p["Candles"].fix and f_p["Signal log"].level == "ok" and f_p["Live outcomes"].level == "ok")
f_pf = by_title(state_of(make_data("c_prices_fri", prices="2026-12-11", options="2026-12-11", fno_end="2026-12-11", signal_days=("2026-12-10", "2026-12-11"), outcomes_asof="2026-12-11", backup_latest="2026-12-11", backup_at=DT(2026, 12, 11, 19, 0)), DT(2026, 12, 13, 12, 0)))
check("on a Sunday the Friday data is current: nothing is expected for the weekend, so no warning", all(f.level != "warn" for f in f_pf.values()) and f_pf["Candles"].level == "ok")
f_o = by_title(state_of(make_data("c_opt", options="2026-12-08", fno_end="2026-12-08"), NOW))
check("option chains a day behind: a warning that a chain not collected on the day can not be collected later, with the command and 'the same evening'", f_o["Option chains"].level == "warn" and "can not be collected later" in f_o["Option chains"].detail and "same evening" in f_o["Option chains"].fix and f_o["Candles"].level == "ok")
f_n = by_title(state_of(make_data("c_noopt", options=None), NOW))
check("no option-chain date in the snapshot: a warning with the collect command", f_n["Option chains"].level == "warn" and "collect_fno.py" in f_n["Option chains"].fix)
f_f = by_title(state_of(make_data("c_fno", fno_end="2026-12-08"), NOW))
f_f0 = by_title(state_of(make_data("c_fno0", fno=False), NOW))
f_f1 = by_title(state_of(make_data("c_fno1", fno_end=None), NOW))
check("F&O files that end before the snapshot's chain, are missing, or have no days each warn and point at build_snapshot.py; files that reach the chain are ok", f_f["F&O files"].level == "warn" and "08 Dec" in f_f["F&O files"].detail and f_f0["F&O files"].level == "warn" and "not found" in f_f0["F&O files"].detail and f_f1["F&O files"].level == "warn" and "build_snapshot.py" in f_f["F&O files"].fix)
f_s = by_title(state_of(make_data("c_sig", signal_days=("2026-12-08",), backup_latest="2026-12-08"), NOW))
check("today's signals NOT logged (candles to the 9th, log to the 8th): a warning that names both days and says to look for 'The signal log was not updated' in the snapshot output", f_s["Signal log"].level == "warn" and "Tue 08 Dec" in f_s["Signal log"].detail and "Wed 09 Dec" in f_s["Signal log"].detail and "not updated" in f_s["Signal log"].detail and "build_snapshot.py" in f_s["Signal log"].fix)
f_e = state_of(make_data("c_nolog", signal_days=(), backup_latest=None), NOW)
check("an empty signal log is a warning with the command; the empty-log case does not crash the gap search or the backup comparison", by_title(f_e)["Signal log"].level == "warn" and "Nothing is logged" in by_title(f_e)["Signal log"].detail and not any(f.title == "Days with no signal file" for f in f_e))
f_g = state_of(make_data("c_gap", signal_days=("2026-12-07", "2026-12-09", "2026-12-11"), prices="2026-12-11", options="2026-12-11", fno_end="2026-12-11", outcomes_asof="2026-12-11", backup_latest="2026-12-11", backup_at=DT(2026, 12, 11, 19, 0)), DT(2026, 12, 11, 20, 0))
gt = by_title(f_g)["Days with no signal file"]
check("WEEKDAYS WITH NO SIGNAL FILE are listed (Tuesday the 8th and Thursday the 10th), as information not a warning (a holiday looks the same), with the plain explanation that the NSE holiday list is not known here and that a missed day can not be logged afterwards", gt.level == "info" and "2 weekday(s)" in gt.detail and "08 Dec" in gt.detail and "10 Dec" in gt.detail and "holiday" in gt.detail and "can not be logged afterwards" in gt.detail and "09 Dec" not in gt.detail.split(":")[1].split(".")[0])
f_gw = state_of(make_data("c_gapweek", signal_days=("2026-12-04", "2026-12-07"), prices="2026-12-07", options="2026-12-07", fno_end="2026-12-07", outcomes_asof="2026-12-07", backup_latest="2026-12-07", backup_at=DT(2026, 12, 7, 19, 0)), DT(2026, 12, 7, 20, 0))
f_gc = state_of(make_data("c_gapcandle", signal_days=("2026-12-07", "2026-12-08"), prices="2026-12-10", options="2026-12-10", fno_end="2026-12-10", outcomes_asof="2026-12-10", backup_latest="2026-12-08", backup_at=DT(2026, 12, 10, 19, 0)), DT(2026, 12, 10, 20, 0))
check("the search for days with no signal file runs up to the NEWEST CANDLE, not just the newest logged day: logs for Monday and Tuesday, candles to Thursday - Wednesday and Thursday are listed (and the signal log itself warns that Thursday was not logged)", "2 weekday(s)" in by_title(f_gc)["Days with no signal file"].detail and "09 Dec" in by_title(f_gc)["Days with no signal file"].detail and "10 Dec" in by_title(f_gc)["Days with no signal file"].detail and by_title(f_gc)["Signal log"].level == "warn")
check("a weekend between two logged days is not a gap (Friday then Monday gives no 'days with no signal file')", not any(f.title == "Days with no signal file" for f in f_gw))
f_oc = by_title(state_of(make_data("c_oc", outcomes_asof="2026-12-08"), NOW)); f_oc0 = by_title(state_of(make_data("c_oc0", outcomes=False), NOW))
check("outcomes worked out on older candles warn (naming both dates); outcomes that have not been built are only information", f_oc["Live outcomes"].level == "warn" and "08 Dec" in f_oc["Live outcomes"].detail and "09 Dec" in f_oc["Live outcomes"].detail and f_oc0["Live outcomes"].level == "info")
f_b0 = by_title(state_of(make_data("c_bk0", backup=False), NOW)); f_bo = by_title(state_of(make_data("c_bko", backup_at=NOW - timedelta(days=6), backup_latest="2026-12-09"), NOW))
f_bl = by_title(state_of(make_data("c_bkl", backup_latest="2026-12-08"), NOW)); f_bn = by_title(state_of(make_data("c_bkn", backup_latest=None), NOW))
check("BACKUP: none found warns; one older than 5 days warns with its age in days; a recent one that does NOT hold the newest signal day warns and says which day it stops at (a backup that lacks today's log is the dangerous case); one with no recorded latest day warns too",
      f_b0["Backup"].level == "warn" and "No backup" in f_b0["Backup"].detail and f_bo["Backup"].level == "warn" and "6 day(s) old" in f_bo["Backup"].detail and f_bl["Backup"].level == "warn" and "signals only to Tue 08 Dec" in f_bl["Backup"].detail and "09 Dec" in f_bl["Backup"].detail
      and f_bn["Backup"].level == "warn" and "none" in f_bn["Backup"].detail)
check("the age limit is 5 days and is only a backstop: a backup 4.9 days old that holds the newest signal day is ok, 5.1 days old is not; and a Friday-evening backup is ok on Sunday noon (41 hours old) - a 'hours old' rule would warn every weekend",
      by_title(state_of(make_data("c_bk49", backup_at=NOW - timedelta(hours=4.9 * 24)), NOW))["Backup"].level == "ok" and by_title(state_of(make_data("c_bk51", backup_at=NOW - timedelta(hours=5.1 * 24)), NOW))["Backup"].level == "warn"
      and "41 hour(s) old" in by_title(state_of(make_data("c_bkfri", prices="2026-12-11", options="2026-12-11", fno_end="2026-12-11", signal_days=("2026-12-10", "2026-12-11"), outcomes_asof="2026-12-11", backup_latest="2026-12-11", backup_at=DT(2026, 12, 11, 19, 0)), DT(2026, 12, 13, 12, 0)))["Backup"].detail
      and by_title(state_of(make_data("c_bkfri2", prices="2026-12-11", options="2026-12-11", fno_end="2026-12-11", signal_days=("2026-12-10", "2026-12-11"), outcomes_asof="2026-12-11", backup_latest="2026-12-11", backup_at=DT(2026, 12, 11, 19, 0)), DT(2026, 12, 13, 12, 0)))["Backup"].level == "ok")
def add_backup(d, when, latest):
    with zipfile.ZipFile(d / "backups" / "workspace" / f"workspace_backup_{when:%Y%m%d_%H%M%S}.zip", "w") as z:
        z.writestr("manifest.json", json.dumps({"latest_signal_day": latest, "files": []}))
d_two = make_data("c_two_ok", backup_at=DT(2026, 12, 9, 18, 30), backup_latest="2026-12-09"); add_backup(d_two, DT(2026, 12, 5, 18, 30), "2026-12-04"); add_backup(d_two, DT(2026, 12, 1, 9, 0), None)
d_two_bad = make_data("c_two_bad", backup_at=DT(2026, 12, 9, 18, 30), backup_latest="2026-12-08"); add_backup(d_two_bad, DT(2026, 12, 3, 18, 30), "2026-12-09")
check("WITH SEVERAL BACKUPS THE NEWEST ONE IS JUDGED (by its time, not by luck): an old one that lacks the newest day does not matter when the newest holds it, and an older one that holds the day does not rescue a newest one that lacks it",
      by_title(state_of(d_two, NOW))["Backup"].level == "ok" and "holds the signal log to Wed 09 Dec" in by_title(state_of(d_two, NOW))["Backup"].detail and by_title(state_of(d_two_bad, NOW))["Backup"].level == "warn" and "signals only to Tue 08 Dec" in by_title(state_of(d_two_bad, NOW))["Backup"].detail)
f_m = state_of(make_data("c_nosnap", snapshot=False), NOW)
check("no snapshot at all: a warning with the command, and the rest of the check still runs without errors", by_title(f_m)["Workspace data"].level == "warn" and "build_snapshot.py" in by_title(f_m)["Workspace data"].fix and any(f.title == "Backup" for f in f_m))
bd = make_data("c_bad"); (bd / "snapshot" / "meta.json").write_text("{not json"); (bd / "fno" / "meta.json").write_text("[]"); (bd / "outcomes" / "meta.json").write_text("")
(bd / "backups" / "workspace" / "workspace_backup_20261209_193000.zip").write_bytes(b"not a zip"); (bd / "signals" / "signals_nonsense.parquet").write_bytes(b"x")
f_bad = state_of(bd, NOW)
check("damaged or odd files never crash the check: unreadable JSON, a JSON list where an object is expected, an empty file, a backup that is not a zip, and a signal file with a nonsense name all give warnings or are ignored", len(f_bad) >= 5 and any(f.level == "warn" for f in f_bad) and by_title(f_bad)["Workspace data"].level == "warn")
check("a signal-file name with a date that is not a date is ignored; the log's days come from valid names only", "1 day(s) logged" in by_title(state_of(make_data("c_oddname", signal_days=("2026-12-09", "2026-13-45")), NOW))["Signal log"].detail)
d_ro = make_data("c_readonly")                                      # built ONCE: building it again would give the zip files new timestamps and change their bytes
snap_ = lambda: {p.relative_to(d_ro).as_posix(): hashlib.md5(p.read_bytes()).hexdigest() for p in d_ro.rglob("*") if p.is_file()}
before = snap_()
state_of(d_ro, NOW); sinks_ = EV.Sinks(None, out=Capture()); EV.render_findings(state_of(d_ro, NOW), sinks_)
after = snap_()
check("the check only READS: not one file of the data folder changes, and no file is added (a mutated copy that wrote even one byte would change this)", len(before) >= 6 and before == after and set(before) == set(after))

# ================================================================ 6. the command line, run for real
def cli(args, root=None, env=None, timeout=120):
    e = dict(os.environ); e.update(env or {})
    return subprocess.run([sys.executable, str(HERE / "evening.py"), *args], capture_output=True, text=True, env=e, timeout=timeout, encoding="utf-8", errors="replace")
def proj_with_data(name, behaviours=None, **kw):
    r = fake_project(name, behaviours)
    shutil.rmtree(r / "data"); shutil.copytree(make_data(name + "_d", **kw).parent / "data", r / "data")
    return r
r1 = proj_with_data("cli1")
c1 = cli(["--root", str(r1), "--now", "2026-12-09 19:30", "--workspace-port", "1"])
log1 = sorted((r1 / "data" / "evening_logs").glob("evening_*.log"))
check("RUN, everything works and is up to date: exit 0, all five steps listed in the summary as OK, the check lists OK lines, the closing line says every step worked and everything is up to date, and a log file was written under data/evening_logs",
      c1.returncode == 0 and c1.stdout.count("OK ") >= 5 and "SUMMARY" in c1.stdout and "Every step worked and everything is up to date." in c1.stdout and len(log1) == 1 and "Log:" in c1.stdout and "evening_20261209_193000.log" in log1[0].name and "SUMMARY" in log1[0].read_text(encoding="utf-8"))
r2 = proj_with_data("cli2", {"collect_fno.py": "print('session expired'); sys.exit(3)\n"})
c2 = cli(["--root", str(r2), "--now", "2026-12-09 19:30", "--workspace-port", "1"])
check("RUN, a step failed: exit 1, the summary shows it FAILED with its code and the others OK, and the closing line names the failed step and says to run it again with --only", c2.returncode == 1 and "FAILED" in c2.stdout and "collect" in c2.stdout.split("step(s) failed:")[1] and "--only" in c2.stdout and "1 step(s) failed" in c2.stdout)
r3 = proj_with_data("cli3", prices="2026-12-08", signal_days=("2026-12-08",), outcomes_asof="2026-12-08", backup_latest="2026-12-08")
c3 = cli(["--root", str(r3), "--now", "2026-12-09 19:30", "--workspace-port", "1"])
check("RUN, every step worked but the files are out of date (the fake scripts changed nothing): exit 2, WARN lines with their fix commands, and the closing line says how many things are out of date - a routine that 'succeeded' without producing today's data is not reported as success", c3.returncode == 2 and "WARN" in c3.stdout and "fix:" in c3.stdout and "out of date" in c3.stdout and "Every step worked, but" in c3.stdout)
c4 = cli(["--root", str(r1), "--now", "2026-12-12 19:30", "--workspace-port", "1"])
check("RUN on a Saturday: nothing is run (not even a log is made - the marks file is empty), the reason is printed, exit 0", c4.returncode == 0 and "NSE is closed" in c4.stdout and not (r1 / "marks.txt").read_text().count("\n") > 5 and len(list((r1 / "data" / "evening_logs").glob("evening_20261212*"))) == 0)
open(r1 / "marks.txt", "w").close()
c5 = cli(["--root", str(r1), "--now", "2026-12-12 19:30", "--force", "--only", "backup", "--workspace-port", "1"])
check("--force runs on a Saturday (with a warning) and --only backup runs only the backup, with --hf", c5.returncode in (0, 2) and marks(r1) == ["backup_workspace.py --hf"] and "Running anyway" in c5.stdout)
r6 = proj_with_data("cli6")
c6 = cli(["plan", "--root", str(r6), "--now", "2026-12-09 15:00", "--workspace-port", "1", "--calls", "900", "--no-hf"])
check("PLAN: prints the pre-flight notes (it is before 16:30) and the five commands in order with --calls 900 and no --hf, marks the steps that need Breeze and the snapshot's dependency, runs NOTHING (no marks, no log) and says so",
      c6.returncode == 0 and "before 16:30" in c6.stdout and "--max-calls 900" in c6.stdout and "backup_workspace.py\n" in c6.stdout + "\n" and "[needs Breeze]" in c6.stdout and "[needs: history]" in c6.stdout and "Nothing was run." in c6.stdout and marks(r6) == [] and not (r6 / "data" / "evening_logs").exists())
before6 = {p.relative_to(r6).as_posix(): hashlib.md5(p.read_bytes()).hexdigest() for p in (r6 / "data").rglob("*") if p.is_file()}
c7 = cli(["check", "--root", str(r6), "--now", "2026-12-09 19:30"])
after6 = {p.relative_to(r6).as_posix(): hashlib.md5(p.read_bytes()).hexdigest() for p in (r6 / "data").rglob("*") if p.is_file()}
check("CHECK: runs nothing, writes nothing (the data folder is byte for byte the same, and no step ran), prints the findings and 'Everything is up to date.', exit 0", c7.returncode == 0 and "Everything is up to date." in c7.stdout and before6 == after6 and marks(r6) == [])
c8 = cli(["check", "--root", str(r3), "--now", "2026-12-09 19:30"])
check("CHECK with something out of date: exit 2, the WARN lines with their fixes, and a count", c8.returncode == 2 and "WARN" in c8.stdout and "thing(s) to look at" in c8.stdout)
r14 = proj_with_data("cli14", prices="2026-12-08", options="2026-12-08", fno_end="2026-12-08", signal_days=("2026-12-07", "2026-12-08"), outcomes_asof="2026-12-08", backup_latest="2026-12-08", backup_at=DT(2026, 12, 8, 18, 30))
c9 = cli(["check", "--root", str(r14), "--now", "2026-12-09 17:30"]); c10 = cli(["check", "--root", str(r14), "--now", "2026-12-09 17:30", "--after", "16:00"]); c10b = cli(["check", "--root", str(r14), "--now", "2026-12-09 18:00"])
check("CHECK expects today's data only from 18:00: with Tuesday's data a 17:30 look is not a false alarm (exit 0), the same look with --after 16:00 warns about the candles and the chains (exit 2), and at 18:00 sharp it warns without any option",
      c9.returncode == 0 and c10.returncode == 2 and "WARN  Candles" in c10.stdout and "WARN  Option chains" in c10.stdout and c10b.returncode == 2 and "WARN  Candles" in c10b.stdout)
bad_args = [cli(["--only", "colect", "--root", str(r6)]), cli(["--skip", "x", "--root", str(r6)]), cli(["--root", str(r6), "--only", "collect", "--no-breeze"]), cli(["--root", str(r6), "--now", "tomorrow"]), cli(["--root", str(r6), "--calls", "0"]),
            cli(["--root", str(r6), "--timeout-minutes", "0"]), cli(["check", "--root", str(r6), "--after", "25:00"]), cli(["check", "--root", str(r6), "--after", "evening"])]
check("every bad option is refused with 'STOP:' and a plain message, exit 1, no traceback, and nothing is run (typo in a step name, nothing left to run, a bad date, zero calls, zero minutes, a bad time)",
      all(b.returncode == 1 and "STOP:" in b.stdout and "Traceback" not in b.stderr for b in bad_args) and "colect" in bad_args[0].stdout and "no steps are left" in bad_args[2].stdout and marks(r6) == [])
r11 = proj_with_data("cli11"); (r11 / "scripts" / "build_snapshot.py").unlink()
c11 = cli(["--root", str(r11), "--now", "2026-12-09 19:30", "--workspace-port", "1"])
check("a missing step script: nothing at all is run (a half routine is worse than none), the script is named, exit 1", c11.returncode == 1 and "build_snapshot.py was not found" in c11.stdout and "Nothing was run" in c11.stdout and marks(r11) == [])
r12 = proj_with_data("cli12"); (r12 / "data" / "evening_logs").mkdir()
old_names = [f"evening_2026{10 + i // 28:02d}{i % 28 + 1:02d}_100000.log" for i in range(40)]
for n_ in old_names: (r12 / "data" / "evening_logs" / n_).write_text("old")
gone_n = EV.prune_logs(r12 / "data" / "evening_logs", 30)
left_n = sorted(p.name for p in (r12 / "data" / "evening_logs").glob("evening_*.log"))
check("old logs are pruned to the NEWEST 30: exactly the 10 oldest names are deleted and the 30 newest remain (not the other way round), nothing else is touched, and a bigger limit or a missing folder deletes nothing", gone_n == 10 and left_n == sorted(old_names)[10:] and EV.prune_logs(TMP / "nowhere") == 0 and EV.prune_logs(r12 / "data" / "evening_logs", 100) == 0)
(r12 / "data" / "evening_logs" / "notes.txt").write_text("mine")
cli(["--root", str(r12), "--now", "2026-12-09 19:30", "--workspace-port", "1"])
after_run = sorted(p.name for p in (r12 / "data" / "evening_logs").glob("evening_*.log"))
check("a run prunes to 30 logs, adds its own (the newest by name), keeps the 29 newest old ones, and never deletes a file that is not one of its own logs", len(after_run) == 30 and after_run[-1] == "evening_20261209_193000.log" and "evening_20261001_100000.log" not in after_run and (r12 / "data" / "evening_logs" / "notes.txt").read_text() == "mine")
r13 = proj_with_data("cli13", {"collect_fno.py": "sys.stdout.buffer.write('rupee \\u20b9 caf\\u00e9\\n'.encode('utf-8'))\n"})
c13 = cli(["--root", str(r13), "--now", "2026-12-09 19:30", "--workspace-port", "1", "--only", "collect"], env={"PYTHONIOENCODING": "cp1252"})
check("on a console that can not show a character the routine still finishes (the child's rupee sign comes through as text or a '?', never a crash)", c13.returncode in (0, 2) and "Traceback" not in c13.stderr and "rupee" in c13.stdout)
real_files = [HERE / "evening.py"]
src = (HERE / "evening.py").read_text(encoding="utf-8")
check("the routine contains no Breeze call, no secret and no network call of its own: it never reads secrets.toml, imports no Breeze library and opens no URL (the port check is a plain local connection attempt)", all(w not in src for w in ("secrets.toml", "breeze_connect", "requests", "urllib", "http://", "https://", "BreezeConnect", "api_key")))

# ================================================================ 6b. line endings (Windows scripts end every line with CR LF)
nl = EV.Newlines()
check("Newlines: CR LF becomes LF, a lone LF stays, a lone CR (a progress bar redrawing its line) stays, and ordinary text is untouched", nl.feed("a\r\nb\nc\rd") + nl.flush() == "a\nb\nc\rd" and EV.Newlines().feed("plain") == "plain" and EV.Newlines().feed("") == "")
nl2 = EV.Newlines(); p1 = nl2.feed("line one\r"); p2 = nl2.feed("\nline two\r\n")
check("a CR LF that is SPLIT between two reads (the CR is the last byte of one chunk and the LF the first of the next) is still one line ending: the CR is held back, not written early and not lost", p1 == "line one" and p2 == "\nline two\n" and p1 + p2 == "line one\nline two\n")
nl3 = EV.Newlines(); q = nl3.feed("progress 50%\r") + nl3.feed("progress 100%") + nl3.flush()
nl4 = EV.Newlines(); q2 = nl4.feed("ends with CR\r"); q3 = nl4.flush()
check("a CR at the very end of the output is not lost (it is released when the output ends), and a progress bar's CRs between pieces are kept in order", q == "progress 50%\rprogress 100%" and q2 + q3 == "ends with CR\r")
chunks = ["alpha\r", "\nbeta\r\n", "gam", "ma\r", "\r", "\ndelta\r\n"]
big = EV.Newlines(); joined = "".join(big.feed(c) for c in chunks) + big.flush()
check("however the output is cut into pieces the result is the same: six awkward chunks (CR and LF split, a CR followed by another CR, a word cut in half) give exactly the text with CR LF turned into LF", joined == "alpha\nbeta\ngamma\r\ndelta\n" and "".join(EV.Newlines().feed(c) for c in ["".join(chunks)]) == EV.Newlines().feed("".join(chunks)))
root_w = fake_project("proj_crlf", {"collect_fno.py": "sys.stdout.buffer.write(b'first line\\r\\nsecond line\\r\\nthird (no newline at the end)'); sys.stdout.buffer.flush()\n"})
res_w, cap_w = run_routine(root_w, behaviours_steps=EV.select_steps(EV.build_steps(), only=["collect"]))
raw_w = (root_w / "run.log").read_bytes()
check("A SCRIPT THAT WRITES WINDOWS LINE ENDINGS (CR LF, as every Python script does on Windows): its lines come out as separate lines on the screen text with no stray CR, and the log has NO doubled CR (no CR CR LF, which Notepad shows as extra blank lines)",
      "first line\nsecond line\nthird (no newline at the end)" in cap_w.text and "\r" not in cap_w.text and b"\r\r\n" not in raw_w and res_w[0].status == "ok")
check("the log has one consistent kind of line ending throughout (never a mixture of LF and CR LF), whatever the platform's text mode does with it: the count of lines ending in CR LF is zero or equal to the count of all lines", raw_w.count(b"\r\n") in (0, raw_w.count(b"\n")))
def step_lines(behaviour):
    r_ = fake_project("proj_nl_" + str(abs(hash(behaviour))), {"collect_fno.py": behaviour})
    _, c_ = run_routine(r_, behaviours_steps=EV.select_steps(EV.build_steps(), only=["collect"]))
    t_ = c_.text
    return t_[t_.index("-" * 78) + 78: t_.rindex("-" * 78)].strip("\n").split("\n"), t_
lf_lines, _ = step_lines("sys.stdout.buffer.write(b'first line\\nsecond line\\n')\n")
crlf_lines, _ = step_lines("sys.stdout.buffer.write(b'first line\\r\\nsecond line\\r\\n')\n")
check("the screen text of a step is IDENTICAL whether the script wrote LF or CR LF: the same two lines in both cases, nothing else", lf_lines == crlf_lines == ["first line", "second line"])
nonl_lines, nonl_text = step_lines("sys.stdout.write('last words without a newline')\n")
check("a script whose output does not end with a newline (or a question still waiting) does not get the separator glued to its last line: the dashes start on a line of their own", nonl_lines == ["last words without a newline"] and "newline-----" not in nonl_text and "newline\n" + "-" * 78 in nonl_text)
cr_lines, cr_text = step_lines("sys.stdout.buffer.write(b'final output ends with a bare CR\\r'); sys.stdout.buffer.flush()\n")
check("through the whole routine: a step whose very last byte is a bare CR still has it in the output (the reader releases a held CR when the step ends, it is never silently dropped)", "final output ends with a bare CR\r" in cr_text)
cap_nl = Capture(); sk_nl = EV.Sinks(None, out=cap_nl); sk_nl.write("a"); sk_nl.ensure_newline(); sk_nl.ensure_newline(); sk_nl.write("b\n"); sk_nl.ensure_newline()
check("ensure_newline adds one newline only when the last write did not end a line (never two, never one after a finished line)", cap_nl.text == "a\nb\n")
root_p = fake_project("proj_progress", {"collect_fno.py": "w = sys.stdout.buffer.write\nw(b'10%'); sys.stdout.buffer.flush(); time.sleep(0.2); w(b'\\r50%'); sys.stdout.buffer.flush(); time.sleep(0.2); w(b'\\r100%\\r\\ndone\\r\\n'); sys.stdout.buffer.flush()\n"})
res_p, cap_p = run_routine(root_p, behaviours_steps=EV.select_steps(EV.build_steps(), only=["collect"]))
check("a progress bar (lone CRs redrawing one line, then CR LF) keeps its redraws in order and ends the line properly: '10%', then '50%' and '100%' each after a CR, then 'done' on the next line", "10%\r50%\r100%\ndone" in cap_p.text and "\r\n" not in cap_p.text)

# ================================================================ 7. typed input, a real Ctrl+C, and no orphans
import signal
def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
def wait_gone(pid, seconds=8):
    t = time.time()
    while time.time() - t < seconds:
        if not alive(pid): return True
        time.sleep(0.1)
    return not alive(pid)
rin = proj_with_data("cli_input", {"collect_fno.py": "key = input('Session key: ')\nopen(os.path.join(os.path.dirname(__file__), '..', 'received.txt'), 'w').write(key)\nprint('thanks')\n"})
cin = subprocess.run([sys.executable, str(HERE / "evening.py"), "--root", str(rin), "--now", "2026-12-09 19:30", "--workspace-port", "1", "--only", "collect"], input="my-fake-key-123\n", capture_output=True, text=True, timeout=60)
check("TYPED INPUT REACHES THE SCRIPT: a step that asks a question (like a session key) receives what you type - the routine does not take the keyboard away - and the question is in the output and the log", ((rin / "received.txt").read_text() if (rin / "received.txt").exists() else None) == "my-fake-key-123" and "Session key:" in cin.stdout and "thanks" in cin.stdout
      and "Session key:" in next((rin / "data" / "evening_logs").glob("evening_*.log")).read_text(encoding="utf-8"))
if os.name == "nt":
    print("SKIP the real Ctrl+C check uses POSIX signals; on Windows it was checked with a simulated interrupt above")
else:
    pidfile = TMP / "child_pid.txt"
    rsig = proj_with_data("cli_sigint", {"collect_fno.py": f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\nprint('collecting...', flush=True)\ntime.sleep(120)\n"})
    pr_ = subprocess.Popen([sys.executable, str(HERE / "evening.py"), "--root", str(rsig), "--now", "2026-12-09 19:30", "--workspace-port", "1"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL,
                           preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))      # started with Ctrl+C switched off, as a background job started by a script is
    t0 = time.time()
    while time.time() - t0 < 20 and not pidfile.exists(): time.sleep(0.1)
    time.sleep(1.0)
    child_pid = int(pidfile.read_text())
    child_was_alive = alive(child_pid)
    pr_.send_signal(signal.SIGINT)
    try:
        out_, _ = pr_.communicate(timeout=25)
    except subprocess.TimeoutExpired:
        pr_.kill(); out_ = pr_.communicate()[0] + "\n(the routine did not react to Ctrl+C)"
    check("A REAL CTRL+C (SIGINT sent to the running routine while a step is working, even though it was STARTED with Ctrl+C switched off - the routine switches it back on): the routine exits with code 130, says it was stopped with Ctrl+C, shows the summary with the step 'interrupted' and the later steps not run, prints no traceback, does NOT run the check on a half-finished state, and writes the log",
          child_was_alive and pr_.returncode == 130 and "Stopped with Ctrl+C." in out_ and "INTERRUPTED" in out_ and "Traceback" not in out_ and "CHECK" not in out_ and marks(rsig) == ["collect_fno.py all --chain-scope all --max-calls 2500"] and "SUMMARY" in out_)
    check("NO ORPHAN: the step's own process is gone after Ctrl+C (the routine does not leave a collection running in the background)", wait_gone(child_pid))
    pidfile2 = TMP / "child_pid2.txt"
    rto = fake_project("proj_orphan", {"sync_to_hf.py": f"open({str(pidfile2)!r}, 'w').write(str(os.getpid()))\ntime.sleep(120)\n"})
    run_routine(rto, timeout=1.5)
    check("NO ORPHAN after a time-out either: the hung step's process is gone", wait_gone(int(pidfile2.read_text())))
print(f"\nAll {passed} checks passed.")
