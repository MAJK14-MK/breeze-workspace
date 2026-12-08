"""Offline test of core/hf_sync.py. No network, no token. Everything happens in memory or in a
temporary folder, so your real database and your real dataset are never touched.

The central check is a round trip: back up a database, restore the backup into a fresh database,
back THAT up again, and require every file to be byte-identical. That proves nothing was lost or
changed in between (types, missing values, dates, times, True/False, accents)."""
import json
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from core import adjust, db, fno, hf_sync as H, history

passed = 0
def check(name, cond):
    global passed
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name
    passed += 1

# ================================================================ a small but realistic database
def new_db():
    con = duckdb.connect(":memory:")
    db.init_schema(con); history.ensure_tables(con); fno.ensure_tables(con); adjust.ensure_table(con)
    return con

def ins(con, table, **row):
    cols = ", ".join(f'"{c}"' for c in row)
    marks = ", ".join("?" for _ in row)
    con.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))

def weekdays(start: date, n: int):
    d, out = start, []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out

def populate(con):
    ins(con, "instruments", nse_symbol="RELIANCE", breeze_code="RELIND", company_name="Reliance Industries Ltd",
        is_index=False, has_fno=True, lot_size=500, mapping_status="verified", updated_at=datetime(2026, 12, 8, 12, 53, 20, 179500))
    ins(con, "instruments", nse_symbol="NIFTY", breeze_code="NIFTY", company_name="Nifty 50 \u20b9 & Co \u00e9",
        is_index=True, has_fno=True, lot_size=None, mapping_status="verified", updated_at=None)
    ins(con, "instruments", nse_symbol="TCS", breeze_code="TCS", company_name=None, is_index=False, has_fno=False,
        lot_size=175, mapping_status="unverified", updated_at=datetime(2026, 12, 1, 9, 0, 0))
    for code in ("RELIND", "NIFTY", "TCS"):
        for i, d in enumerate(weekdays(date(2025, 6, 2), 30) + weekdays(date(2026, 1, 5), 30)):
            ins(con, "candles_cash", stock_code=code, interval="1day", ts=datetime(d.year, d.month, d.day),
                open=100.5 + i, high=101.25 + i, low=99.75 + i, close=100.0 + i * 0.5,
                volume=None if code == "NIFTY" else 1000 + i)
    for i in range(4):
        ins(con, "candles_cash", stock_code="NIFTY", interval="5minute", ts=datetime(2026, 12, 7, 9, 15 + 5 * i, 0, 250000),
            open=25726.9, high=25779.55, low=25689.2, close=25772.1, volume=0)
    for exp in (date(2026, 12, 29), date(2027, 1, 25)):
        for i, d in enumerate(weekdays(date(2026, 11, 2), 20)):
            ins(con, "futures_daily", stock_code="NIFTY", expiry_date=exp, trade_date=d, open=26000.0 + i, high=26100.0 + i,
                low=25900.0 + i, close=26050.0 + i, volume=None if i == 3 else 3_000_000 + i, open_interest=12_000_000 + i * 1000)
    for k in (25900.0, 26000.0):
        ins(con, "options_daily", stock_code="NIFTY", expiry_date=date(2026, 12, 8), opt_type="CE", strike_price=k,
            trade_date=date(2026, 12, 7), open=33.4, high=50.85, low=15.9, close=43.35, volume=453_633_830, open_interest=13_889_785)
    for snap in (date(2026, 12, 8), date(2026, 12, 9)):
        for i, k in enumerate((25900.0, 26000.0, 26100.0)):
            for opt in ("CE", "PE"):
                ins(con, "option_chain_snapshots", snapshot_date=snap, snapshot_label="eod", captured_at=datetime(snap.year, snap.month, snap.day, 17, 22, 6, 626864),
                    stock_code="NIFTY", expiry_date=date(2026, 12, 29), opt_type=opt, strike_price=k, ltp=None if i == 2 else 10.5 + i,
                    ltt=None if i == 2 else datetime(snap.year, snap.month, snap.day, 15, 29, 58), best_bid_price=10.0, best_bid_qty=65,
                    best_offer_price=11.0, best_offer_qty=130, open=9.0, high=12.0, low=8.0, previous_close=10.0, ltp_pct_change=5.0,
                    upper_circuit=99.0, lower_circuit=0.05, total_qty_traded=1000, spot_price=25935.35, ltq=65,
                    open_interest=0 if i == 2 else 1000 + i, oi_change=50 - i, total_buy_qty=5000, total_sell_qty=4000, is_stale=(i == 2))
    for j, st in enumerate(("ok", "ok", "STOPPED")):
        ins(con, "collection_log", job="collect_futures", started_at=datetime(2026, 12, 8, 14, 46 + j, 10), finished_at=datetime(2026, 12, 8, 14, 47 + j, 0),
            status=st, rows_written=158 * (j + 1), calls_used=6, message=None if j == 0 else "6 contracts")
    ins(con, "api_calls_daily", day=date(2026, 12, 7), calls=907)
    ins(con, "api_calls_daily", day=date(2026, 12, 8), calls=1490)
    for c in ("RELIND", "NIFTY"):
        ins(con, "history_status", stock_code=c, bar_interval="1day", backfill_done=True, checked_through=date(2026, 12, 7), updated_at=datetime(2026, 12, 8, 12, 0, 0))
    ins(con, "history_status", stock_code="TCS", bar_interval="1day", backfill_done=False, checked_through=None, updated_at=None)
    ins(con, "futures_status", stock_code="NIFTY", expiry_date=date(2026, 12, 29), checked_through=date(2026, 12, 7), updated_at=datetime(2026, 12, 8, 17, 22, 6))
    ins(con, "corporate_actions", nse_symbol="NESTLEIND", ex_date=date(2024, 1, 5), kind="factor", breeze_code="NESIND", factor=10.0,
        purpose="Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", status="unadjusted", observed=10.32, t_ratio=1.01, override=None,
        updated_at=datetime(2026, 12, 8, 18, 0, 0))
    ins(con, "corporate_actions", nse_symbol="VEDL", ex_date=date(2026, 4, 30), kind="demerger", breeze_code="VEDLIM", factor=None,
        purpose="Demerger", status="info", observed=None, t_ratio=None, override="skip", updated_at=datetime(2026, 12, 8, 18, 0, 0))

