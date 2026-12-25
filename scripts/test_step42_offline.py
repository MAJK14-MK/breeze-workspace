"""Step 42 offline test: exchange holidays (config/nse_holidays.txt) in the launcher, poller, routines, schedule, day check and week review.
Read-only: no Breeze call, no session key, nothing in your data or database is changed (temporary folders only).   Run:  python scripts/test_step42_offline.py   Expected: All 31 checks passed."""
import io, json, sys, tempfile, shutil, contextlib
from datetime import datetime, date
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
from core import launcher as LN, market_calendar as MC
import go, intraday as IN, routine as RT, schedule as SC, intraday_review as IR, check_day as CD
H = MC.load(ROOT)
ok = 0
def check(name, cond):
    global ok
    assert cond, name
    ok += 1
    print("  ok ", name)
xmas = datetime(2026, 12, 25, 8, 30)
# launcher
p, why = LN.recommend(xmas, H); check("launcher recommends morning on Christmas, naming it", p == "morning" and "Christmas" in why and "Mon 28 Dec" in why)
for plan in ("day", "poller", "evening"):
    try:
        LN.build_plan(plan, xmas, holidays=H); check(f"{plan} refused on Christmas", False)
    except LN.LauncherError as e:
        check(f"{plan} plan refused on Christmas with the reason", "Christmas" in str(e))
check("morning plan allowed on Christmas", [s.key for s in LN.build_plan("morning", xmas, holidays=H)] == ["morning"])
check("normal Thursday day plan unchanged", [s.key for s in LN.build_plan("day", datetime(2026, 12, 24, 8, 30), holidays=H)] == ["morning", "poller", "vwap", "evening", "backup"])
check("Monday 28 Dec: no morning in the day plan", [s.key for s in LN.build_plan("day", datetime(2026, 12, 28, 8, 30), holidays=H)] == ["poller", "vwap", "evening", "backup"])
check("Tuesday 29 Dec: morning included", LN.default_morning(datetime(2026, 12, 29, 8, 30), H))
check("day after a Tuesday holiday (Wed 25 Nov): no morning (the holiday run did it)", not LN.default_morning(datetime(2026, 11, 25, 8, 30), H))
check("without a calendar: old rules (Wed morning yes, Mon no)", LN.default_morning(datetime(2026, 11, 25, 8, 30)) and not LN.default_morning(datetime(2026, 12, 28, 8, 30)))
check("without a calendar: Christmas behaves like any Friday (old behaviour)", LN.recommend(xmas)[0] == "day")
check("weekend poller plan still allowed (scripts refuse themselves, as before)", [s.key for s in LN.build_plan("poller", datetime(2026, 12, 26, 9), holidays=H)] == ["poller"])
# go.py
lines = []
ctx = LN.Context(root=ROOT, now=lambda: datetime(2026, 12, 25, 8, 50), say=lines.append, interactive=False, ask_yes=lambda *a: True)
rc = go.main(["day", "--root", str(ROOT)], ctx=ctx)
check("go.py day on Christmas: STOP with the holiday, exit 1, nothing run", rc == 1 and any("STOP" in l and "Christmas" in l for l in lines))
# intraday.py
class Clock:
    def __init__(s, t): s.t = t
    def now(s): return s.t
    def sleep(s, x): pass
