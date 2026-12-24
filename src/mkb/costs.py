"""Local usage ledger. Prices are estimates, missing usage is never zero usage.

Stores identifiers and provider token counters only, never prompts or credentials.
Each native request has one row; streaming updates replace rather than sum usage.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from contextvars import ContextVar
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

logger = logging.getLogger(__name__)
_context = ContextVar("mkb_cost_context", default=None)
_write_failures = 0
PRICING = {"version": "deepseek_cny_20261118_v1", "currency": "CNY",
           "input_per_million": "2.00", "cached_input_per_million": "0.04", "output_per_million": "8.00"}
CONTEXT_KEYS = ("trace_id", "project_ids", "job_id", "bench_run_id", "eval_run_id", "case_id", "stage", "processor_id", "processor_name")


def now():
    return datetime.now(timezone.utc).isoformat()


def ledger_path():
    if os.environ.get("MKB_COST_LEDGER_PATH"):
        return Path(os.environ["MKB_COST_LEDGER_PATH"]).resolve()
    from mkb.agent_traces import trace_root
    return trace_root().parent / "llm_usage.sqlite3"


def context():
    from mkb.trace_context import current_trace_context
    return {k: v for k, v in {**current_trace_context(), **(_context.get() or {})}.items() if k in CONTEXT_KEYS}


def activate(metadata):
    return _context.set({k: v for k, v in metadata.items() if k in CONTEXT_KEYS})


def deactivate(token):
    _context.reset(token)


def _connection():
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    path.chmod(0o600)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""CREATE TABLE IF NOT EXISTS requests (
        id TEXT PRIMARY KEY, started_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        model TEXT NOT NULL, source TEXT NOT NULL, context_json TEXT NOT NULL,
        status TEXT NOT NULL, usage_json TEXT, usage_format TEXT,
        provider_key TEXT UNIQUE, duplicate_of TEXT, basis TEXT NOT NULL,
        pricing_json TEXT NOT NULL)""")
    return connection


@contextmanager
def _ledger():
    from mkb import runtime_sql
    if runtime_sql.enabled():
        with runtime_sql.transaction() as transaction:
            yield runtime_sql.UsageConnection(transaction)
    else:
        with closing(_connection()) as db, db:
            yield db


def _safe_write(function):
    global _write_failures
    try:
        with _ledger() as connection:
            function(connection)
    except Exception:
        _write_failures += 1
        logger.warning("Cost recording failed; model execution continues", exc_info=True)


def begin(model, source, *, metadata=None, identifier=None, started_at=None, basis="request_usage_at_configured_rates"):
    identifier = identifier or str(uuid.uuid4())
    metadata = {k: v for k, v in (metadata if metadata is not None else context()).items() if k in CONTEXT_KEYS}
    timestamp = started_at or now()
    _safe_write(lambda db: db.execute("""INSERT OR IGNORE INTO requests
        (id,started_at,updated_at,model,source,context_json,status,basis,pricing_json)
        VALUES (?,?,?,?,?,?,'RUNNING',?,?)""", (identifier, timestamp, now(), str(model or "unknown"), source,
            json.dumps(metadata, ensure_ascii=False, default=str), basis, json.dumps(PRICING))))
    return identifier


def usage(identifier, data, *, format="openai", provider_id=None):
    if hasattr(data, "model_dump"):
        data = data.model_dump(mode="json", exclude_none=True)
    if not isinstance(data, dict):
        return
    # Whitelist counters: never persist arbitrary provider metadata.
    keys = ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
            "cached_prompt_tokens", "prompt_token_count", "candidates_token_count", "total_token_count",
            "cached_content_token_count", "thoughts_token_count")
    clean = {k: data[k] for k in keys if k in data}
    details = data.get("prompt_tokens_details")
    if isinstance(details, dict) and "cached_tokens" in details:
        clean["prompt_tokens_details"] = {"cached_tokens": details["cached_tokens"]}
    def write(db):
        row = db.execute("SELECT model FROM requests WHERE id=?", (identifier,)).fetchone()
        if row is None:
            return
        key = str(row["model"]).removeprefix("openai/").lower() + ":" + str(provider_id) if provider_id else None
        existing = db.execute("SELECT id FROM requests WHERE provider_key=?", (key,)).fetchone() if key else None
        if existing and existing["id"] != identifier:
            db.execute("UPDATE requests SET duplicate_of=?,status='DUPLICATE',updated_at=? WHERE id=?",
                       (existing["id"], now(), identifier))
            return
        db.execute("UPDATE requests SET usage_json=?,usage_format=?,provider_key=COALESCE(?,provider_key),updated_at=? WHERE id=?",
                   (json.dumps(clean), format, key, now(), identifier))
    _safe_write(write)


def finish(identifier, status="COMPLETED"):
    _safe_write(lambda db: db.execute("UPDATE requests SET status=?,updated_at=? WHERE id=? AND duplicate_of IS NULL",
                                     (status, now(), identifier)))


