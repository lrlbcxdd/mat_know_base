"""Additive SQLAlchemy persistence with optimistic writes and immutable blobs."""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Column, Integer, MetaData, String, Table, UniqueConstraint, insert, select, update
from sqlalchemy.exc import IntegrityError

from mkb.exceptions import ConflictError, NotFoundError

from .models import ObjectRef, canonical

metadata = MetaData()
KINDS = ("benchmarks", "bench_versions", "bench_infer_runs", "bench_infer_cases",
         "bench_prediction_bundles", "bench_eval_runs", "bench_eval_cases")
TABLES = {
    name: Table(
        name, metadata,
        Column("id", String(36), primary_key=True),
        Column("parent_id", String(36), index=True),
        Column("slot", String(255)),
        Column("state", String(32), nullable=False, index=True),
        Column("payload", JSON, nullable=False),
        Column("revision", Integer, nullable=False, default=1),
        Column("created_at", String(40), nullable=False),
        Column("updated_at", String(40), nullable=False),
        UniqueConstraint("parent_id", "slot", name=f"uq_{name}_parent_slot"),
    ) for name in KINDS
}


def now():
    return datetime.now(timezone.utc).isoformat()


class Repository:
    def __init__(self, database, object_store):
        self.database = database
        self.objects = object_store
        self._ready = False
        self._lock = threading.Lock()

    def initialize(self):
        if self.database is None:
            raise ConflictError("Benchmarks require a database")
        with self._lock:
            if not self._ready:
                with self.database.transaction() as session:
                    metadata.create_all(session.connection(), checkfirst=True)
                self._ready = True

    def get(self, kind, identifier):
        self.initialize()
        with self.database.session() as session:
            row = session.execute(select(TABLES[kind]).where(TABLES[kind].c.id == str(identifier))).mappings().first()
            if row is None:
                raise NotFoundError(f"{kind}: {identifier}")
            return dict(row)

    def list(self, kind, *, parent=None, limit=1000):
        self.initialize()
        table = TABLES[kind]
        query = select(table).order_by(table.c.created_at.desc(), table.c.id).limit(min(limit, 10000))
        if parent is not None:
            query = query.where(table.c.parent_id == str(parent))
        with self.database.session() as session:
            return [dict(r) for r in session.execute(query).mappings()]

    def create(self, kind, payload, *, parent=None, slot=None, state="DRAFT", identifier=None):
        self.initialize()
        row = dict(id=identifier or str(uuid.uuid4()), parent_id=parent, slot=slot, state=state,
                   payload=payload, revision=1, created_at=now(), updated_at=now())
        canonical(payload)
        try:
            with self.database.transaction() as session:
                session.execute(insert(TABLES[kind]).values(**row))
        except IntegrityError as exc:
            raise ConflictError("Duplicate benchmark operation/version/case") from exc
        return row

    def cached_judge(self, key):
        self.initialize()
        table = TABLES["bench_eval_cases"]
        with self.database.session() as session:
            row = session.execute(select(table).where(
                table.c.state.in_(("COMPLETED", "NEEDS_REVIEW")), table.c.payload["judge_key"].as_string() == key
            ).order_by(table.c.created_at.desc()).limit(1)).mappings().first()
            return dict(row) if row else None

    def change(self, kind, row, *, payload=None, state=None, guard=None):
        values = dict(payload=payload if payload is not None else row["payload"],
                      state=state or row["state"], updated_at=now(), revision=row["revision"] + 1)
        canonical(values["payload"])
        with self.database.transaction() as session:
            if guard is not None:
                parent_kind, parent_id, states = guard
                parent = session.execute(select(TABLES[parent_kind].c.state).where(
                    TABLES[parent_kind].c.id == parent_id).with_for_update()).scalar_one()
                if parent not in states:
                    raise InterruptedError("Parent run stopped before this checkpoint could commit")
            result = session.execute(update(TABLES[kind]).where(
                TABLES[kind].c.id == row["id"], TABLES[kind].c.revision == row["revision"]
            ).values(**values))
            if result.rowcount != 1:
                raise ConflictError("Benchmark changed concurrently; reload before retrying")
        return {**row, **values}

    def put(self, data: bytes) -> dict:
        if self.objects is None:
            raise ConflictError("Benchmarks require an object store")
        hash_ = hashlib.sha256(data).hexdigest()
        key = f"sha256/{hash_[:2]}/{hash_}"
        if not self.objects.exists("benchmarks", key):
            self.objects.put_bytes("benchmarks", key, data)
        return ObjectRef(bucket="benchmarks", key=key, sha256=hash_, size=len(data)).model_dump()

    def put_json(self, data):
        return self.put(canonical(data))

    def read(self, ref):
        ref = ObjectRef.model_validate(ref)
        data = self.objects.get_bytes(ref.bucket, ref.key)
        if len(data) != ref.size or hashlib.sha256(data).hexdigest() != ref.sha256:
            raise ConflictError("Benchmark object integrity check failed")
        return data

    def read_json(self, ref):
        return json.loads(self.read(ref))
