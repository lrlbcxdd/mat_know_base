import pytest

from mkb import KnowledgeBase, ConflictError, ValidationError


@pytest.fixture
def service(tmp_path):
    with KnowledgeBase.from_url(database_url=f"sqlite:///{tmp_path / 'bench.db'}",
                               object_store_url=(tmp_path / 'objects').as_uri()) as kb:
        yield kb.benchmarks


def manifest():
    return {"evaluation_only": True, "cases": [{"case_id": "C1", "title": "Paper",
        "method": "rule_backbone", "targets": [{"target_id": "T1", "name": "Core",
        "backbone": "AAA", "count_unit_ids": ["T1"]}]}]}


def setup(service):
    b = service.create("Main")
    v1 = service.create_version(b["id"], manifest()); service.publish(v1["id"])
    v2 = service.create_version(b["id"], manifest()); service.publish(v2["id"])
    infer = service.repo.create("bench_infer_runs", {"version_id": v1["id"],
        "space_snapshot": {"definition": {"version": 25}}, "agent": {"model": "test"}}, parent=v1["id"], state="COMPLETED")
    prediction = {"status": "COMPLETED", "templates": [{"sequence": "AAA"}]}
    service.repo.create("bench_infer_cases", {"case_id": "C1", "attempt_no": 1,
        "snapshots": [{"stage": stage, "object": service.repo.put_json(prediction)} for stage in ["initial", "final"]]}, parent=infer["id"], state="COMPLETED")
    spec = {"infer_run_id": infer["id"]}
    for role in ["initial", "final", "human"]:
        bundle = service.import_bundle(v2["id"], {"version_id": v2["id"], "stage": "external" if role == "human" else role,
            "source_label": role, "predictions": [{"case_id": "C1", "templates": prediction["templates"]}]})
        evaluation = service.create_eval(bundle["id"]); service.evaluate(evaluation["id"])
        spec[role + "_eval_id"] = evaluation["id"]
    return b, v1, v2, infer, spec


def test_archive_is_reversible_and_preserves_state_and_results(service):
    b, v1, v2, infer, spec = setup(service)
    result = service.eval_run(spec["final_eval_id"])
    archived = service.archive("bench_eval_runs", result["id"], reason="Repeated scoring")
    assert archived["state"] == "COMPLETED" and archived["summary"] == result["summary"]
    assert result["id"] not in {row["id"] for row in service.eval_runs(v2["id"])}
    assert result["id"] in {row["id"] for row in service.eval_runs(v2["id"], include_archived=True)}
    assert service.export(result["id"], "json")[0]
    service.archive("bench_eval_runs", result["id"], archived=False)
    assert service.eval_run(result["id"])["cases"] == result["cases"]
    assert result["id"] in {row["id"] for row in service.eval_runs(v2["id"])}


def test_archiving_version_does_not_reuse_its_version_number(service):
    b, v1, v2, infer, spec = setup(service)
    service.archive("bench_versions", v2["id"])
    assert len(service.versions(b["id"])) == 1
    assert service.create_version(b["id"], manifest())["version"] == 3


def test_active_work_cannot_be_hidden_by_archiving(service):
    b, v1, v2, infer, spec = setup(service)
    row = service.repo.get("bench_infer_runs", infer["id"])
    service.repo.change("bench_infer_runs", row, state="RUNNING")
    for kind, identifier in [("bench_infer_runs", infer["id"]), ("bench_versions", v1["id"]), ("benchmarks", b["id"])]:
        with pytest.raises(ConflictError): service.archive(kind, identifier)
    with pytest.raises(ValidationError): service.archive("bench_eval_cases", "anything")


def test_cross_version_presentation_checks_actual_snapshots_and_keeps_origin(service):
    b, v1, v2, infer, spec = setup(service)
    original = service.version(v2["id"])["manifest_sha256"]
    profile = service.configure_presentation(v2["id"], spec)["presentation"]
    assert profile["source_version_id"] == v1["id"]
    assert profile["evaluation_version_id"] == v2["id"]
    assert service.version(v2["id"])["manifest_sha256"] == original
    rows = service.infer_runs(v2["id"])
    assert len(rows) == 1 and rows[0]["version_id"] == v1["id"]
    assert rows[0]["display_version_id"] == v2["id"]
    assert service.infer_run(infer["id"])["version_id"] == v1["id"]


def test_presentation_refuses_different_predictions_or_missing_cases(service):
    b, v1, v2, infer, spec = setup(service)
    bundle = service.import_bundle(v2["id"], {"version_id": v2["id"], "stage": "final",
        "predictions": [{"case_id": "C1", "templates": [{"sequence": "CCC"}]}]})
    evaluation = service.create_eval(bundle["id"]); service.evaluate(evaluation["id"])
    altered = {**spec, "final_eval_id": evaluation["id"]}
    with pytest.raises(ValidationError, match="predictions differ"):
        service.configure_presentation(v2["id"], altered)
    child = service.repo.list("bench_infer_cases", parent=infer["id"])[0]
    service.repo.change("bench_infer_cases", child, state="FAILED")
    with pytest.raises(ValidationError, match="every case"):
        service.configure_presentation(v2["id"], spec)
