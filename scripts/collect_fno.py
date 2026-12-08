"""Step 11: collect F&O data: option-chain snapshots and futures candles.

Run it AFTER 4:00 PM on trading days (see below). Prints no secrets.
Do not run two scripts at the same time (the database allows one at a time).

  python scripts/collect_fno.py all --dry-run     # show the plan, no login, no calls
  python scripts/collect_fno.py chains            # option chains only
  python scripts/collect_fno.py futures           # futures only (any time)
  python scripts/collect_fno.py all               # chains first, then futures

Why chains come first: Breeze gives only the CURRENT chain, so a missed day can
never be recovered. Futures history can be fetched later.

Chains are collected for all F&O indices plus the stocks listed in
config/chain_symbols.txt. Futures are collected for every F&O stock and index.
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd
from core import db, fno, master, settings
from core.breeze_client import BreezeClient, BreezeError
from core.history import expected_complete

ap = argparse.ArgumentParser()
ap.add_argument("what", choices=["chains", "futures", "all"])
ap.add_argument("--symbols", help="comma-separated NSE symbols, for both jobs (overrides the lists)")
ap.add_argument("--contracts", type=int, default=2, help="futures: nearest N live contracts (default 2)")
ap.add_argument("--expiries", type=int, default=2, help="chains: nearest N option expiries (default 2)")
ap.add_argument("--lookback-days", type=int, default=100,
                help="futures: how far back to start a contract the first time (default 100)")
ap.add_argument("--chain-scope", choices=["core", "all"], default="core",
                help="core = indices + config/chain_symbols.txt (default); all = every F&O stock")
ap.add_argument("--chain-file", default=str(ROOT / "config" / "chain_symbols.txt"))
ap.add_argument("--max-calls", type=int, default=1500, help="stop after this many calls in one run")
ap.add_argument("--limit", type=int, help="only the first N instruments (for a small trial)")
ap.add_argument("--dry-run", action="store_true", help="show the plan and stop (no login, no calls)")
ap.add_argument("--force-intraday", action="store_true",
                help="allow chains during market hours, stored under an intraday label")
ap.add_argument("--refresh-master", action="store_true", help="download a fresh security master first")
args = ap.parse_args()

do_chains = args.what in ("chains", "all")
do_futures = args.what in ("futures", "all")
now = datetime.now()
exp = expected_complete(now)

con = db.connect()
db.init_schema(con)
fno.ensure_tables(con)

n_inst = con.execute("SELECT count(*) FROM instruments WHERE has_fno OR is_index").fetchall()[0][0]
if n_inst == 0:
    raise SystemExit("No F&O instruments in the instruments table. Run scripts/build_instruments.py first.")

label = None
if do_chains:
    try:
        label = fno.label_for(now, args.force_intraday)
    except fno.ChainTimeError as e:
        if not args.dry_run:
            raise SystemExit(f"STOP: {e}\nTo collect futures only, run:  python scripts/collect_fno.py futures")
        label = "not collectable now"
        print(f"NOTE (dry run only): {e}\n"
              "      The plan below is still shown. A real chain run is refused until after 16:00.\n")

# ---- expiry dates from the security master
try:
    if args.refresh_master:
        print("Master downloaded from:", master.download_master())
    _, fno_path = master.find_files(master.MASTER_DIR)
    age = (now - datetime.fromtimestamp(fno_path.stat().st_mtime)).days
    expiries, info = fno.load_expiries(fno_path)
except master.MasterError as e:
    raise SystemExit(f"STOP: {e}")
print(f"Expiry dates read from {fno_path.name}: {len(expiries)} underlyings.")
if age >= 3:
    print(f"WARNING: that file is {age} days old. Contracts that expired since then may still be listed "
          "and new ones missing. Add --refresh-master to download a fresh copy.")

symbols = [s for s in args.symbols.split(",")] if args.symbols else None
print(f"Latest finished trading day: {exp} | clock: {now:%Y-%m-%d %H:%M}"
      + (f" | chain label: {label}" if label else ""))

chain_jobs, fut_jobs, notes = [], [], []
if do_chains:
    chain_syms = fno.read_symbol_file(args.chain_file)
    uni, n1 = fno.select_universe(con, "all" if args.chain_scope == "all" else "core", symbols, chain_syms)
    if args.limit:
        uni = uni[: args.limit]
    chain_jobs, cmissing = fno.plan_chains(uni, expiries, exp, args.expiries)
    notes += [f"chains: {n}" for n in n1]
    if cmissing:
        notes.append(f"chains: no live option expiry in the master for: {cmissing[:12]}")
    print(f"\nChains: {len(uni)} underlyings, {len(chain_jobs)} chains, {2 * len(chain_jobs)} calls")
if do_futures:
    uni_f, n2 = fno.select_universe(con, "all", symbols)
    if args.limit:
        uni_f = uni_f[: args.limit]
    fut_jobs, fmissing = fno.plan_futures(con, uni_f, expiries, exp, args.contracts)
    notes += [f"futures: {n}" for n in n2]
    if fmissing:
        notes.append(f"futures: no live contract in the master for: {fmissing[:12]}")
    need = sum(1 for j in fut_jobs if j["needs_call"])
    print(f"Futures: {len(uni_f)} underlyings, {len(fut_jobs)} contracts, {need} need a call "
          f"({len(fut_jobs) - need} already up to date)")
for n in notes:
    print("  note:", n)

total_calls = 2 * len(chain_jobs) + sum(1 for j in fut_jobs if j["needs_call"])
used = con.execute("SELECT calls FROM api_calls_daily WHERE day = ?", [now.date()]).fetchall()
used = int(used[0][0]) if used else 0
print(f"\nCalls needed: {total_calls} | already used today: {used} | run limit: {args.max_calls}")
if args.dry_run:
    print("\nDry run only. No login, no calls.")
    con.close()
    raise SystemExit(0)
if total_calls == 0:
    print("\nNothing to do.")
    con.close()
    raise SystemExit(0)

try:
    client = BreezeClient.from_secrets(con=con).connect()
except BreezeError as e:
    raise SystemExit(f"STOP: {e}")
print(client.summary(), "\n")

stop_text = {
    "session": "The session key expired. Generate a new one, update secrets.toml, and run again.",
    "daily_cap": "The daily call budget was reached. Run again tomorrow.",
    "run_cap": f"The run limit of {args.max_calls} calls was reached. Run again to continue.",
    "errors": "Five requests in a row failed with errors. Check your connection and session key.",
}
problems = []

# ================================================================ chains
if do_chains and chain_jobs:
    started = datetime.now()
    calls0 = client.calls_this_run
    cres = fno.run_chains(client, con, chain_jobs, now, label, args.max_calls, save_raw=True,
                          progress=lambda i, n, r: print(f"  chain {i}/{n} {r['symbol']} {r['expiry']} -> {r['status']}"))
    stored = cres["stored"]
    print("\n=== Option chains ===")
    if stored["error"]:
        print("NOT STORED:", stored["error"])
    else:
        print(f"Stored {stored['rows']:,} rows from {stored['chains']} chains under snapshot date "
              f"{stored['run_date']} (label {label}).")
        if stored["run_date"] and stored["run_date"] < exp:
            print(f"Note: the newest trade in the data is {stored['run_date']}, older than the latest trading day "
                  f"{exp}. Either {exp} was a market holiday or Breeze has not updated yet.")
    print(f"{'symbol':10s} {'expiry':11s} {'status':10s} {'strikes':>7s} {'range':>17s} {'spot':>9s}")
    for r in cres["results"][:40]:
        s = r["stats"]
        rng = f"{s['min']:g}-{s['max']:g}" if s and s["min"] is not None else "-"
        spot_txt = format(s["spot"], "g") if s and s["spot"] else "-"
        n_strikes = s["strikes"] if s else 0
        print(f"{r['symbol']:10s} {str(r['expiry']):11s} {r['status']:10s} "
              f"{n_strikes:>7d} {rng:>17s} {spot_txt:>9s}")
        for nt in r["notes"]:
            print(f"      {nt}")
        if r["status"] != "ok":
            problems.append((r["symbol"], str(r["expiry"]), "chain", r["status"], "; ".join(r["notes"])))
    if cres["stopped"]:
        print("\nSTOPPED:", stop_text[cres["stopped"]], "Chains already fetched were saved.")
    try:
        db.log_run(con, "collect_chains", started, cres["stopped"] or ("failed" if stored["error"] else "ok"),
                   rows_written=stored["rows"], calls_used=client.calls_this_run - calls0,
                   message=f"{stored['chains']} chains, label {label}")
    except Exception as e:
        print("(Could not write the run log:", type(e).__name__ + ")")
    if cres["stopped"] in ("session", "daily_cap", "errors"):
        do_futures = False

# ================================================================ futures
if do_futures and fut_jobs:
    started = datetime.now()
    calls0 = client.calls_this_run
    fres = fno.run_futures(client, con, fut_jobs, exp, args.lookback_days, args.max_calls,
                           progress=lambda i, n, r: print(f"  {i}/{n} done | calls this run {client.calls_this_run}")
                           if i % 20 == 0 or i == n else None)
    res = fres["results"]
    by = {k: sum(1 for r in res if r["status"] == k) for k in ("ok", "failed", "mismatch", "error")}
    print("\n=== Futures ===")
    print(f"Fetched: {by['ok']} | already up to date: {fres['skipped']} | no data: {by['failed']} | "
          f"wrong contract returned: {by['mismatch']} | errors: {by['error']}")
    print(f"Candles written: {sum(r['rows'] for r in res):,} | bad candles dropped: {sum(r['bad'] for r in res)}")
    for r in res:
        if r["status"] != "ok" or r["notes"]:
            problems.append((r["symbol"], str(r["expiry"]), "futures", r["status"], "; ".join(r["notes"])))
    shown = [p for p in problems if p[2] == "futures"][:25]
    if shown:
        print("\nNeeds a look:")
        for p in shown:
            print(f"  {p[0]:12s} {p[1]:11s} {p[3]:9s} {p[4]}")
    if fres["stopped"]:
        print("\nSTOPPED:", stop_text[fres["stopped"]], "Progress is saved.")
    try:
        db.log_run(con, "collect_futures", started, fres["stopped"] or "ok",
                   rows_written=sum(r["rows"] for r in res), calls_used=client.calls_this_run - calls0,
                   message=f"{len(res)} contracts")
    except Exception as e:
        print("(Could not write the run log:", type(e).__name__ + ")")

if problems:
    export = settings.DATA_DIR / "exports"
    export.mkdir(exist_ok=True)
    pd.DataFrame(problems, columns=["symbol", "expiry", "job", "status", "note"]).to_csv(
        export / "fno_problems.csv", index=False)
    print("\nFull problem list: data/exports/fno_problems.csv")
print("\n" + client.summary())
con.close()
print("Done. Next: python scripts/check_fno.py")
