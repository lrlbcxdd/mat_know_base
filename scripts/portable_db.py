"""Import file-backed state into a separate, restored PostgreSQL database."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import sqlite3

from dotenv import load_dotenv
import psycopg
from psycopg import sql


def connect(name, *, readonly=False):
    from mkb.config import settings as s
    return psycopg.connect(dbname=name, host=s.pg_host, port=s.pg_port, user=s.pg_user,
                            password=s.pg_password, autocommit=True,
                            options="-c default_transaction_read_only=on" if readonly else "")


def files(root):
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Missing source directory")
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Unexpected symbolic link inside file inventory")
        if path.is_file() and path.name != ".DS_Store":
            yield path.relative_to(root).as_posix(), path


def import_objects(db, root):
    """Resumable copy. Never replace an existing key, even in the staging DB."""
    from mkb.adapters.object_store import _safe_key
    existing = {(b, k): (size, digest) for b, k, size, digest in db.execute(
        "SELECT bucket,key,size,etag FROM object_blobs")}
    count = total = 0
    seen = set()
    batch = []

    def flush():
        if not batch:
            return
        with db.cursor() as cur, cur.copy(
            "COPY object_blobs(bucket,key,data,size,etag,last_modified) FROM STDIN (FORMAT BINARY)"
        ) as stream:
            stream.set_types(["varchar", "text", "bytea", "int8", "varchar", "timestamptz"])
            for row in batch:
                stream.write_row(row)
        batch.clear()
        print("Objects copied", count, total, flush=True)

    pending = 0
    for rel, path in files(root):
        bucket, key = rel.split("/", 1)
        _safe_key(bucket)
        _safe_key(key)
        if bucket not in ("archive", "benchmarks", "processed", "raw", "temp"):
            raise ValueError("Unexpected bucket " + bucket)
        buf = path.read_bytes()
        digest = sha256(buf).hexdigest()
        if bucket == "benchmarks" and key.startswith("sha256/") and key.split("/")[-1] != digest:
            raise ValueError("Content address mismatch")
        seen.add((bucket, key))
        count += 1
        total += len(buf)
        if (bucket, key) in existing:
            if existing[bucket, key] != (len(buf), digest):
                raise ValueError("Existing object differs, stopped without replacing it")
            continue
        batch.append((bucket, key, buf, len(buf), digest, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)))
        pending += len(buf)
        if pending >= 64 * 1024**2 or len(batch) >= 1500:
            flush()
            pending = 0
    flush()
    if set(existing) - seen or not count:
        raise ValueError("Unexpected objects or empty source")
    print("Object inventory", count, total, flush=True)


def load_rows(db, table, cols, rows):
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, cols)))
    count = 0
    with db.cursor() as cur, cur.copy(statement) as copy:
        for row in rows:
            copy.write_row(row)
            count += 1
    return count


def linked_traces(db, folder):
    """Additional local roots are opt-in. Require a recorded run identifier."""
    if folder is None:
        return 0
    from mkb.runtime_sql import summary
    ids = {r[0] for r in db.execute("SELECT id FROM bench_eval_runs UNION SELECT id FROM bench_infer_runs")}
    count = 0
    for path in sorted(folder.glob("*/metadata.json")):
        body = path.read_bytes()
        meta = json.loads(body)
        if not ids.intersection([meta.get("eval_run_id"),meta.get("bench_run_id")]):
            continue
        tid = meta["trace_id"]
        if tid != path.parent.name:
            raise ValueError("Trace id mismatch")
        event_file = path.with_name("events.jsonl")
        events = event_file.read_bytes() if event_file.exists() else b""
        old = db.execute("SELECT body FROM mkb_trace_metadata WHERE trace_id=%s",(tid,)).fetchone()
        if old:
            prior = b"".join(x[0] for x in db.execute(
                "SELECT body FROM mkb_trace_chunks WHERE owner=%s ORDER BY seq",(tid,)))
            if old[0] != body or prior != events:
                raise ValueError("Conflicting trace from another root")
            continue
        db.execute("INSERT INTO mkb_trace_metadata VALUES (%s,%s,%s)", (tid,body,summary(meta, events)))
        if events:
            db.execute("INSERT INTO mkb_trace_chunks(owner,body) VALUES (%s,%s)", (tid,events))
        count += 1
    return count


def import_runtime(db, legacy=None, additional=None):
    """One transaction. A failure leaves the object import available to resume."""
    from mkb.config import settings as s
    from mkb import runtime_sql
    from mkb.agent_traces import trace_root
    from mkb.costs import ledger_path

    trace = trace_root().resolve(strict=True)
    ledger = ledger_path().resolve(strict=True)
    inventory = {}
    with db.transaction():
        if db.execute("SELECT count(*) FROM custom_skills").fetchone()[0]:
            raise ValueError("This release has custom skills. Migrate their resources first.")
        if db.execute("SELECT count(*) FROM background_jobs WHERE status IN ('RUNNING','QUEUED','CANCELLING')").fetchone()[0]:
            raise ValueError("Not a quiescent snapshot")
        db.execute(runtime_sql.DDL)
        hashes = {d for d, in db.execute("SELECT DISTINCT etag FROM object_blobs")}
        if not hashes:
            raise ValueError("Import the object store first")
        for sid, path in db.execute("SELECT script_id,storage_path FROM post_processor_scripts").fetchall():
            data = Path(path).read_bytes()
            db.execute("INSERT INTO mkb_script_sources VALUES (%s,%s)", (sid, data))
            db.execute("UPDATE post_processor_scripts SET storage_path=%s WHERE script_id=%s",
                       (runtime_sql.binding(data),sid))
        inventory["scripts"] = db.execute("SELECT count(*) FROM mkb_script_sources").fetchone()[0]
        import contextlib
        with contextlib.closing(sqlite3.connect(ledger.as_uri()+"?mode=ro", uri=True)) as source:
            source.execute("BEGIN")
            rows = source.execute("SELECT * FROM requests ORDER BY id")
            inventory["usage"] = load_rows(db, "mkb_usage_requests", [d[0] for d in rows.description], rows)
        print("Ledger and script rows", inventory, flush=True)
        def metadata():
            for file in sorted(trace.glob("*/metadata.json")):
                content = file.read_bytes()
                data = json.loads(content)
                if data["trace_id"] != file.parent.name:
                    raise ValueError("Trace id mismatch")
                events = file.with_name("events.jsonl")
                yield (data["trace_id"], content, runtime_sql.summary(
                    data, events.read_bytes() if events.exists() and "has_agent_events" not in data else b""))

        def chunks():
            for path in sorted(trace.glob("*/events.jsonl")):
                if not path.with_name("metadata.json").is_file():
                    raise ValueError("Orphan event stream")
                yield path.parent.name, path.read_bytes()
            for path in sorted(trace.glob("*.jsonl")):
                yield path.name, path.read_bytes()

        inventory["traces"] = load_rows(db, "mkb_trace_metadata", ["trace_id","body","summary"],metadata())
        inventory["streams"] = load_rows(db,"mkb_trace_chunks",["owner","body"],chunks())
        inventory["additional"] = linked_traces(db,additional)
        inventory["traces"] = db.execute("SELECT count(*) FROM mkb_trace_metadata").fetchone()[0]
        inventory["streams"] = db.execute("SELECT count(*) FROM mkb_trace_chunks").fetchone()[0]
        print("Trace rows",inventory,flush=True)

        # Preserve extra local-only inputs. Identical content already present in
        # canonical objects is indexed by digest instead of copied twice.
        roots = {"uploads":Path("data/uploads"), "processed":Path(s.processed_local_root)}
        if Path("data/papers").exists():
            roots["papers"] = Path("data/papers")
        if Path("data/inbox").exists():
            roots["inbox"] = Path("data/inbox")
        if legacy is not None:
            roots["legacy"] = legacy
        index = []
        for kind, folder in roots.items():
            for rel, path in files(folder):
                if rel == ".gitkeep" or (kind=="uploads" and rel.startswith("_temp/")):
                    continue
                data = path.read_bytes()
                h = sha256(data).hexdigest()
                index.append((kind, rel, h, len(data)))
                if h not in hashes:
                    db.execute("INSERT INTO mkb_file_extras VALUES (%s,%s)", (h,data))
                    hashes.add(h)
        inventory["local_index"] = load_rows(db,"mkb_file_index",["kind","path","digest","size"],index)
        inventory["extras"] = db.execute("SELECT count(*) FROM mkb_file_extras").fetchone()[0]
        db.execute("INSERT INTO mkb_portable_release VALUES (1,%s)", (json.dumps(inventory),))
        print("Portable runtime",inventory,flush=True)


def verify(db):
    """Read-only validation of bytes, references and runtime prerequisites."""
    from mkb.benchmarks.repository import KINDS

    def require(ok, reason):
        if not ok:
            raise ValueError(reason)

    def refs(value):
        if isinstance(value, dict):
            if value.get("bucket") == "benchmarks" and "key" in value:
                yield value
            for child in value.values():
                yield from refs(child)
        elif isinstance(value, list):
            for child in value:
                yield from refs(child)

    require(db.execute("SELECT revision FROM mkb_portable_release").fetchall() == [(1,)],
            "Unknown portable schema")
    require(not db.execute("SELECT 1 FROM custom_skills LIMIT 1").fetchone(),
            "Custom skills require external resources")
    counts = Counter()
    blobs = {}
    for bucket, key, size, digest, actual, checksum in db.execute(
            "SELECT bucket,key,size,etag,octet_length(data),encode(sha256(data),'hex') FROM object_blobs"):
        require((size, digest) == (actual, checksum), "Object checksum mismatch")
        if bucket == "benchmarks" and key.startswith("sha256/"):
            require(key == f"sha256/{digest[:2]}/{digest}", "Invalid content address")
        blobs[bucket, key] = (digest, size)
        counts["objects"] += 1
        counts["bytes"] += size
    for bucket, key, digest in db.execute("SELECT s3_bucket,s3_key,sha256 FROM assets"):
        require(blobs.get((bucket, key), (None,))[0] == digest and digest, "Missing or mismatched source")
        counts["assets"] += 1
    for bucket, key, meta in db.execute("SELECT s3_bucket,s3_key,conversion_metadata FROM processed_assets"):
        require((bucket, key) in blobs, "Missing processed asset")
        counts["processed"] += 1
        for rel in (meta or {}).get("artifact_files") or []:
            require((bucket, key.rsplit("/", 1)[0] + "/" + rel) in blobs, "Missing processed artifact")
            counts["artifacts"] += 1
    for table in KINDS:
        for payload, in db.execute(sql.SQL("SELECT payload FROM {}").format(sql.Identifier(table))):
            counts[table] += 1
            for ref in refs(payload):
                require(blobs.get(("benchmarks", ref["key"])) == (ref["sha256"], ref["size"]),
                        "Missing or corrupt frozen Bench input or output")
                counts["bench_refs"] += 1
    for path, digest in db.execute("""
        SELECT storage_path,encode(sha256(body),'hex') FROM post_processor_scripts
        LEFT JOIN mkb_script_sources USING(script_id)"""):
        require(digest and path == "sql:sha256:" + digest, "Invalid registered script")
        counts["scripts"] += 1
    known = set(blobs.values())
    for digest, actual, size in db.execute(
            "SELECT digest,encode(sha256(body),'hex'),octet_length(body) FROM mkb_file_extras"):
        require(digest == actual, "File checksum mismatch")
        known.add((digest, size))
    for entry in db.execute("SELECT digest,size FROM mkb_file_index"):
        require(entry in known, "Unresolved preserved file")
        counts["indexed_files"] += 1
    for tid, body, summary in db.execute("SELECT trace_id,body,summary FROM mkb_trace_metadata"):
        require(json.loads(body)["trace_id"] == tid == json.loads(summary)["trace_id"], "Trace mismatch")
        counts["traces"] += 1
    counts["streams"] = db.execute("SELECT count(*) FROM mkb_trace_chunks").fetchone()[0]
    counts["usage"] = db.execute("SELECT count(*) FROM mkb_usage_requests").fetchone()[0]
    print(json.dumps(counts, sort_keys=True))
    return dict(counts)


def export_files(db, destination, kind):
    """Optional recovery of the imported historical file mirror to a new directory."""
    rows = db.execute("SELECT path,digest,size FROM mkb_file_index WHERE kind=%s ORDER BY path",
                      (kind,)).fetchall()
    if not rows:
        raise ValueError("No preserved files in this category")
    destination.mkdir(mode=0o700, exist_ok=False)
    keys = {digest: (bucket, key) for digest, bucket, key in db.execute(
        "SELECT etag,bucket,key FROM object_blobs")}
    for name, digest, size in rows:
        rel = PurePosixPath(name)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts or "\\" in name:
            raise ValueError("Unsafe archive name")
        target = destination.joinpath(*rel.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        if digest in keys:
            row = db.execute("SELECT data FROM object_blobs WHERE bucket=%s AND key=%s",
                             keys[digest]).fetchone()
        else:
            row = db.execute("SELECT body FROM mkb_file_extras WHERE digest=%s", (digest,)).fetchone()
        if not row or len(row[0]) != size or sha256(row[0]).hexdigest() != digest:
            raise ValueError("Missing or corrupt preserved file")
        with target.open("xb") as stream:
            stream.write(row[0])
    print("Files recovered", len(rows))


def main():
    load_dotenv(".env", override=False)
    from mkb.config import settings as s
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["objects", "runtime", "verify", "export-files"])
    parser.add_argument("--target", required=True)
    parser.add_argument("--legacy-trace-dir",type=Path)
    parser.add_argument("--additional-trace-dir",type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--kind", choices=["uploads", "processed", "legacy", "papers", "inbox"])
    args = parser.parse_args()
    if args.action == "export-files" and not (args.kind and args.output):
        parser.error("export-files requires --kind and --output")
    writing = args.action in ("objects", "runtime")
    if writing and (s.object_store_backend != "file" or args.target in (s.pg_database, "postgres", "template0", "template1")):
        parser.error("Import requires file configuration and a separate target database")
    with connect(args.target, readonly=not writing) as db:
        if db.execute("SELECT current_database()").fetchone()[0] != args.target:
            raise ValueError("Wrong target")
        if writing and db.execute("SELECT to_regclass('mkb_portable_release')").fetchone()[0]:
            raise ValueError("Target is already a portable database")
        if args.action == "export-files":
            export_files(db, args.output, args.kind)
        elif args.action == "objects":
            import_objects(db, Path(s.object_store_root))
        elif args.action == "runtime":
            import_runtime(db,args.legacy_trace_dir,args.additional_trace_dir)
        else:
            verify(db)


if __name__ == "__main__":
    main()