def _counter(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Missing/invalid token counter")
    return value


def normalized_usage(data, format="openai"):
    """LiteLLM completion_tokens already includes reasoning. Do not add thoughts."""
    try:
        if format == "adk_litellm":
            prompt = _counter(data.get("prompt_token_count"))
            output = _counter(data.get("candidates_token_count"))
            cached = _counter(data.get("cached_content_token_count", 0))
            # ADK maps absent provider cache detail to zero; zero is not proof.
            cache_known = cached > 0
            total = data.get("total_token_count")
        else:
            prompt = _counter(data.get("prompt_tokens"))
            output = _counter(data.get("completion_tokens"))
            candidates = []
            details = data.get("prompt_tokens_details")
            if isinstance(details, dict) and "cached_tokens" in details:
                candidates.append(_counter(details["cached_tokens"]))
            for key in ("prompt_cache_hit_tokens", "cached_prompt_tokens"):
                if key in data:
                    candidates.append(_counter(data[key]))
            if len(set(candidates)) > 1:
                raise ValueError("Conflicting cache counters")
            cache_known = bool(candidates)
            cached = candidates[0] if candidates else 0
            total = data.get("total_tokens")
            if "prompt_cache_miss_tokens" in data and cache_known and _counter(data["prompt_cache_miss_tokens"]) + cached != prompt:
                raise ValueError("Inconsistent cache counters")
        if cached > prompt or total is not None and _counter(total) != prompt + output:
            raise ValueError("Inconsistent token totals")
        return {"input_tokens": prompt, "cached_input_tokens": cached, "output_tokens": output,
                "cache_known": cache_known, "total_tokens": prompt + output}
    except (ValueError, AttributeError):
        return None


def estimate(row):
    data = json.loads(row["usage_json"]) if row.get("usage_json") else None
    tokens = normalized_usage(data, row.get("usage_format") or "openai") if data else None
    result = {"tokens": tokens, "cost_min": None, "cost_max": None, "usage_status": "missing_usage"}
    if tokens is None:
        return result
    model = row["model"].removeprefix("openai/").lower()
    if model != "deepseek-v4.1-flash-1017":
        return {**result, "usage_status": "unpriced_model"}
    rates = json.loads(row["pricing_json"])
    p, c, o = (Decimal(tokens[k]) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
    r, h, w = (Decimal(rates[k]) for k in ("input_per_million", "cached_input_per_million", "output_per_million"))
    high = ((p - c) * r + c * h + o * w) / Decimal(1000000)
    low = high if tokens["cache_known"] else (p * h + o * w) / Decimal(1000000)
    return {**result, "cost_min": str(low), "cost_max": str(high),
            "usage_status": "known" if tokens["cache_known"] else "cache_not_reported"}


def report(*, project_id=None, bench_run_id=None, eval_run_id=None, scope=None, limit=100, offset=0):
    # The local ledger is small. Filtering in Python keeps project ID arrays
    # portable across SQLite builds without JSON extensions.
    with _ledger() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM requests WHERE duplicate_of IS NULL ORDER BY started_at DESC,id")]
    selected = []
    for row in rows:
        metadata = json.loads(row.pop("context_json"))
        category = "bench" if metadata.get("bench_run_id") or metadata.get("eval_run_id") or row["source"] == "judge" else "ordinary"
        if (project_id and project_id not in metadata.get("project_ids", [])
                or bench_run_id and metadata.get("bench_run_id") != bench_run_id
                or eval_run_id and metadata.get("eval_run_id") != eval_run_id
                or scope and category != scope):
            continue
        selected.append({**row, "context": metadata, "scope": category, **estimate(row)})
    sums = {"cost_min": Decimal(0), "cost_max": Decimal(0)}
    counters = dict(requests=len(selected), known_usage=0, missing_usage=0, unpriced_model=0, cache_not_reported=0,
                    input_tokens=0, cached_input_tokens=0, output_tokens=0)
    groups = {}
    for row in selected:
        status = row["usage_status"]
        if row["tokens"]:
            counters["known_usage"] += 1
            for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
                counters[key] += row["tokens"][key]
        if status in counters:
            counters[status] += 1
        if row["cost_min"] is not None:
            for k in sums:
                sums[k] += Decimal(row[k])
        label = row["context"].get("processor_name") or row["context"].get("stage") or row["source"]
        group = groups.setdefault(label, {"stage": label, "requests": 0, "cost_min": Decimal(0), "cost_max": Decimal(0), "missing_usage": 0})
        group["requests"] += 1
        group["missing_usage"] += int(status in ("missing_usage", "unpriced_model"))
        for k in sums:
            if row[k] is not None:
                group[k] += Decimal(row[k])
    for row in selected:
        row.pop("usage_json", None)
        row.pop("provider_key", None)
        row["pricing"] = json.loads(row.pop("pricing_json"))
    return {"pricing": PRICING, "summary": {**counters, **{k: str(v) for k, v in sums.items()},
            "complete": counters["missing_usage"] == counters["unpriced_model"] == counters["cache_not_reported"] == _write_failures == 0,
            "recording_errors_this_process": _write_failures},
            "groups": [{**g, "cost_min": str(g["cost_min"]), "cost_max": str(g["cost_max"])} for g in groups.values()],
            "items": selected[offset:offset + limit], "total": len(selected),
            "notice": "按给定单价估算，非服务商账单。图片与文本同价，不重复计算思考或缓存 tokens；缺失用量不按零费用处理。"}
