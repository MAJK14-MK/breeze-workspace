"""Step 9 diagnosis: show how the master files and the instruments table look.
Makes no Breeze calls and needs no secrets. Prints no secrets.
Stands alone: it does not depend on core/master.py.

Run:  python scripts/diag_master.py
"""
import csv
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db, settings

FOLDER = settings.DATA_DIR / "master"


def read_table(path: Path):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    delim = max([",", "|", "\t", ";"], key=lambda d: lines[0].count(d))
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim, quotechar='"')
    headers = [h.strip() for h in next(reader)]
    rows = [dict(zip(headers, (v.strip() for v in rec))) for rec in reader]
    return delim, headers, rows


def describe(path: Path, max_values: int = 12):
    delim, headers, rows = read_table(path)
    print(f"\n=== {path.name} | {len(rows)} rows | delimiter {delim!r} ===")
    print("Headers:", headers)
    for i, r in enumerate(rows[:2], 1):
        print(f"Row {i}:", {k: v[:28] for k, v in r.items()})
    print("\nColumns with few distinct values (shows how types are labelled):")
    for k in headers:
        counts = {}
        for r in rows:
            v = r.get(k, "")
            counts[v] = counts.get(v, 0) + 1
        if len(counts) <= 30:
            top = sorted(counts.items(), key=lambda kv: -kv[1])[:max_values]
            print(f"  {k}: " + ", ".join(f"{v[:20]!r} x{n}" for v, n in top))


print("=== Files in data/master ===")
files = sorted(p for p in FOLDER.iterdir() if p.is_file())
for p in files:
    print(f"  {p.name:35s} {p.stat().st_size:>10,} bytes")

low = lambda p: p.name.lower()
fno = [p for p in files if re.match(r"^(fo|fno)", low(p)) and p.suffix.lower() in (".txt", ".csv")]
eq = [p for p in files if "nse" in low(p) and "scrip" in low(p) and p not in fno
      and not low(p).startswith(("cd", "bse")) and p.suffix.lower() in (".txt", ".csv")]
print("\nAuto-detected equity files:", [p.name for p in eq])
print("Auto-detected F&O files:   ", [p.name for p in fno])
for p in (min(eq, key=lambda p: len(p.name)) if eq else None,
          min(fno, key=lambda p: len(p.name)) if fno else None):
    if p:
        describe(p)

print("\n=== instruments table ===")
con = db.connect(read_only=True)
q = lambda s: con.execute(s).fetchall()
print("rows:", q("SELECT count(*) FROM instruments")[0][0],
      "| has_fno:", q("SELECT count(*) FROM instruments WHERE has_fno")[0][0],
      "| indices:", q("SELECT count(*) FROM instruments WHERE is_index")[0][0])
print("\nsymbol, breeze_code, is_index, has_fno, lot_size, mapping_status")
for sym in ("RELIANCE", "HDFCBANK", "TCS", "INFY", "SBIN", "NIFTY", "BANKNIFTY", "NIFBAN", "CNXBAN"):
    r = q(f"SELECT nse_symbol, breeze_code, is_index, has_fno, lot_size, mapping_status "
          f"FROM instruments WHERE nse_symbol = '{sym}'")
    print(f"  {sym:10s}", r[0] if r else "NOT IN TABLE")
con.close()
print("\nDiagnosis finished.")
