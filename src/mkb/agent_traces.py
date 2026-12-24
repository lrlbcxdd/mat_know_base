"""Local, append-only ADK event recording. No scientific interpretation.

Enabled for every AgentRunner attempt. MKB_AGENT_TRACE_DIR overrides data/agent_traces.
Recording failures are reported but must never change agent execution.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from mkb import runtime_sql
from mkb.trace_context import current_trace_context

logger = logging.getLogger(__name__)
_SECRET_KEYS = {"api_key", "apikey", "authorization", "password", "access_token", "refresh_token", "client_secret", "cookie", "set_cookie"}


def _is_secret_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in _SECRET_KEYS or normalized.endswith(("_api_key", "_token", "_secret", "_password"))


def _redact_text(value: str) -> str:
    value = re.sub(r"(?i)\bBearer\s+[^\s\"']+", "Bearer [REDACTED]", value)
    return re.sub(r"(?i)([?&](?:api_key|access_token|token|key)=)[^&#\s]+", r"\1[REDACTED]", value)


def trace_root() -> Path:
    return Path(os.environ.get("MKB_AGENT_TRACE_DIR", "data/agent_traces")).resolve()


def redact(value):
    """Omit credential fields, while retaining evidence and sequence strings."""
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if _is_secret_key(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TraceRecorder:
    def __init__(self, *, app_name: str, agent_name: str, session_id: str, message: str, context: dict | None = None, source="agent", event_format="adk"):
        self.trace_id: str | None = None
        self._failed = False
        self._count = 0
        self.metadata = {
            "schema_version": 1, "trace_id": str(uuid.uuid4()),
            "source": source, "event_format": event_format, "app_name": app_name, "agent_name": agent_name,
            "session_id": session_id, "input": message, "status": "RUNNING",
            "started_at": _now(), "finished_at": None, "event_count": 0,
            "project_ids": [], "has_agent_events": False,
        }
        inherited = {**current_trace_context(), **(context or {})}
        for key in ("project_ids", "stage", "processor_id", "processor_name", "space_id", "job_id", "parent_trace_id", "bench_run_id", "case_id", "attempt_no", "eval_run_id"):
            if key in inherited:
                self.metadata[key] = inherited[key]
        self.metadata["project_ids"] = list(dict.fromkeys(str(p) for p in self.metadata["project_ids"] if p and str(p) != "__upload__"))
        self._explicit_projects = bool(self.metadata["project_ids"])
        try:
            self._postgres = runtime_sql.enabled()
            if not self._postgres:
                self.directory = trace_root() / self.metadata["trace_id"]
                self.directory.mkdir(parents=True, exist_ok=False)
            self._save_metadata()
            self.trace_id = self.metadata["trace_id"]
        except Exception:
            self._disable()

    def _disable(self):
        if not self._failed:
            logger.warning("Agent trace recording unavailable; agent execution continues", exc_info=True)
        self._failed = True

    def _save_metadata(self):
        if self._postgres:
            runtime_sql.save_metadata(redact(self.metadata))
            return
        temporary = self.directory / "metadata.tmp"
        temporary.write_text(json.dumps(redact(self.metadata), ensure_ascii=False, default=str), encoding="utf-8")
        temporary.replace(self.directory / "metadata.json")

    def _append(self, row):
        line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
        if self._postgres:
            runtime_sql.append_event(self.trace_id, line)
        else:
            with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(line)

    def record(self, event):
        if self._failed:
            return
        try:
            raw = redact(event.model_dump(mode="json", exclude_none=True))
            self._count += 1
            row = {"index": self._count, "recorded_at": _now(), "event": raw}
            self._append(row)
            # Use explicit tool arguments rather than guessing project IDs from UUIDs.
            for part in (raw.get("content") or {}).get("parts", []):
                args = (part.get("function_call") or {}).get("args") or {}
                project_id = args.get("project_id") if isinstance(args, dict) else None
                if not self._explicit_projects and project_id and str(project_id) not in self.metadata["project_ids"]:
                    self.metadata["project_ids"].append(str(project_id))
                    self._save_metadata()
        except Exception:
            self._disable()

    def annotate(self, **metadata):
        if self._failed:
            return
        try:
            self.metadata.update(metadata)
            self._save_metadata()
        except Exception:
            self._disable()

    def record_progress(self, event):
        if self._failed:
            return
        try:
            self._count += 1
            row = {"message": event} if isinstance(event, str) else dict(event)
            if row.get("stage") in {"agent_text", "tool_call", "tool_result", "agent_fallback"} and not self.metadata["has_agent_events"]:
                self.metadata["has_agent_events"] = True
                self._save_metadata()
            row = redact({**row, "index": self._count, "timestamp": _now()})
            self._append(row)
        except Exception:
            self._disable()

    def finish(self, status: str, *, error=None, output=None):
        if self._failed:
            return
        try:
            self.metadata.update(status=status, error=error, output=output,
                                 finished_at=_now(), event_count=self._count)
            self._save_metadata()
        except Exception:
            self._disable()


def list_traces():
    """Return metadata, inferring missing progress-log flags from old archives."""
    if runtime_sql.enabled():
        return runtime_sql.list_traces()
    root = trace_root()
    if not root.exists():
        return []
    traces = []
    for path in root.glob("*/metadata.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            # Older progress archives lack this flag. Inspect only until a model/tool
            # event is found; keep original metadata files unchanged.
            if row.get("event_format") == "progress" and "has_agent_events" not in row:
                row["has_agent_events"] = False
                events_path = path.parent / "events.jsonl"
                if events_path.exists():
                    with events_path.open(encoding="utf-8") as stream:
                        for line in stream:
                            try: event = json.loads(line)
                            except ValueError: continue
                            if event.get("stage") in {"agent_text", "tool_call", "tool_result", "agent_fallback"}:
                                row["has_agent_events"] = True
                                break
            row.pop("input", None)
            row.pop("output", None)
            traces.append(row)
        except (OSError, ValueError):
            logger.warning("Cannot read trace metadata: %s", path.name)
    return traces


def read_trace(trace_id: str):
    # UUID validation also prevents path traversal through the read-only API.
    try:
        identifier = str(uuid.UUID(trace_id))
    except ValueError:
        return None
    if runtime_sql.enabled():
        return runtime_sql.read_trace(identifier)
    directory = trace_root() / identifier
    try:
        metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    events = []
    try:
        with (directory / "events.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    # A concurrent writer may not have finished the final line.
                    continue
    except FileNotFoundError:
        pass
    metadata["events"] = events
    metadata["event_count"] = len(events)
    return metadata
