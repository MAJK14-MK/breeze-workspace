"""Step 45 (option A): liquid stocks get a new daily candle every morning; every other NSE stock is updated on Saturdays.

Changes two files (each is copied to <name>.bak_step45 first; if any required piece is not found exactly once, NOTHING is changed):
  scripts/download_history.py   a new choice  --scope daily  = F&O stocks + indices + the symbols in config/daily_symbols.txt
                                (if that file is missing, it falls back to the F&O stocks + indices, as today)
  scripts/routine.py            * the morning candle step runs  download_history.py --scope daily --max-calls 2500
                                * the morning budget estimate is 2,000 calls (was 700)
                                * the candle GATE compares the day's stocks with the stocks of the DAILY list on the previous day, so a
                                  day of weekly-only stocks (Saturday run, first full download) never makes Monday look 'partly published'
  python scripts/apply_step45.py           apply
  python scripts/apply_step45.py --check   show what would change, change nothing
  python scripts/apply_step45.py --undo    put both originals back
"""
import py_compile
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DH = ROOT / "scripts" / "download_history.py"
RT = ROOT / "scripts" / "routine.py"
SUFFIX = ".bak_step45"

DAILY_BLOCK = '''{i}elif args.scope == "daily":                                     # Step 45: F&O stocks + indices + config/daily_symbols.txt
{i}    _daily_file = Path(__file__).resolve().parents[1] / "config" / "daily_symbols.txt"
{i}    _daily = [s.strip().upper().replace("'", "") for s in (_daily_file.read_text(encoding="utf-8").splitlines() if _daily_file.exists() else [])
{i}              if s.strip() and not s.strip().startswith("#")]
{i}    if _daily:
{i}        where += " AND (has_fno OR is_index OR nse_symbol IN (" + ",".join("'" + s + "'" for s in _daily) + "))"
{i}    else:
{i}        print("note: config/daily_symbols.txt is missing or empty, so only the F&O stocks and indices are updated (run scripts/build_daily_list.py).")
{i}        where += " AND (has_fno OR is_index)"'''

HELPER = '''def _daily_scope_sql(root=None) -> str:
    """Step 45: the SQL condition (on instruments i) for the stocks the morning routine updates every day."""
    f = Path(root or ROOT) / "config" / "daily_symbols.txt"
    names = [s.strip().upper().replace("'", "") for s in (f.read_text(encoding="utf-8").splitlines() if f.exists() else []) if s.strip() and not s.strip().startswith("#")]
    if names:
        return "(i.has_fno OR i.is_index OR i.nse_symbol IN (" + ",".join("'" + s + "'" for s in names) + "))"
    return "(i.has_fno OR i.is_index)"


def _scoped_count(con, day) -> int:
    """Step 45: how many stocks OF THE DAILY LIST have a daily candle on `day` (0 when it can not be worked out; the gate then uses the plain count)."""
    try:
        rows = q(con, "SELECT COUNT(DISTINCT c.stock_code) FROM candles_cash c JOIN instruments i ON CAST(i.breeze_code AS VARCHAR) = CAST(c.stock_code AS VARCHAR) "
                      f"WHERE CAST(c.{qi('interval')} AS VARCHAR) = '1day' AND SUBSTR(CAST(c.ts AS VARCHAR), 1, 10) = ? AND {_daily_scope_sql()}", [day.isoformat()])
        return int(rows[0][0] or 0)
    except Exception:                                                # noqa: BLE001
        return 0


'''

GATE_NEW = '''{i}base = _scoped_count(con, days[1][0]) if len(days) > 1 else 0          # Step 45: the daily list's stocks on the previous day
{i}base = base or (days[1][1] if len(days) > 1 else 0)
{i}if newest == expect and len(days) > 1 and base and n < THIN_SHARE * base:'''

