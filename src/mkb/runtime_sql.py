"""PostgreSQL storage for app traces, usage and portable script bindings.

The portable marker is written last by the offline importer. Legacy installations
keep their file recorder until they explicitly migrate. No private local paths,
credentials or executable files are materialized at startup.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import re

from sqlalchemy import text


DDL = """
CREATE TABLE mkb_trace_metadata (
    trace_id text PRIMARY KEY, body bytea NOT NULL, summary text NOT NULL
);
CREATE TABLE mkb_trace_chunks (
    owner text NOT NULL, seq bigint GENERATED ALWAYS AS IDENTITY,
    body bytea NOT NULL, PRIMARY KEY(owner,seq)
);
CREATE TABLE mkb_usage_requests (
    id text PRIMARY KEY, started_at text NOT NULL, updated_at text NOT NULL,
    model text NOT NULL, source text NOT NULL, context_json text NOT NULL,
    status text NOT NULL, usage_json text, usage_format text,
    provider_key text UNIQUE, duplicate_of text, basis text NOT NULL, pricing_json text NOT NULL
);
CREATE TABLE mkb_script_sources (
    script_id uuid PRIMARY KEY REFERENCES post_processor_scripts(script_id) ON DELETE CASCADE,
    body bytea NOT NULL
);
CREATE TABLE mkb_file_index (
    kind text NOT NULL, path text NOT NULL, digest text NOT NULL, size bigint NOT NULL,
    PRIMARY KEY(kind,path)
);
CREATE TABLE mkb_file_extras (digest text PRIMARY KEY, body bytea NOT NULL);
CREATE TABLE mkb_portable_release (revision int PRIMARY KEY, inventory jsonb NOT NULL)
"""

_detected = False


def activate(database):
    """Called only by the configured web application, never an arbitrary SDK."""
    from mkb.config import settings
    global _detected
    _detected = False
    engine = getattr(database, "engine", None)
    if engine is not None and engine.dialect.name == "postgresql":
        with engine.connect() as c:
            if c.scalar(text("SELECT to_regclass('mkb_portable_release')")):
                if c.scalar(text("SELECT revision FROM mkb_portable_release")) != 1:
                    raise RuntimeError("Incomplete or unknown portable database revision")
                if settings.object_store_backend != "sql":
                    raise RuntimeError("Portable database requires MKB_OBJECT_STORE_BACKEND=sql")
                _detected = True
    if settings.runtime_storage == "postgres" and not _detected:
        raise RuntimeError("Expected a completed portable PostgreSQL migration")


def enabled():
    from mkb.config import settings
    return _detected or settings.runtime_storage == "postgres"


@contextmanager
def transaction():
    from mkb.db.engine import sync_engine
    with sync_engine.begin() as db:
        yield db


def summary(metadata, events=b""):
    data = {k: v for k, v in metadata.items() if k not in ("input", "output")}
    if data.get("event_format") == "progress" and "has_agent_events" not in data:
        data["has_agent_events"] = False
        for line in events.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("stage") in ("agent_text", "tool_call", "tool_result", "agent_fallback"):
                data["has_agent_events"] = True
                break
    return json.dumps(data, ensure_ascii=False, default=str)


def save_metadata(metadata):
    with transaction() as db:
        db.execute(text("""INSERT INTO mkb_trace_metadata(trace_id,body,summary)
            VALUES (:id,:body,:summary) ON CONFLICT(trace_id) DO UPDATE
            SET body=excluded.body,summary=excluded.summary"""),
            dict(id=metadata["trace_id"], body=json.dumps(metadata, ensure_ascii=False, default=str).encode(),
                 summary=summary(metadata)))


def append_event(owner, line):
    with transaction() as db:
        db.execute(text("INSERT INTO mkb_trace_chunks(owner,body) VALUES (:owner,:body)"),
                   dict(owner=owner, body=line.encode()))


def list_traces():
    with transaction() as db:
        return [json.loads(s) for s in db.scalars(text("SELECT summary FROM mkb_trace_metadata"))]


def read_trace(identifier):
    with transaction() as db:
        body = db.scalar(text("SELECT body FROM mkb_trace_metadata WHERE trace_id=:id"), {"id": identifier})
        if body is None:
            return None
        result = json.loads(bytes(body))
        events = []
        for chunk in db.scalars(text("SELECT body FROM mkb_trace_chunks WHERE owner=:id ORDER BY seq"),
                                {"id": identifier}):
            for line in bytes(chunk).splitlines():
                try:
                    events.append(json.loads(line))
                except ValueError:
                    continue
        return dict(result, events=events, event_count=len(events))


class UsageConnection:
    """Adapter for the ledger's fixed SQLite queries. SQL values remain bound."""
    def __init__(self, db):
        self.db = db

    def execute(self, query, params=()):
        statement = re.sub(r"\brequests\b", "mkb_usage_requests", query).replace("?", "%s")
        if statement.startswith("INSERT OR IGNORE "):
            statement = statement.replace("INSERT OR IGNORE ", "INSERT ", 1) + " ON CONFLICT DO NOTHING"
        result = self.db.exec_driver_sql(statement, tuple(params))
        return result.mappings() if result.returns_rows else result


def portable(session):
    return (session.get_bind().dialect.name == "postgresql"
            and bool(session.scalar(text("SELECT to_regclass('mkb_portable_release')"))))


def binding(code):
    return "sql:sha256:" + sha256(code).hexdigest()


def script_bytes(session, script):
    from pathlib import Path
    if not script.storage_path.startswith("sql:sha256:"):
        return Path(script.storage_path).read_bytes()
    body = session.scalar(text("SELECT body FROM mkb_script_sources WHERE script_id=:id"),
                          {"id": script.script_id})
    if body is None or binding(bytes(body)) != script.storage_path:
        raise ValueError("Missing or corrupt registered Python source")
    return bytes(body)


def store_script(session, script, code):
    script.storage_path = binding(code)
    session.flush()
    session.execute(text("INSERT INTO mkb_script_sources(script_id,body) VALUES (:id,:body)"),
                    {"id": script.script_id, "body": code})
