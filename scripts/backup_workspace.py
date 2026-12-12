"""Step 21: back up the things in this project that can NOT be recreated, check the backup, and (optionally) copy it to your private Hugging Face dataset.

WHAT IS BACKED UP (always)
  data/signals/        the signal log. Every signal the screener showed, written the evening it was shown and never rewritten. If it is lost, the live track record is lost.
  data/workspace/watchlists.json   your watchlists
  config/              the files you decided by hand (futures_overrides.csv, chain_symbols.txt, ...)
WITH --include-derived
  data/outcomes/, data/backtests/   results that CAN be rebuilt (build_outcomes.py, run_backtest.py) but take time; the backtest's trades file can be a few MB
NEVER BACKED UP
  .streamlit/secrets.toml and anything with 'secret' in its name or ending .env, the database (it already has its own backup, sync_to_hf.py), .venv, temporary and .bak files.
  A backup copied to the cloud must never contain a password or a key. This is checked by the tests.

WHAT A BACKUP IS: one zip file, data/backups/workspace/workspace_backup_YYYYMMDD_HHMMSS.zip, with a manifest.json inside listing every file and its SHA-256. After writing it the tool
reads it back and checks every file against the manifest; a backup that does not verify is deleted and reported. If nothing changed since the last backup, no new file is made.

COMMANDS (python scripts/backup_workspace.py <command>)
  backup     make a backup now (the default when no command is given). Add --hf to copy it to your private Hugging Face dataset.
  list       the backups you have, how old each is, and what is in the newest
  verify     check a backup against its own manifest (the newest one unless you name a file)
  compare    check the newest backup against the live files: has a day of the signal log gone missing, or has a logged row been changed? (it must never be)
  restore    unpack a backup into a NEW folder (never over live files): restore <zip> --to <folder>

HUGGING FACE. The repository and the token are found in .streamlit/secrets.toml (a key whose name contains 'token' with a value that starts hf_, and a key whose name contains 'repo' or
'dataset' with a value like user/name) or given with --hf-repo and the HF_TOKEN environment variable. It refuses to upload unless the repository is PRIVATE, uploads under backups/, checks the file
is there afterwards, and never prints the token. Try  backup --hf --dry-run  first: it shows what it found and what it would do, and sends nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path

FORMAT = 1
NAME_RE = re.compile(r"^workspace_backup_(\d{8})_(\d{6})\.zip$")
MANIFEST = "manifest.json"
STALE_HOURS = 36
KEY_COLUMNS = ["symbol", "setup"]
FROZEN_COLUMNS = ["close", "stop", "t1", "t2", "entry_low", "entry_high", "fo_verdict", "evidence", "logged_at"]
EXCLUDE_DIRS = {".venv", ".streamlit", "__pycache__", ".git", "node_modules"}
EXCLUDE_SUFFIX = (".tmp", ".bak", ".env", ".duckdb", ".pyc", ".wal")
HF_DIR = "backups"


class BackupError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


# ================================================================ what goes in
def is_excluded(path: Path) -> bool:
    """True for anything that must never be backed up: secrets, keys, the database, temporary and backup files, environments."""
    parts = {p.lower() for p in path.parts}
    if parts & EXCLUDE_DIRS:
        return True
    n = path.name.lower()
    return "secret" in n or n.endswith(EXCLUDE_SUFFIX) or n in (".env", "token", "tokens.json")


def collect(root: Path, data: Path, include_derived: bool = False) -> list:
    """[(archive name, path)] of the files to back up, sorted. Archive names are 'data/...' and 'config/...' whatever the folders really are called."""
    out = []

    def add_dir(folder: Path, prefix: str, patterns=("*",), recursive=False):
        if not folder.is_dir():
            return
        for pat in patterns:
            for p in sorted(folder.rglob(pat) if recursive else folder.glob(pat)):
                if p.is_file() and not is_excluded(p.relative_to(folder)) and not is_excluded(p):
                    out.append((f"{prefix}/{p.relative_to(folder).as_posix()}", p))

    add_dir(data / "signals", "data/signals", ("*.parquet",))
    wl = data / "workspace" / "watchlists.json"
    if wl.is_file():
        out.append(("data/workspace/watchlists.json", wl))
    add_dir(root / "config", "config", recursive=True)
    if include_derived:
        add_dir(data / "outcomes", "data/outcomes")
        add_dir(data / "backtests", "data/backtests")
    seen, uniq = set(), []
    for a, p in sorted(out, key=lambda t: t[0]):
        if a not in seen:
            seen.add(a)
            uniq.append((a, p))
    return uniq


def sha256_of(path_or_bytes) -> str:
    h = hashlib.sha256()
    if isinstance(path_or_bytes, (bytes, bytearray)):
        h.update(path_or_bytes)
    else:
        with open(path_or_bytes, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def signal_days(arcnames) -> list:
    return sorted(m.group(1) for a in arcnames for m in [re.match(r"^data/signals/signals_(\d{4}-\d{2}-\d{2})\.parquet$", a)] if m)


# ================================================================ writing and checking a zip
def _write_zip(zip_path: Path, files: list, manifest: dict):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr(MANIFEST, json.dumps(manifest, indent=1))
        for arc, p in files:
            z.write(p, arc)


def read_manifest(zip_path: Path) -> dict:
    try:
        with zipfile.ZipFile(zip_path) as z:
            return json.loads(z.read(MANIFEST).decode("utf-8"))
    except KeyError:
        raise BackupError(f"{Path(zip_path).name} has no {MANIFEST}: it is not a backup made by this tool.")
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        raise BackupError(f"{Path(zip_path).name} can not be read as a backup ({type(e).__name__}).")


def verify_zip(zip_path: Path) -> dict:
    """Check a backup against its own manifest. Returns {'ok': bool, 'problems': [...], 'files': n, 'manifest': {...}}. Never raises for a bad backup."""
    problems = []
    try:
        man = read_manifest(zip_path)
    except BackupError as e:
        return {"ok": False, "problems": [str(e)], "files": 0, "manifest": None}
    try:
        with zipfile.ZipFile(zip_path) as z:
            bad = z.testzip()
            if bad:
                problems.append(f"{bad}: the stored data is damaged (checksum of the zip format)")
            names = set(z.namelist()) - {MANIFEST}
            listed = {f["path"]: f for f in man.get("files", [])}
            for arc in sorted(set(listed) - names):
                problems.append(f"{arc}: listed in the manifest but missing from the zip")
            for arc in sorted(names - set(listed)):
                problems.append(f"{arc}: in the zip but not listed in the manifest")
            for arc in sorted(set(listed) & names):
                data = z.read(arc)
                if len(data) != listed[arc]["size"] or sha256_of(data) != listed[arc]["sha256"]:
                    problems.append(f"{arc}: does not match the manifest (size or SHA-256 differs)")
    except (zipfile.BadZipFile, OSError) as e:
        problems.append(f"the zip can not be read ({type(e).__name__})")
    if man.get("format") != FORMAT:
        problems.append(f"the manifest says format {man.get('format')}, this tool reads format {FORMAT}")
    return {"ok": not problems, "problems": problems, "files": len(man.get("files", [])), "manifest": man}


# ================================================================ listing, retention
def list_backups(out_dir: Path) -> list:
    """The backups in out_dir, newest first: [{'path', 'name', 'when', 'size'}]. Only files named like our own."""
    out_dir = Path(out_dir)
    res = []
    for p in sorted(out_dir.glob("workspace_backup_*.zip")) if out_dir.is_dir() else []:
        m = NAME_RE.match(p.name)
        if m:
            res.append({"path": p, "name": p.name, "when": datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"), "size": p.stat().st_size})
    return sorted(res, key=lambda b: b["when"], reverse=True)


def prune(out_dir: Path, keep: int) -> list:
    """Delete the oldest of OUR backups beyond `keep`. Never touches other files. Returns the names removed."""
    if keep < 1:
        raise BackupError("--keep must be at least 1.")
    gone = []
    for b in list_backups(out_dir)[keep:]:
        b["path"].unlink()
        gone.append(b["name"])
    return gone


# ================================================================ backup
def run_backup(root: Path, data: Path, out_dir: Path, now: datetime | None = None, include_derived: bool = False, keep: int = 14, force: bool = False, log=print) -> dict:
    """Make a verified backup. Returns {'status': 'created'|'unchanged', 'path', 'manifest', 'pruned'}. Raises BackupError for anything the user must see."""
    now = now or datetime.now()
    files = collect(root, data, include_derived)
    if not files:
        raise BackupError(f"There is nothing to back up: no signal log in {data / 'signals'}, no watchlists and no config files. Check that --data points at your data folder.")
    entries = [{"path": a, "size": p.stat().st_size, "sha256": sha256_of(p)} for a, p in files]
    sig = signal_days(e["path"] for e in entries)
    if not sig:
        log("  warning: there is no signal log yet (data/signals is empty or missing). This backup holds only your watchlists and config files.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    previous = list_backups(out_dir)
    if previous and not force:
        try:
            pm = read_manifest(previous[0]["path"])
            if {f["path"]: f["sha256"] for f in pm.get("files", [])} == {e["path"]: e["sha256"] for e in entries}:
                log(f"Nothing has changed since {previous[0]['name']}: no new backup made (use --force to make one anyway).")
                return {"status": "unchanged", "path": previous[0]["path"], "manifest": pm, "pruned": []}
        except BackupError:
            pass                                                    # the previous backup is damaged: make a fresh one
    manifest = {"format": FORMAT, "created_at": now.strftime("%Y-%m-%d %H:%M:%S"), "derived_included": bool(include_derived), "files": entries,
                "totals": {"files": len(entries), "bytes": sum(e["size"] for e in entries)}, "signal_days": sig, "latest_signal_day": sig[-1] if sig else None}
    name = f"workspace_backup_{now:%Y%m%d_%H%M%S}.zip"
    final, tmp = out_dir / name, out_dir / (name + ".tmp")
    try:
        _write_zip(tmp, files, manifest)
        rep = verify_zip(tmp)
        if not rep["ok"]:
            raise BackupError("The backup was written but did not verify, so it was thrown away: " + "; ".join(rep["problems"][:3]))
        os.replace(tmp, final)
    finally:
        if tmp.exists():
            tmp.unlink()
    pruned = prune(out_dir, keep)
    log(f"Backup written: {final}  ({final.stat().st_size / 1024:,.0f} KB, {len(entries)} files, {len(sig)} signal day(s)"
        + (f", latest {sig[-1]}" if sig else "") + "). Verified against its manifest.")
    if pruned:
        log(f"Removed {len(pruned)} older backup(s) beyond the newest {keep}.")
    return {"status": "created", "path": final, "manifest": manifest, "pruned": pruned}


# ================================================================ restore
def run_restore(zip_path: Path, to: Path, log=print) -> list:
    """Unpack a verified backup into a folder that has none of its files yet. Never overwrites. Returns the paths written."""
    rep = verify_zip(zip_path)
    if not rep["ok"]:
        raise BackupError("This backup does not verify, so nothing was unpacked: " + "; ".join(rep["problems"][:3]))
    names = [f["path"] for f in rep["manifest"]["files"]]
    for n in names:
        parts = Path(n).parts
        if Path(n).is_absolute() or ".." in parts or n.startswith(("/", "\\")) or ":" in n:
            raise BackupError(f"The backup contains an unsafe path ({n}), so nothing was unpacked.")
    to = Path(to)
    clash = [n for n in names if (to / n).exists()]
    if clash:
        raise BackupError(f"{len(clash)} file(s) already exist under {to} (for example {clash[0]}). Nothing was unpacked: restore into a new, empty folder, then copy what you need.")
    written = []
    with zipfile.ZipFile(zip_path) as z:
        for n in names:
            dest = to / n
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(n))
            written.append(dest)
    log(f"Restored {len(written)} file(s) into {to}. Nothing was overwritten; copy what you need from there.")
    return written


# ================================================================ compare with the live files
def _read_parquet(source):
    import pandas as pd
    return pd.read_parquet(source)


def compare_live(zip_path: Path, root: Path, data: Path) -> dict:
    """Has anything that was in the backup been lost or changed? Returns {'problems': [...], 'notes': [...], 'checked': n, 'rows_checked': bool}.
    A problem is serious: a signal-log day that is missing now, or a logged row that was removed or altered (the log is first-write-wins, so this must never happen). A note is normal:
    a day that gained rows, a new day, or a config file edited since."""
    rep = verify_zip(zip_path)
    if not rep["ok"]:
        raise BackupError("The backup itself does not verify, so it can not be compared: " + "; ".join(rep["problems"][:3]))
    problems, notes, rows_checked = [], [], False
    try:
        import pandas  # noqa: F401
        have_pandas = True
    except ImportError:
        have_pandas = False
    live = {a: p for a, p in collect(root, data, include_derived=bool(rep["manifest"].get("derived_included")))}
    with zipfile.ZipFile(zip_path) as z:
        for f in rep["manifest"]["files"]:
            arc = f["path"]
            if arc not in live:
                (problems if arc.startswith("data/signals/") else notes).append(f"{arc}: in the backup but not found now" + (" (a signal-log day has gone missing)" if arc.startswith("data/signals/") else ""))
                continue
            if sha256_of(live[arc]) == f["sha256"]:
                continue
            if arc.startswith("data/signals/") and have_pandas:
                rows_checked = True
                try:
                    old = _read_parquet(io.BytesIO(z.read(arc)))
                    new = _read_parquet(live[arc])
                except Exception as e:                              # noqa: BLE001
                    problems.append(f"{arc}: changed and can not be read now ({type(e).__name__})")
                    continue
                key = lambda d: {tuple(r) for r in d[KEY_COLUMNS].astype(str).itertuples(index=False, name=None)}
                if not key(old) <= key(new):
                    problems.append(f"{arc}: {len(key(old) - key(new))} logged signal(s) have been removed")
                    continue
                cols = [c for c in FROZEN_COLUMNS if c in old.columns and c in new.columns]
                o = old.set_index(KEY_COLUMNS)[cols].astype(str)
                n = new.set_index(KEY_COLUMNS)[cols].astype(str).reindex(o.index)
                altered = int((o != n).any(axis=1).sum())
                if altered:
                    problems.append(f"{arc}: {altered} logged signal(s) have different values now (the log must never rewrite a row)")
                else:
                    notes.append(f"{arc}: {len(new) - len(old)} signal(s) added since the backup")
            else:
                (notes if not arc.startswith("data/signals/") else notes).append(f"{arc}: differs from the backup" + (" (install pandas to check its rows)" if arc.startswith("data/signals/") else ""))
    new_days = sorted(set(signal_days(live)) - set(signal_days(f["path"] for f in rep["manifest"]["files"])))
    if new_days:
        notes.append(f"{len(new_days)} signal day(s) are new since the backup: {', '.join(new_days)}")
    return {"problems": problems, "notes": notes, "checked": len(rep["manifest"]["files"]), "rows_checked": rows_checked}


# ================================================================ Hugging Face
def _parse_toml(text: str) -> dict:
    """The key = "value" pairs of a TOML file, flattened with dots. Uses tomllib or tomli when there is one, else a simple line reader that is enough for secrets files."""
    for mod in ("tomllib", "tomli"):
        try:
            tl = __import__(mod)
            data = tl.loads(text)
            flat = {}
            def walk(d, pre=""):
                for k, v in d.items():
                    if isinstance(v, dict):
                        walk(v, pre + k + ".")
                    else:
                        flat[pre + k] = v
            walk(data)
            return flat
        except ImportError:
            continue
        except Exception:                                           # noqa: BLE001 - a TOML the library rejects: fall through to the line reader
            break
    flat, section = {}, ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^\[([^\]]+)\]$", s)
        if m:
            section = m.group(1).strip() + "."
            continue
        m = re.match(r"^([A-Za-z0-9_.\-\"]+)\s*=\s*(.+)$", s)
        if m:
            v = m.group(2).strip()
            if v[:1] in "\"'" and v[-1:] == v[:1] and len(v) >= 2:
                v = v[1:-1]
            flat[section + m.group(1).strip('"')] = v
    return flat


def find_hf_settings(secrets_path: Path, repo_override: str | None = None, env: dict | None = None) -> dict:
    """{'repo': 'user/name', 'token': 'hf_...', 'repo_key': name, 'token_key': name}. The token is looked for in HF_TOKEN, then in the secrets file. Never guesses between several
    candidates: it lists the key NAMES (never the values) and asks for --hf-repo or HF_TOKEN."""
    env = os.environ if env is None else env
    flat = {}
    if secrets_path and Path(secrets_path).is_file():
        flat = _parse_toml(Path(secrets_path).read_text(encoding="utf-8", errors="replace"))
    token, token_key = env.get("HF_TOKEN") or "", "HF_TOKEN (environment)" if env.get("HF_TOKEN") else ""
    if not token:
        cands = [(k, v) for k, v in flat.items() if "token" in k.lower() and isinstance(v, str) and v.startswith("hf_")]
        if len(cands) > 1:
            raise BackupError("More than one Hugging Face token was found in the secrets file (" + ", ".join(k for k, _ in cands) + "). Set the one to use in the HF_TOKEN environment variable.")
        if not cands:
            raise BackupError("No Hugging Face token was found. Put it in the HF_TOKEN environment variable, or in .streamlit/secrets.toml under a name containing 'token' with a value starting hf_.")
        token_key, token = cands[0]
    repo, repo_key = (repo_override or ""), ("--hf-repo" if repo_override else "")
    if not repo:
        rx = re.compile(r"^[A-Za-z0-9][\w.\-]*/[\w.\-]+$")
        cands = [(k, v) for k, v in flat.items() if any(w in k.lower() for w in ("repo", "dataset")) and isinstance(v, str) and rx.match(v)]
        if len(cands) > 1:
            raise BackupError("More than one repository name was found in the secrets file (" + ", ".join(k for k, _ in cands) + "). Give the one to use with --hf-repo user/name.")
        if not cands:
            raise BackupError("No Hugging Face dataset name was found. Give it with --hf-repo user/name (the same private dataset sync_to_hf.py uses).")
        repo_key, repo = cands[0]
    if not re.match(r"^[A-Za-z0-9][\w.\-]*/[\w.\-]+$", repo):
        raise BackupError(f"'{repo}' is not a repository name of the form user/name.")
    return {"repo": repo, "token": token, "repo_key": repo_key, "token_key": token_key}


def upload_to_hf(zip_path: Path, repo: str, token: str, api=None, dry_run: bool = False, log=print) -> dict:
    """Copy a verified backup to the private dataset under backups/. Refuses if the dataset is not private. Checks the file is there afterwards. Returns what was done."""
    rep = verify_zip(zip_path)
    if not rep["ok"]:
        raise BackupError("The backup does not verify, so it was not uploaded: " + "; ".join(rep["problems"][:3]))
    if api is None:
        try:
            from huggingface_hub import HfApi
        except ImportError:
            raise BackupError("huggingface_hub is not installed in this environment. Run:  pip install huggingface_hub")
        api = HfApi()
    name = Path(zip_path).name
    in_repo = f"{HF_DIR}/{name}"
    try:
        info = api.repo_info(repo_id=repo, repo_type="dataset", token=token)
    except Exception as e:                                          # noqa: BLE001
        raise BackupError(f"The dataset {repo} could not be reached ({type(e).__name__}). Check the name and the token; nothing was uploaded.")
    if getattr(info, "private", None) is not True:
        raise BackupError(f"The dataset {repo} is NOT private. A backup of your trading log must not go to a public repository, so nothing was uploaded. Make it private in its settings on huggingface.co.")
    if dry_run:
        log(f"DRY RUN: would upload {name} ({Path(zip_path).stat().st_size / 1024:,.0f} KB) to the private dataset {repo} as {in_repo}, and write {HF_DIR}/LATEST.json. Nothing was sent.")
        return {"uploaded": False, "dry_run": True, "path_in_repo": in_repo}
    latest = json.dumps({"latest": name, "created_at": rep["manifest"]["created_at"], "files": rep["manifest"]["totals"]["files"], "latest_signal_day": rep["manifest"].get("latest_signal_day")}, indent=1)
    try:
        api.upload_file(path_or_fileobj=str(zip_path), path_in_repo=in_repo, repo_id=repo, repo_type="dataset", token=token, commit_message=f"Workspace backup {name}")
        api.upload_file(path_or_fileobj=latest.encode("utf-8"), path_in_repo=f"{HF_DIR}/LATEST.json", repo_id=repo, repo_type="dataset", token=token, commit_message=f"Latest backup is {name}")
    except Exception as e:                                          # noqa: BLE001
        raise BackupError(f"The upload failed ({type(e).__name__}). The local backup {name} is safe; try again later.")
    try:
        there = api.file_exists(repo_id=repo, filename=in_repo, repo_type="dataset", token=token)
    except Exception as e:                                          # noqa: BLE001
        raise BackupError(f"The upload ran but its result could not be checked ({type(e).__name__}); look at the dataset on huggingface.co.")
    if not there:
        raise BackupError(f"The upload ran but {in_repo} is not in {repo} afterwards. The local backup {name} is safe.")
    log(f"Copied to the private dataset {repo} as {in_repo}, and confirmed it is there.")
    return {"uploaded": True, "dry_run": False, "path_in_repo": in_repo}


def _log_swing_checks(args, root, data):
    """After a backup: save the swing F&O verdict of the newest signal day (scripts/fno_tools.py log). A failure here is a WARNING; it never changes the backup's own result."""
    if args.dry_run:
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import fno_tools
        fno_tools.main(["log", "--root", str(root)] + (["--data", str(data)] if getattr(args, "data", None) else []))
    except Exception as e:                                          # noqa: BLE001
        print(f"WARNING: the swing F&O log step failed ({type(e).__name__}: {str(e)[:160]}). The workspace backup above is complete; run  python scripts/fno_tools.py log  to retry.")


