import io
import json
import uuid
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mkb import KnowledgeBase
from mkb.web.routers import benchmarks as routes
from mkb.web.security import Permission, required_permission


@pytest.fixture
def web(tmp_path, monkeypatch):
    with KnowledgeBase.from_url(database_url=f"sqlite:///{tmp_path / 'bench.db'}",
            object_store_url=(tmp_path / 'objects').as_uri()) as kb:
        calls, jobs = [], {}
        def submit(action, **kwargs):
            key = kwargs["idempotency_key"]
            if key not in jobs:
                jobs[key] = SimpleNamespace(id=uuid.uuid4())
                calls.append((action, kwargs))
            return jobs[key]
        kb.jobs = SimpleNamespace(submit_action=submit, cancel=lambda identifier: calls.append(("cancel", identifier)))
        monkeypatch.setattr(routes, "get_knowledge_base", lambda: kb)
        app = FastAPI(); app.include_router(routes.router)
        yield TestClient(app), kb, calls


def version(client):
    bench = client.post("/api/benchmarks", json={"name": "Synthetic benchmark"}).json()
    case = {"case_id": "C1", "title": "Synthetic", "method": "rule_backbone", "targets": [
        {"target_id": "B1", "name": "A", "backbone": "AAA", "count_unit_ids": ["B1"]}]}
    result = client.post(f"/api/benchmarks/{bench['id']}/versions", json={"cases": [case], "evaluation_only": True})
    assert result.status_code == 200
    identifier = result.json()["id"]
    assert client.post(f"/api/bench-versions/{identifier}/publish").status_code == 200
    return identifier


def test_http_validation_idempotent_eval_and_exports(web):
    client, kb, calls = web
    identifier = version(client)
    assert client.put(f"/api/bench-versions/{identifier}", json={"manifest": {}, "revision": 1}).status_code == 409
    assert client.post(f"/api/bench-versions/{identifier}/bundles", json={"version_id": identifier, "predictions": []}).status_code == 422
    bundle = client.post(f"/api/bench-versions/{identifier}/bundles", json={"version_id": identifier,
        "source_label": "External", "predictions": [{"case_id": "C1", "templates": [{"sequence": "AAA"}]}]}).json()
    first = client.post(f"/api/bench-bundles/{bundle['id']}/eval-runs", json={"request_key": "one"})
    second = client.post(f"/api/bench-bundles/{bundle['id']}/eval-runs", json={"request_key": "one"})
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"] and len(calls) == 1
    assert calls[0][0] == "bench_eval"
    run_id = first.json()["id"]
    kb.benchmarks.evaluate(run_id)
    assert client.get(f"/api/bench-eval-runs/{run_id}").json()["summary"]["tp"] == 1
    assert client.get(f"/api/bench-eval-runs/{run_id}/cases/C1").json()["result"]["prediction"]["templates"] == [{"sequence": "AAA"}]
    exported = client.get(f"/api/bench-eval-runs/{run_id}/export?format=xlsx")
    assert exported.status_code == 200 and zipfile.ZipFile(io.BytesIO(exported.content)).testzip() is None
    assert json.loads(client.get(f"/api/bench-eval-runs/{run_id}/export?format=json").content)["evaluation"]["summary"]["f1"] == 1
    assert client.get(f"/api/bench-eval-runs/{run_id}/export?format=pdf").status_code == 422
    assert client.post(f"/api/bench-versions/{identifier}/infer-runs", json={}).status_code == 422


def test_cancel_and_infer_requires_prepared_inputs(web):
    client, kb, calls = web
    identifier = version(client)
    result = client.post(f"/api/bench-versions/{identifier}/infer-runs", json={"agent": {"space_id": str(uuid.uuid4()), "model": "test"}})
    assert result.status_code == 422 and calls == []
    bundle = kb.benchmarks.import_bundle(identifier, {"version_id": identifier, "predictions": [{"case_id": "C1", "templates": []}]})
    run = client.post(f"/api/bench-bundles/{bundle['id']}/eval-runs", json={}).json()
    assert client.post(f"/api/bench-eval-runs/{run['id']}/cancel").status_code == 200
    assert client.get(f"/api/bench-eval-runs/{run['id']}").json()["state"] == "CANCELLED"
    assert calls[-1][0] == "cancel"
    assert client.post(f"/api/bench-eval-runs/{run['id']}/cancel").status_code == 409


def test_bench_authorization_distinguishes_publishing_and_paid_runs():
    assert required_permission("POST", "/api/bench-versions/id/publish") == Permission.PUBLISH
    assert required_permission("POST", "/api/bench-versions/id/infer-runs") == Permission.JOB_START
    assert required_permission("POST", "/api/bench-bundles/id/eval-runs") == Permission.JOB_START
    assert required_permission("POST", "/api/bench-infer-runs/id/retry") == Permission.JOB_START
    assert required_permission("GET", "/api/benchmarks") == Permission.READ


def test_script_opt_in_failure_is_actionable_403_not_server_error(web, monkeypatch):
    client, kb, calls = web
    def blocked(*_, **kwargs):
        raise PermissionError("Administrator must set MKB_ALLOW_UPLOADED_PYTHON=true")
    monkeypatch.setattr(kb.benchmarks, "create_infer", blocked)
    result = client.post("/api/bench-versions/example/infer-runs", json={"agent": {}})
    assert result.status_code == 403
    assert "MKB_ALLOW_UPLOADED_PYTHON" in result.json()["detail"] and not calls


def test_archive_http_filters_and_restores_without_submitting_jobs(web):
    client, kb, calls = web
    identifier = version(client)
    bid = kb.benchmarks.version(identifier)["benchmark_id"]
    response = client.post(f"/api/bench-records/benchmarks/{bid}/archive", json={"reason": "Acceptance fixture"})
    assert response.status_code == 200 and response.json()["archived"] is True
    assert client.get("/api/benchmarks").json() == []
    assert len(client.get("/api/benchmarks?include_archived=true").json()) == 1
    assert client.get(f"/api/bench-versions/{identifier}").status_code == 200
    assert client.post(f"/api/bench-records/benchmarks/{bid}/archive", json={"archived": False}).status_code == 200
    assert len(client.get("/api/benchmarks").json()) == 1 and not calls
    assert client.post(f"/api/bench-records/benchmarks/{bid}/archive", json={"archived": "false"}).status_code == 422
    assert required_permission("POST", f"/api/bench-records/benchmarks/{bid}/archive") == Permission.MUTATE
