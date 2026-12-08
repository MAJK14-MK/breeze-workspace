"""Back up the local database to a private Hugging Face dataset as Parquet files, and restore it.

Why Parquet files and not the .duckdb file: a database file changes in every byte range each day,
so every upload would be a new full copy. Parquet files split by partition only change where data
was added, so a daily sync uploads a few small files.

Layout in the dataset (one commit per sync, all-or-nothing):
  manifest.json                                         what is in the backup, with a checksum per file
  tables/<table>.parquet                                small tables, whole
  candles_cash/interval=1day/year=2026.parquet          one file per candle interval and year
  futures_daily/expiry_date=2026-12-29.parquet          one file per contract expiry
  options_daily/expiry_date=...parquet                  one file per contract expiry
  option_chain_snapshots/snapshot_date=2026-12-08.parquet   one file per snapshot day

Only files whose content changed are uploaded. Files are written the same way every time (fixed
column order, fixed row order, fixed types), so unchanged data gives an identical file and an
identical checksum.

Safety rules:
  * The dataset must be PRIVATE. A public dataset is refused before anything is exported.
  * If a table in the local database holds less than half the rows the backup already holds, the sync
    stops (a freshly rebuilt or damaged database must not overwrite a good backup). --allow-shrink
    overrides it.
  * A restore checks every downloaded file against its checksum and row count, and checks the row
    count of every restored table, and it never writes into an existing database file.

No secrets are stored: only the tables below.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

MANIFEST = "manifest.json"
FORMAT_VERSION = 1
SHRINK_RATIO = 0.5
SHRINK_MIN_ROWS = 100

ARROW = {"VARCHAR": pa.string(), "DOUBLE": pa.float64(), "BIGINT": pa.int64(), "INTEGER": pa.int32(),
         "BOOLEAN": pa.bool_(), "DATE": pa.date32(), "TIMESTAMP": pa.timestamp("us")}


class SyncError(Exception):
    """A problem the user must see. The message says what happened and what to do."""


@dataclass(frozen=True)
class Spec:
    name: str
    columns: tuple            # ((column, type), ...) in the order they are written
    order_by: tuple           # columns that give every row a fixed position
    keys: tuple = ()          # ((label, sql expression), ...) that split the table into files; () = one file
    replace: bool = True      # restore with INSERT OR REPLACE; False = plain INSERT (collection_log)


def _cols(text: str) -> tuple:
    return tuple(tuple(x.split(":")) for x in text.split())


SPECS = (
    Spec("instruments", _cols("nse_symbol:VARCHAR breeze_code:VARCHAR company_name:VARCHAR is_index:BOOLEAN "
                              "has_fno:BOOLEAN lot_size:INTEGER mapping_status:VARCHAR updated_at:TIMESTAMP"),
         ("nse_symbol",)),
    Spec("candles_cash", _cols("stock_code:VARCHAR interval:VARCHAR ts:TIMESTAMP open:DOUBLE high:DOUBLE "
                               "low:DOUBLE close:DOUBLE volume:BIGINT"),
         ("stock_code", "interval", "ts"),
         (("interval", '"interval"'), ("year", "substr(CAST(ts AS VARCHAR), 1, 4)"))),
    Spec("futures_daily", _cols("stock_code:VARCHAR expiry_date:DATE trade_date:DATE open:DOUBLE high:DOUBLE "
                                "low:DOUBLE close:DOUBLE volume:BIGINT open_interest:BIGINT"),
         ("stock_code", "expiry_date", "trade_date"),
         (("expiry_date", "CAST(expiry_date AS VARCHAR)"),)),
    Spec("options_daily", _cols("stock_code:VARCHAR expiry_date:DATE opt_type:VARCHAR strike_price:DOUBLE "
                                "trade_date:DATE open:DOUBLE high:DOUBLE low:DOUBLE close:DOUBLE "
                                "volume:BIGINT open_interest:BIGINT"),
         ("stock_code", "expiry_date", "opt_type", "strike_price", "trade_date"),
         (("expiry_date", "CAST(expiry_date AS VARCHAR)"),)),
    Spec("option_chain_snapshots",
         _cols("snapshot_date:DATE snapshot_label:VARCHAR captured_at:TIMESTAMP stock_code:VARCHAR "
               "expiry_date:DATE opt_type:VARCHAR strike_price:DOUBLE ltp:DOUBLE ltt:TIMESTAMP "
               "best_bid_price:DOUBLE best_bid_qty:BIGINT best_offer_price:DOUBLE best_offer_qty:BIGINT "
               "open:DOUBLE high:DOUBLE low:DOUBLE previous_close:DOUBLE ltp_pct_change:DOUBLE "
               "upper_circuit:DOUBLE lower_circuit:DOUBLE total_qty_traded:BIGINT spot_price:DOUBLE "
               "ltq:BIGINT open_interest:BIGINT oi_change:BIGINT total_buy_qty:BIGINT "
               "total_sell_qty:BIGINT is_stale:BOOLEAN"),
         ("snapshot_label", "stock_code", "expiry_date", "opt_type", "strike_price"),
         (("snapshot_date", "CAST(snapshot_date AS VARCHAR)"),)),
    # id is left out: it comes from a sequence. Rows are written in id order and get new ids on restore,
    # so the sequence of the restored database carries on from the right place.
    Spec("collection_log", _cols("job:VARCHAR started_at:TIMESTAMP finished_at:TIMESTAMP status:VARCHAR "
                                 "rows_written:BIGINT calls_used:INTEGER message:VARCHAR"),
         ("id",), replace=False),
    Spec("api_calls_daily", _cols("day:DATE calls:INTEGER"), ("day",)),
    Spec("history_status", _cols("stock_code:VARCHAR bar_interval:VARCHAR backfill_done:BOOLEAN "
                                 "checked_through:DATE updated_at:TIMESTAMP"),
         ("stock_code", "bar_interval")),
    Spec("futures_status", _cols("stock_code:VARCHAR expiry_date:DATE checked_through:DATE updated_at:TIMESTAMP"),
         ("stock_code", "expiry_date")),
    Spec("corporate_actions", _cols("nse_symbol:VARCHAR ex_date:DATE kind:VARCHAR breeze_code:VARCHAR "
                                    "factor:DOUBLE purpose:VARCHAR status:VARCHAR observed:DOUBLE "
                                    "t_ratio:DOUBLE override:VARCHAR updated_at:TIMESTAMP"),
         ("nse_symbol", "ex_date", "kind")),
)
SPEC_BY_NAME = {s.name: s for s in SPECS}


# ================================================================ values and files
def _coerce(v, kind: str):
    """Make a value from the database fit its column type exactly. Missing stays missing."""
    if v is None:
        return None
    if kind == "DATE":
        if isinstance(v, datetime):
            return v.date()
        return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])
    if kind == "TIMESTAMP":
        if isinstance(v, datetime):
            return v
        if isinstance(v, date):
            return datetime(v.year, v.month, v.day)
        return datetime.fromisoformat(str(v))
    if kind == "BOOLEAN":
        return bool(v)
    if kind in ("BIGINT", "INTEGER"):
        return int(v)
    if kind == "DOUBLE":
        return float(v)
    return str(v)


def to_arrow(spec: Spec, rows) -> pa.Table:
    by_col = list(zip(*rows)) if rows else [()] * len(spec.columns)
    arrays = [pa.array([_coerce(v, kind) for v in values], type=ARROW[kind])
              for (_, kind), values in zip(spec.columns, by_col)]
    return pa.Table.from_arrays(arrays, names=[c for c, _ in spec.columns])


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _safe(v) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", "none" if v is None else str(v))


def _select(spec: Spec, where: str = "") -> str:
    cols = ", ".join(f'"{c}"' for c, _ in spec.columns)
    order = ", ".join(f'"{c}"' for c in spec.order_by)
    return f"SELECT {cols} FROM {spec.name}{where} ORDER BY {order}"


def _partitions(con, spec: Spec) -> list:
    if not spec.keys:
        return [()]
    exprs = ", ".join(e for _, e in spec.keys)
    order = ", ".join(str(i + 1) for i in range(len(spec.keys)))
    rows = con.execute(f"SELECT DISTINCT {exprs} FROM {spec.name} ORDER BY {order}").fetchall()
    return [tuple(None if v is None else str(v) for v in r) for r in rows]


def _fetch(con, spec: Spec, values: tuple) -> list:
    where, params = "", []
    if spec.keys:
        parts = []
        for (_, expr), v in zip(spec.keys, values):
            if v is None:
                parts.append(f"{expr} IS NULL")
            else:
                parts.append(f"{expr} = ?")
                params.append(v)
        where = " WHERE " + " AND ".join(parts)
    return con.execute(_select(spec, where), params).fetchall()


def _rel_path(spec: Spec, values: tuple) -> str:
    if not spec.keys:
        return f"tables/{spec.name}.parquet"
    parts = [f"{label}={_safe(v)}" for (label, _), v in zip(spec.keys, values)]
    return "/".join([spec.name] + parts[:-1] + [parts[-1] + ".parquet"])


# ================================================================ export
def export_tables(con, workdir: Path) -> dict:
    """Write every table to Parquet files in workdir. Returns {'files', 'tables', 'skipped'}."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    files, tables, skipped = {}, {}, []
    for spec in SPECS:
        try:
            total = int(con.execute(f"SELECT count(*) FROM {spec.name}").fetchall()[0][0])
        except Exception:
            skipped.append(spec.name)          # the table does not exist in this database
            continue
        tables[spec.name] = total
        if total == 0:
            continue                           # an empty table needs no file; a restore creates it empty
        written = 0
        for values in _partitions(con, spec):
            rows = _fetch(con, spec, values)
            rel = _rel_path(spec, values)
            local = workdir / rel
            local.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(to_arrow(spec, rows), local, compression="zstd")
            files[rel] = {"table": spec.name, "rows": len(rows), "bytes": local.stat().st_size,
                          "sha256": _sha256(local)}
            written += len(rows)
        if written != total:
            raise SyncError(f"{spec.name}: the files hold {written:,} rows but the table has {total:,}. "
                            "The database changed while it was being read. Run the sync again.")
    return {"files": files, "tables": tables, "skipped": skipped}


