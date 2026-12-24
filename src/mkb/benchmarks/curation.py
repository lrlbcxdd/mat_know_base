"""Reversible display curation; scientific payloads and run states stay intact."""
from __future__ import annotations

import copy

from mkb.exceptions import ConflictError, ValidationError
from .models import digest
from .repository import now

ARCHIVABLE = {"benchmarks", "bench_versions", "bench_infer_runs", "bench_prediction_bundles", "bench_eval_runs"}
ACTIVE = {"QUEUED", "RUNNING", "EVALUATING"}


def visible(rows, include_archived=False):
    return [row for row in rows if include_archived or not row["payload"].get("archived", False)]


def archive(service, kind, identifier, archived=True, reason=""):
    if kind not in ARCHIVABLE or not isinstance(archived, bool):
        raise ValidationError("Unsupported archive operation")
    row = service.repo.get(kind, identifier)
    if archived:
        versions = ([row] if kind == "bench_versions" else
                    service.repo.list("bench_versions", parent=identifier) if kind == "benchmarks" else [])
        candidates = [row]
        for version in versions:
            candidates += service.repo.list("bench_infer_runs", parent=version["id"])
            candidates += service.repo.list("bench_eval_runs", parent=version["id"])
        if any(item["state"] in ACTIVE for item in candidates):
            raise ConflictError("Stop active work before archiving its records")
    payload = {**row["payload"], "archived": archived, "archive_reason": str(reason),
               "archived_at": now() if archived else None}
    if archived and "pre_archive_updated_at" not in payload:
        payload["pre_archive_updated_at"] = row["updated_at"]
    return service.repo.change(kind, row, payload=payload)


def _dataset(manifest):
    return digest(sorted((case["case_id"], sorted(
        (doc["name"], doc["kind"], doc["media_type"], doc["object"]["sha256"])
        for doc in case["documents"])) for case in manifest["cases"]))


def configure_presentation(service, version_id, specification):
    """Link an unchanged full Infer to rescored bundles without rewriting origin."""
    version = service._published(version_id)
    required = {"infer_run_id", "initial_eval_id", "final_eval_id", "human_eval_id"}
    if not isinstance(specification, dict) or not required <= specification.keys():
        raise ValidationError("Presentation needs a full Infer, initial/final Eval and human Eval")
    infer = service.infer_run(specification["infer_run_id"])
    origin = service._published(infer["version_id"])
    if origin["benchmark_id"] != version["benchmark_id"] or _dataset(origin["manifest"]) != _dataset(version["manifest"]):
        raise ValidationError("Presentation inference must use this benchmark's identical frozen documents")
    expected = {case["case_id"] for case in version["manifest"]["cases"]}
    latest = {}
    for case in infer["cases"]:
        if case["case_id"] not in latest or case["attempt_no"] > latest[case["case_id"]]["attempt_no"]:
            latest[case["case_id"]] = case
    if infer["state"] != "COMPLETED" or set(latest) != expected or any(c["state"] != "COMPLETED" for c in latest.values()):
        raise ValidationError("Presentation requires a completed inference covering every case")
    from .ionics import table
    field = table(version["manifest"])
    proofs = {}
    for role in ("initial", "final", "human"):
        evaluation = service.eval_run(specification[f"{role}_eval_id"])
        if evaluation["version_id"] != version_id or evaluation["state"] != "COMPLETED" or not evaluation.get("summary", {}).get("official"):
            raise ValidationError("Presentation evaluations must be complete and use the selected GT version")
        if {case["case_id"] for case in evaluation["cases"]} != expected:
            raise ValidationError("Presentation evaluation coverage differs from the dataset")
        bundle = service.bundle(evaluation["bundle_id"])
        if bundle["stage"] != ("external" if role == "human" else role):
            raise ValidationError("Presentation evaluation stage is incorrect")
        if role == "human":
            continue
        actual = {p["case_id"]: {"status": p["status"], field: p[field]} for p in bundle["data"]["predictions"]}
        frozen = {}
        for identifier, case in latest.items():
            snapshot = next((s for s in case["snapshots"] if s["stage"] == role), None)
            if snapshot is None:
                raise ValidationError("Inference is missing a required stage snapshot")
            data = snapshot.get("data") or service.repo.read_json(snapshot["object"])
            frozen[identifier] = {"status": data["status"], field: data[field]}
        if digest(actual) != digest(frozen):
            raise ValidationError("Evaluation predictions differ from the linked inference snapshots")
        proofs[role] = digest(frozen)
    profile = {key: str(specification[key]) for key in required}
    profile.update(description=str(specification.get("description", "")), case_count=len(expected),
                   source_version_id=infer["version_id"], evaluation_version_id=version_id,
                   space_version=infer["space_snapshot"]["definition"]["version"],
                   source_space_id=infer.get("agent", {}).get("space_id"),
                   stage_prediction_hashes=proofs, configured_at=now())
    row = service.repo.get("bench_versions", version_id)
    return service.repo.change("bench_versions", row, payload={**row["payload"], "presentation": profile})


def linked_inference(service, version_id, rows):
    profile = service.version(version_id).get("presentation")
    if profile and profile["infer_run_id"] not in {row["id"] for row in rows}:
        row = service.repo.get("bench_infer_runs", profile["infer_run_id"])
        if not row["payload"].get("archived"):
            row = copy.deepcopy(row)
            row["payload"]["display_version_id"] = version_id
            row["payload"]["source_version_id"] = row["payload"]["version_id"]
            rows.append(row)
    return rows
