"""Apply Step 31 to the three files of yours it has to change. Makes no Breeze call, needs no secrets, does not touch your database.

  scripts/intraday.py         make_client() now delegates to scripts/breeze_login.py, which understands your BreezeClient CLASS (the probe stopped because it only looked for a login FUNCTION).
  scripts/backup_workspace.py after a backup, the intraday option-chain days are archived (and, with --hf, uploaded once to your private dataset). A failure there prints a WARNING and never changes the backup's result.
  workspace/main.py           three new pages in the workspace: Intraday OI, Strategy Desk and Signal Lab.

SAFE BY DESIGN: it first checks that every file it is about to change contains exactly the text it expects, once, and that every new file it relies on is there. If anything does not match it changes NOTHING and
tells you which file and what. It keeps a copy of each changed file in data/backups/step31/. After writing, it checks that the patched files compile and that the new workspace pages import; if they do not
(when they did before) it puts your original files back. It works on Windows line endings and can be run twice.

Run:  python scripts/apply_step31.py
"""
import argparse
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="project folder (default: this project)")
ap.add_argument("--no-import-check", action="store_true", help="skip importing the new pages afterwards")
args = ap.parse_args()
ROOT = Path(args.root)

NEEDED = ["scripts/breeze_login.py", "scripts/intraday_archive.py", "scripts/intraday_calc.py", "workspace/views/_support.py", "workspace/views/intraday.py", "workspace/views/strategy.py",
          "workspace/views/signal_lab.py", "core/opt_greeks.py", "core/opt_strategy.py", "core/signal_lab.py"]

NEW_MAKE_CLIENT = '''def make_client(spec=None):
    """The logged-in Breeze client. Step 31: the work is done by scripts/breeze_login.py, which also understands a BreezeClient class."""
    try:
        import breeze_login                                                  # the file next to this one
    except ImportError:
        raise ClientError("scripts/breeze_login.py was not found next to intraday.py. Extract the Step 31 zip again.")
    return breeze_login.resolve_client(spec, ClientError, root=ROOT)


'''
COMMANDS_MARK = "# ================================================================ commands"

ARCHIVE_HELPER = '''def _archive_intraday(args, root, data, out):
    """After a backup: archive the intraday option-chain days (one verified zip per day, uploaded once with --hf). A failure here is a WARNING; it never changes the backup's own result."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import intraday_archive as ia
    except ImportError:
        return
    try:
        hf = None
        if args.hf:
            s = find_hf_settings(Path(args.secrets) if args.secrets else root / ".streamlit" / "secrets.toml", args.hf_repo)
            hf = {"repo": s["repo"], "token": s["token"]}
        ia.archive_all(data, Path(out).parent / "intraday", hf=hf, dry_run=args.dry_run)
    except Exception as e:                                          # noqa: BLE001
        print(f"WARNING: the intraday archive step failed ({type(e).__name__}: {str(e)[:160]}). The workspace backup above is complete; run  python scripts/intraday_archive.py --hf  to retry.")


'''
COMMAND_LINE_MARK = "# ================================================================ the command line"
CALL_LINE = "_archive_intraday(args, root, data, out)"

PAGES = [("intraday", "intraday", "Intraday OI", ":material/timeline:", "intraday-oi"), ("strategy", "strategy", "Strategy Desk", ":material/calculate:", "strategy-desk"),
         ("signal_lab", "signal_lab", "Signal Lab", ":material/psychology:", "signal-lab")]


def read(path):
    raw = path.read_bytes().decode("utf-8-sig")
    return raw.replace("\r\n", "\n"), "\r\n" in raw


def patch_intraday(t):
    if "breeze_login.resolve_client" in t:
        return t, "already applied"
    if t.count("def make_client(spec=None):") != 1 or t.count(COMMANDS_MARK) != 1:
        raise ValueError("scripts/intraday.py does not contain 'def make_client(spec=None):' and the '# ===== commands' heading exactly once each")
    a, b = t.index("def make_client(spec=None):"), t.index(COMMANDS_MARK)
    if b < a:
        raise ValueError("scripts/intraday.py: the '# ===== commands' heading comes before make_client")
    return t[:a] + NEW_MAKE_CLIENT + t[b:], "will change"


def patch_backup(t):
    if "def _archive_intraday(" in t:
        return t, "already applied"
    if t.count(COMMAND_LINE_MARK) != 1:
        raise ValueError("scripts/backup_workspace.py does not contain the '# ===== the command line' heading exactly once")
    m = list(re.finditer(r'(?m)^([ \t]*)print\("--dry-run only matters together with --hf\."\)\n([ \t]*)return 0$', t))
    if len(m) != 1:
        raise ValueError("scripts/backup_workspace.py: could not find the end of the backup command (the '--dry-run only matters together with --hf.' line followed by 'return 0')")
    indent = m[0].group(2)
    t = t[:m[0].start(2)] + f"{indent}{CALL_LINE}\n" + t[m[0].start(2):]
    i = t.index(COMMAND_LINE_MARK)
    return t[:i] + ARCHIVE_HELPER + t[i:], "will change"