def counts(con): return H.table_counts(con)
def shas(exp): return {p: m["sha256"] for p, m in exp["files"].items()}

con = new_db(); populate(con)
total_rows = sum(counts(con).values())
tmp = Path(tempfile.mkdtemp())

# ================================================================ export
exp = H.export_tables(con, tmp / "e1")
paths = set(exp["files"])
expected = {
    "tables/instruments.parquet", "tables/collection_log.parquet", "tables/api_calls_daily.parquet", "tables/history_status.parquet",
    "tables/futures_status.parquet", "tables/corporate_actions.parquet",
    "candles_cash/interval=1day/year=2025.parquet", "candles_cash/interval=1day/year=2026.parquet", "candles_cash/interval=5minute/year=2026.parquet",
    "futures_daily/expiry_date=2026-12-29.parquet", "futures_daily/expiry_date=2027-01-25.parquet",
    "options_daily/expiry_date=2026-12-08.parquet",
    "option_chain_snapshots/snapshot_date=2026-12-08.parquet", "option_chain_snapshots/snapshot_date=2026-12-09.parquet",
}
check("files are split the way the layout says (candles by interval and year, futures by expiry, chains by day)", paths == expected)
check("every table is counted and nothing is skipped", set(exp["tables"]) == set(H.SPEC_BY_NAME) and exp["skipped"] == [])
check("the rows in the files add up to the rows in each table",
      all(sum(m["rows"] for m in exp["files"].values() if m["table"] == t) == n for t, n in exp["tables"].items()))
check("table counts equal the database", exp["tables"] == counts(con))
t = pq.read_table(tmp / "e1/candles_cash/interval=5minute/year=2026.parquet")
check("parquet columns have exactly the declared types",
      [(f.name, str(f.type)) for f in t.schema] == [(c, str(H.ARROW[k])) for c, k in H.SPEC_BY_NAME["candles_cash"].columns])
