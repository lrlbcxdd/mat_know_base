"""Explicit article/run identity propagated through worker and async execution."""
from __future__ import annotations

import asyncio
import functools
import inspect
from contextlib import contextmanager
from contextvars import ContextVar

_context = ContextVar("mkb_trace_context", default=None)
_operation = ContextVar("mkb_trace_operation", default=None)


def current_trace_context():
    return dict(_context.get() or {})


@contextmanager
def trace_scope(**metadata):
    token = _context.set({**current_trace_context(), **metadata})
    try:
        yield
    finally:
        _context.reset(token)


def annotate_operation(**metadata):
    recorder = _operation.get()
    if recorder is not None:
        recorder.annotate(**metadata)
    context = current_trace_context()
    context.update(metadata)
    _context.set(context)


def record_post_processor(function):
    """Record script-only as well as agent-backed post-processing, preserving errors."""
    signature = inspect.signature(function)

    @functools.wraps(function)
    async def wrapped(*args, **kwargs):
        from mkb.agent_traces import TraceRecorder
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        projects = values.get("project_ids") or ([values["project_id"]] if values.get("project_id") else [])
        metadata = {"stage": "post_process", "project_ids": [str(p) for p in projects],
                    "space_id": str(values.get("space_id") or ""),
                    "processor_id": values.get("reviewer_id") or "default"}
        recorder = TraceRecorder(app_name="post_processor", agent_name="Post-processing",
                                 session_id="", message="", context=metadata,
                                 source="operation", event_format="progress")
        callback = values.get("progress_callback")

        def progress(event):
            recorder.record_progress(event)
            if callback is not None:
                callback(event)

        values["progress_callback"] = progress
        token = _operation.set(recorder)
        try:
            with trace_scope(**metadata, parent_trace_id=recorder.trace_id):
                result = await function(*bound.args, **bound.kwargs)
            if isinstance(result, dict):
                if result.get("reviewer_name"):
                    recorder.annotate(processor_name=result["reviewer_name"])
                status = str(result.get("status") or "COMPLETED").upper()
                if status in {"ERROR", "FAILED"}: status = "FAILED"
            else:
                status = "COMPLETED"
            recorder.finish(status, output=result)
            return result
        except BaseException as exc:
            cancelled = isinstance(exc, asyncio.CancelledError) or type(exc).__name__ == "JobCancelled"
            recorder.finish("CANCELLED" if cancelled else "FAILED", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            _operation.reset(token)

    return wrapped