def make_manifest(exp: dict, now: datetime) -> dict:
    return {"format": FORMAT_VERSION, "written_at": f"{now:%Y-%m-%d %H:%M:%S}",
            "tables": exp["tables"], "skipped": exp["skipped"], "files": exp["files"]}


# ================================================================ planning
def plan_upload(exp: dict, remote_manifest: dict | None, allow_shrink: bool = False) -> dict:
    remote = remote_manifest or {}
    rfiles, rtables = remote.get("files", {}), remote.get("tables", {})
    shrunk = []
    for t in sorted(set(rtables) | set(exp["tables"])):
        before, now = rtables.get(t, 0), exp["tables"].get(t, 0)
        if before >= SHRINK_MIN_ROWS and now < SHRINK_RATIO * before:
            shrunk.append((t, before, now))
    if shrunk and not allow_shrink:
        lines = "\n".join(f"   {t}: the backup holds {b:,} rows, this database holds {n:,}" for t, b, n in shrunk)
        raise SyncError("STOP: this database holds far fewer rows than the backup:\n" + lines +
                        "\nA damaged or freshly rebuilt database must not overwrite a good backup. "
                        "Nothing was uploaded. If the shrink is intended, run again with --allow-shrink.")
    changed = sorted(p for p, m in exp["files"].items() if rfiles.get(p, {}).get("sha256") != m["sha256"])
    manifest_changed = (remote_manifest is None or remote.get("tables") != exp["tables"]
                        or set(rfiles) != set(exp["files"]) or remote.get("skipped") != exp["skipped"])
    return {"changed": changed, "unchanged": len(exp["files"]) - len(changed),
            "manifest_changed": manifest_changed, "shrunk": shrunk}


