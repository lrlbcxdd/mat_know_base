"""Read-only article-to-run association, plus objective event inspection."""
import uuid

from fastapi import APIRouter, HTTPException, Query

from mkb.agent_traces import list_traces, read_trace, redact
from mkb.web.dependencies import get_knowledge_base
from mkb.web.job_backend import list_trace_job_rows, serialize_web_job

router = APIRouter()
STAGES = {
    "bench_judge": "Bench Judge 评测",
    "upload": "文件导入", "process": "正文／附件解析", "extract": "通用 Frame 提取",
    "project": "Space 初提", "space_extract": "Space 初提", "frame_extract": "通用 Frame 提取",
    "projection_review": "后处理", "post_process": "后处理", "frame_review": "Frame 复核",
    "feedback_review": "反馈复核", "projection_fix": "字段复核", "clarification": "信息澄清",
    "knowledge_graph": "知识图谱提取", "workflow_extract": "Workflow 提取",
    "workflow_canonicalization": "Workflow 规范化",
}


def project_references(row):
    """Use explicit IDs from persisted job ownership/results, never title guessing."""
    identifiers = set()

    def add(value):
        try: identifiers.add(str(uuid.UUID(str(value))))
        except (ValueError, TypeError, AttributeError): pass

    def visit(value):
        if isinstance(value, list):
            for item in value: visit(item)
        elif isinstance(value, dict):
            add(value.get("project_id"))
            for identifier in value.get("project_ids") or []: add(identifier)
            for key in ("created_projects", "reused_projects", "results", "ingested", "duplicates"):
                if isinstance(value.get(key), (dict, list)): visit(value[key])

    add(row.get("project_id"))
    visit(row.get("result"))
    for event in row.get("events") or []:
        payload = event.get("payload") if isinstance(event, dict) else None
        if isinstance(payload, dict):
            add(payload.get("project_id"))
            for identifier in payload.get("project_ids") or []: add(identifier)
    return sorted(identifiers)


def _log_kind(row):
    if row.get("source") == "judge":
        return "judge", "Judge 评测", "冻结的评测输入、原始响应及程序校验结果；缓存复用会单独标注。"
    if row.get("event_format") == "adk" or (row.get("source") == "agent" and not row.get("event_format")):
        return "agent", "Agent 运行", "ADK 返回的模型与工具事件；是否形成 ReAct 循环以实际事件为准。"
    if row.get("has_agent_events") or any(event.get("stage") in {"agent_text", "tool_call", "tool_result", "agent_fallback"}
                                          for event in row.get("events", []) if isinstance(event, dict)):
        return "agent_progress", "Agent 过程片段", "任务进度中保留了模型／工具事件，可能截短或不完整；不等同完整 Agent trace。"
    return "execution", "执行日志", "程序或流程的执行事件；这条记录未保存模型／工具决策过程。"


def _decorate(row):
    label = STAGES.get(row.get("stage"), row.get("agent_name") or row.get("app_name") or "运行")
    if row.get("processor_name"):
        label += " · " + row["processor_name"]
    identifiers = []
    for identifier in row.get("project_ids") or []:
        try: identifiers.append(str(uuid.UUID(str(identifier))))
        except (ValueError, TypeError, AttributeError): pass
    row["project_ids"] = list(dict.fromkeys(identifiers))
    row["stage_label"] = label
    row["record_kind"], row["record_kind_label"], row["record_kind_description"] = _log_kind(row)
    return row


def _job_metadata(row):
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    return _decorate({
        "trace_id": "job:" + str(row["job_id"]), "source": "job", "event_format": "progress",
        "stage": row.get("kind"), "processor_name": result.get("reviewer_name"),
        "agent_name": row.get("label") or row.get("kind"), "status": row.get("status"),
        "started_at": row.get("started_at") or row.get("created_at"), "finished_at": row.get("finished_at"),
        "event_count": len(row.get("events") or []), "project_ids": project_references(row),
        "has_agent_events": any(event.get("stage") in {"agent_text", "tool_call", "tool_result", "agent_fallback"} for event in row.get("events") or [] if isinstance(event, dict)),
    })


def _saved_jobs(kb, project_id, *, all_history=False):
    if (not project_id and not all_history) or getattr(kb, "database", None) is None:
        return [serialize_web_job(job) for job in kb.jobs.list(limit=1000)]
    # Drain pending worker progress before reading persistence. Include shared uploads
    # and session jobs, then match their explicit result IDs. No 1000-job cut-off for
    # an individual article, and no changes to the historical rows.
    kb.jobs.list(limit=1)
    rows = list_trace_job_rows(kb.database, project_id)
    return [row for row in rows if not project_id or project_id in project_references(row)]


