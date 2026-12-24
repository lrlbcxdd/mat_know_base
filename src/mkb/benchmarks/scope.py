"""Case-scoped agent persistence. No GT or other run's answers are exposed."""
from contextlib import contextmanager

from sqlalchemy import event, false
from sqlalchemy.orm import with_loader_criteria

from mkb.db.models import (Base, ResearchProject, Space, KnowledgeFrame, Projection,
                           Asset, ProcessedAsset, ProjectAsset, Feedback)


class ScopedDatabase:
    def __init__(self, database, *, project_id, frame_id, space_id, asset_ids, processed_ids, active, fence=None):
        self.database = database
        self.project_id, self.frame_id, self.space_id = project_id, frame_id, space_id
        self.assets, self.processed = set(asset_ids), set(processed_ids)
        self.active = active
        self.fence = fence
        self.capabilities = database.capabilities

    def session(self):
        session = self.database.session()
        criteria = {
            ResearchProject: ResearchProject.project_id == self.project_id,
            KnowledgeFrame: KnowledgeFrame.frame_id == self.frame_id,
            Projection: (Projection.frame_id == self.frame_id) & (Projection.space_id == self.space_id),
            Space: Space.space_id == self.space_id,
            Asset: Asset.asset_id.in_(self.assets),
            ProcessedAsset: ProcessedAsset.processed_asset_id.in_(self.processed),
            ProjectAsset: (ProjectAsset.project_id == self.project_id) & ProjectAsset.asset_id.in_(self.assets),
            Feedback: Feedback.target_project_id == self.project_id,
        }

        def execute(state):
            self.active()
            if not state.is_select or not state.is_orm_statement:
                raise PermissionError("Bench tools only allow scoped ORM reads and checked object writes")
            statement = state.statement
            for mapper in Base.registry.mappers:
                cls = mapper.class_
                statement = statement.options(with_loader_criteria(cls, criteria.get(cls, false()), include_aliases=True))
            state.statement = statement

        def flush(session, *_):
            (self.fence(session) if self.fence else self.active())
            if session.deleted:
                raise PermissionError("Bench tools cannot delete records")
            for obj in set(session.new) | set(session.dirty):
                allowed = (
                    isinstance(obj, Projection) and obj.frame_id == self.frame_id and obj.space_id == self.space_id
                    or isinstance(obj, KnowledgeFrame) and obj.frame_id == self.frame_id and obj.project_id == self.project_id
                    or isinstance(obj, Feedback) and obj.target_frame_id == self.frame_id and obj.target_project_id == self.project_id
                )
                if not allowed:
                    raise PermissionError("Bench write is outside this case's validation workspace")

        event.listen(session, "do_orm_execute", execute)
        event.listen(session, "before_flush", flush)
        event.listen(session, "before_commit", lambda session: self.fence(session) if self.fence else self.active())
        return session

    @contextmanager
    def transaction(self):
        with self.session() as session, session.begin():
            yield session

    def check(self):
        self.active()

    def close(self):
        pass


class ScopedObjects:
    def __init__(self, objects, allowed, active):
        self.objects, self.allowed, self.active = objects, set(allowed), active
        self.capabilities = objects.capabilities
        self.authoritative = getattr(objects, "authoritative", False) is True

    def _check(self, bucket, key):
        self.active()
        if (bucket, key) not in self.allowed:
            raise PermissionError("Object is not part of this case's frozen inputs")

    def get_bytes(self, bucket, key):
        self._check(bucket, key)
        return self.objects.get_bytes(bucket, key)

    def exists(self, bucket, key):
        self._check(bucket, key)
        return self.objects.exists(bucket, key)

    def open(self, bucket, key):
        self._check(bucket, key)
        return self.objects.open(bucket, key)

    def list(self, bucket, prefix=""):
        raise PermissionError("Bench tools cannot enumerate the object store")

    def put_bytes(self, *args):
        raise PermissionError("Bench inputs are immutable")

    delete = put_bytes

    def check(self, buckets=()):
        self.active()

    def close(self):
        pass
