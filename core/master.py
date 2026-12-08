"""Read Breeze's security master files and build the instruments table.

Why this exists: Breeze uses its own stock codes (Reliance is RELIND, SBIN is
STABAN) and the SDK's get_names() can return the wrong instrument (HDFCBANK
matched an old warrant). So we map NSE symbol -> Breeze code ourselves, using
only the equity rows of the master file, and check every code against Breeze
before trusting it (scripts/verify_mapping.py).

The parser reads column NAMES, not positions, and prints what it found. If it
cannot find what it needs, it stops and prints the real headers and labels
instead of guessing or quietly flagging nothing.

Version 2 changes (after the first real run):
- The NSE F&O file is chosen explicitly. BSE files (FOBSEScripMaster.txt) are
  never used.
- The F&O file (about 24 MB) is read as a stream and only the needed columns
  are kept, so memory stays small.
- Instrument labels are matched by pattern (FUT/OPT + IDX/IND/STK), and the
  labels found are printed.
- If no F&O instrument is recognised, it stops with the labels it saw.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import Counter
from pathlib import Path

import pandas as pd

from core import settings

MASTER_DIR = settings.DATA_DIR / "master"
URLS = [
    "https://directlink.icicidirect.com/MotherAppMaster/SecurityMaster.zip",
    "http://directlink.icicidirect.com/NewSecurityMaster/SecurityMaster.zip",
]

# Column names we accept (compared after removing spaces, quotes, underscores, case).
ALIASES = {
    "code":    ["shortname", "stockcode", "isecstockcode", "scripshortname"],
    "nse":     ["exchangecode", "exchangestockcode", "exchangesymbol", "nsesymbol", "symbol"],
    "company": ["companyname", "name", "scripname", "securityname"],
    "series":  ["series"],
    "lot":     ["lotsize", "marketlot", "lot"],
    "instr":   ["instrumentname", "instrumenttype", "instrument"],
}


class MasterError(Exception):
    """Problem reading the master files. The message says what to send us."""


def norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def kind_of(label: str):
    """Classify an F&O instrument label: 'index', 'stock' or None."""
    ins = label.strip().upper()
    if ins.startswith(("FUT", "OPT")):
        if ins.endswith(("IDX", "IND")):
            return "index"
        if ins.endswith("STK"):
            return "stock"
    return None


def download_master(folder: Path = MASTER_DIR) -> str:
    """Download and extract SecurityMaster.zip. Returns the URL that worked."""
    import requests

    folder.mkdir(parents=True, exist_ok=True)
    for url in URLS:
        try:
            r = requests.get(url, timeout=90, headers={"User-Agent": "Mozilla/5.0"})
        except requests.RequestException as e:
            print(f"Could not reach {url}: {type(e).__name__}")
            continue
        if r.status_code == 200 and r.content[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                z.extractall(folder)
            return url
        print(f"{url} -> HTTP {r.status_code}, not a zip file")
    raise MasterError("Download failed from every address.")


def _open(path: Path):
    return open(path, "r", encoding="utf-8-sig", errors="replace", newline="")


def _clean(v: str) -> str:
    return v.strip().strip('"').strip()


def read_headers(path: Path) -> list[str]:
    with _open(Path(path)) as f:
        first = f.readline()
        if not first.strip():
            raise MasterError(f"{Path(path).name} is empty.")
        delim = max([",", "|", "\t", ";"], key=first.count)
        return [_clean(h) for h in next(csv.reader([first], delimiter=delim,
                                                    quotechar='"', skipinitialspace=True))]


def read_table(path: Path, keep: set[str] | None = None) -> tuple[list[str], list[dict]]:
    """Stream a master file. Returns (original headers, rows).

    Row keys are normalised header names. If `keep` is given, only those
    columns are stored, which keeps big files light on memory.
    """
    path = Path(path)
    with _open(path) as f:
        first = f.readline()
        if not first.strip():
            raise MasterError(f"{path.name} is empty.")
        delim = max([",", "|", "\t", ";"], key=first.count)
        f.seek(0)
        reader = csv.reader(f, delimiter=delim, quotechar='"', skipinitialspace=True)
        headers = [_clean(h) for h in next(reader)]
        keys = [norm(h) for h in headers]
        use, seen = [], set()
        for i, k in enumerate(keys):
            if k and k not in seen and (keep is None or k in keep):
                use.append((i, k))
                seen.add(k)
        rows = []
        for rec in reader:
            if not rec:
                continue
            n = len(rec)
            rows.append({k: (_clean(rec[i]) if i < n else "") for i, k in use})
    if not rows:
        raise MasterError(f"{path.name} has a header but no data rows.")
    return headers, rows


def _pick(keys: set[str], role: str):
    for a in ALIASES[role]:
        if a in keys:
            return a
    return None


def _need(keys: set[str], role: str, headers: list[str], fname: str) -> str:
    col = _pick(keys, role)
    if col is None:
        raise MasterError(
            f"{fname}: no column for '{role}'. Looked for {ALIASES[role]}.\n"
            f"The file's headers are: {headers}\n"
            "Paste this message into the chat so the mapping can be adjusted.")
    return col


def find_files(folder: Path = MASTER_DIR, equity_file: str | None = None,
               fno_file: str | None = None) -> tuple[Path, Path]:
    """Pick the NSE equity file and the NSE F&O file. BSE/MCX/CD/MF files are skipped."""
    folder = Path(folder)
    if equity_file and fno_file:
        return folder / equity_file, folder / fno_file
    files = [p for p in folder.iterdir()
             if p.is_file() and p.suffix.lower() in (".txt", ".csv")]
    low = lambda p: p.name.lower()
    fno = [p for p in files
           if re.match(r"^fo", low(p)) and "nse" in low(p) and "bse" not in low(p)]
    eq = [p for p in files
          if low(p).startswith("nse") and "scrip" in low(p)]
    if (not eq and not equity_file) or (not fno and not fno_file):
        raise MasterError(
            "Could not find the NSE equity and NSE F&O files. Files found: "
            f"{[p.name for p in files]}. Re-run with --equity-file NAME --fno-file NAME.")
    eq_p = folder / equity_file if equity_file else min(eq, key=lambda p: len(p.name))
    fno_p = folder / fno_file if fno_file else min(fno, key=lambda p: len(p.name))
    return eq_p, fno_p


def _int(s: str):
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def build_instruments(eq_path: Path, fno_path: Path,
                      allowed_series=("EQ", "BE")) -> tuple[pd.DataFrame, list[str]]:
    """Return (instruments DataFrame, report lines)."""
    log: list[str] = []

    # ---- F&O file: which codes have futures/options, lot sizes, index codes ----
    fh = read_headers(fno_path)
    fkeys = {norm(h) for h in fh}
    f_code = _need(fkeys, "code", fh, fno_path.name)
    f_instr = _pick(fkeys, "instr")
    f_lot = _pick(fkeys, "lot")
    f_exch = "exchangecode" if "exchangecode" in fkeys else None
    f_comp = _pick(fkeys, "company")
    keep = {c for c in (f_code, f_instr, f_lot, f_exch, f_comp) if c}
    _, frows = read_table(fno_path, keep)
    log.append(f"F&O file {fno_path.name}: {len(frows):,} rows | columns used: "
               f"code={f_code}, instrument={f_instr}, lot={f_lot}")

    labels = Counter(r.get(f_instr, "").strip().upper() for r in frows) if f_instr else Counter()
    if f_instr:
        log.append("  Instrument labels: " + ", ".join(f"{k or '(blank)'} x{n}"
                                                       for k, n in labels.most_common(12)))
    else:
        log.append("  WARNING: no instrument column. All F&O codes are treated as "
                   "stocks and no index is detected.")

    index_codes, stock_fno, lots, idx_info = set(), set(), {}, {}
    for r in frows:
        code = r.get(f_code, "").strip()
        if not code:
            continue
        kind = kind_of(r.get(f_instr, "")) if f_instr else "stock"
        if kind == "index":
            index_codes.add(code)
            idx_info.setdefault(code, (r.get(f_exch, "") if f_exch else "",
                                       r.get(f_comp, "") if f_comp else ""))
        elif kind == "stock":
            stock_fno.add(code)
        else:
            continue
        lot = _int(r.get(f_lot, "")) if f_lot else None
        if lot:
            lots.setdefault(code, []).append(lot)

    if not index_codes and not stock_fno:
        raise MasterError(
            f"{fno_path.name}: no F&O instrument was recognised.\n"
            f"Instrument labels found: {dict(labels.most_common(20))}\n"
            f"Headers: {fh}\n"
            "Expected labels like FUTIDX, OPTIDX, FUTSTK, OPTSTK. "
            "Paste this message into the chat so the mapping can be adjusted.")

    lot_of = {c: Counter(v).most_common(1)[0][0] for c, v in lots.items()}
    multi = sum(1 for v in lots.values() if len(set(v)) > 1)
    log.append(f"  Index codes with F&O: {len(index_codes)}")
    for c in sorted(index_codes):
        ex, co = idx_info[c]
        log.append(f"     {c:12s} exchange code: {ex or '-':14s} name: {co or '-'}")
    log.append(f"  Stock codes with F&O: {len(stock_fno)}"
               + (f" | {multi} codes show more than one lot size (most common used)" if multi else ""))

    # ---- Equity file ----
    eh, erows = read_table(eq_path)
    ekeys = set(erows[0].keys())
    e_code = _need(ekeys, "code", eh, eq_path.name)
    e_series = _pick(ekeys, "series")
    e_comp = _pick(ekeys, "company")
    log.append(f"Equity file {eq_path.name}: {len(erows):,} rows | columns: "
               f"code={e_code}, series={e_series}, company={e_comp}")
    if e_series:
        want = {s.upper() for s in allowed_series}
        rows = [r for r in erows if r.get(e_series, "").strip().upper() in want]
        log.append(f"  Kept series {sorted(want)}: {len(rows):,} of {len(erows):,} rows")
    else:
        rows = erows
        log.append("  WARNING: no series column, so warrants/bonds cannot be filtered out.")

    e_nse = None
    for alias in ALIASES["nse"]:
        if alias in ekeys:
            vals = [r.get(alias, "").strip().upper() for r in rows]
            vals = [v for v in vals if v]
            if vals and len(set(vals)) / len(vals) > 0.8:
                e_nse = alias
                break
    if e_nse is None:
        raise MasterError(
            f"{eq_path.name}: found no column holding NSE symbols (each value should be "
            f"nearly unique). Looked for {ALIASES['nse']}.\nHeaders: {eh}\n"
            "Paste this message into the chat so the mapping can be adjusted.")
    log.append(f"  NSE symbol column: {e_nse}")

    prio = {s.upper(): i for i, s in enumerate(allowed_series)}
    seen, dups = {}, 0
    for r in rows:
        sym = r.get(e_nse, "").strip().upper()
        code = r.get(e_code, "").strip()
        if not sym or not code:
            continue
        p = prio.get(r.get(e_series, "").strip().upper(), 99) if e_series else 0
        if sym in seen:
            dups += 1
            if p >= seen[sym][0]:
                continue
        seen[sym] = (p, {
            "nse_symbol": sym, "breeze_code": code,
            "company_name": r.get(e_comp, "") if e_comp else "",
            "is_index": False, "has_fno": code in stock_fno,
            "lot_size": lot_of.get(code) if code in stock_fno else None,
            "mapping_status": "unverified",
        })
    if dups:
        log.append(f"  {dups} duplicate NSE symbols; the preferred series was kept")
    out = [v[1] for v in seen.values()]

    known_codes = {o["breeze_code"] for o in out}
    missing = sorted(stock_fno - known_codes)
    log.append(f"  F&O stock codes NOT found among cash stocks: {len(missing)}"
               + (f" -> {missing[:15]}" if missing else ""))
    flagged = sum(1 for o in out if o["has_fno"])
    log.append(f"  Cash stocks flagged as F&O: {flagged}")

    for code in sorted(index_codes):
        out.append({"nse_symbol": code, "breeze_code": code,
                    "company_name": idx_info[code][1] or code,
                    "is_index": True, "has_fno": True, "lot_size": lot_of.get(code),
                    "mapping_status": "unverified"})

    df = pd.DataFrame(out)
    df["lot_size"] = pd.array(df["lot_size"].tolist(), dtype="Int64")
    return df, log


def store_instruments(con, df: pd.DataFrame) -> int:
    """Save to the instruments table, keeping 'verified' where the code is unchanged."""
    from core import db

    old = {s: (c, st) for s, c, st in con.execute(
        "SELECT nse_symbol, breeze_code, mapping_status FROM instruments").fetchall()}
    df = df.copy()
    df["mapping_status"] = [
        old[s][1] if s in old and old[s][0] == c else "unverified"
        for s, c in zip(df["nse_symbol"], df["breeze_code"])
    ]
    return db.upsert(con, "instruments", df)
