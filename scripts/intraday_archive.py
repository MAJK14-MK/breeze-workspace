"""Step 31: back up the intraday option-chain data, which can NOT be fetched again (Breeze gives only the current chain).

WHY A SEPARATE ARCHIVE. scripts/backup_workspace.py makes one zip of the signal log, watchlists and config, and keeps the newest 14. The intraday chains grow every day (a few MB a day), so putting them in
that zip would copy the whole history into every backup. Here each DAY becomes its own zip, written once, verified, and uploaded once.

  data/intraday/<day>/...   ->   data/backups/intraday/intraday_<day>.zip      (every file of that day, with a manifest of sizes and SHA-256 hashes)
  data/intraday/probe/...   ->   data/backups/intraday/intraday_probe.zip      (the raw chains saved by  intraday.py probe: what Breeze really returns)

A day that is still being collected is archived too (so a disk failure mid-week loses at most the current session); its zip is rewritten at the next run if the day's files changed. A day whose files did not
change is left alone. After writing, each zip is read back and checked against its manifest; one that does not verify is deleted and reported. The local archive is never pruned: it is the data you can not recreate.

HUGGING FACE. With --hf each zip that has not been uploaded yet (or has changed) is copied to your PRIVATE dataset under intraday/, and the upload is confirmed. It refuses to upload unless the dataset is private,
and never prints the token. A ledger (data/backups/intraday/uploaded.json) remembers what was uploaded, so a day is sent once.

  python scripts/intraday_archive.py [archive]     archive every day, and with --hf upload what is new (--dry-run shows what would be sent)
  python scripts/intraday_archive.py status        which days have data, which are archived, which are uploaded, and which have changed since
  python scripts/intraday_archive.py verify        check every archive against its manifest
  python scripts/intraday_archive.py restore intraday_2026-12-14.zip --to data_restored    unpack into a NEW folder (never over live files)

It is also run automatically at the end of  python scripts/backup_workspace.py  (the evening and morning routines already do that), after the Step 31 patch.
EXIT CODES  0 fine | 1 a problem the user must see (a zip that did not verify, an upload that failed, a dataset that is not private).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMAT = 1
MANIFEST = "manifest.json"
LEDGER = "uploaded.json"
HF_DIR = "intraday"
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAME_RE = re.compile(r"^intraday_(\d{4}-\d{2}-\d{2}|probe)\.zip$")
SUFFIX_SKIP = (".tmp", ".bak", ".pyc", ".duckdb", ".wal")


class ArchiveError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


def sha256_of(x) -> str:
    h = hashlib.sha256()
    if isinstance(x, (bytes, bytearray)):
        h.update(x)
    else:
        with open(x, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


# ================================================================ what there is
def _files_in(folder: Path) -> list:
    """[(archive name, path)] of the files of one day folder (or the probe folder), sorted. Temporary and secret-looking files are never included."""
    out = []
    for p in sorted(Path(folder).rglob("*")):
        if p.is_file() and not p.name.lower().endswith(SUFFIX_SKIP) and "secret" not in p.name.lower():
            out.append((p.relative_to(folder).as_posix(), p))
    return out


def sources(data) -> dict:
    """{label: [(arcname, path)]}: every day folder with at least one file (label 'YYYY-MM-DD') and the probe folder (label 'probe'). Folders with odd names are ignored."""
    root = Path(data) / "intraday"
    out = {}
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        if DAY_RE.match(d.name) or d.name == "probe":
            files = _files_in(d)
            if files:
                out[d.name] = files
    return out


def zip_name(label: str) -> str:
    return f"intraday_{label}.zip"


# ================================================================ writing and checking a zip
def verify_zip(path) -> dict:
    """{'ok', 'problems', 'manifest'}: the zip checked against its own manifest. Never raises for a bad zip."""
    problems, man = [], None
    try:
        with zipfile.ZipFile(path) as z:
            try:
                man = json.loads(z.read(MANIFEST).decode("utf-8"))
            except KeyError:
                return {"ok": False, "problems": [f"{Path(path).name} has no {MANIFEST}"], "manifest": None}
            bad = z.testzip()
            if bad:
                problems.append(f"{bad}: the stored data is damaged")
            listed = {f["path"]: f for f in man.get("files", [])}
            names = set(z.namelist()) - {MANIFEST}
            for a in sorted(set(listed) - names):
                problems.append(f"{a}: listed in the manifest but missing from the zip")
            for a in sorted(names - set(listed)):
                problems.append(f"{a}: in the zip but not listed in the manifest")
            for a in sorted(set(listed) & names):
                data = z.read(a)
                if len(data) != listed[a]["size"] or sha256_of(data) != listed[a]["sha256"]:
                    problems.append(f"{a}: does not match the manifest")
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        return {"ok": False, "problems": [f"{Path(path).name} can not be read ({type(e).__name__})"], "manifest": man}
    if man and man.get("format") != FORMAT:
        problems.append(f"the manifest says format {man.get('format')}, this tool reads format {FORMAT}")
    return {"ok": not problems, "problems": problems, "manifest": man}


def _entries(files) -> list:
    return [{"path": a, "size": p.stat().st_size, "sha256": sha256_of(p)} for a, p in files]


def archive_one(label: str, files: list, out_dir: Path, now=None, log=print) -> dict:
    """Make (or refresh) the zip of one day. Returns {'status': 'created'|'updated'|'unchanged', 'path', 'name'}. Raises ArchiveError if the new zip does not verify."""
    now = now or datetime.now()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / zip_name(label)
    entries = _entries(files)
    existed = final.exists()
    if existed:
        old = verify_zip(final)
        if old["ok"] and {f["path"]: f["sha256"] for f in old["manifest"]["files"]} == {e["path"]: e["sha256"] for e in entries}:
            return {"status": "unchanged", "path": final, "name": final.name}
    manifest = {"format": FORMAT, "label": label, "created_at": now.strftime("%Y-%m-%d %H:%M:%S"), "files": entries, "totals": {"files": len(entries), "bytes": sum(e["size"] for e in entries)}}
    tmp = final.with_name(final.name + ".tmp")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.writestr(MANIFEST, json.dumps(manifest, indent=1))
            for a, p in files:
                z.write(p, a)
        rep = verify_zip(tmp)
        if not rep["ok"]:
            raise ArchiveError(f"{final.name} was written but did not verify, so it was thrown away: " + "; ".join(rep["problems"][:3]))
        os.replace(tmp, final)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"status": "updated" if existed else "created", "path": final, "name": final.name}


# ================================================================ the ledger and Hugging Face
def read_ledger(out_dir: Path) -> dict:
    try:
        v = json.loads((Path(out_dir) / LEDGER).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def write_ledger(out_dir: Path, ledger: dict):
    p = Path(out_dir) / LEDGER
    tmp = p.with_name(p.name + ".tmp")
    try:
        tmp.write_text(json.dumps(ledger, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()


def pending_uploads(out_dir: Path, repo: str) -> list:
    """The zips that are not on the dataset yet or changed since they were uploaded: [(path, sha256)]."""
    led = read_ledger(out_dir)
    done = led.get("files", {}) if led.get("repo") == repo else {}
    out = []
    for p in sorted(Path(out_dir).glob("intraday_*.zip")):
        if NAME_RE.match(p.name):
            h = sha256_of(p)
            if done.get(p.name) != h:
                out.append((p, h))
    return out


def upload_pending(out_dir: Path, hf: dict, api=None, dry_run: bool = False, log=print) -> dict:
    """Copy the zips that are new or changed to the private dataset under intraday/. `hf` is {'repo', 'token'}. Returns {'uploaded': [...], 'would': [...]}. Raises ArchiveError for anything the user must see."""
    repo, token = hf["repo"], hf["token"]
    todo = pending_uploads(out_dir, repo)
    if not todo:
        return {"uploaded": [], "would": []}
    for p, _ in todo:
        rep = verify_zip(p)
        if not rep["ok"]:
            raise ArchiveError(f"{p.name} does not verify, so nothing was uploaded: " + "; ".join(rep["problems"][:2]))
    if api is None:
        try:
            from huggingface_hub import HfApi
        except ImportError:
            raise ArchiveError("huggingface_hub is not installed in this environment. Run:  pip install huggingface_hub")
        api = HfApi()
    try:
        info = api.repo_info(repo_id=repo, repo_type="dataset", token=token)
    except Exception as e:                                           # noqa: BLE001
        raise ArchiveError(f"The dataset {repo} could not be reached ({type(e).__name__}). Check the name and the token; nothing was uploaded.")
    if getattr(info, "private", None) is not True:
        raise ArchiveError(f"The dataset {repo} is NOT private. Intraday data must not go to a public repository, so nothing was uploaded. Make it private in its settings on huggingface.co.")
    if dry_run:
        for p, _ in todo:
            log(f"DRY RUN: would upload {p.name} ({p.stat().st_size / 1024:,.0f} KB) to {repo} as {HF_DIR}/{p.name}. Nothing was sent.")
        return {"uploaded": [], "would": [p.name for p, _ in todo]}
    led = read_ledger(out_dir)
    files = led.get("files", {}) if led.get("repo") == repo else {}
    done = []
    for p, h in todo:
        in_repo = f"{HF_DIR}/{p.name}"
        try:
            api.upload_file(path_or_fileobj=str(p), path_in_repo=in_repo, repo_id=repo, repo_type="dataset", token=token, commit_message=f"Intraday archive {p.name}")
            there = api.file_exists(repo_id=repo, filename=in_repo, repo_type="dataset", token=token)
        except Exception as e:                                       # noqa: BLE001
            write_ledger(out_dir, {"repo": repo, "files": files})
            raise ArchiveError(f"The upload of {p.name} failed ({type(e).__name__}). The local archive is safe; {len(done)} file(s) were uploaded before it. Try again later.")
        if not there:
            write_ledger(out_dir, {"repo": repo, "files": files})
            raise ArchiveError(f"The upload of {p.name} ran but {in_repo} is not in {repo} afterwards. The local archive is safe.")
        files[p.name] = h
        done.append(p.name)
    write_ledger(out_dir, {"repo": repo, "files": files})
    log(f"Copied {len(done)} intraday archive(s) to the private dataset {repo} under {HF_DIR}/, and confirmed they are there.")
    return {"uploaded": done, "would": []}


# ================================================================ the whole job
def archive_all(data, out_dir, hf: dict | None = None, dry_run: bool = False, api=None, log=print, now=None) -> dict:
    """Archive every day (and the probe), then upload what is new. Returns {'created', 'updated', 'unchanged', 'uploaded', 'would'}. A zip that does not verify raises ArchiveError after the others were done."""
    res = {"created": [], "updated": [], "unchanged": [], "uploaded": [], "would": [], "problems": []}
    src = sources(data)
    if not src:
        log("Intraday archive: no intraday data to archive yet.")
    for label, files in src.items():
        try:
            r = archive_one(label, files, out_dir, now=now, log=log)
        except ArchiveError as e:
            res["problems"].append(str(e))
            continue
        res[r["status"]].append(r["name"])
    if src:
        n_new = len(res["created"]) + len(res["updated"])
        log(f"Intraday archive: {len(src)} source(s): {len(res['created'])} created, {len(res['updated'])} refreshed, {len(res['unchanged'])} unchanged. Each was read back and checked." if n_new or res["unchanged"] else "Intraday archive: nothing to do.")
    if hf is not None:                                   # a day that failed does not stop the good days from being protected
        up = upload_pending(out_dir, hf, api=api, dry_run=dry_run, log=log)
        res["uploaded"], res["would"] = up["uploaded"], up["would"]
    if res["problems"]:
        raise ArchiveError("; ".join(res["problems"]))
    return res


def status(data, out_dir, hf_repo: str | None = None) -> list:
    """[{'label', 'files', 'archived', 'changed', 'uploaded'}] for every source, newest first."""
    out = []
    led = read_ledger(out_dir)
    for label, files in sorted(sources(data).items(), reverse=True):
        z = Path(out_dir) / zip_name(label)
        archived = changed = False
        if z.exists():
            rep = verify_zip(z)
            archived = rep["ok"]
            if rep["ok"]:
                changed = {f["path"]: f["sha256"] for f in rep["manifest"]["files"]} != {e["path"]: e["sha256"] for e in _entries(files)}
        up = None
        if hf_repo is not None or led.get("repo"):
            repo = hf_repo or led.get("repo")
            up = bool(z.exists() and led.get("repo") == repo and led.get("files", {}).get(z.name) == sha256_of(z))
        out.append({"label": label, "files": len(files), "archived": archived, "changed": changed, "uploaded": up})
    return out


def restore(zip_path, to, log=print) -> list:
    """Unpack a verified archive into a folder that has none of its files yet. Never overwrites."""
    rep = verify_zip(zip_path)
    if not rep["ok"]:
        raise ArchiveError("This archive does not verify, so nothing was unpacked: " + "; ".join(rep["problems"][:3]))
    names = [f["path"] for f in rep["manifest"]["files"]]
    for n in names:
        if Path(n).is_absolute() or ".." in Path(n).parts or ":" in n or n.startswith(("/", "\\")):
            raise ArchiveError(f"The archive contains an unsafe path ({n}), so nothing was unpacked.")
    label = rep["manifest"].get("label", "restored")
    to = Path(to)
    clash = [n for n in names if (to / label / n).exists()]
    if clash:
        raise ArchiveError(f"{len(clash)} file(s) already exist under {to / label} (for example {clash[0]}). Nothing was unpacked: restore into a new, empty folder.")
    written = []
    with zipfile.ZipFile(zip_path) as z:
        for n in names:
            dest = to / label / n
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(n))
            written.append(dest)
    log(f"Restored {len(written)} file(s) into {to / label}. Nothing was overwritten; copy what you need from there into data/intraday/{label}/.")
    return written


# ================================================================ the command line
def main(argv=None, out=print, api=None, now=None) -> int:
    ap = argparse.ArgumentParser(description="Archive the intraday option-chain data. See the top of this file.")
    ap.add_argument("command", nargs="?", default="archive", choices=["archive", "status", "verify", "restore"])
    ap.add_argument("zip", nargs="?")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--data", default=None)
    ap.add_argument("--out", default=None, help="where the archives go (default: <data>/backups/intraday)")
    ap.add_argument("--hf", action="store_true")
    ap.add_argument("--hf-repo", default=None)
    ap.add_argument("--secrets", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--to", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root)
    data = Path(args.data) if args.data else root / "data"
    out_dir = Path(args.out) if args.out else data / "backups" / "intraday"
    try:
        if args.command == "archive":
            hf = None
            if args.hf:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                try:
                    import backup_workspace as bw
                except ImportError:
                    raise ArchiveError("scripts/backup_workspace.py was not found next to this file, which is where the Hugging Face settings are read.")
                try:
                    s = bw.find_hf_settings(Path(args.secrets) if args.secrets else root / ".streamlit" / "secrets.toml", args.hf_repo)
                except Exception as e:                               # noqa: BLE001 - BackupError: say what it said
                    raise ArchiveError(str(e))
                out(f"Hugging Face: dataset {s['repo']} (token not shown).")
                hf = {"repo": s["repo"], "token": s["token"]}
            archive_all(data, out_dir, hf=hf, dry_run=args.dry_run, api=api, log=out, now=now)
            return 0
        if args.command == "status":
            rows = status(data, out_dir)
            if not rows:
                out("No intraday data yet in " + str(Path(data) / "intraday") + ".")
                return 0
            for r in rows:
                state = ("archived" + (", CHANGED since the archive (run the archive again)" if r["changed"] else "")) if r["archived"] else "NOT archived"
                up = "" if r["uploaded"] is None else (", uploaded" if r["uploaded"] else ", NOT uploaded")
                out(f"  {r['label']:10s} {r['files']:>3} file(s)  {state}{up}")
            return 0
        if args.command == "verify":
            zips = sorted(out_dir.glob("intraday_*.zip")) if out_dir.is_dir() else []
            if not zips:
                out(f"No archives in {out_dir}.")
                return 1
            bad = 0
            for z in zips:
                rep = verify_zip(z)
                out(f"  {z.name}: " + ("OK" if rep["ok"] else "PROBLEMS: " + "; ".join(rep["problems"][:2])))
                bad += 0 if rep["ok"] else 1
            return 1 if bad else 0
        if not args.zip or not args.to:
            raise ArchiveError("restore needs a file and a new folder:  restore intraday_2026-12-14.zip --to data_restored")
        z = Path(args.zip)
        restore(z if z.exists() else out_dir / args.zip, Path(args.to), log=out)
        return 0
    except ArchiveError as e:
        out(f"STOP: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