# ================================================================ remotes
class DirRemote:
    """A folder that behaves like the dataset. Used for rehearsals and tests, and works offline."""

    def __init__(self, root, private: bool = True):
        self.root, self.private, self.name = Path(root), private, str(root)

    def check_private(self):
        if not self.private:
            raise SyncError("The dataset is PUBLIC. Make it private first. Nothing was exported.")

    def read_manifest(self):
        p = self.root / MANIFEST
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def commit(self, files: dict, manifest_path: Path, message: str):
        self.root.mkdir(parents=True, exist_ok=True)
        for rel, local in files.items():
            dest = self.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local, dest)
        shutil.copy2(manifest_path, self.root / MANIFEST)     # the manifest goes last
        with open(self.root / "_commits.log", "a", encoding="utf-8") as f:
            f.write(message + "\n")

    def download(self, rel: str, dest_dir: Path) -> Path:
        p = self.root / rel
        if not p.exists():
            raise SyncError(f"{rel} is listed in the manifest but is missing from the backup.")
        return p


def _is_not_found(e: Exception) -> bool:
    name = type(e).__name__
    return "EntryNotFound" in name and "Repository" not in name


class HfRemote:
    """The private Hugging Face dataset."""

    def __init__(self, repo: str, token: str):
        from huggingface_hub import HfApi

        self.repo, self.token, self.name = repo, token, repo
        self.api = HfApi(token=token)

    def check_private(self):
        info = self.api.dataset_info(self.repo)
        if not getattr(info, "private", False):
            raise SyncError(f"The dataset {self.repo} is PUBLIC. Make it private on huggingface.co "
                            "(Settings of the dataset) before syncing. Nothing was exported.")

    def read_manifest(self):
        from huggingface_hub import hf_hub_download

        try:
            p = hf_hub_download(repo_id=self.repo, filename=MANIFEST, repo_type="dataset",
                                token=self.token, force_download=True)
        except Exception as e:
            if _is_not_found(e):
                return None                    # a new dataset with no backup yet
            raise
        return json.loads(Path(p).read_text(encoding="utf-8"))

    def commit(self, files: dict, manifest_path: Path, message: str):
        from huggingface_hub import CommitOperationAdd

        ops = [CommitOperationAdd(path_in_repo=rel, path_or_fileobj=str(local)) for rel, local in files.items()]
        ops.append(CommitOperationAdd(path_in_repo=MANIFEST, path_or_fileobj=str(manifest_path)))
        self.api.create_commit(repo_id=self.repo, repo_type="dataset", operations=ops, commit_message=message)

    def download(self, rel: str, dest_dir: Path) -> Path:
        from huggingface_hub import hf_hub_download

        return Path(hf_hub_download(repo_id=self.repo, filename=rel, repo_type="dataset",
                                    token=self.token, force_download=True))