def _trace_matches(row, query):
    return query in " ".join(str(row.get(key) or "") for key in (
        "trace_id", "session_id", "agent_name", "app_name", "project_ids", "stage_label", "processor_name", "record_kind_label",
    )).lower()


@router.get("/api/trace-projects")
def trace_projects(q: str = "", limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), include_removed: bool = False):
    kb = get_knowledge_base()
    rows = [_decorate(row) for row in list_traces()]
    rows.extend(_job_metadata(row) for row in _saved_jobs(kb, None, all_history=True))
    groups = {}
    removed = set()
    for row in rows:
        for project_id in row.get("project_ids") or ["__unassigned__"]:
            if project_id in removed:
                continue
            if project_id not in groups:
                collection = kb.collections.get(uuid.UUID(project_id)) if project_id != "__unassigned__" else None
                missing = project_id != "__unassigned__" and collection is None
                if missing and not include_removed:
                    removed.add(project_id)
                    continue
                name = ((collection.name or collection.source_path or project_id) if collection is not None else
                        ("未关联 Project 的运行" if project_id == "__unassigned__" else "已移除 Project · " + project_id))
                groups[project_id] = {"project_id": project_id, "project_name": name, "removed_project": missing, "items": []}
            groups[project_id]["items"].append(row)
    query = q.strip().lower()
    output, matched_ids = [], set()
    for group in groups.values():
        by_title = bool(query and (query in group["project_name"].lower() or query in group["project_id"].lower()))
        matches = group.pop("items")
        if query and not by_title: matches = [row for row in matches if _trace_matches(row, query)]
        if not matches: continue
        group.update(trace_count=len(matches), latest_at=max(str(row.get("started_at") or "") for row in matches),
                     project_match=by_title)
        matched_ids.update(row["trace_id"] for row in matches)
        output.append(group)
    output.sort(key=lambda group: group["latest_at"], reverse=True)
    output.sort(key=lambda group: group["project_id"] == "__unassigned__")
    return {"items": output[offset:offset + limit], "total": len(output), "trace_total": len(matched_ids)}


@router.get("/api/traces")
def traces(q: str = "", project_id: str | None = None, unassigned: bool = False, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), bench_run_id: str | None = None, case_id: str | None = None):
    if project_id:
        try: project_id = str(uuid.UUID(project_id))
        except ValueError: raise HTTPException(status_code=400, detail="Invalid project ID")
    rows = [_decorate(row) for row in list_traces()]
    for row in _saved_jobs(get_knowledge_base(), project_id, all_history=unassigned):
        if row.get("events") or project_id or unassigned: rows.append(_job_metadata(row))
    if project_id:
        rows = [row for row in rows if project_id in row.get("project_ids", [])]
    if unassigned:
        rows = [row for row in rows if not row.get("project_ids")]
    if bench_run_id:
        rows = [row for row in rows if row.get("bench_run_id") == bench_run_id]
    if case_id:
        rows = [row for row in rows if row.get("case_id") == case_id]
    if q.strip():
        query = q.strip().lower()
        rows = [row for row in rows if _trace_matches(row, query)]
    rows.sort(key=lambda row: str(row.get("started_at") or ""), reverse=True)
    return {"items": rows[offset:offset + limit], "total": len(rows),
            "job_history_limit": None if project_id else 1000}


@router.get("/api/projects/{project_id}/traces")
def project_traces(project_id: str, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
    return traces(project_id=project_id, q="", limit=limit, offset=offset)


@router.get("/api/traces/{trace_id}")
def trace(trace_id: str, project_id: str | None = None):
    if not trace_id.startswith("job:"):
        recorded = read_trace(trace_id)
        if recorded:
            if project_id and project_id not in recorded.get("project_ids", []):
                raise HTTPException(status_code=404, detail="Trace is not associated with this project")
            return _decorate(recorded)
    try: identifier = str(uuid.UUID(trace_id.removeprefix("job:")))
    except ValueError: raise HTTPException(status_code=404, detail="Trace not found")
    job = get_knowledge_base().jobs.get(identifier)
    if job is None: raise HTTPException(status_code=404, detail="Trace not found")
    row = serialize_web_job(job)
    metadata = _job_metadata(row)
    if project_id and project_id not in metadata["project_ids"]:
        raise HTTPException(status_code=404, detail="Trace is not associated with this project")
    return redact({**metadata, "error": row.get("error"), "events": row.get("events") or [],
                   "notice": "Existing job progress events only; missing or truncated payloads cannot be reconstructed."})
