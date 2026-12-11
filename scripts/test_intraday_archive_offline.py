"""Offline test of scripts/intraday_archive.py. No network, no Hugging Face, no secrets; every folder is a temporary one and the Hugging Face API is a FAKE that can be public, private, unreachable, refuse an
upload, or say a file is not there afterwards. What matters most is tested hardest: that a day's data is never lost or altered, that a zip which does not verify is never trusted, that nothing is uploaded to a
public dataset, that a day is uploaded once and again only when it changed, and that restoring never overwrites."""
import json
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import intraday_archive as IA

passed = 0
def check(name, fn):
    """fn must return True. A crash inside it fails THIS check (with the reason) instead of crashing the whole test."""
    global passed
    try:
        ok, why = bool(fn()), ""
    except Exception as e:                                           # noqa: BLE001
        ok, why = False, f"  [crashed: {type(e).__name__}: {str(e)[:90]}]"
    print(("PASS " if ok else "FAIL ") + name + (why if not ok else ""))
    assert ok, name + why
    passed += 1

TMP = Path(tempfile.mkdtemp(prefix="bzw_s31b_"))
def folder(name):
    p = TMP / name
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True)
    return p
NOW = datetime(2026, 12, 14, 16, 5)
TOKEN = "hf_THIS_TOKEN_MUST_NEVER_BE_PRINTED_123"
def lines():
    buf = []
    return buf, buf.append
def make_data(name, days=("2026-12-11", "2026-12-14"), probe=True, extra=True):
    root = folder(name)
    data = root / "data"
    for d in days:
        dd = data / "intraday" / d
        dd.mkdir(parents=True)
        (dd / "chains.parquet").write_bytes(b"CHAINS-" + d.encode() * 50)
        (dd / "summary.parquet").write_bytes(b"SUMMARY-" + d.encode() * 20)
        (dd / "events.jsonl").write_bytes(b'{"kind": "start"}\n{"kind": "stop"}\n')
        (dd / "settled.txt").write_text("18", encoding="utf-8")
        if extra:
            (dd / "chain_093000.parquet.tmp").write_bytes(b"half written")        # temporary: never archived
            (dd / "my_secret_notes.txt").write_text("x")                             # secret-looking: never archived
    if probe:
        (data / "intraday" / "probe").mkdir(parents=True)
        (data / "intraday" / "probe" / "probe_20261211_093000_CE.parquet").write_bytes(b"PROBE-CE" * 10)
        (data / "intraday" / "probe" / "probe_20261211_093000_PE.parquet").write_bytes(b"PROBE-PE" * 10)
    return root, data, data / "backups" / "intraday"
class Info:
    def __init__(self, private): self.private = private
class FakeApi:
    """A fake Hugging Face API. mode: private, public, unreachable, fail_upload, vanish (says the file is not there afterwards)."""
    def __init__(self, mode="private", fail_after=None):
        self.mode, self.uploads, self.calls, self.fail_after = mode, [], [], fail_after
    def repo_info(self, repo_id, repo_type, token):
        self.calls.append(("repo_info", repo_id))
        if self.mode == "unreachable": raise OSError("no network")
        return Info(False if self.mode == "public" else True)
    def upload_file(self, path_or_fileobj, path_in_repo, repo_id, repo_type, token, commit_message):
        if self.mode == "fail_upload" or (self.fail_after is not None and len(self.uploads) >= self.fail_after): raise OSError("upload refused")
        self.uploads.append((Path(path_or_fileobj).name, path_in_repo, repo_id, repo_type))
    def file_exists(self, repo_id, filename, repo_type, token):
        return self.mode != "vanish" and any(u[1] == filename for u in self.uploads)
HF = {"repo": "me/private-data", "token": TOKEN}
def md5(p):
    import hashlib
    return hashlib.md5(Path(p).read_bytes()).hexdigest()