check("microseconds in a timestamp survive", t.column("ts")[0].as_py() == datetime(2026, 12, 7, 9, 15, 0, 250000))
t = pq.read_table(tmp / "e1/tables/instruments.parquet").to_pylist()
by = {r["nse_symbol"]: r for r in t}
check("missing values stay missing (not 0, not empty text)", by["NIFTY"]["lot_size"] is None and by["NIFTY"]["updated_at"] is None and by["TCS"]["company_name"] is None)
check("accents, the rupee sign and & survive", by["NIFTY"]["company_name"] == "Nifty 50 \u20b9 & Co \u00e9")
check("True and False stay True and False", by["RELIANCE"]["has_fno"] is True and by["TCS"]["has_fno"] is False)
cl = pq.read_table(tmp / "e1/tables/collection_log.parquet")
check("collection_log is written without its id, in id order", "id" not in cl.column_names and cl.column("status").to_pylist() == ["ok", "ok", "STOPPED"])
exp_b = H.export_tables(con, tmp / "e1b")
check("exporting twice gives identical checksums (the file is deterministic)", shas(exp) == shas(exp_b))

# ================================================================ planning and syncing to a folder
remote = H.DirRemote(tmp / "remote")
now = datetime(2026, 12, 8, 19, 0)
r1 = H.sync(con, remote, tmp / "w1", now)
check("first sync uploads every file and writes the manifest", r1["committed"] and len(r1["changed"]) == len(expected) and (tmp / "remote/manifest.json").exists())
man = json.loads((tmp / "remote/manifest.json").read_text())
check("manifest lists every file with rows, bytes and a checksum", set(man["files"]) == expected and all({"table", "rows", "bytes", "sha256"} <= set(m) for m in man["files"].values()))
check("manifest records the row count of every table", man["tables"] == counts(con) and man["format"] == 1)
check("all files really are in the remote folder", all((tmp / "remote" / p).exists() for p in expected))
r2 = H.sync(con, remote, tmp / "w2", now + timedelta(hours=1))
check("syncing again with no change uploads nothing and makes no commit", not r2["changed"] and not r2["committed"] and r2["unchanged"] == len(expected))
check("commit log holds one entry only", (tmp / "remote/_commits.log").read_text().count("\n") == 1)

# one new day of data
d = date(2026, 12, 9)
ins(con, "candles_cash", stock_code="RELIND", interval="1day", ts=datetime(2026, 12, 9), open=1, high=2, low=1, close=1.5, volume=10)
ins(con, "option_chain_snapshots", snapshot_date=date(2026, 12, 10), snapshot_label="eod", captured_at=datetime(2026, 12, 10, 17, 0), stock_code="NIFTY",
    expiry_date=date(2026, 12, 29), opt_type="CE", strike_price=26000.0, ltp=1.0, ltt=datetime(2026, 12, 10, 15, 29), best_bid_price=1.0, best_bid_qty=1,
    best_offer_price=1.0, best_offer_qty=1, open=1.0, high=1.0, low=1.0, previous_close=1.0, ltp_pct_change=0.0, upper_circuit=1.0, lower_circuit=1.0,
    total_qty_traded=1, spot_price=1.0, ltq=1, open_interest=1, oi_change=1, total_buy_qty=1, total_sell_qty=1, is_stale=False)
ins(con, "collection_log", job="collect_chains", started_at=datetime(2026, 12, 10, 17, 0), finished_at=datetime(2026, 12, 10, 17, 1), status="ok", rows_written=1, calls_used=2, message="x")
r3 = H.sync(con, remote, tmp / "w3", now + timedelta(days=1))
check("a new day uploads only the files that changed",
      set(r3["changed"]) == {"candles_cash/interval=1day/year=2026.parquet", "option_chain_snapshots/snapshot_date=2026-12-10.parquet", "tables/collection_log.parquet"})
check("old years, old expiries and old chain days are not uploaded again", r3["unchanged"] == len(expected) - 2 and r3["committed"])
check("the manifest follows the new rows", json.loads((tmp / "remote/manifest.json").read_text())["tables"] == counts(con))

# ================================================================ dry run, privacy, shrink guard
before = (tmp / "remote/_commits.log").read_text()
ins(con, "api_calls_daily", day=date(2026, 12, 10), calls=44)
r4 = H.sync(con, remote, tmp / "w4", now + timedelta(days=1, hours=1), dry_run=True)
check("dry run reports the change but uploads nothing", r4["changed"] == ["tables/api_calls_daily.parquet"] and not r4["committed"] and (tmp / "remote/_commits.log").read_text() == before)
pub = H.DirRemote(tmp / "pub", private=False)
try:
    H.sync(con, pub, tmp / "w5", now); check("a public dataset is refused", False)
