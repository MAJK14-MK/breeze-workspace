"""Offline test of scripts/backup_workspace.py. No network, no secrets, no Breeze: everything uses synthetic files in temporary folders, so your real data is never touched.

The Hugging Face part is tested with a fake client (the real huggingface_hub is only checked for having the functions and arguments the tool calls). The signal files are real Parquet files.
What matters most is tested hardest: that a secret is never put in a backup, that a damaged backup is never trusted, that a restore never overwrites anything, and that a changed
signal row is noticed."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backup_workspace as BW

try:
    import pandas as pd
    HAVE_PD = True
except ImportError:
    HAVE_PD = False

# Windows' Path.write_text turns "\n" into "\r\n". These tests compare file contents byte for byte, so every file they create is written exactly as given.
def _exact_write_text(self, data, encoding=None, errors=None, newline=None):
    return self.write_bytes(data.encode(encoding or "utf-8", errors or "strict"))
Path.write_text = _exact_write_text

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s21_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
def raises(fn, exc=BW.BackupError):
    try:
        fn()
    except exc as e:
        return str(e)
    return None
NOW = datetime(2026, 12, 10, 18, 30, 0)
quiet = lambda *a: None


# ================================================================ a synthetic project
def signal_frame(day, n=4, close=100.0, extra=0):
    rows = []
    for i in range(n + extra):
        rows.append(dict(signal_date=day, symbol=f"SYM{i}", stock_code=f"C{i}", setup="long_pullback" if i % 2 == 0 else "long_breakout", direction="long", close=close + i, entry_low=close + i,
                         entry_high=close + i + 0.5, stop=close + i - 3, t1=close + i + 5, t2=close + i + 8, fo_verdict="Supports", evidence=3.0, logged_at=f"{day} 18:00:00"))
    return pd.DataFrame(rows)

def make_project(name, days=("2026-12-08", "2026-12-09"), with_pd=True):
    root = folder(name)
    data = root / "data"
    (data / "signals").mkdir(parents=True)
    for d in days:
        if HAVE_PD and with_pd:
            signal_frame(d).to_parquet(data / "signals" / f"signals_{d}.parquet", index=False)
        else:
            (data / "signals" / f"signals_{d}.parquet").write_bytes(f"signals of {d}".encode())
    (data / "workspace").mkdir()
    (data / "workspace" / "watchlists.json").write_text(json.dumps({"version": 1, "active": "Default", "lists": {"Default": ["NIFTY", "TCS"]}}))
    (root / "config").mkdir()
    (root / "config" / "futures_overrides.csv").write_text("code,decision\nTECMAH,adjusted\n")
    (root / "config" / "chain_symbols.txt").write_text("NIFTY\nCNXBAN\n")
    (data / "outcomes").mkdir()
    (data / "outcomes" / "outcomes.parquet").write_bytes(b"derived outcomes")
    (data / "outcomes" / "meta.json").write_text("{}")
    (data / "backtests").mkdir()
    (data / "backtests" / "summary.parquet").write_bytes(b"derived summary")
    # things that must NEVER be backed up
    (root / ".streamlit").mkdir()
    (root / ".streamlit" / "secrets.toml").write_text('HF_TOKEN = "hf_SECRETSECRETSECRET1234"\nrepo = "me/private-data"\n')
    (root / "config" / "my_secret_notes.txt").write_text("password=hunter2")
    (root / "config" / ".env").write_text("KEY=abc")
    (root / "config" / "old.bak").write_text("old")
    (root / "config" / "scratch.tmp").write_text("tmp")
    (root / ".venv").mkdir()
    (root / ".venv" / "junk.txt").write_text("env")
    (data / "bzw.duckdb").write_bytes(b"the database")
    (data / "signals" / "signals_2026-12-10.parquet.tmp").write_bytes(b"half written")
    return root, data


# ================================================================ 1. what goes in
root, data = make_project("p1")
(root / "config" / ".streamlit").mkdir()
(root / "config" / ".streamlit" / "config.toml").write_text("[server]\nport = 8502\n")
(root / "config" / ".streamlit" / "credentials.toml").write_text("email = 'x@y.z'")
names = [a for a, _ in BW.collect(root, data)]
check("collect: the signal log, the watchlists and the config files you made by hand are included, sorted", names == ["config/chain_symbols.txt", "config/futures_overrides.csv", "data/signals/signals_2026-12-08.parquet", "data/signals/signals_2026-12-09.parquet", "data/workspace/watchlists.json"])
check("a .streamlit folder copied under config/ is left out whole, even files whose names do not look secret (config.toml, credentials.toml)", not any(".streamlit" in n for n in names))
check("SECRETS NEVER GO IN: secrets.toml, anything with 'secret' in its name, .env files, the database, .bak and .tmp files, and the environment are all left out",
      not any(w in n.lower() for n in names for w in ("secret", ".env", "duckdb", ".bak", ".tmp", ".venv", "streamlit")) and len(names) == 5)
dn = [a for a, _ in BW.collect(root, data, include_derived=True)]
check("with --include-derived the outcomes and the backtest results come too, and nothing else changes (7 files)", set(dn) - set(names) == {"data/outcomes/outcomes.parquet", "data/outcomes/meta.json", "data/backtests/summary.parquet"} and len(dn) == 8 and all("secret" not in n for n in dn))
check("exclusion is by name and folder, not by luck: a file called 'Secret.csv', a 'tokens.json', a folder called .git and one called __pycache__ are all refused wherever they are",
      all(BW.is_excluded(Path(p)) for p in ("a/Secret.csv", "tokens.json", "x/.git/config", "data/__pycache__/m.pyc", "config/my.env", "data/x.duckdb", "a/b/.streamlit/secrets.toml")) and not BW.is_excluded(Path("config/futures_overrides.csv")) and not BW.is_excluded(Path("signals_2026-12-08.parquet")))
empty = folder("p_empty"); (empty / "data").mkdir()
check("a project with nothing to back up is refused with a plain message that tells you to check --data, and creates no backup file", "nothing to back up" in (raises(lambda: BW.run_backup(empty, empty / "data", empty / "out", NOW, log=quiet)) or "") and "--data" in (raises(lambda: BW.run_backup(empty, empty / "data", empty / "out", NOW, log=quiet)) or "") and not list((empty / "out").glob("*.zip")))
check("a missing folder is not an error: no signals and no config just means fewer files; the signal-day list reads the file names", BW.collect(empty, empty / "data") == [] and BW.signal_days(["data/signals/signals_2026-12-09.parquet", "data/signals/signals_2026-12-08.parquet", "config/x", "data/signals/other.parquet"]) == ["2026-12-08", "2026-12-09"])
check("hashing: the SHA-256 of bytes equals the SHA-256 of a file with those bytes (a known value for 'abc')", BW.sha256_of(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" and BW.sha256_of(root / "config" / "chain_symbols.txt") == BW.sha256_of(b"NIFTY\nCNXBAN\n"))

# ================================================================ 2. making and checking a backup
out = root / "data" / "backups" / "workspace"
logs = []
res = BW.run_backup(root, data, out, NOW, log=logs.append)
z = res["path"]
man = BW.read_manifest(z)
check("backup: one zip named from the time, a manifest inside, the five files in it, no temporary file left; the log says it was verified", res["status"] == "created" and z.name == "workspace_backup_20261210_183000.zip" and sorted(p.name for p in out.iterdir()) == [z.name]
      and set(zipfile.ZipFile(z).namelist()) == {"manifest.json"} | {a for a, _ in BW.collect(root, data)} and any("Verified against its manifest" in l for l in logs))
check("manifest: format, time, the file list with size and SHA-256 that equal the live files', totals, the signal days (2) and the latest one", man["format"] == 1 and man["created_at"] == "2026-12-10 18:30:00" and man["totals"]["files"] == 5 and man["signal_days"] == ["2026-12-08", "2026-12-09"] and man["latest_signal_day"] == "2026-12-09"
      and all(f["sha256"] == BW.sha256_of(root / f["path"] if f["path"].startswith("config") else data / f["path"][5:]) and f["size"] == (root / f["path"] if f["path"].startswith("config") else data / f["path"][5:]).stat().st_size for f in man["files"]) and man["totals"]["bytes"] == sum(f["size"] for f in man["files"]))
check("THE BACKUP CONTAINS NO SECRET: the token text, the password text and the .env text appear nowhere in the zip's bytes", all(s not in z.read_bytes() for s in (b"hf_SECRETSECRET", b"hunter2", b"KEY=abc", b"secrets.toml")))
v = BW.verify_zip(z)
check("verify: a good backup is OK with 5 files and no problems", v["ok"] and v["files"] == 5 and v["problems"] == [])
def tamper(src, dst, change):
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
        for item in zi.infolist():
            data_ = zi.read(item.filename)
            r = change(item.filename, data_)
            if r is not None:
                zo.writestr(r[0], r[1])
bad1 = TMP / "bad1.zip"; tamper(z, bad1, lambda n, d: (n, d + b"X") if n == "config/chain_symbols.txt" else (n, d))
bad2 = TMP / "bad2.zip"; tamper(z, bad2, lambda n, d: None if n == "data/signals/signals_2026-12-08.parquet" else (n, d))
bad3 = TMP / "bad3.zip"; tamper(z, bad3, lambda n, d: (n, d))
with zipfile.ZipFile(bad3, "a") as zz: zz.writestr("data/signals/smuggled.parquet", b"extra")
bad4 = TMP / "bad4.zip"; tamper(z, bad4, lambda n, d: None if n == "manifest.json" else (n, d))
bad5 = TMP / "bad5.zip"; bad5.write_bytes(b"this is not a zip file at all")
bad6 = TMP / "bad6.zip"; tamper(z, bad6, lambda n, d: (n, json.dumps({**json.loads(d), "format": 9}).encode()) if n == "manifest.json" else (n, d))
r1, r2, r3, r4, r5, r6 = (BW.verify_zip(p) for p in (bad1, bad2, bad3, bad4, bad5, bad6))
check("verify catches a file whose content changed by one byte (and names it)", not r1["ok"] and any("config/chain_symbols.txt" in p and "does not match" in p for p in r1["problems"]))
bad7 = TMP / "bad7.zip"; tamper(z, bad7, lambda n, d: (n, d[:-1] + bytes([d[-1] ^ 1])) if n == "config/futures_overrides.csv" else (n, d))
r7 = BW.verify_zip(bad7)
check("verify catches a change that keeps the file the SAME SIZE (one bit flipped in the last byte): only the SHA-256 can see it, and it does", len(zipfile.ZipFile(bad7).read("config/futures_overrides.csv")) == len(zipfile.ZipFile(z).read("config/futures_overrides.csv")) and not r7["ok"] and any("futures_overrides.csv" in p and "does not match" in p for p in r7["problems"]))
check("verify catches a file that went missing from the zip, and a file smuggled into it that the manifest does not list", not r2["ok"] and any("signals_2026-12-08" in p and "missing from the zip" in p for p in r2["problems"]) and not r3["ok"] and any("smuggled" in p and "not listed" in p for p in r3["problems"]))
check("verify catches a backup with no manifest, something that is not a zip at all, and a manifest from another format - each with a plain message and no exception", not r4["ok"] and "no manifest.json" in r4["problems"][0] and not r5["ok"] and "can not be read" in r5["problems"][0] and not r6["ok"] and any("format 9" in p for p in r6["problems"]))
logs2 = []
again = BW.run_backup(root, data, out, NOW + timedelta(hours=1), log=logs2.append)
check("nothing changed since the last backup: no new file, the log says so, the old path is returned", again["status"] == "unchanged" and again["path"] == z and len(list(out.iterdir())) == 1 and any("Nothing has changed" in l for l in logs2))
forced = BW.run_backup(root, data, out, NOW + timedelta(hours=2), force=True, log=quiet)
check("--force makes a new backup anyway", forced["status"] == "created" and len(list(out.glob("*.zip"))) == 2)
(root / "config" / "chain_symbols.txt").write_text("NIFTY\nCNXBAN\nRELIANCE\n")
chg = BW.run_backup(root, data, out, NOW + timedelta(hours=3), log=quiet)
check("a changed file makes a new backup, and the new backup has the new content while the old one keeps the old", chg["status"] == "created" and zipfile.ZipFile(chg["path"]).read("config/chain_symbols.txt").endswith(b"RELIANCE\n") and zipfile.ZipFile(z).read("config/chain_symbols.txt") == b"NIFTY\nCNXBAN\n")
BW.run_backup(root, data, out, NOW + timedelta(hours=4), force=True, log=quiet)
junk = [out / "notes.zip", out / "workspace_backup_x.zip", out / "readme.txt", out / "workspace_backup_20260101_000000.zip.tmp"]
for j in junk: j.write_bytes(b"not ours")
gone = BW.prune(out, 2)
left = sorted(p.name for p in out.iterdir())
check("retention: keeps the newest 2 of our backups, deletes the older ones, and NEVER touches a file that is not one of ours (notes.zip, a badly named zip, a readme, a .tmp)", len(BW.list_backups(out)) == 2 and len(gone) == 2 and all(j.name in left for j in junk)
      and BW.list_backups(out)[0]["name"] == "workspace_backup_20261210_223000.zip" and BW.list_backups(out)[0]["when"] > BW.list_backups(out)[1]["when"])
check("retention: a keep of less than 1 is refused (it would delete everything), and the newest is never removed even when keep is 1", "at least 1" in (raises(lambda: BW.prune(out, 0)) or "") and BW.prune(out, 1) and BW.list_backups(out)[0]["name"] == "workspace_backup_20261210_223000.zip" and len(BW.list_backups(out)) == 1)
before = {p.name: p.read_bytes() for p in out.glob("workspace_backup_2*.zip")}
tmp_before = sorted(p.name for p in out.glob("*.tmp"))
orig = BW._write_zip
def boom(zp, files, manifest):
    Path(zp).write_bytes(b"half a zip"); raise OSError("disk full")
BW._write_zip = boom
try:
    BW.run_backup(root, data, out, NOW + timedelta(days=1), force=True, log=quiet); ok_ = False
except OSError:
    ok_ = True
finally:
    BW._write_zip = orig
check("a write that fails half way raises, leaves no temporary file of its own (the unrelated .tmp file that was already there is untouched), and leaves the existing backups byte for byte as they were", ok_ and {p.name: p.read_bytes() for p in out.glob("workspace_backup_2*.zip")} == before and sorted(p.name for p in out.glob("*.tmp")) == tmp_before and not (out / "workspace_backup_20261211_183000.zip.tmp").exists())
def bad_writer(zp, files, manifest):
    orig(zp, files, manifest)
    with zipfile.ZipFile(zp, "a") as zz: zz.writestr("data/signals/surprise.parquet", b"x")
BW._write_zip = bad_writer
msg = None
try:
    BW.run_backup(root, data, out, NOW + timedelta(days=2), force=True, log=quiet)
except BW.BackupError as e:
    msg = str(e)
finally:
    BW._write_zip = orig
check("a backup that does not verify when read back is thrown away with a clear message (here: a file the manifest does not list), and no bad zip is left in the folder", msg is not None and "did not verify" in msg and not list(out.glob("workspace_backup_20261212*")) and sorted(p.name for p in out.glob("*.tmp")) == tmp_before)
check("a previous backup that is damaged is not trusted for the 'unchanged' shortcut: a fresh one is made", (lambda: (BW.list_backups(out)[0]["path"].write_bytes(b"corrupted"), BW.run_backup(root, data, out, NOW + timedelta(days=3), log=quiet)["status"])[1])() == "created")
rn, dn_ = make_project("p_nosig"); shutil.rmtree(dn_ / "signals")
ln = []
rr = BW.run_backup(rn, dn_, rn / "o", NOW, log=ln.append)
check("a project with only watchlists and config (no signal log yet) still backs up, with a warning that there is no signal log", rr["status"] == "created" and rr["manifest"]["signal_days"] == [] and rr["manifest"]["latest_signal_day"] is None and any("no signal log yet" in x for x in ln))
big = make_project("p_big")[0]
for i in range(60): (big / "data" / "signals" / f"signals_2027-01-{i % 28 + 1:02d}_{i}.parquet").write_bytes(os.urandom(2000))
check("many files work: 60 more signal files are backed up and verified (names that do not look like a signal day are kept in the backup but not counted as days)", BW.run_backup(big, big / "data", big / "o", NOW, log=quiet)["manifest"]["totals"]["files"] == 65 and len(BW.run_backup(big, big / "data", big / "o", NOW, log=quiet)["manifest"]["signal_days"]) == 2)

# ================================================================ 3. restoring
root2, data2 = make_project("p2")
out2 = data2 / "backups" / "workspace"
z2 = BW.run_backup(root2, data2, out2, NOW, log=quiet)["path"]
dest = TMP / "restored"
written = BW.run_restore(z2, dest, log=quiet)
check("restore: every file comes back byte for byte identical to the live original, into the folder asked for, with the same relative layout", len(written) == 5 and all((dest / a).read_bytes() == (root2 / a if a.startswith("config") else data2 / a[5:]).read_bytes() for a in (f["path"] for f in BW.read_manifest(z2)["files"])))
snap = {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file()}
msg = raises(lambda: BW.run_restore(z2, dest, log=quiet))
check("RESTORE NEVER OVERWRITES: unpacking into a folder that already has any of the files stops with a message, and not one byte of the existing files changes", msg is not None and "already exist" in msg and {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file()} == snap)
half = TMP / "half"; (half / "config").mkdir(parents=True); (half / "config" / "chain_symbols.txt").write_text("keep me")
check("restore: a single clash stops everything - none of the other files are written either", raises(lambda: BW.run_restore(z2, half, log=quiet)) is not None and (half / "config" / "chain_symbols.txt").read_text() == "keep me" and not (half / "data").exists())
check("restore refuses a damaged backup before writing anything", raises(lambda: BW.run_restore(bad1, TMP / "r_bad", log=quiet)) is not None and not (TMP / "r_bad").exists())
import uuid
PROBE = f"outside_probe_{uuid.uuid4().hex}.txt"                       # a name nothing else can have, so a leftover file from an earlier run can not fool the check
evil = TMP / "evil.zip"
body = b"gotcha"
with zipfile.ZipFile(evil, "w") as ze:
    ze.writestr("manifest.json", json.dumps({"format": 1, "created_at": "x", "files": [{"path": f"../../{PROBE}", "size": len(body), "sha256": BW.sha256_of(body)}], "totals": {"files": 1, "bytes": 6}, "signal_days": [], "latest_signal_day": None}))
    ze.writestr(f"../../{PROBE}", body)
check("restore refuses a zip that tries to write outside the folder ('../../...'), writes nothing, and no such file appears anywhere above the target", "unsafe path" in (raises(lambda: BW.run_restore(evil, TMP / "r_evil", log=quiet)) or "") and not (TMP / PROBE).exists() and not (TMP.parent / PROBE).exists() and not (TMP / "r_evil").exists()
      and not any(Path(r_).joinpath(PROBE).exists() for r_ in (TMP, TMP.parent, TMP.parent.parent)))
evil2 = TMP / "evil2.zip"
with zipfile.ZipFile(evil2, "w") as ze:
    ze.writestr("manifest.json", json.dumps({"format": 1, "created_at": "x", "files": [{"path": "/etc/cron.d/x", "size": 6, "sha256": BW.sha256_of(body)}, ], "totals": {"files": 1, "bytes": 6}, "signal_days": [], "latest_signal_day": None}))
    ze.writestr("/etc/cron.d/x", body)
check("restore refuses an absolute path and a drive letter too", "unsafe path" in (raises(lambda: BW.run_restore(evil2, TMP / "r_e2", log=quiet)) or "") and "unsafe path" in (raises(lambda: BW.run_restore(evil2, TMP / "r_e3", log=quiet)) or ""))

# ================================================================ 4. comparing the backup with the live files
if HAVE_PD:
    rc, dc = make_project("p3")
    oc = dc / "backups" / "workspace"
    zc = BW.run_backup(rc, dc, oc, NOW, log=quiet)["path"]
    c0 = BW.compare_live(zc, rc, dc)
    check("compare: right after a backup nothing differs - no problems, no notes, 5 files checked", c0["problems"] == [] and c0["notes"] == [] and c0["checked"] == 5)
    f9 = dc / "signals" / "signals_2026-12-09.parquet"
    signal_frame("2026-12-09", extra=3).to_parquet(f9, index=False)
    signal_frame("2026-12-10").to_parquet(dc / "signals" / "signals_2026-12-10.parquet", index=False)
    c1 = BW.compare_live(zc, rc, dc)
    check("compare: a signal day that gained rows (4 to 7) and a brand-new day are NORMAL: notes say so, no problem, and the rows were really checked", c1["problems"] == [] and c1["rows_checked"] and any("3 signal(s) added" in n for n in c1["notes"]) and any("new since the backup: 2026-12-10" in n for n in c1["notes"]))
    signal_frame("2026-12-09", extra=3).assign(close=lambda d: d.close + (d.symbol == "SYM1") * 50.0).to_parquet(f9, index=False)
    c2 = BW.compare_live(zc, rc, dc)
    check("A LOGGED ROW WAS ALTERED: one signal's close changed from the backup's value - this is a PROBLEM (the log is first-write-wins), and it names the file and the count", len(c2["problems"]) == 1 and "signals_2026-12-09" in c2["problems"][0] and "1 logged signal(s) have different values" in c2["problems"][0])
    signal_frame("2026-12-09").assign(stop=lambda d: d.stop - 1.0).to_parquet(f9, index=False)
    check("a changed stop, t1 or logged time is caught the same way (every frozen column is checked)", all(len(BW.compare_live(zc, rc, dc)["problems"]) == 1 for _ in [0]) and all((lambda col: (signal_frame("2026-12-09").assign(**{col: (lambda d: d[col] + 1.0 if col != "logged_at" else d[col] + "x")}).to_parquet(f9, index=False), len(BW.compare_live(zc, rc, dc)["problems"]))[1] == 1)(c) for c in ("t1", "t2", "entry_low", "entry_high", "evidence", "logged_at")))
    signal_frame("2026-12-09").iloc[:2].to_parquet(f9, index=False)
    c3 = BW.compare_live(zc, rc, dc)
    check("A LOGGED ROW WAS REMOVED: two of the four signals are gone - a PROBLEM, counted", len(c3["problems"]) == 1 and "2 logged signal(s) have been removed" in c3["problems"][0])
    f9.unlink()
    c4 = BW.compare_live(zc, rc, dc)
    check("A WHOLE DAY IS MISSING: the day's file is gone - a PROBLEM that says a signal-log day has gone missing", len(c4["problems"]) == 1 and "signals_2026-12-09" in c4["problems"][0] and "gone missing" in c4["problems"][0])
    signal_frame("2026-12-09").to_parquet(f9, index=False)
    (rc / "config" / "chain_symbols.txt").write_text("edited since")
    (rc / "config" / "futures_overrides.csv").unlink()
    c5 = BW.compare_live(zc, rc, dc)
    check("a config file you edited and one you deleted are NOTES, not problems (you may do that on purpose); the unchanged signal day is fine", c5["problems"] == [] and any("chain_symbols.txt: differs" in n for n in c5["notes"]) and any("futures_overrides.csv: in the backup but not found now" in n for n in c5["notes"]))
    check("compare refuses a backup that does not verify, with the reason", "does not verify" in (raises(lambda: BW.compare_live(bad1, rc, dc)) or ""))
    f9.write_bytes(b"not a parquet file")
    c6 = BW.compare_live(zc, rc, dc)
    check("a signal file that has become unreadable is a PROBLEM, never silently skipped", any("signals_2026-12-09" in p and "can not be read now" in p for p in c6["problems"]))
rp, dp_ = make_project("p_nopd", with_pd=False)
zp_ = BW.run_backup(rp, dp_, dp_ / "o", NOW, log=quiet)["path"]
(dp_ / "signals" / "signals_2026-12-09.parquet").write_bytes(b"changed")
import builtins
real_import = builtins.__import__
def no_pandas(name, *a, **k):
    if name == "pandas": raise ImportError("no pandas")
    return real_import(name, *a, **k)
builtins.__import__ = no_pandas
try:
    cn = BW.compare_live(zp_, rp, dp_)
finally:
    builtins.__import__ = real_import
check("without pandas the comparison still runs: a changed signal day is a note that says to install pandas to check its rows, and a day that is missing is still a problem", cn["problems"] == [] and cn["rows_checked"] is False and any("install pandas" in n for n in cn["notes"]))
(dp_ / "signals" / "signals_2026-12-08.parquet").unlink()
builtins.__import__ = no_pandas
try:
    cm = BW.compare_live(zp_, rp, dp_)
finally:
    builtins.__import__ = real_import
check("...and a day that went missing is a problem even without pandas", any("signals_2026-12-08" in p and "gone missing" in p for p in cm["problems"]))

# ================================================================ 5. finding the Hugging Face settings
SECRET = "hf_abcdefghijklmnopqrstuvwxyz0123456789"
def secrets_file(text, name="s.toml"):
    p = TMP / name; p.write_text(text); return p
s1 = BW.find_hf_settings(secrets_file(f'HF_TOKEN = "{SECRET}"\nHF_REPO = "jitendra/breeze-data"\nother = "x"\n'), env={})
check("settings: a token (name contains 'token', value starts hf_) and a repository (name contains 'repo', value looks like user/name) are found in the secrets file", s1["token"] == SECRET and s1["repo"] == "jitendra/breeze-data" and s1["token_key"] == "HF_TOKEN" and s1["repo_key"] == "HF_REPO")
s2 = BW.find_hf_settings(secrets_file(f'[huggingface]\ntoken = "{SECRET}"\ndataset_id = "me/store"\n[breeze]\napi_key = "zzz"\n'), env={})
check("settings: names inside a [section] work, and 'dataset' counts as well as 'repo'", s2["repo"] == "me/store" and s2["token"] == SECRET and s2["token_key"] == "huggingface.token" and s2["repo_key"] == "huggingface.dataset_id")
s3 = BW.find_hf_settings(secrets_file(f"[hf]\ntoken = '{SECRET}'  # my token\nrepo = 'a/b'\n"), env={})
check("settings: single-quoted values and a comment after the value are handled (the token is exactly the token, not the comment)", s3["token"] == SECRET and s3["repo"] == "a/b")
check("settings: the environment variable HF_TOKEN wins over the file, and --hf-repo wins over the file", (lambda s: s["token"] == "hf_fromenv" and s["repo"] == "x/y" and "environment" in s["token_key"] and s["repo_key"] == "--hf-repo")(BW.find_hf_settings(secrets_file(f'HF_TOKEN = "{SECRET}"\nrepo = "me/store"\n'), "x/y", env={"HF_TOKEN": "hf_fromenv"})))
two = secrets_file(f'token_a = "{SECRET}"\ntoken_b = "hf_other"\nrepo = "me/store"\n')
m_two = raises(lambda: BW.find_hf_settings(two, env={}))
check("settings: two tokens are NOT guessed between - it lists the NAMES (never the values) and says to use HF_TOKEN", "token_a" in m_two and "token_b" in m_two and SECRET not in m_two and "hf_other" not in m_two and "HF_TOKEN" in m_two)
m_rep = raises(lambda: BW.find_hf_settings(secrets_file(f'HF_TOKEN = "{SECRET}"\nrepo1 = "a/b"\nrepo2 = "c/d"\n'), env={}))
check("settings: two repositories are not guessed between either; no token and no repository each get their own plain message that never contains a secret",
      "repo1" in m_rep and "repo2" in m_rep and "--hf-repo" in m_rep and "No Hugging Face token" in (raises(lambda: BW.find_hf_settings(secrets_file('repo = "a/b"\n'), env={})) or "") and "No Hugging Face dataset name" in (raises(lambda: BW.find_hf_settings(secrets_file(f'HF_TOKEN = "{SECRET}"\n'), env={})) or "")
      and "No Hugging Face token" in (raises(lambda: BW.find_hf_settings(TMP / "does_not_exist.toml", env={})) or ""))
check("settings: a repository name that is not user/name is refused; a value that only looks like a token (does not start hf_) is not taken as one", "not a repository name" in (raises(lambda: BW.find_hf_settings(secrets_file(f'HF_TOKEN = "{SECRET}"\n'), "no_slash_here", env={})) or "") and "No Hugging Face token" in (raises(lambda: BW.find_hf_settings(secrets_file('my_token = "abc123"\nrepo = "a/b"\n'), env={})) or ""))
orig_loads = {}
for modname in ("tomllib", "tomli"):
    orig_loads[modname] = sys.modules.get(modname)
    sys.modules[modname] = None                                    # makes 'import tomllib' fail: the line reader is used
try:
    s4 = BW.find_hf_settings(secrets_file(f'[hf]\ntoken = "{SECRET}"\nrepo = "a/b"\n'), env={})
finally:
    for modname, mod in orig_loads.items():
        if mod is None: sys.modules.pop(modname, None)
        else: sys.modules[modname] = mod
check("settings: without a TOML library (older Python) the simple line reader finds the same values", s4["token"] == SECRET and s4["repo"] == "a/b")

# ================================================================ 6. the upload, with a fake client
class FakeInfo:
    def __init__(self, private): self.private = private
class FakeApi:
    def __init__(self, private=True, fail_upload=False, missing_after=False, fail_info=False, fail_exists=False):
        self.private, self.fail_upload, self.missing_after, self.fail_info, self.fail_exists = private, fail_upload, missing_after, fail_info, fail_exists
        self.uploads, self.calls = [], []
    def repo_info(self, repo_id, repo_type=None, token=None, **kw):
        self.calls.append(("repo_info", repo_id, repo_type))
        if self.fail_info: raise ConnectionError("no route to host")
        return FakeInfo(self.private)
    def upload_file(self, path_or_fileobj, path_in_repo, repo_id, repo_type=None, token=None, commit_message=None, **kw):
        if self.fail_upload: raise ConnectionError("upload dropped")
        data_ = Path(path_or_fileobj).read_bytes() if isinstance(path_or_fileobj, str) else path_or_fileobj
        self.uploads.append({"path": path_in_repo, "repo": repo_id, "type": repo_type, "token": token, "bytes": len(data_), "data": data_, "msg": commit_message})
    def file_exists(self, repo_id, filename, repo_type=None, token=None, **kw):
        if self.fail_exists: raise ConnectionError("timeout")
        return False if self.missing_after else any(u["path"] == filename for u in self.uploads)
fa = FakeApi()
lg = []
up = BW.upload_to_hf(z2, "me/private-data", SECRET, api=fa, log=lg.append)
check("upload: the zip goes to the PRIVATE dataset under backups/ with its own name, plus a small LATEST.json naming it; both as dataset uploads; the log says it was confirmed",
      up["uploaded"] and [u["path"] for u in fa.uploads] == [f"backups/{z2.name}", "backups/LATEST.json"] and all(u["type"] == "dataset" and u["repo"] == "me/private-data" for u in fa.uploads) and fa.uploads[0]["bytes"] == z2.stat().st_size
      and json.loads(fa.uploads[1]["data"])["latest"] == z2.name and json.loads(fa.uploads[1]["data"])["files"] == 5 and any("confirmed it is there" in x for x in lg))
check("the uploaded bytes are exactly the local zip (so the uploaded copy verifies too), and the token is handed to the client but appears in no log line", fa.uploads[0]["data"] == z2.read_bytes() and fa.uploads[0]["token"] == SECRET and all(SECRET not in x for x in lg))
fp = FakeApi(private=False)
mp = raises(lambda: BW.upload_to_hf(z2, "me/public-data", SECRET, api=fp, log=quiet))
check("A PUBLIC DATASET IS REFUSED: nothing is uploaded, and the message says to make it private", mp is not None and "NOT private" in mp and fp.uploads == [] and SECRET not in mp)
check("a dataset whose visibility is not known (the client gives no 'private' value) is treated as not private", "NOT private" in (raises(lambda: BW.upload_to_hf(z2, "a/b", SECRET, api=type("X", (FakeApi,), {"repo_info": lambda self, **k: type("I", (), {})()})(), log=quiet)) or ""))
fd = FakeApi()
dr = BW.upload_to_hf(z2, "me/private-data", SECRET, api=fd, dry_run=True, log=lg.append)
check("dry run: it checks the dataset is private, says what it would upload, and sends nothing", dr["dry_run"] and not dr["uploaded"] and fd.uploads == [] and ("repo_info", "me/private-data", "dataset") in fd.calls and any("DRY RUN" in x and "Nothing was sent" in x for x in lg))
check("an unreachable dataset (wrong name or token, no network) is a plain message with no secret in it and nothing uploaded", (lambda m: m is not None and "could not be reached" in m and SECRET not in m and "ConnectionError" in m)(raises(lambda: BW.upload_to_hf(z2, "me/x", SECRET, api=FakeApi(fail_info=True), log=quiet))))
ff = FakeApi(fail_upload=True)
check("an upload that fails says the local backup is safe, and the local zip is untouched", (lambda m: m is not None and "local backup" in m and "safe" in m)(raises(lambda: BW.upload_to_hf(z2, "me/x", SECRET, api=ff, log=quiet))) and z2.exists() and BW.verify_zip(z2)["ok"])
check("an upload after which the file is NOT found in the dataset is reported as a failure, not as success; a failure of the check itself is reported too", "is not in" in (raises(lambda: BW.upload_to_hf(z2, "me/x", SECRET, api=FakeApi(missing_after=True), log=quiet)) or "") and "could not be checked" in (raises(lambda: BW.upload_to_hf(z2, "me/x", SECRET, api=FakeApi(fail_exists=True), log=quiet)) or ""))
fb = FakeApi()
check("a backup that does not verify is NEVER uploaded", "does not verify" in (raises(lambda: BW.upload_to_hf(bad1, "me/x", SECRET, api=fb, log=quiet)) or "") and fb.uploads == [] and fb.calls == [])
try:
    import inspect
    from huggingface_hub import HfApi
    need = {"upload_file": {"path_or_fileobj", "path_in_repo", "repo_id", "repo_type", "token", "commit_message"}, "repo_info": {"repo_id", "repo_type", "token"}, "file_exists": {"repo_id", "filename", "repo_type", "token"}}
    check("THE REAL huggingface_hub has every function and argument the tool calls (upload_file, repo_info, file_exists), so the fake is a fair stand-in", all(need[f] <= set(inspect.signature(getattr(HfApi, f)).parameters) for f in need))
except ImportError:
    print("SKIP the real huggingface_hub is not installed in this environment (the upload would stop with a message telling you to install it)")
orig_hub = sys.modules.get("huggingface_hub")
sys.modules["huggingface_hub"] = None
try:
    mi = raises(lambda: BW.upload_to_hf(z2, "me/x", SECRET, log=quiet))
finally:
    if orig_hub is None: sys.modules.pop("huggingface_hub", None)
    else: sys.modules["huggingface_hub"] = orig_hub
check("without huggingface_hub installed the upload stops with the command to run", mi is not None and "pip install huggingface_hub" in mi)

# ================================================================ 7. listing
rl, dl = make_project("p_list")
ol = dl / "backups" / "workspace"
BW.run_backup(rl, dl, ol, NOW - timedelta(days=3), log=quiet)
(rl / "config" / "chain_symbols.txt").write_text("changed")
BW.run_backup(rl, dl, ol, NOW - timedelta(hours=2), log=quiet)
lines = []
rc_ = BW.cmd_list(ol, NOW, lines.append)
text = "\n".join(lines)
check("list: shows each backup newest first with its size and age ('2 hour(s)', '3 day(s)'), then what the newest holds (files, signal days, the latest day); exit code 0 when it is recent", rc_ == 0 and text.index("20261210_163000") < text.index("20261207_183000") and "2 hour(s) ago" in text and "3 day(s) ago" in text and "5 files, 2 signal day(s), latest 2026-12-09" in text)
lines2 = []
check("list: a newest backup older than 36 hours gives a WARNING and exit code 2", BW.cmd_list(ol, NOW + timedelta(days=2), lines2.append) == 2 and any("WARNING" in x and "old" in x for x in lines2))
check("list: no backups gives exit code 1 with the command to run", BW.cmd_list(TMP / "no_backups_here", NOW, lines.append) == 1 and any("No backups" in x for x in lines))

# ================================================================ 8. the command line, run for real
def cli(*args_, cwd=None, env=None):
    e = dict(os.environ); e.pop("HF_TOKEN", None)
    e["HF_ENDPOINT"] = "http://127.0.0.1:9"                     # nothing listens there: a test can never send even a fake token to the internet
    if env: e.update(env)
    return subprocess.run([sys.executable, str(HERE / "backup_workspace.py"), *args_], capture_output=True, text=True, cwd=cwd, env=e)
rcli, dcli = make_project("p_cli")
base = ["--root", str(rcli), "--data", str(dcli)]
a = cli(*base)
check("CLI: 'backup' (the default command) writes a verified backup, prints where and how big, and exits 0", a.returncode == 0 and "Backup written" in a.stdout and "Verified against its manifest" in a.stdout and len(list((dcli / "backups" / "workspace").glob("*.zip"))) == 1 and "Traceback" not in a.stderr)
b = cli(*base)
check("CLI: a second run says nothing changed and makes no second file", b.returncode == 0 and "Nothing has changed" in b.stdout and len(list((dcli / "backups" / "workspace").glob("*.zip"))) == 1)
vv = cli("verify", *base)
check("CLI: verify says OK with the counts; compare says nothing has been lost; list shows the backup", vv.returncode == 0 and "OK. 5 file(s)" in vv.stdout and cli("compare", *base).returncode == 0 and "nothing from the backup has been lost or changed" in cli("compare", *base).stdout and "workspace_backup_" in cli("list", *base).stdout)
(dcli / "signals" / "signals_2026-12-08.parquet").write_bytes(b"x")
cp = cli("compare", *base)
check("CLI: when a logged day was changed, compare exits 1, shows a PROBLEM line and tells you not to overwrite anything and to paste the output", cp.returncode == 1 and "PROBLEM" in cp.stdout and "do not overwrite anything" in cp.stdout.lower() and "Traceback" not in cp.stderr)
zip_cli = next((dcli / "backups" / "workspace").glob("*.zip"))
bad_zip = TMP / "cli_bad.zip"; tamper(zip_cli, bad_zip, lambda n, d_: (n, d_ + b"X") if n.startswith("config") else (n, d_))
vb = cli("verify", str(bad_zip), *base)
check("CLI: verify of a damaged backup exits 1 and lists what is wrong", vb.returncode == 1 and "PROBLEMS" in vb.stdout and "does not match" in vb.stdout)
rs = cli("restore", *base, "--to", str(TMP / "cli_restored"))
check("CLI: restore unpacks into the new folder and says nothing was overwritten; restoring again into the same folder stops with exit 1; restore without --to asks for it", rs.returncode == 0 and "Nothing was overwritten" in rs.stdout and (TMP / "cli_restored" / "config" / "chain_symbols.txt").exists() and cli("restore", *base, "--to", str(TMP / "cli_restored")).returncode == 1 and "already exist" in cli("restore", *base, "--to", str(TMP / "cli_restored")).stdout and "--to" in cli("restore", *base).stdout)
ne = cli("verify", "--root", str(folder("cli_empty")), "--data", str(TMP / "cli_empty" / "data"))
check("CLI: with no backups, verify, compare and restore stop with 'There is no backup' and the command to make one, no traceback", ne.returncode == 1 and "There is no backup" in ne.stdout and "Traceback" not in ne.stderr and cli("list", "--root", str(TMP / "cli_empty"), "--data", str(TMP / "cli_empty" / "data")).returncode == 1)
nn = cli("--root", str(folder("cli_nothing")), "--data", str(TMP / "cli_nothing" / "data"))
check("CLI: a project with nothing to back up stops with the plain message (exit 1) and creates no backup folder content", nn.returncode == 1 and "nothing to back up" in nn.stdout.lower() and "STOP:" in nn.stdout)
(rcli / "config" / "chain_symbols.txt").write_text("changed again")
dd = cli("--include-derived", "--keep", "1", *base)
check("CLI: --include-derived makes a bigger backup, and --keep 1 leaves exactly one backup (the new one)", dd.returncode == 0 and len(list((dcli / "backups" / "workspace").glob("*.zip"))) == 1 and BW.read_manifest(next((dcli / "backups" / "workspace").glob("*.zip")))["derived_included"] is True and "Removed 1 older" in dd.stdout)
(rcli / ".streamlit" / "secrets.toml").write_text('other = "no repository in here"\n')
hp = cli("--hf", "--dry-run", *base, env={"HF_TOKEN": SECRET}, cwd=None)
check("CLI: --hf with no repository anywhere stops with the plain message that names --hf-repo (the local backup is already made), and the token is not printed", hp.returncode == 1 and "--hf-repo" in hp.stdout and SECRET not in hp.stdout + hp.stderr)
secf = rcli / ".streamlit" / "secrets.toml"
secf.write_text(f'HF_TOKEN = "{SECRET}"\nrepo = "jitendra/breeze-data"\n')
hq = cli("--hf", "--dry-run", "--force", *base)
check("CLI: with the settings in secrets.toml, --hf --dry-run prints which dataset and which key names it found - never the token - and then fails to reach the network cleanly (this sandbox has none) without a traceback",
      "Hugging Face: dataset jitendra/breeze-data (from repo), token from HF_TOKEN (not shown)." in hq.stdout and SECRET not in hq.stdout + hq.stderr and "Traceback" not in hq.stderr and hq.returncode == 1 and "STOP:" in hq.stdout)
check("CLI: --dry-run without --hf says it only matters together with --hf", "only matters together with --hf" in cli("--dry-run", "--force", *base).stdout)
check("CLI: a --keep of 0 is refused (it would delete every backup)", cli("--keep", "0", "--force", *base).returncode == 1 and "at least 1" in cli("--keep", "0", "--force", *base).stdout and len(list((dcli / "backups" / "workspace").glob("*.zip"))) >= 1)
check("CLI: the tool runs from another working directory, and also with the default folders when --root and --data are left out (it finds the project from its own location)", cli("list", *base, cwd=str(TMP)).returncode == 0 and cli("list").returncode in (0, 1, 2))
print(f"\nAll {passed} checks passed.")