# ================================================================ 1. what there is
R1, D1, O1 = make_data("w1")
src = IA.sources(D1)
check("SOURCES: each day folder with files, and the probe folder, are listed (3 sources); temporary files (.tmp) and files with 'secret' in their name are never included; the names inside the zip are relative to the day folder", lambda: sorted(src) == ["2026-12-11", "2026-12-14", "probe"] and [a for a, _ in src["2026-12-14"]] == ["chains.parquet", "events.jsonl", "settled.txt", "summary.parquet"] and len(src["probe"]) == 2)
(D1 / "intraday" / "not-a-day").mkdir(); (D1 / "intraday" / "not-a-day" / "x.parquet").write_bytes(b"x"); (D1 / "intraday" / "2026-12-1").mkdir(); (D1 / "intraday" / "2026-12-1" / "x.parquet").write_bytes(b"x")
(D1 / "intraday" / "2026-12-15").mkdir(); (D1 / "intraday" / "stray.txt").write_text("x")
check("folders with odd names, an empty day folder and stray files are ignored; a missing intraday folder gives nothing", lambda: sorted(IA.sources(D1)) == ["2026-12-11", "2026-12-14", "probe"] and IA.sources(TMP / "nowhere") == {})

# ================================================================ 2. one zip
files = src["2026-12-14"]
r = IA.archive_one("2026-12-14", files, O1, now=NOW)
z = O1 / "intraday_2026-12-14.zip"
rep = IA.verify_zip(z)
check("A DAY BECOMES ONE ZIP, intraday_<day>.zip, holding every file plus a manifest with each file's size and SHA-256; it verifies; status 'created'; no .tmp is left behind", lambda: r["status"] == "created" and z.exists() and rep["ok"] and rep["manifest"]["label"] == "2026-12-14" and rep["manifest"]["totals"]["files"] == 4
      and sorted(f["path"] for f in rep["manifest"]["files"]) == ["chains.parquet", "events.jsonl", "settled.txt", "summary.parquet"] and not list(O1.glob("*.tmp")) and rep["manifest"]["created_at"] == "2026-12-14 16:05:00")
with zipfile.ZipFile(z) as zz:
    check("THE ZIP HOLDS THE EXACT BYTES of the live files (the chain file read back from the zip equals the original)", lambda: zz.read("chains.parquet") == (D1 / "intraday" / "2026-12-14" / "chains.parquet").read_bytes() and zz.read("events.jsonl").count(b"\r") == 0)
before = md5(z)
r2 = IA.archive_one("2026-12-14", files, O1, now=datetime(2026, 12, 14, 18, 0))
check("RUN AGAIN WITH NOTHING CHANGED: 'unchanged', the zip is byte for byte the same (not rewritten with a new time)", lambda: r2["status"] == "unchanged" and md5(z) == before)
(D1 / "intraday" / "2026-12-14" / "events.jsonl").write_bytes(b'{"kind": "start"}\n{"kind": "stop"}\n{"kind": "late"}\n')
files2 = IA.sources(D1)["2026-12-14"]
r3 = IA.archive_one("2026-12-14", files2, O1, now=datetime(2026, 12, 14, 18, 0))
check("A CHANGED DAY (the poller wrote more) is REFRESHED: status 'updated', the new zip verifies and holds the new events; the old one is replaced atomically (one zip, no .tmp)", lambda: r3["status"] == "updated" and IA.verify_zip(z)["ok"] and b"late" in zipfile.ZipFile(z).read("events.jsonl") and len(list(O1.glob("intraday_2026-12-14*"))) == 1)
(D1 / "intraday" / "2026-12-14" / "extra_chain_100000.parquet").write_bytes(b"NEW FILE")
r4 = IA.archive_one("2026-12-14", IA.sources(D1)["2026-12-14"], O1, now=NOW)
check("a NEW FILE in the day (a small chain file written after the first archive) also counts as a change", lambda: r4["status"] == "updated" and IA.verify_zip(z)["manifest"]["totals"]["files"] == 5)
# a corrupt existing archive is replaced, not trusted
z.write_bytes(b"this is not a zip")
r5 = IA.archive_one("2026-12-14", IA.sources(D1)["2026-12-14"], O1, now=NOW)
check("A DAMAGED EXISTING ARCHIVE is not trusted: it is rebuilt from the live files and verifies afterwards", lambda: r5["status"] == "updated" and IA.verify_zip(z)["ok"])
# verification catches tampering
tam = folder("tamper") / "intraday_2026-12-11.zip"
IA.archive_one("2026-12-11", IA.sources(D1)["2026-12-11"], tam.parent, now=NOW)
with zipfile.ZipFile(tam) as zi: members = {n: zi.read(n) for n in zi.namelist()}
members["chains.parquet"] = b"ALTERED"
with zipfile.ZipFile(tam, "w") as zo:
    for n, b in members.items(): zo.writestr(n, b)