EDITS = {
    DH: [
        ("scope choices", re.compile(r'choices=\["fno", "all"\], default="fno"'), lambda m: 'choices=["fno", "all", "daily"], default="fno"', True),
        ("scope help", re.compile(r'all = every cash stock"\)'), lambda m: 'all = every cash stock; daily = F&O + indices + config/daily_symbols.txt (Step 45)")', False),
        ("daily scope", re.compile(r'^([ \t]*)elif args\.scope == "fno":\n[ \t]*where \+= " AND \(has_fno OR is_index\)"[ \t]*$', re.M),
         lambda m: m.group(0) + "\n" + DAILY_BLOCK.format(i=m.group(1)), True),
    ],
    RT: [
        ("budget estimate", re.compile(r'^EVENING_COST, MORNING_COST = 1000, 700\b[^\n]*$', re.M),
         lambda m: ('EVENING_COST, MORNING_COST = 1000, 2000   # Step 45: chains about 930 | candles for the daily list (about 1,500) + futures about 447\n'
                    'HISTORY_CALLS = 2500                      # Step 45: the call limit given to download_history.py --scope daily in the morning'), True),
        ("morning candle step", re.compile(r'EV\.Step\("history", "download_history\.py", \(\), True, \(\), "daily candles from Breeze"\)'),
         lambda m: 'EV.Step("history", "download_history.py", ("--scope", "daily", "--max-calls", str(HISTORY_CALLS)), True, (), "daily candles: F&O stocks, indices and the liquid stocks of config/daily_symbols.txt (Step 45)")', True),
        ("gate helper", re.compile(r'^def check_candles\(', re.M), lambda m: HELPER + m.group(0), True),
        ("gate comparison", re.compile(r'^([ \t]*)if newest == expect and len\(days\) > 1 and days\[1\]\[1\] and n < THIN_SHARE \* days\[1\]\[1\]:[ \t]*$', re.M),
         lambda m: GATE_NEW.format(i=m.group(1)), True),
        ("refusal wording", re.compile(r'so this would spend about 225 Breeze calls to find nothing'),
         lambda m: 'so this would spend about 1,500 Breeze calls to find nothing', False),
    ],
}


def read(p: Path):
    raw = p.read_bytes()
    return raw.decode("utf-8").replace("\r\n", "\n"), b"\r\n" in raw


def main() -> int:
    for p in EDITS:
        if not p.exists():
            print(f"STOP: {p} was not found. Run this from the project folder.")
            return 1
    if "--undo" in sys.argv:
        done = 0
        for p in EDITS:
            b = p.with_name(p.name + SUFFIX)
            if b.exists():
                shutil.copy2(b, p)
                print(f"Restored {p.relative_to(ROOT)}")
                done += 1
        print("Nothing to undo." if not done else "Undo complete.")
        return 0
    plan = {}
    for p, edits in EDITS.items():
        text, crlf = read(p)
        if "Step 45" in text:
            print(f"Already done: {p.relative_to(ROOT)} has the Step 45 change. Nothing changed.")
            return 0
        new = text
        for name, pat, rep, required in edits:
            n = len(pat.findall(new))
            if n == 1:
                new = pat.sub(rep, new, count=1)
                print(f"  {p.name}: {name}")
            elif required:
                print(f"STOP: in {p.name} the {name} was found {n} time(s), expected exactly 1. Nothing changed. Attach {p.name} to the chat.")
                return 1
            else:
                print(f"  {p.name}: {name} not found (harmless, skipped)")
        plan[p] = (new, crlf)
    if "--check" in sys.argv:
        print("Check only: nothing was written.")
        return 0
    for p, (new, crlf) in plan.items():
        shutil.copy2(p, p.with_name(p.name + SUFFIX))
        p.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
    for p in plan:
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as e:
            for q in plan:
                shutil.copy2(q.with_name(q.name + SUFFIX), q)
            print(f"STOP: {p.name} did not compile after the change, so both originals were put back.\n{e}")
            return 1
    print("Done: download_history.py and routine.py updated (originals saved with .bak_step45).")
    print("Check:  python scripts/download_history.py --scope daily --dry-run")
    print("        python scripts/routine.py morning --dry-run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
