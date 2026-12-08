"""Step 8a: download Breeze's security master (symbol list) and show its layout.

It only LOOKS at the files: no parsing yet. We design the symbol mapping from
what it shows. Makes no Breeze API calls and needs no secrets.

Run:  python scripts/inspect_master.py
"""
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests
from core import settings

URLS = [
    "https://directlink.icicidirect.com/MotherAppMaster/SecurityMaster.zip",
    "http://directlink.icicidirect.com/NewSecurityMaster/SecurityMaster.zip",
]
SEARCH_TERMS = ["RELIND", "RELIANCE", "HDFBAN", "HDFCBANK", "NIFTY"]
MASTER_DIR = settings.DATA_DIR / "master"


def download(dest: Path) -> str | None:
    for url in URLS:
        try:
            r = requests.get(url, timeout=90, headers={"User-Agent": "Mozilla/5.0"})
        except requests.RequestException as e:
            print(f"Could not reach {url}: {type(e).__name__}")
            continue
        if r.status_code == 200 and r.content[:2] == b"PK":
            dest.write_bytes(r.content)
            return url
        print(f"{url} -> HTTP {r.status_code}, not a zip file")
    return None


def decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def show(line: str, width: int = 330) -> str:
    return line if len(line) <= width else line[:width] + " ..."


def main() -> None:
    MASTER_DIR.mkdir(parents=True, exist_ok=True)
    zpath = MASTER_DIR / "SecurityMaster.zip"
    url = download(zpath)
    if not url:
        raise SystemExit("Download failed. Paste the messages above into the chat.")
    print("Downloaded from:", url, "| size:", zpath.stat().st_size, "bytes")

    with zipfile.ZipFile(zpath) as z:
        z.extractall(MASTER_DIR)
        names = z.namelist()
    print("\nFiles in the zip:", names)

    for name in names:
        path = MASTER_DIR / name
        if not path.is_file():
            continue
        text = decode(path.read_bytes())
        lines = text.splitlines()
        print(f"\n{'=' * 70}\n{name} | {len(lines)} lines")
        for i, ln in enumerate(lines[:3]):
            print(f"  line {i + 1}: {show(ln)}")
        low = [t.upper() for t in SEARCH_TERMS]
        for term in low:
            hits = [ln for ln in lines[1:] if term in ln.upper()]
            if hits:
                print(f"  '{term}': {len(hits)} matching lines. First 2:")
                for ln in hits[:2]:
                    print(f"     {show(ln)}")
    print("\nInspection finished.")


if __name__ == "__main__":
    main()