# ================================================================ sync and restore
def sync(con, remote, workdir: Path, now: datetime, dry_run: bool = False, allow_shrink: bool = False) -> dict:
    """Export, compare with the backup, upload what changed. Returns a result dictionary."""
    remote.check_private()
    exp = export_tables(con, workdir)
    plan = plan_upload(exp, remote.read_manifest(), allow_shrink)
    res = {"tables": exp["tables"], "skipped": exp["skipped"], "files": len(exp["files"]),
           "changed": plan["changed"], "unchanged": plan["unchanged"], "uploaded_bytes":
           sum(exp["files"][p]["bytes"] for p in plan["changed"]), "committed": False,
           "manifest_changed": plan["manifest_changed"], "shrunk": plan["shrunk"],
           "meta": {p: exp["files"][p] for p in plan["changed"]}}
    if dry_run or (not plan["changed"] and not plan["manifest_changed"]):
        return res
    manifest_path = Path(workdir) / MANIFEST
    manifest_path.write_text(json.dumps(make_manifest(exp, now), indent=1, sort_keys=True), encoding="utf-8")
    total = sum(exp["tables"].values())
    remote.commit({p: Path(workdir) / p for p in plan["changed"]}, manifest_path,
                  f"sync {now:%Y-%m-%d %H:%M}: {len(plan['changed'])} files, {total:,} rows in {len(exp['tables'])} tables")
    res["committed"] = True
    return res


def _insert(con, spec: Spec, table: pa.Table):
    cols = [c for c, _ in spec.columns if c in table.column_names]
    table = table.select(cols)
    col_sql = ", ".join(f'"{c}"' for c in cols)
    verb = "INSERT OR REPLACE" if spec.replace else "INSERT"
    con.register("_bzw_incoming", table)
    try:
        con.execute(f"{verb} INTO {spec.name} ({col_sql}) SELECT {col_sql} FROM _bzw_incoming")
    finally:
        con.unregister("_bzw_incoming")


def restore(remote, con, workdir: Path, log=print) -> dict:
    """Rebuild the tables in `con` (an empty database with the tables already created) from the backup."""
    manifest = remote.read_manifest()
    if not manifest:
        raise SyncError("There is no backup in the dataset yet (no manifest.json). Run scripts/sync_to_hf.py first.")
    if manifest.get("format") != FORMAT_VERSION:
        raise SyncError(f"The backup uses format {manifest.get('format')}, this code reads format {FORMAT_VERSION}.")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    files = manifest["files"]
    for i, (rel, meta) in enumerate(sorted(files.items()), 1):
        spec = SPEC_BY_NAME.get(meta["table"])
        if spec is None:
            raise SyncError(f"{rel}: the backup holds a table this code does not know ({meta['table']}).")
        local = Path(remote.download(rel, workdir))
        if _sha256(local) != meta["sha256"]:
            raise SyncError(f"{rel}: the downloaded file does not match its checksum. The download is damaged or the "
                            "backup was changed by hand. Nothing more was restored; try again.")
        table = pq.read_table(local)
        if table.num_rows != meta["rows"]:
            raise SyncError(f"{rel}: holds {table.num_rows:,} rows but the manifest says {meta['rows']:,}.")
        unknown = set(table.column_names) - {c for c, _ in spec.columns}
        if unknown:
            raise SyncError(f"{rel}: has columns this code does not know: {sorted(unknown)}.")
        _insert(con, spec, table)
        if i % 10 == 0 or i == len(files):
            log(f"  restored {i}/{len(files)} files")
    for t, want in manifest["tables"].items():
        try:
            got = int(con.execute(f"SELECT count(*) FROM {t}").fetchall()[0][0])
        except Exception as e:
            raise SyncError(f"The table {t} does not exist in the new database ({type(e).__name__}).") from None
        if got != want:
            raise SyncError(f"{t}: restored {got:,} rows but the backup holds {want:,}.")
    return {"tables": manifest["tables"], "files": len(files), "written_at": manifest.get("written_at"),
            "skipped": manifest.get("skipped", [])}


def table_counts(con) -> dict:
    out = {}
    for spec in SPECS:
        try:
            out[spec.name] = int(con.execute(f"SELECT count(*) FROM {spec.name}").fetchall()[0][0])
        except Exception:
            pass
    return out