except H.SyncError as e:
    check("a public dataset is refused before anything is exported", "PUBLIC" in str(e) and not (tmp / "w5").exists() and not (tmp / "pub").exists())
empty = new_db()
try:
    H.sync(empty, remote, tmp / "w6", now); check("an empty database does not overwrite the backup", False)
except H.SyncError as e:
    check("an empty database is refused and the message names the tables", "STOP" in str(e) and "candles_cash" in str(e) and "--allow-shrink" in str(e))
check("and nothing in the backup changed", (tmp / "remote/_commits.log").read_text() == before)
for t_ in ("candles_cash",):
    con.execute(f"DELETE FROM {t_} WHERE stock_code IN ('NIFTY', 'TCS')")
try:
    H.sync(con, remote, tmp / "w7", now); check("losing more than half of a table is refused", False)
except H.SyncError as e:
    check("losing more than half of a table is refused", "candles_cash" in str(e))
r8 = H.sync(con, remote, tmp / "w8", now + timedelta(days=2), allow_shrink=True)
check("--allow-shrink lets an intended shrink through", r8["committed"])
con.close()

# ================================================================ restore and the round trip
con = new_db(); populate(con)
remote = H.DirRemote(tmp / "remote2")
H.sync(con, remote, tmp / "wa", now)
fresh = new_db()
res = H.restore(remote, fresh, tmp / "rw")
check("restore rebuilds every table with the same number of rows", counts(fresh) == counts(con) and res["files"] == len(expected))
rt = H.export_tables(fresh, tmp / "rt")
check("ROUND TRIP: back up the restored database and every file is byte-identical to the original backup", shas(rt) == shas(H.export_tables(con, tmp / "orig")))
rows = fresh.execute("SELECT nse_symbol, lot_size, company_name, has_fno FROM instruments ORDER BY nse_symbol").fetchall()
check("spot check after restore: missing values, accents, True/False", rows[0][1] is None and "\u20b9" in rows[0][2] and rows[2][3] in (False, 0) and rows[1][3] in (True, 1))
ins(fresh, "collection_log", job="after_restore", started_at=datetime(2026, 12, 9, 17, 0), status="ok")
ids = [r[0] for r in fresh.execute("SELECT id FROM collection_log ORDER BY id").fetchall()]
check("collection_log takes a new row after a restore and ids do not collide", len(ids) == 4 and len(set(ids)) == 4 and ids == sorted(ids))
ins(fresh, "candles_cash", stock_code="RELIND", interval="1day", ts=datetime(2026, 12, 9), open=1, high=2, low=1, close=1.5, volume=10)
check("the restored database accepts the next day's data (primary keys work)", counts(fresh)["candles_cash"] == counts(con)["candles_cash"] + 1)
dup_rejected = False
try:
    ins(fresh, "candles_cash", stock_code="RELIND", interval="1day", ts=datetime(2026, 12, 9), open=1, high=2, low=1, close=1.5, volume=10)
except Exception:
    dup_rejected = True
check("the primary key still rejects a duplicate", dup_rejected)