members2 = dict(members); members2["extra.bin"] = b"x"; members2.pop("settled.txt")
tam2 = tam.parent / "intraday_2026-12-12.zip"
with zipfile.ZipFile(tam2, "w") as zo:
    for n, b in members2.items(): zo.writestr(n, b)
v1, v2 = IA.verify_zip(tam), IA.verify_zip(tam2)
plain = tam.parent / "plain.txt"; plain.write_text("x")
nomani = tam.parent / "nomanifest.zip"
with zipfile.ZipFile(nomani, "w") as zo: zo.writestr("a.txt", "x")
check("VERIFY CATCHES a file whose content no longer matches its manifest, a file missing from the zip, a file in the zip that the manifest does not list, a file that is not a zip, a path that does not exist, and a zip with no manifest",
      lambda: not v1["ok"] and any("chains.parquet: does not match" in p for p in v1["problems"]) and not v2["ok"] and any("settled.txt: listed in the manifest but missing" in p for p in v2["problems"]) and any("extra.bin: in the zip but not listed" in p for p in v2["problems"])
      and not IA.verify_zip(plain)["ok"] and not IA.verify_zip(TMP / "nothing.zip")["ok"] and not IA.verify_zip(nomani)["ok"] and "has no manifest.json" in IA.verify_zip(nomani)["problems"][0])
real_verify = IA.verify_zip
IA.verify_zip = lambda p: {"ok": False, "problems": ["simulated: does not verify"], "manifest": None} if str(p).endswith(".tmp") else real_verify(p)
try:
    try:
        IA.archive_one("2026-12-11", IA.sources(D1)["2026-12-11"], folder("badwrite"), now=NOW); err6 = None
    except IA.ArchiveError as e:
        err6 = str(e)
finally:
    IA.verify_zip = real_verify
check("A NEW ZIP THAT DOES NOT VERIFY is thrown away and reported (ArchiveError), and no zip and no .tmp is left in the folder", lambda: err6 is not None and "did not verify, so it was thrown away" in err6 and not list((TMP / "badwrite").glob("*")))
real_replace = os.replace
os.replace = lambda a, b: (_ for _ in ()).throw(OSError("disk full"))
try:
    try:
        IA.archive_one("2026-12-11", IA.sources(D1)["2026-12-11"], folder("fullwrite"), now=NOW); err7 = "none"
    except OSError as e:
        err7 = str(e)
finally:
    os.replace = real_replace
check("A WRITE THAT FAILS AT THE LAST STEP raises and leaves no zip and no .tmp", lambda: err7 == "disk full" and not list((TMP / "fullwrite").glob("*")))

# ================================================================ 3. the whole job, without Hugging Face
R2, D2, O2 = make_data("w2")
buf, log = lines()
res = IA.archive_all(D2, O2, log=log, now=NOW)
check("ARCHIVE_ALL makes one zip per day and one for the probe (3 zips), every one verifies, and says so in one line; nothing is uploaded without --hf", lambda: sorted(res["created"]) == ["intraday_2026-12-11.zip", "intraday_2026-12-14.zip", "intraday_probe.zip"] and all(IA.verify_zip(p)["ok"] for p in O2.glob("intraday_*.zip")) and res["uploaded"] == [] and "3 created, 0 refreshed, 0 unchanged. Each was read back and checked." in "".join(buf))
buf2, log2 = lines()
res2 = IA.archive_all(D2, O2, log=log2, now=NOW)
check("the second run changes nothing: 3 unchanged, no zip rewritten", lambda: res2["unchanged"] and len(res2["unchanged"]) == 3 and not res2["created"] and not res2["updated"] and "0 created, 0 refreshed, 3 unchanged" in "".join(buf2))
buf3, log3 = lines()
IA.archive_all(folder("nodata_root") / "data", folder("nodata_out"), log=log3)
check("with no intraday data it says so and does not create anything", lambda: "no intraday data to archive yet" in "".join(buf3) and not list((TMP / "nodata_out").glob("*")))
live_before = {p.relative_to(D2).as_posix(): md5(p) for p in (D2 / "intraday").rglob("*") if p.is_file()}
IA.archive_all(D2, O2, log=lambda s: None, now=NOW)
check("THE LIVE FILES ARE NEVER TOUCHED: every file under data/intraday is byte for byte the same after archiving, and none was added or removed", lambda: {p.relative_to(D2).as_posix(): md5(p) for p in (D2 / "intraday").rglob("*") if p.is_file()} == live_before)
(D2 / "intraday" / "2026-12-14" / "chains.parquet").write_bytes(b"CHANGED AFTER ARCHIVE")
buf4, log4 = lines()
res4 = IA.archive_all(D2, O2, log=log4, now=NOW)
check("a day that changed after its archive is refreshed (1 refreshed, 2 unchanged); the other days are left alone", lambda: res4["updated"] == ["intraday_2026-12-14.zip"] and len(res4["unchanged"]) == 2)
# one bad source does not stop the others
real_arch = IA.archive_one
def flaky(label, files, out_dir, now=None, log=print):
    if label == "2026-12-11": raise IA.ArchiveError("simulated failure for 2026-12-11")
    return real_arch(label, files, out_dir, now=now, log=log)
