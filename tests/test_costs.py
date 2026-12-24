import json
from types import SimpleNamespace

import pytest

from mkb import costs

MODEL = "openai/DeepSeek-V4.1-Flash-1017"


def add(usage=None, model=MODEL, **kwargs):
    identifier = costs.begin(model, "agent", **kwargs)
    if usage is not None:
        costs.usage(identifier, usage)
    costs.finish(identifier)
    return identifier


def test_cache_subset_and_reasoning_not_double_counted():
    add({"prompt_tokens": 1000000, "completion_tokens": 1000000, "total_tokens": 2000000,
         "prompt_tokens_details": {"cached_tokens": 500000}, "completion_tokens_details": {"reasoning_tokens": 300000}})
    summary = costs.report()["summary"]
    assert summary["cost_min"] == summary["cost_max"] == "9.02"
    assert summary["output_tokens"] == 1000000 and summary["complete"]


def test_absent_cache_is_a_range_and_absent_usage_is_not_zero():
    add({"prompt_tokens": 1000000, "completion_tokens": 1000000})
    add()
    report = costs.report()
    assert report["summary"]["cost_min"] == "8.04" and report["summary"]["cost_max"] == "10.00"
    assert report["summary"]["missing_usage"] == report["summary"]["cache_not_reported"] == 1
    assert not report["summary"]["complete"]
    assert next(r for r in report["items"] if r["usage_status"] == "missing_usage")["cost_max"] is None


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": -1, "completion_tokens": 10},
    {"prompt_tokens": True, "completion_tokens": 10},
    {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 20},
    {"prompt_tokens": 5, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 6}},
    {"prompt_tokens": 5, "completion_tokens": 10, "prompt_cache_hit_tokens": 1, "cached_prompt_tokens": 2},
])
def test_invalid_usage_cannot_produce_precise_cost(usage):
    add(usage)
    assert costs.report()["summary"]["missing_usage"] == 1


def test_streaming_updates_and_archived_provider_ids_are_idempotent():
    identifier = costs.begin(MODEL, "vision")
    costs.usage(identifier, {"prompt_tokens": 10, "completion_tokens": 2}, provider_id="native-1")
    costs.usage(identifier, {"prompt_tokens": 10, "completion_tokens": 3}, provider_id="native-1")
    duplicate = costs.begin(MODEL.removeprefix("openai/"), "judge")
    costs.usage(duplicate, {"prompt_tokens": 10, "completion_tokens": 3}, provider_id="native-1")
    costs.finish(identifier); costs.finish(duplicate)
    result = costs.report()["summary"]
    assert result["requests"] == 1 and result["output_tokens"] == 3


def test_other_models_are_not_priced_using_deepseek_rates():
    add({"prompt_tokens": 10, "completion_tokens": 20}, model="openai/GLM-5.3-EV")
    result = costs.report()
    assert result["summary"]["unpriced_model"] == 1
    assert result["items"][0]["cost_min"] is None


def test_filters_no_credentials_and_failed_calls_are_kept():
    metadata = {"project_ids": ["P"], "bench_run_id": "B", "stage": "space_extract", "api_key": "secret"}
    identifier = add({"prompt_tokens": 10, "completion_tokens": 20}, metadata=metadata)
    costs.finish(identifier, "FAILED")
    add({"prompt_tokens": 1, "completion_tokens": 2})
    result = costs.report(project_id="P", bench_run_id="B", scope="bench")
    assert result["total"] == 1 and result["items"][0]["status"] == "FAILED"
    assert "secret" not in json.dumps(result)


def test_adk_thinking_is_included_in_output_and_zero_cache_is_not_proof():
    tokens = costs.normalized_usage({"prompt_token_count": 100, "candidates_token_count": 80,
        "total_token_count": 180, "thoughts_token_count": 60, "cached_content_token_count": 0}, "adk_litellm")
    assert tokens["output_tokens"] == 80 and not tokens["cache_known"]


@pytest.mark.asyncio
async def test_real_model_wrapper_records_each_request_without_network(monkeypatch):
    from google.adk.models.lite_llm import LiteLlm
    from mkb.agents.metered_llm import MeteredLiteLlm
    async def fake(self, llm_request, stream=False):
        yield SimpleNamespace(usage_metadata={"prompt_token_count": 10, "candidates_token_count": 5,
              "total_token_count": 15, "cached_content_token_count": 4})
    monkeypatch.setattr(LiteLlm, "generate_content_async", fake)
    token = costs.activate({"bench_run_id": "B", "trace_id": "T"})
    try:
        model = MeteredLiteLlm(model=MODEL)
        async for _ in model.generate_content_async(None): pass
    finally:
        costs.deactivate(token)
    result = costs.report(bench_run_id="B")
    assert result["summary"]["requests"] == 1 and result["items"][0]["context"]["trace_id"] == "T"


def test_read_only_http_summary(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mkb.web.routers import costs as routes
    add({"prompt_tokens": 10, "completion_tokens": 20})
    app = FastAPI(); app.include_router(routes.router)
    client = TestClient(app)
    assert client.get("/api/costs").json()["summary"]["requests"] == 1
    assert client.get("/api/costs?project_id=bad").status_code == 422


def test_historical_backfill_is_idempotent_and_skips_native_and_cached(tmp_path):
    from scripts.backfill_llm_costs import import_audit, import_traces

    response = {"id": "synthetic-receipt", "model": MODEL, "choices": [{}],
                "usage": {"prompt_tokens": 13, "completion_tokens": 4, "total_tokens": 17}}
    for name in ("old", "native", "cached"):
        path = tmp_path / name
        path.mkdir()
        meta = {"source": "judge", "private": "must not persist"}
        if name == "native":
            meta["cost_recording"] = "requests_v1"
        (path / "metadata.json").write_text(json.dumps(meta))
        (path / "events.jsonl").write_text(json.dumps({
            "stage": "judge_response", "cached": name == "cached", "payload": response,
        }))
    (tmp_path / "example_raw.json").write_text(json.dumps(response))
    for _ in range(2):
        assert import_traces(tmp_path)["skipped_traces"] == 2
        assert import_audit(tmp_path) == 1
    report = costs.report()
    assert report["summary"]["requests"] == 1
    assert report["summary"]["input_tokens"] == 13
    assert "must not persist" not in json.dumps(report)