def patch_main(t):
    out, status = t, "will change"
    lm = list(re.finditer(r"(?m)^(from workspace\.views import )([^#\n]+?)([ \t]*#.*)?$", t))
    if len(lm) != 1:
        raise ValueError("workspace/main.py: could not find exactly one 'from workspace.views import ...' line")
    names = [n.strip() for n in lm[0].group(2).split(",") if n.strip()]
    want = [p[1] for p in PAGES]
    entries = [p for p in PAGES if f'("{p[0]}", {p[1]}.render' not in t]
    if all(w in names for w in want) and not entries:
        return t, "already applied"
    merged = sorted(set(names) | set(want))
    new_line = lm[0].group(1) + ", ".join(merged) + (lm[0].group(3) or "")
    out = out[:lm[0].start()] + new_line + out[lm[0].end():]
    dm = list(re.finditer(r'(?m)^([ \t]*)\("data_health", data_health\.render,', out))
    if len(dm) != 1:
        raise ValueError('workspace/main.py: could not find the ("data_health", data_health.render, ...) entry of PAGE_DEFS exactly once')
    indent = dm[0].group(1)
    add = "".join(f'{indent}("{k}", {mod}.render, "{title}", "{icon}", "{path}", False),\n' for k, mod, title, icon, path in entries)
    out = out[:dm[0].start()] + add + out[dm[0].start():]
    return out, status


TARGETS = [("scripts/intraday.py", patch_intraday), ("scripts/backup_workspace.py", patch_backup), ("workspace/main.py", patch_main)]


def can_import(code):
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, cwd=str(ROOT))
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:200]


problems, plan, texts, crlf = [], [], {}, {}
for rel in NEEDED:
    if not (ROOT / rel).exists():
        problems.append(f"{rel} is not there: extract the Step 31 zip into the project folder first.")
for rel, fn in TARGETS:
    p = ROOT / rel
    if not p.exists():
        problems.append(f"{rel} was not found in {ROOT}.")
        continue
    t, crlf[rel] = read(p)
    try:
        new, status = fn(t)
    except ValueError as e:
        problems.append(str(e))
        continue
    texts[rel] = new
    plan.append((rel, status))
for rel, status in plan:
    if status == "will change":
        try:
            compile(texts[rel], rel, "exec")
        except SyntaxError as e:
            problems.append(f"{rel}: the result would not be valid Python ({e.msg}, line {e.lineno}). Nothing was changed.")
if problems:
    print("STOP. Nothing was changed.\n")
    for x in problems:
        print(" -", x)
    print("\nPaste this message into the chat.")
    raise SystemExit(1)
changed = [rel for rel, s in plan if s == "will change"]
if not changed:
    print("Already applied. Nothing to do.")
    raise SystemExit(0)

IMPORT_CODE = "import sys; sys.path.insert(0, %r); import workspace.views.intraday, workspace.views.strategy, workspace.views.signal_lab, core.opt_greeks, core.opt_strategy, core.signal_lab" % str(ROOT)
check_imports = not args.no_import_check
baseline_ok = (True, "") if not check_imports else can_import(IMPORT_CODE)
backup = ROOT / "data" / "backups" / "step31"
backup.mkdir(parents=True, exist_ok=True)
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
saved = {}
for rel in changed:
    saved[rel] = (ROOT / rel).read_bytes()
    (backup / f"{Path(rel).name}.{stamp}.bak").write_bytes(saved[rel])
for rel in changed:
    text = texts[rel].replace("\n", "\r\n") if crlf[rel] else texts[rel]
    tmp = (ROOT / rel).with_name(Path(rel).name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, ROOT / rel)
    print(f"Changed {rel}  (copy kept in data/backups/step31/{Path(rel).name}.{stamp}.bak)")
notes = []
if not check_imports:
    notes.append("the import check was skipped (--no-import-check).")
elif not baseline_ok[0]:
    notes.append(f"the new pages could not be imported even BEFORE the change ({baseline_ok[1]}), so the patched files could not be tested. Run this in the environment you run the workspace in (the one with (.venv) in the prompt).")
else:
    ok, msg = can_import(IMPORT_CODE)
    if not ok:
        for rel, data in saved.items():
            (ROOT / rel).write_bytes(data)
        print(f"\nSTOP. The new pages could not be imported after the change ({msg}), so your original files were put back. Nothing is changed now.")
        print("Paste this message into the chat.")
        raise SystemExit(1)
    print("Import check passed: the new pages and engines load.")
for x in notes:
    print("NOTE:", x)
print("\nDone. Next: python scripts/test_breeze_login_offline.py ; python scripts/test_intraday_archive_offline.py ; python scripts/test_opt_engine_offline.py ; python scripts/test_signal_lab_offline.py ; python scripts/test_workspace_views_offline.py")