out = io.StringIO(); called = []
rc = IN.main(["run", "--root", str(ROOT)], out=out.write, clock=Clock(datetime(2026, 12, 25, 8, 59)), client_factory=lambda: called.append(1))
check("poller refuses on Christmas before any login", rc == 0 and "Christmas" in out.getvalue() and not called)
out = io.StringIO()
rc = IN.main(["plan", "--root", str(ROOT), "--expiries", "NIFTY:2026-12-29;CNXBAN:2026-12-29", "--db", "/nonexistent.duckdb"], out=out.write, clock=Clock(datetime(2026, 12, 24, 8, 59)))
check("poller plan on a normal Thursday still runs", rc == 0 and "Intraday poll, Thu 24 Dec" in out.getvalue())
out = io.StringIO()
rc = IN.main(["plan", "--root", str(ROOT), "--force", "--expiries", "NIFTY:2026-12-29;CNXBAN:2026-12-29", "--db", "/nonexistent.duckdb"], out=out.write, clock=Clock(datetime(2026, 12, 25, 8, 59)))
check("poller --force still overrides on a holiday", rc == 0 and "Intraday poll, Fri 25 Dec" in out.getvalue())
# routine.py
out = io.StringIO()
rc = RT.main(["evening", "--root", str(ROOT), "--db", "/nonexistent.duckdb", "--now", "2026-12-25 18:00"], out=out.write)
check("evening routine refuses on Christmas", rc == 0 and "exchange holiday (Christmas)" in out.getvalue())
check("morning after Christmas (Mon 28 08:40) expects Thu 24", RT.expected_day(datetime(2026, 12, 28, 8, 40), H) == date(2026, 12, 24))
check("morning on Christmas expects Thu 24", RT.expected_day(datetime(2026, 12, 25, 18, 0), H) == date(2026, 12, 24))
check("without a calendar, expected_day is the old rule", RT.expected_day(datetime(2026, 12, 28, 8, 40)) == date(2026, 12, 25))
pre = RT.preflight("morning", datetime(2026, 12, 25, 18, 0), used=0, holidays=H)
check("morning routine is NOT refused on Christmas evening (like a weekend)", pre["stop"] == "")
pre = RT.preflight("morning", datetime(2026, 12, 24, 18, 0), used=0, holidays=H)
check("morning routine still refused on a normal trading evening", "overnight" in pre["stop"])
# schedule.py: rebuild your 25 Dec state (3 polls, Ctrl+C at 09:21)
tmp = Path(tempfile.mkdtemp()); shutil.copytree(ROOT / "config", tmp / "config")
d = tmp / "data" / "intraday" / "2026-12-25"; d.mkdir(parents=True)
ev = [{"t": "2026-12-25 09:13:00", "kind": "start", "every": 3}] + [{"t": f"2026-12-25 09:{m}:55", "kind": "poll", "slot": f"09:{m+1}"} for m in (14, 17, 20)] + [{"t": "2026-12-25 09:21:00", "kind": "stop", "reason": "interrupted"}]
(d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in ev) + "\n")
(tmp / "data" / "intraday" / "probe").mkdir(); (tmp / "data" / "intraday" / "probe" / "x.parquet").write_text("x")
out = io.StringIO()
rc = SC.main(["now", "--root", str(tmp), "--data", str(tmp / "data"), "--db", str(tmp / "none.duckdb"), "--now", "2026-12-25 18:44"], out=out.write)
s = out.getvalue()
check("schedule on Christmas: no PARTIAL poll and no DUE evening for Fri 25", "for Fri 25 Dec" not in s and "PARTIAL" not in s)
check("schedule says today is a holiday", "exchange holiday (Christmas)" in s)
f = SC.Facts(); f.probe_done = True
items = SC.build_items(datetime(2026, 12, 25, 18, 44), f, SC.learn([], None), set(H), days_ahead=3)
check("schedule: no job at all for Fri 25 Dec, and Monday 28 Dec has its poll", not any(it.job.day == date(2026, 12, 25) for it in items) and any(it.job.kind == "intraday" and it.job.day == date(2026, 12, 28) for it in items))
# intraday_review
days = IR.weekdays_back(date(2026, 12, 28), 10, IR.load_holidays(ROOT))
check("week review skips Christmas", date(2026, 12, 25) not in days and len(days) == 10 and days[0] == date(2026, 12, 14))
# check_day with your real output lines
w1 = "WARN Candles: Newest candles are for Thu 24 Dec 2026 but Fri 25 Dec 2026 is expected. If that day was an exchange holiday this is fine; otherwise Breeze may not have published it yet."
w2 = "WARN Option chains: Newest option chain is for Thu 24 Dec 2026; Fri 25 Dec 2026 is expected. A chain that is not collected on the day can not be collected later."
w3 = "WARN Candles: Newest candles are for Wed 23 Dec 2026 but Thu 24 Dec 2026 is expected."
res = {"schedule": {"found": True, "code": 0, "lines": ["NEXT: at Mon 28 Dec 09:00: python scripts/intraday.py run"], "busy": False, "timeout": False, "error": ""},
       "evening": {"found": True, "code": 0, "lines": [w1, w2, w3], "busy": False, "timeout": False, "error": ""},
       "intraday": {"found": True, "code": 0, "lines": [], "busy": False, "timeout": False, "error": ""}}
att, nxt = CD.analyse(res, H)
check("check_day ignores the two Christmas WARNs but keeps a real one", att == [w3[:150]])
att, _ = CD.analyse(res)
check("check_day without a calendar: unchanged (all three counted)", len(att) == 3)
# the calendar file
check("calendar: 16 holidays in 2026 and 10 in 2027, all weekdays, no bad lines", sum(d.year == 2026 for d in H) == 16 and sum(d.year == 2027 for d in H) == 10 and MC.read_holidays(ROOT)[1] == [])
bad = Path(tempfile.mkdtemp()); (bad / "config").mkdir(); (bad / "config" / "nse_holidays.txt").write_text("2026-12-25 Christmas\n2026-13-01 typo\n")
h2, probs = MC.read_holidays(bad)
check("a typo line is reported and skipped, the rest is used", list(h2) == [date(2026, 12, 25)] and len(probs) == 1)
check("missing file: only weekends closed", MC.load(Path(tempfile.mkdtemp())) == {})
print(f"\nAll {ok} checks passed.")