IA.archive_one = flaky
R3, D3, O3 = make_data("w3")
try:
    try:
        IA.archive_all(D3, O3, log=lambda s: None, now=NOW); err8 = None
    except IA.ArchiveError as e:
        err8 = str(e)
finally:
    IA.archive_one = real_arch
check("ONE FAILING DAY DOES NOT STOP THE OTHERS: the other two zips are made, and then the failure is reported as an ArchiveError naming the day", lambda: err8 is not None and "2026-12-11" in err8 and (O3 / "intraday_2026-12-14.zip").exists() and (O3 / "intraday_probe.zip").exists() and not (O3 / "intraday_2026-12-11.zip").exists())

R3b, D3b, O3b = make_data("w3b")
IA.archive_one = flaky
api_flaky = FakeApi("private")
try:
    try:
        IA.archive_all(D3b, O3b, hf=HF, api=api_flaky, log=lambda s: None, now=NOW); err8b = None
    except IA.ArchiveError as e:
        err8b = str(e)
finally:
    IA.archive_one = real_arch
check("A DAY THAT FAILED TO ARCHIVE DOES NOT STOP THE GOOD DAYS FROM BEING UPLOADED: with 2026-12-11 failing, the other day and the probe are still copied to the dataset (2 uploads), and then the failure is reported", lambda: err8b is not None and "2026-12-11" in err8b and sorted(u[0] for u in api_flaky.uploads) == ["intraday_2026-12-14.zip", "intraday_probe.zip"] and "intraday_2026-12-11.zip" not in IA.read_ledger(O3b).get("files", {}))

# ================================================================ 4. Hugging Face
R4, D4, O4 = make_data("w4")
api = FakeApi("private")
buf5, log5 = lines()
res5 = IA.archive_all(D4, O4, hf=HF, api=api, log=log5, now=NOW)
check("UPLOAD: with a private dataset all 3 zips are copied under intraday/ (path intraday/intraday_<day>.zip, repo type dataset), each confirmed to be there, and the output says so; the token is never printed", lambda: sorted(res5["uploaded"]) == ["intraday_2026-12-11.zip", "intraday_2026-12-14.zip", "intraday_probe.zip"]
      and sorted(u[1] for u in api.uploads) == ["intraday/intraday_2026-12-11.zip", "intraday/intraday_2026-12-14.zip", "intraday/intraday_probe.zip"] and all(u[2] == "me/private-data" and u[3] == "dataset" for u in api.uploads) and "confirmed they are there" in "".join(buf5) and TOKEN not in "".join(buf5))