# ================================================================ damaged or missing backups
bad = tmp / "remote_bad"
import shutil
shutil.copytree(tmp / "remote2", bad)
victim = bad / "candles_cash/interval=1day/year=2026.parquet"
data = bytearray(victim.read_bytes()); data[len(data) // 2] ^= 0xFF; victim.write_bytes(bytes(data))
try:
    H.restore(H.DirRemote(bad), new_db(), tmp / "rw2"); check("a damaged file is detected", False)
except H.SyncError as e:
    check("a damaged file is detected by its checksum and named", "checksum" in str(e) and "year=2026" in str(e))
gone = tmp / "remote_gone"; shutil.copytree(tmp / "remote2", gone); (gone / "tables/instruments.parquet").unlink()
try:
    H.restore(H.DirRemote(gone), new_db(), tmp / "rw3"); check("a missing file is detected", False)
except H.SyncError as e:
    check("a missing file is detected and named", "instruments" in str(e) and "missing" in str(e))
try:
    H.restore(H.DirRemote(tmp / "nothing"), new_db(), tmp / "rw4"); check("restoring from an empty dataset says so", False)
except H.SyncError as e:
    check("restoring from an empty dataset says so", "no backup" in str(e))
wrong = tmp / "remote_fmt"; shutil.copytree(tmp / "remote2", wrong)
m = json.loads((wrong / "manifest.json").read_text()); m["format"] = 99; (wrong / "manifest.json").write_text(json.dumps(m))
try:
    H.restore(H.DirRemote(wrong), new_db(), tmp / "rw5"); check("an unknown backup format is refused", False)
except H.SyncError as e:
    check("an unknown backup format is refused", "format" in str(e))
nt = tmp / "remote_notable"; shutil.copytree(tmp / "remote2", nt)
bare = duckdb.connect(":memory:"); db.init_schema(bare)       # a database that lacks the status tables
stopped = False
try:
    H.restore(H.DirRemote(nt), bare, tmp / "rw6")
except Exception:
    stopped = True
check("a database missing a table stops the restore with an error (the script then deletes the file)", stopped)

# ================================================================ row order and the final row-count check
order = new_db()
for sym in ("ZZZ", "AAA", "MMM"):                      # inserted out of order on purpose
    ins(order, "instruments", nse_symbol=sym, breeze_code=sym, company_name=sym, is_index=False, has_fno=False, lot_size=1,
        mapping_status="verified", updated_at=None)
for d_ in (date(2026, 12, 9), date(2026, 12, 7), date(2026, 12, 8)):
    ins(order, "api_calls_daily", day=d_, calls=1)
eo = H.export_tables(order, tmp / "ord")
check("rows are written in key order whatever order they were inserted in",
      pq.read_table(tmp / "ord/tables/instruments.parquet").column("nse_symbol").to_pylist() == ["AAA", "MMM", "ZZZ"]
      and pq.read_table(tmp / "ord/tables/api_calls_daily.parquet").column("day").to_pylist() == [date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)])
liar = tmp / "remote_liar"; shutil.copytree(tmp / "remote2", liar)
m = json.loads((liar / "manifest.json").read_text()); m["tables"]["instruments"] += 1; (liar / "manifest.json").write_text(json.dumps(m))
try:
    H.restore(H.DirRemote(liar), new_db(), tmp / "rw7"); check("a manifest that promises more rows than were restored is caught", False)
except H.SyncError as e:
    check("a manifest that promises more rows than were restored is caught", "instruments" in str(e) and "restored 3" in str(e))

# ================================================================ tables that are missing or empty
part = new_db(); populate(part)
part.execute("DROP TABLE options_daily"); part.execute("DELETE FROM api_calls_daily")
ex2 = H.export_tables(part, tmp / "p1")
check("a table that does not exist is skipped and listed", ex2["skipped"] == ["options_daily"] and "options_daily" not in ex2["tables"])
check("an empty table gets no file but is counted as 0", ex2["tables"]["api_calls_daily"] == 0 and not any(p.startswith("tables/api_calls_daily") for p in ex2["files"]))
rp = H.DirRemote(tmp / "remote3"); H.sync(part, rp, tmp / "p2", now)
tgt = new_db(); H.restore(rp, tgt, tmp / "p3")
check("restore of that backup leaves the empty table empty", counts(tgt)["api_calls_daily"] == 0 and counts(tgt)["options_daily"] == 0)

# ================================================================ a bigger table, and value coercion
big = new_db()
n = 20_000
cols = {"stock_code": pa.array([f"S{i % 200}" for i in range(n)]), "interval": pa.array(["1day"] * n),
        "ts": pa.array([datetime(2026, 1, 1) + timedelta(minutes=i) for i in range(n)], type=pa.timestamp("us")),
        "open": pa.array([float(i) for i in range(n)]), "high": pa.array([float(i) + 1 for i in range(n)]),
        "low": pa.array([float(i) - 1 for i in range(n)]), "close": pa.array([float(i) + 0.5 for i in range(n)]),
        "volume": pa.array([None if i % 17 == 0 else i for i in range(n)], type=pa.int64())}
