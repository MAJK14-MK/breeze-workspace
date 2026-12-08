"""Step 9a: build the instruments table (NSE symbol -> Breeze code) from the
security master. Makes no Breeze API calls and needs no secrets.

Run:
  python scripts/build_instruments.py            # use files already downloaded
  python scripts/build_instruments.py --refresh  # download a fresh master first
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import db, master, settings

ap = argparse.ArgumentParser()
ap.add_argument("--refresh", action="store_true", help="download the master again")
ap.add_argument("--equity-file", help="file name inside data/master, if auto-detect fails")
ap.add_argument("--fno-file", help="file name inside data/master, if auto-detect fails")
args = ap.parse_args()

try:
    if args.refresh or not master.MASTER_DIR.exists() or not any(master.MASTER_DIR.glob("*.txt")):
        print("Downloaded from:", master.download_master())
    eq, fno = master.find_files(master.MASTER_DIR, args.equity_file, args.fno_file)
    print("Equity file:", eq.name, "| F&O file:", fno.name, "\n")
    df, log = master.build_instruments(eq, fno)
except master.MasterError as e:
    raise SystemExit(f"STOP: {e}")

print("\n".join(log))

con = db.connect()
db.init_schema(con)
n = master.store_instruments(con, df)

stocks = df[~df.is_index]
print(f"\nSaved {n} instruments to the database.")
print(f"  cash stocks: {len(stocks)} | with F&O: {int(stocks.has_fno.sum())} | indices: {int(df.is_index.sum())}")

print("\n=== Spot checks (NSE symbol -> Breeze code, company) ===")
for sym in ("RELIANCE", "HDFCBANK", "TCS", "INFY", "SBIN", "ICICIBANK", "ITC", "NIFTY"):
    row = df[df.nse_symbol == sym]
    if row.empty:
        print(f"  {sym:10s} -> NOT FOUND")
    else:
        r = row.iloc[0]
        print(f"  {sym:10s} -> {r.breeze_code:10s} | {str(r.company_name)[:38]:38s} | "
              f"F&O: {bool(r.has_fno)} | lot: {r.lot_size}")

export = settings.DATA_DIR / "exports"
export.mkdir(exist_ok=True)
df.sort_values(["is_index", "nse_symbol"], ascending=[False, True]).to_csv(
    export / "nse_instruments.csv", index=False)
print("\nFull list saved to data/exports/nse_instruments.csv (opens in Excel).")
con.close()
print("Done. Next: python scripts/verify_mapping.py")