check("THE LEDGER records what was uploaded with each zip's hash, for this dataset only", lambda: IA.read_ledger(O4)["repo"] == "me/private-data" and sorted(IA.read_ledger(O4)["files"]) == ["intraday_2026-12-11.zip", "intraday_2026-12-14.zip", "intraday_probe.zip"] and IA.read_ledger(O4)["files"]["intraday_probe.zip"] == IA.sha256_of(O4 / "intraday_probe.zip"))
api2 = FakeApi("private")
res6 = IA.archive_all(D4, O4, hf=HF, api=api2, log=lambda s: None, now=NOW)
check("A SECOND RUN UPLOADS NOTHING (the day is sent once): no upload and no call to the dataset at all", lambda: res6["uploaded"] == [] and api2.uploads == [] and api2.calls == [])
(D4 / "intraday" / "2026-12-14" / "events.jsonl").write_bytes(b"MORE EVENTS\n")
api3 = FakeApi("private")
res7 = IA.archive_all(D4, O4, hf=HF, api=api3, log=lambda s: None, now=NOW)
check("a day that changed is uploaded AGAIN (only that day, 1 upload) and the ledger is updated", lambda: res7["uploaded"] == ["intraday_2026-12-14.zip"] and [u[0] for u in api3.uploads] == ["intraday_2026-12-14.zip"] and IA.read_ledger(O4)["files"]["intraday_2026-12-14.zip"] == IA.sha256_of(O4 / "intraday_2026-12-14.zip"))
api4 = FakeApi("private")
IA.archive_all(D4, O4, hf={"repo": "me/other-dataset", "token": TOKEN}, api=api4, log=lambda s: None, now=NOW)
check("a DIFFERENT DATASET is treated as nothing uploaded yet (all 3 are sent there) and the ledger now names it", lambda: len(api4.uploads) == 3 and IA.read_ledger(O4)["repo"] == "me/other-dataset")
R5, D5, O5 = make_data("w5")
api5 = FakeApi("public")
try:
    IA.archive_all(D5, O5, hf=HF, api=api5, log=lambda s: None, now=NOW); err9 = None
except IA.ArchiveError as e:
    err9 = str(e)
check("A PUBLIC DATASET IS REFUSED: nothing is uploaded, the message says the dataset is not private and how to fix it, the local archive is made, and the token is not in the message", lambda: err9 is not None and "is NOT private" in err9 and "make it private" in err9.lower() and api5.uploads == [] and TOKEN not in err9 and (O5 / "intraday_2026-12-14.zip").exists() and not (O5 / IA.LEDGER).exists())
api6 = FakeApi("unreachable")
try:
    IA.archive_all(D5, O5, hf=HF, api=api6, log=lambda s: None, now=NOW); err10 = None
except IA.ArchiveError as e:
    err10 = str(e)
check("AN UNREACHABLE DATASET (no network, wrong name or token) is reported plainly, nothing is uploaded, and the local archive is safe", lambda: err10 is not None and "could not be reached (OSError)" in err10 and api6.uploads == [] and TOKEN not in err10)
api7 = FakeApi("fail_upload")
try:
    IA.archive_all(D5, O5, hf=HF, api=api7, log=lambda s: None, now=NOW); err11 = None
except IA.ArchiveError as e:
    err11 = str(e)
check("A REFUSED UPLOAD is reported ('The upload of ... failed ... The local archive is safe') and the ledger does not claim anything was uploaded", lambda: err11 is not None and "failed (OSError)" in err11 and "local archive is safe" in err11 and IA.read_ledger(O5).get("files", {}) == {})
api8 = FakeApi("private", fail_after=1)
R6, D6, O6 = make_data("w6")
try:
    IA.archive_all(D6, O6, hf=HF, api=api8, log=lambda s: None, now=NOW); err12 = None
except IA.ArchiveError as e:
    err12 = str(e)
led12 = IA.read_ledger(O6)
check("A FAILURE PART WAY keeps what WAS uploaded in the ledger (1 file) so the next run sends only the other 2; the message says how many went before", lambda: err12 is not None and "1 file(s) were uploaded before it" in err12 and len(led12["files"]) == 1 and len(IA.pending_uploads(O6, "me/private-data")) == 2)
api9 = FakeApi("vanish")
R7, D7, O7 = make_data("w7")
try:
    IA.archive_all(D7, O7, hf=HF, api=api9, log=lambda s: None, now=NOW); err13 = None
except IA.ArchiveError as e:
    err13 = str(e)
check("AN UPLOAD THAT THE DATASET DOES NOT SHOW AFTERWARDS is not counted as done: the message says the file is not there, and the ledger stays empty", lambda: err13 is not None and "is not in me/private-data afterwards" in err13 and IA.read_ledger(O7).get("files", {}) == {})
api10 = FakeApi("private")
buf6, log6 = lines()
R8, D8, O8 = make_data("w8")
res8 = IA.archive_all(D8, O8, hf=HF, api=api10, dry_run=True, log=log6, now=NOW)
check("DRY RUN says what it would upload (3 lines with sizes) and sends nothing, writes no ledger; it still checks the dataset is private", lambda: res8["would"] and len(res8["would"]) == 3 and api10.uploads == [] and "".join(buf6).count("DRY RUN: would upload") == 3 and not (O8 / IA.LEDGER).exists() and api10.calls == [("repo_info", "me/private-data")])
bad_zip = O8 / "intraday_2026-12-11.zip"
bad_zip.write_bytes(b"corrupt")
try:
    IA.upload_pending(O8, HF, api=FakeApi("private"), log=lambda s: None); err14 = None
