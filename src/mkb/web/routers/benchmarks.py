"""Bench HTTP transport; domain and persistence stay in the SDK service."""
from functools import wraps

from fastapi import APIRouter, Body, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError as PydanticValidationError

from mkb.exceptions import ConflictError, NotFoundError, ValidationError
from mkb.web.dependencies import get_knowledge_base

router = APIRouter(prefix="/api", tags=["benchmarks"])


def errors(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except (ValidationError, PydanticValidationError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(422, f"Missing required field: {exc.args[0]}") from exc
    return wrapped


def service():
    return get_knowledge_base().benchmarks


@router.get("/bench-capabilities")
def capabilities():
    kb = get_knowledge_base()
    return {"registered_python_enabled": kb.config.allow_uploaded_python,
            "tool_policy": "closed_documents", "inference_submitted": False}


def launch(kind, run):
    kb = get_knowledge_base()
    if run["state"] == "QUEUED":
        job = kb.jobs.submit_action("bench_" + kind, run_id=run["id"],
            idempotency_key=f"bench:{kind}:{run['id']}:{run.get('generation', 'first')}")
        run = kb.benchmarks.attach_job("bench_infer_runs" if kind == "infer" else "bench_eval_runs", run["id"], str(job.id))
    return {**run, "job_id": run.get("job_id")}


@router.get("/benchmarks")
@errors
def list_benchmarks(include_archived: bool = False):
    return service().list(include_archived=include_archived)


@router.post("/bench-projects/{project_id}/documents")
@errors
def project_documents(project_id: str):
    return service().freeze_project(project_id)


@router.post("/benchmarks")
@errors
def create_benchmark(body: dict = Body(...)):
    return service().create(body.get("name", ""), body.get("description", ""))


@router.get("/benchmarks/{benchmark_id}/versions")
@errors
def versions(benchmark_id: str, include_archived: bool = False):
    return service().versions(benchmark_id, include_archived=include_archived)


@router.post("/benchmarks/{benchmark_id}/versions")
@errors
def create_version(benchmark_id: str, body: dict = Body(...)):
    return service().create_version(benchmark_id, body)


@router.get("/bench-versions/{version_id}")
@errors
def version(version_id: str):
    return service().version(version_id)


@router.put("/bench-versions/{version_id}")
@errors
def update_version(version_id: str, body: dict = Body(...)):
    return service().update_version(version_id, body["manifest"], body["revision"])


@router.get("/bench-versions/{version_id}/validate")
@errors
def validate_version(version_id: str):
    return service().validate_version(version_id)


@router.post("/bench-versions/{version_id}/publish")
@errors
def publish(version_id: str):
    return service().publish(version_id)


@router.post("/bench-documents")
async def upload_document(file: UploadFile = File(...)):
    try:
        data = await file.read(100 * 1024 * 1024 + 1)
        return service().add_document(data)
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()


@router.get("/bench-versions/{version_id}/bundles")
@errors
def bundles(version_id: str, include_archived: bool = False):
    return service().bundles(version_id, include_archived=include_archived)


@router.post("/bench-versions/{version_id}/bundles")
@errors
def import_bundle(version_id: str, body: dict = Body(...)):
    return service().import_bundle(version_id, body)


@router.get("/bench-bundles/{bundle_id}")
@errors
def bundle(bundle_id: str):
    return service().bundle(bundle_id)


@router.get("/bench-versions/{version_id}/infer-runs")
@errors
def infer_runs(version_id: str, include_archived: bool = False):
    return service().infer_runs(version_id, include_archived=include_archived)


@router.post("/bench-versions/{version_id}/infer-runs")
@errors
def create_infer(version_id: str, body: dict = Body(...)):
    return launch("infer", service().create_infer(version_id, body["agent"], body.get("request_key")))


@router.get("/bench-infer-runs/{run_id}")
@errors
def infer_run(run_id: str):
    return service().infer_run(run_id)


@router.post("/bench-infer-runs/{run_id}/retry")
@errors
def retry(run_id: str, body: dict = Body(default={})):
    return launch("infer", service().retry_infer(run_id, body.get("case_ids")))


@router.get("/bench-versions/{version_id}/eval-runs")
@errors
def eval_runs(version_id: str, include_archived: bool = False):
    return service().eval_runs(version_id, include_archived=include_archived)


@router.post("/bench-records/{kind}/{identifier}/archive")
@errors
def archive(kind: str, identifier: str, body: dict = Body(...)):
    return service().archive(kind, identifier, body.get("archived", True), body.get("reason", ""))


@router.post("/bench-bundles/{bundle_id}/eval-runs")
@errors
def create_eval(bundle_id: str, body: dict = Body(default={})):
    return launch("eval", service().create_eval(bundle_id, body.get("spec"), body.get("request_key")))


@router.get("/bench-eval-runs/{run_id}")
@errors
def eval_run(run_id: str):
    return service().eval_run(run_id)


@router.get("/bench-eval-runs/{run_id}/cases/{case_id}")
@errors
def case_result(run_id: str, case_id: str):
    return service().case_result(run_id, case_id)


@router.post("/bench-{kind}-runs/{run_id}/cancel")
@errors
def cancel(kind: str, run_id: str):
    if kind not in ("infer", "eval"):
        raise ValidationError("Unknown run kind")
    job_id = service().cancel(kind, run_id)
    if job_id:
        get_knowledge_base().jobs.cancel(job_id)
    return {"ok": True}


@router.get("/bench-eval-runs/{run_id}/export")
@errors
def export(run_id: str, format: str = "json"):
    if format not in ("json", "xlsx"):
        raise ValidationError("Export format must be json or xlsx")
    data, media_type, filename = service().export(run_id, format)
    return Response(data, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/bench-comparison")
@errors
def compare(left: str, right: str):
    return service().compare(left, right)
