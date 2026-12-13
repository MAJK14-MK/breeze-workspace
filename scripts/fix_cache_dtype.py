import os, sys
from pathlib import Path

p = Path(__file__).resolve().parents[1] / "core" / "fno_features.py"
raw = p.read_bytes().decode("utf-8-sig")
crlf = "\r\n" in raw
t = raw.replace("\r\n", "\n")
OLD = "    return d[DAILY_COLUMNS].reset_index(drop=True)\n"
NEW = ("    out = d[DAILY_COLUMNS].reset_index(drop=True)\n"
       "    for c in (\"date\", \"expiry\"):          # one resolution whatever the path: pandas 3 gives microseconds for dates read from text, a cache file gives nanoseconds\n"
       "        out[c] = _ns(out[c])\n"
       "    return out\n")
if "out[c] = _ns(out[c])" in t:
    print("Already applied."); sys.exit(0)
if t.count(OLD) != 1:
    print("STOP. Nothing was changed: the line  return d[DAILY_COLUMNS].reset_index(drop=True)  was not found exactly once in core/fno_features.py. Paste this message to the chat.")
    sys.exit(1)
new = t.replace(OLD, NEW)
compile(new, str(p), "exec")
backup = p.parents[1] / "data" / "backups" / "step34"
backup.mkdir(parents=True, exist_ok=True)
(backup / "fno_features.py.before_dtype_fix.bak").write_bytes(p.read_bytes())
tmp = p.with_name(p.name + ".tmp")
tmp.write_bytes((new.replace("\n", "\r\n") if crlf else new).encode("utf-8"))
os.replace(tmp, p)
print("Changed core/fno_features.py (original kept in data/backups/step34/)")