except IA.ArchiveError as e:
    err14 = str(e)
check("A ZIP THAT DOES NOT VERIFY IS NEVER UPLOADED: the upload stops before sending anything, naming the file", lambda: err14 is not None and "intraday_2026-12-11.zip does not verify" in err14)
check("a ledger that is damaged or not an object is read as empty (everything is then uploaded again: the safe side)", lambda: (lambda p: (p.write_text("not json"), IA.read_ledger(p.parent))[1])(folder("ledger_bad") / IA.LEDGER) == {} and (lambda p: (p.write_text("[1, 2]"), IA.read_ledger(p.parent))[1])(folder("ledger_list") / IA.LEDGER) == {} and IA.read_ledger(TMP / "nowhere") == {})

# ================================================================ 5. status, verify, restore
R9, D9, O9 = make_data("w9")
check("STATUS before any archive: every source 'NOT archived'; with no ledger there is no upload column", lambda: all(not r["archived"] for r in IA.status(D9, O9)) and all(r["uploaded"] is None for r in IA.status(D9, O9)) and [r["label"] for r in IA.status(D9, O9)] == ["probe", "2026-12-14", "2026-12-11"])
IA.archive_all(D9, O9, hf=HF, api=FakeApi("private"), log=lambda s: None, now=NOW)
(D9 / "intraday" / "2026-12-14" / "chains.parquet").write_bytes(b"CHANGED")
st = {r["label"]: r for r in IA.status(D9, O9)}
check("STATUS after archiving and uploading: archived and uploaded for all; the day changed since is flagged 'changed'; the unchanged ones are not", lambda: all(r["archived"] and r["uploaded"] for r in st.values()) and st["2026-12-14"]["changed"] and not st["2026-12-11"]["changed"] and st["2026-12-14"]["files"] == 4)
o = []
code_s = IA.main(["status", "--data", str(D9)], out=o.append)
check("the status command prints one line per source with 'CHANGED since the archive (run the archive again)' on the changed day, exit 0", lambda: code_s == 0 and sum(1 for l in o if "archived" in l) == 3 and any("2026-12-14" in l and "CHANGED since the archive" in l for l in o))
o2 = []
code_v = IA.main(["verify", "--data", str(D9)], out=o2.append)
(O9 / "intraday_2026-12-11.zip").write_bytes(b"damaged")
o3 = []
code_v2 = IA.main(["verify", "--data", str(D9)], out=o3.append)
check("the verify command prints OK for each good archive and exits 0; with one damaged it says PROBLEMS for that one and exits 1; with no archives it says so and exits 1", lambda: code_v == 0 and all("OK" in l for l in o2) and code_v2 == 1 and any("intraday_2026-12-11.zip: PROBLEMS" in l for l in o3) and IA.main(["verify", "--data", str(folder("empty_v") / "data")], out=lambda s: None) == 1)
IA.archive_all(D9, O9, log=lambda s: None, now=NOW)                  # rebuilds the damaged one
zr = O9 / "intraday_2026-12-14.zip"
to = folder("restore_to")
written = IA.restore(zr, to, log=lambda s: None)
check("RESTORE unpacks into <to>/<day>/ with the exact bytes (the chain file equals what was archived), and says nothing was overwritten", lambda: len(written) == 4 and (to / "2026-12-14" / "chains.parquet").read_bytes() == b"CHANGED" and (to / "2026-12-14" / "events.jsonl").exists())
try:
    IA.restore(zr, to, log=lambda s: None); err15 = None
except IA.ArchiveError as e:
    err15 = str(e)
check("RESTORE NEVER OVERWRITES: a second restore into the same folder is refused with the count and an example, and the files are unchanged", lambda: err15 is not None and "already exist" in err15 and "restore into a new, empty folder" in err15 and (to / "2026-12-14" / "chains.parquet").read_bytes() == b"CHANGED")
evil = folder("evil") / "intraday_2026-12-20.zip"
with zipfile.ZipFile(evil, "w") as zo:
    zo.writestr("../escape.txt", "x")
    zo.writestr(IA.MANIFEST, json.dumps({"format": 1, "label": "2026-12-20", "files": [{"path": "../escape.txt", "size": 1, "sha256": IA.sha256_of(b"x")}], "totals": {}}))
