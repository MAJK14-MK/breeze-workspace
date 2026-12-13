import os, sys
from pathlib import Path

p = Path(__file__).resolve().parent / "test_apply_step35_offline.py"
raw = p.read_bytes().decode("utf-8-sig")
crlf = "\r\n" in raw
t = raw.replace("\r\n", "\n")

A_OLD = '    shutil.copy(PATCHER, root / "scripts" / "apply_step35.py")\n    return root\n'
A_NEW = ('    if new_files:\n'
         '        for src_file in sorted((SANDBOX_ROOT / "core").glob("*.py")):          # whatever your real _fno.py imports (fno_data, fno_engine, opt_greeks ...) must exist in the mini project too\n'
         '            dest = root / "core" / src_file.name\n'
         '            if not dest.exists() and f"core/{src_file.name}" not in skip and src_file.name != "settings.py":\n'
         '                shutil.copy(src_file, dest)\n'
         '    shutil.copy(PATCHER, root / "scripts" / "apply_step35.py")\n    return root\n')
B_OLD = "code1, out1 = patch(P1)\n"
B_NEW = ('code1, out1 = patch(P1)\n'
         'if code1 != 0 or "Import check passed" not in out1:\n'
         '    print("--- what the patcher said in the first check:\\n" + out1 + "---")\n')

if "for src_file in sorted((SANDBOX_ROOT" in t:
    print("Already applied."); sys.exit(0)
if t.count(A_OLD) != 1 or t.count(B_OLD) != 1:
    print("STOP. Nothing was changed: the lines this script edits were not found exactly once in scripts/test_apply_step35_offline.py. Paste this message to the chat.")
    sys.exit(1)
new = t.replace(A_OLD, A_NEW).replace(B_OLD, B_NEW)
compile(new, str(p), "exec")
backup = p.parents[1] / "data" / "backups" / "step35"
backup.mkdir(parents=True, exist_ok=True)
(backup / "test_apply_step35_offline.py.before_fix.bak").write_bytes(p.read_bytes())
tmp = p.with_name(p.name + ".tmp")
tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
os.replace(tmp, p)
print("Changed scripts/test_apply_step35_offline.py (original kept in data/backups/step35/)")