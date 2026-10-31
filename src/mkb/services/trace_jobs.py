"""Read persisted job history for trace inspection without Web-layer SQL imports."""

from __future__ import annotations

from sqlalchemy import or_

from mkb.db.models import BackgroundJob


def list_persisted_job_rows(database, project_id: str | None = None) -> list[dict]:
    rows = []
    with database.session() as session:
        query = session.query(BackgroundJob)
        if project_id:
            query = query.filter(or_(
                BackgroundJob.project_id == project_id,
                BackgroundJob.project_id.is_(None),
                BackgroundJob.project_id.in_(["__upload__", "__batch__"]),
            ))
        query = query.order_by(BackgroundJob.created_at.desc())
        for job in query.yield_per(100):
            row = {key: getattr(job, key) for key in (
                "job_id", "kind", "label", "status", "project_id", "events", "result", "error",
                "started_at", "finished_at", "created_at",
            )}
            for key in ("started_at", "finished_at", "created_at"):
                if row[key] is not None:
                    row[key] = row[key].isoformat()
            rows.append(row)
    return rows