try:
    IA.restore(evil, folder("evil_to"), log=lambda s: None); err16 = None
except IA.ArchiveError as e:
    err16 = str(e)
check("A MALICIOUS ARCHIVE (a path that climbs out with '..') is refused before anything is written", lambda: err16 is not None and "unsafe path" in err16 and not (TMP / "evil_to" / ".." / "escape.txt").exists() and not (TMP / "escape.txt").exists())
try:
    IA.restore(O9 / "intraday_nothing.zip", folder("rs2"), log=lambda s: None); err17 = None
except IA.ArchiveError as e:
    err17 = str(e)
o4 = []
check("restoring a file that does not exist or without --to gives a plain STOP and exit 1", lambda: err17 is not None and IA.main(["restore"], out=o4.append) == 1 and "restore needs a file and a new folder" in "".join(o4))

# ================================================================ 6. the command line with Hugging Face settings
ROOT_C = folder("cmdroot"); data_c = ROOT_C / "data"
for d in ("2026-12-14",):
    (data_c / "intraday" / d).mkdir(parents=True); (data_c / "intraday" / d / "summary.parquet").write_bytes(b"S")
mod_bw = type(sys)("backup_workspace")
mod_bw.find_hf_settings = lambda secrets, repo: {"repo": repo or "me/private-data", "token": TOKEN, "repo_key": "x", "token_key": "y"}
sys.modules["backup_workspace"] = mod_bw
o5 = []
code_a = IA.main(["--root", str(ROOT_C), "--hf", "--dry-run"], out=o5.append, api=FakeApi("private"), now=NOW)
check("THE ARCHIVE COMMAND WITH --hf reads the dataset and token through backup_workspace's own settings finder (so the same secrets file and the same rules), says which dataset (the token is never shown), and with --dry-run sends nothing; exit 0",
      lambda: code_a == 0 and any("Hugging Face: dataset me/private-data (token not shown)." in l for l in o5) and any("DRY RUN: would upload" in l for l in o5) and TOKEN not in "".join(o5))
mod_bw.find_hf_settings = lambda secrets, repo: (_ for _ in ()).throw(RuntimeError("No Hugging Face token was found. Put it in the HF_TOKEN environment variable."))
ROOT_D = folder("cmdroot2"); (ROOT_D / "data" / "intraday" / "2026-12-14").mkdir(parents=True); (ROOT_D / "data" / "intraday" / "2026-12-14" / "summary.parquet").write_bytes(b"S")
o6 = []
code_b = IA.main(["--root", str(ROOT_D), "--hf"], out=o6.append, api=FakeApi("private"), now=NOW)
check("WHEN THE HUGGING FACE SETTINGS CAN NOT BE FOUND the command stops BEFORE touching anything, with the finder's own message (exit 1): no archive folder is created", lambda: code_b == 1 and "STOP: No Hugging Face token was found" in "".join(o6) and not (ROOT_D / "data" / "backups").exists())
sys.modules.pop("backup_workspace", None)
o7 = []
code_c = IA.main(["--root", str(ROOT_C)], out=o7.append, now=NOW)
check("WITHOUT --hf the command archives locally only (exit 0) and needs no settings and no network; the archive is in data/backups/intraday", lambda: code_c == 0 and (data_c / "backups" / "intraday" / "intraday_2026-12-14.zip").exists())
src_text = (HERE / "intraday_archive.py").read_text(encoding="utf-8")
import re
check("THE ARCHIVE NEVER DELETES OR CHANGES LIVE DATA, AND NEVER PRINTS THE TOKEN: exactly two unlink calls (its own .tmp files), no rmtree, no order call, and the token is never inside an f-string or a print",
      lambda: src_text.count(".unlink(") == 2 and "shutil.rmtree" not in src_text and "place_order" not in src_text and not re.search(r"f[\"'][^\"'\n]*\{[^}\n]*token", src_text) and not re.search(r"(print|log|out)\([^)\n]*token", src_text.replace("token not shown", "")))
print(f"\nAll {passed} checks passed.")