def _archive_intraday(args, root, data, out):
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


# ================================================================ the command line
def _age_text(hours: float) -> str:
    return f"{hours:.0f} hour(s)" if hours < 48 else f"{hours / 24:.0f} day(s)"


def cmd_list(out_dir: Path, now: datetime | None = None, log=print) -> int:
    now = now or datetime.now()
    bks = list_backups(out_dir)
    if not bks:
        log(f"No backups in {out_dir}. Make one with:  python scripts/backup_workspace.py")
        return 1
    for b in bks:
        log(f"  {b['name']}   {b['size'] / 1024:>8,.0f} KB   {_age_text((now - b['when']).total_seconds() / 3600)} ago")
    new = bks[0]
    rep = read_manifest(new["path"])
    log(f"\nNewest: {rep['created_at']}, {rep['totals']['files']} files, {len(rep['signal_days'])} signal day(s)" + (f", latest {rep['latest_signal_day']}" if rep["latest_signal_day"] else "") + ("; includes derived results" if rep.get("derived_included") else ""))
    age = (now - new["when"]).total_seconds() / 3600
    if age > STALE_HOURS:
        log(f"WARNING: the newest backup is {_age_text(age)} old. Run the backup after each evening's collection.")
        return 2
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Back up the project's irreplaceable files. See the top of this file.")
    ap.add_argument("command", nargs="?", default="backup", choices=["backup", "list", "verify", "compare", "restore"])
    ap.add_argument("zip", nargs="?", help="a backup file (verify, compare and restore; default: the newest)")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="the project folder")
    ap.add_argument("--data", default=None, help="the data folder (default: <root>/data)")
    ap.add_argument("--out", default=None, help="where backups are kept (default: <data>/backups/workspace)")
    ap.add_argument("--keep", type=int, default=14, help="how many backups to keep (default 14)")
    ap.add_argument("--include-derived", action="store_true", help="also back up outcomes and backtest results")
    ap.add_argument("--force", action="store_true", help="make a backup even if nothing changed")
    ap.add_argument("--hf", action="store_true", help="also copy the backup to the private Hugging Face dataset")
    ap.add_argument("--hf-repo", default=None, help="the dataset as user/name (default: found in .streamlit/secrets.toml)")
    ap.add_argument("--secrets", default=None, help="the secrets file (default: <root>/.streamlit/secrets.toml)")
    ap.add_argument("--dry-run", action="store_true", help="with --hf: show what would be uploaded, send nothing")
    ap.add_argument("--to", default=None, help="restore: the NEW folder to unpack into")
    args = ap.parse_args(argv)
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    out = Path(args.out) if args.out else data / "backups" / "workspace"
    try:
        if args.command == "list":
            return cmd_list(out)
        target = Path(args.zip) if args.zip else (list_backups(out)[0]["path"] if list_backups(out) else None)
        if args.command == "backup":
            res = run_backup(root, data, out, include_derived=args.include_derived, keep=args.keep, force=args.force)
            if args.hf:
                s = find_hf_settings(Path(args.secrets) if args.secrets else root / ".streamlit" / "secrets.toml", args.hf_repo)
                print(f"Hugging Face: dataset {s['repo']} (from {s['repo_key']}), token from {s['token_key']} (not shown).")
                upload_to_hf(res["path"], s["repo"], s["token"], dry_run=args.dry_run)
            elif args.dry_run:
                print("--dry-run only matters together with --hf.")
            _archive_intraday(args, root, data, out)
            _log_swing_checks(args, root, data)
            return 0
        if target is None:
            raise BackupError(f"There is no backup in {out}. Make one with:  python scripts/backup_workspace.py")
        if args.command == "verify":
            rep = verify_zip(target)
            if rep["ok"]:
                m = rep["manifest"]
                print(f"{Path(target).name}: OK. {rep['files']} file(s), every one matches the manifest ({m['created_at']}; {len(m['signal_days'])} signal day(s)).")
                return 0
            print(f"{Path(target).name}: PROBLEMS")
            for p in rep["problems"]:
                print("  -", p)
            return 1
        if args.command == "compare":
            rep = compare_live(target, root, data)
            print(f"Compared {rep['checked']} file(s) of {Path(target).name} with the live files" + (" (signal rows checked)." if rep["rows_checked"] else " (install pandas to check signal rows)."))
            for n in rep["notes"]:
                print("  note:", n)
            for p in rep["problems"]:
                print("  PROBLEM:", p)
            print("RESULT: " + ("nothing from the backup has been lost or changed." if not rep["problems"] else "something that should never change HAS changed. Do not overwrite anything; paste this to me."))
            return 1 if rep["problems"] else 0
        if args.command == "restore":
            if not args.to:
                raise BackupError("Say where to unpack, into a NEW folder:  restore --to data_restored")
            run_restore(target, Path(args.to))
            return 0
    except BackupError as e:
        print(f"STOP: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
