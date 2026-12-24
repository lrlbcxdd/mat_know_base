"""Shared utilities for agent modules."""

from __future__ import annotations

import asyncio
import functools
import os
import threading
from dataclasses import dataclass

from mkb.agents.metered_llm import MeteredLiteLlm as LiteLlm

from mkb.config import settings
from mkb.db.engine import init_db


class JobCancelled(BaseException):
    """Raised inside a worker thread / coroutine to signal job cancellation."""


def ensure_llm_env() -> None:
    """Set env vars used by LiteLLM for OpenAI-compatible providers."""
    effective_api_key = settings.llm_api_key or settings.openai_api_key
    effective_api_base = settings.llm_api_base or settings.openai_api_base

    if effective_api_key:
        os.environ["OPENAI_API_KEY"] = effective_api_key
    if effective_api_base:
        os.environ["OPENAI_API_BASE"] = effective_api_base


def create_llm(model: str | None = None) -> LiteLlm:
    """Create a LiteLlm instance with env setup."""
    from mkb.execution_context import current_execution
    execution = current_execution()
    if execution is not None:
        return LiteLlm(model=model or execution["model"], timeout=execution["timeout_seconds"],
                       api_key=settings.llm_api_key or settings.openai_api_key,
                       api_base=settings.llm_api_base or settings.openai_api_base)
    ensure_llm_env()
    from mkb.runtime_settings import get_setting

    if model is None:
        model = get_setting("extraction_model")
    timeout = int(get_setting("agent_llm_timeout"))
    return LiteLlm(model=model, timeout=timeout)


_loop_lock = threading.Lock()
_loop_ready = threading.Event()
_loop: asyncio.AbstractEventLoop | None = None


def _loop_thread_main() -> None:
    """Run a dedicated event loop forever for sync->async bridging."""
    global _loop
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    _loop = loop
    _loop_ready.set()
    loop.run_forever()


def _get_or_start_loop() -> asyncio.AbstractEventLoop:
    """Return the shared background loop, starting it once on first use."""
    global _loop
    if _loop and _loop.is_running():
        return _loop

    with _loop_lock:
        if _loop and _loop.is_running():
            return _loop
        _loop_ready.clear()
        t = threading.Thread(target=_loop_thread_main, name="mkb-agent-loop", daemon=True)
        t.start()

    _loop_ready.wait(timeout=5)
    if not _loop or not _loop.is_running():
        raise RuntimeError("Failed to initialize shared async loop for agent execution")
    return _loop


def run_async_sync(coro):
    """Execute a coroutine from sync code on a stable, shared event loop."""
    loop = _get_or_start_loop()
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    return future.result()


def sync_agent_run(async_fn):
    """Decorator that wraps an async agent function with init_db + asyncio.run."""
    @functools.wraps(async_fn)
    def wrapper(*args, **kwargs):
        init_db()
        return run_async_sync(async_fn(*args, **kwargs))
    return wrapper


@dataclass
class SpaceConfig:
    """Lightweight carrier for Space attributes needed by the projection agent."""
    domain: str
    system_prompt: str
    extraction_schema: dict
    field_descriptions: dict
    purpose: str | None = None