big.register("_big", pa.table(cols)); big.execute("INSERT INTO candles_cash SELECT * FROM _big"); big.unregister("_big")
rb = H.DirRemote(tmp / "remote4"); H.sync(big, rb, tmp / "b1", now)
back = new_db(); H.restore(rb, back, tmp / "b2")
check(f"{n:,} candle rows survive a backup and a restore", counts(back)["candles_cash"] == n)
check("and the restored data is identical (round trip checksums)", shas(H.export_tables(back, tmp / "b3")) == shas(H.export_tables(big, tmp / "b4")))
check("coerce: dates, times, flags and numbers from any source",
      H._coerce("2026-12-29", "DATE") == date(2026, 12, 29) and H._coerce(datetime(2026, 12, 29, 5), "DATE") == date(2026, 12, 29)
      and H._coerce("2026-12-08 17:22:06.626864", "TIMESTAMP") == datetime(2026, 12, 8, 17, 22, 6, 626864)
      and H._coerce(date(2026, 1, 2), "TIMESTAMP") == datetime(2026, 1, 2) and H._coerce(1, "BOOLEAN") is True
      and H._coerce(0, "BOOLEAN") is False and H._coerce(5.0, "BIGINT") == 5 and H._coerce(3, "DOUBLE") == 3.0
      and H._coerce(None, "DATE") is None and H._coerce(7, "VARCHAR") == "7")
check("partition paths are safe file names", H._rel_path(H.SPEC_BY_NAME["candles_cash"], ("5 min/ute", "2026")) == "candles_cash/interval=5_min_ute/year=2026.parquet"
      and H._rel_path(H.SPEC_BY_NAME["futures_daily"], (None,)) == "futures_daily/expiry_date=none.parquet")

# ================================================================ the Hugging Face wrapper, with the network mocked
class Info: private = True
def fake_hf(repo, private=True, store=None, existing_manifest=None):
    store = {} if store is None else store
    api = mock.MagicMock()
    api.dataset_info.return_value = type("I", (), {"private": private})()
    def create_commit(repo_id, repo_type, operations, commit_message):
        store["call"] = dict(repo_id=repo_id, repo_type=repo_type, message=commit_message, paths=[o.path_in_repo for o in operations])
        for o in operations:
            store[o.path_in_repo] = Path(o.path_or_fileobj).read_bytes()
    api.create_commit.side_effect = create_commit
    return api, store

con = new_db(); populate(con)
store = {}
api, store = fake_hf("me/breeze-market-data", store=store)
def hf_download(repo_id, filename, repo_type, token, force_download):
    if filename not in store:
        raise type("EntryNotFoundError", (Exception,), {})("404")
    p = tmp / "hfcache" / filename; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(store[filename]); return str(p)
with mock.patch("huggingface_hub.HfApi", return_value=api), mock.patch("huggingface_hub.hf_hub_download", side_effect=hf_download):
    hf = H.HfRemote("me/breeze-market-data", "hf_not_a_real_token")
    check("a new dataset with no manifest reads as 'no backup yet'", hf.read_manifest() is None)
    r = H.sync(con, hf, tmp / "h1", now)
    c = store["call"]
    check("one commit, to the right dataset repo, with the right type", api.create_commit.call_count == 1 and c["repo_id"] == "me/breeze-market-data" and c["repo_type"] == "dataset")
    check("the commit holds every data file plus the manifest", set(c["paths"]) == expected | {"manifest.json"} and "sync 2026-12-08" in c["message"])
    r = H.sync(con, hf, tmp / "h2", now)
    check("a second sync through the wrapper uploads nothing", not r["committed"] and api.create_commit.call_count == 1)
    ins(con, "api_calls_daily", day=date(2026, 12, 11), calls=1)
    r = H.sync(con, hf, tmp / "h3", now)
    check("a small change uploads one file and the manifest", store["call"]["paths"] == ["tables/api_calls_daily.parquet", "manifest.json"])
    rest = new_db(); H.restore(hf, rest, tmp / "h4")
    check("restore through the wrapper gives the same data", counts(rest) == counts(con))
    api.dataset_info.return_value = type("I", (), {"private": False})()
    try:
        H.sync(con, hf, tmp / "h5", now); check("a public Hugging Face dataset is refused", False)
    except H.SyncError as e:
        check("a public Hugging Face dataset is refused and the repo is named", "PUBLIC" in str(e) and "me/breeze-market-data" in str(e) and api.create_commit.call_count == 2)
    def repo_missing(**kw): raise type("RepositoryNotFoundError", (Exception,), {})("no such repo")
    got = "returned"
    with mock.patch("huggingface_hub.hf_hub_download", side_effect=repo_missing):
        try:
            hf.read_manifest()
        except Exception as e:
            got = type(e).__name__
    check("a wrong repo or token is an error, not 'no backup yet'", got == "RepositoryNotFoundError")

print(f"\nAll {passed} checks passed.")
