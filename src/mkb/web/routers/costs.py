"""Read-only model usage and estimated CNY costs."""
import uuid

from fastapi import APIRouter, HTTPException, Query

from mkb import costs
from mkb.web.dependencies import get_knowledge_base

router = APIRouter(prefix="/api", tags=["costs"])


@router.get("/costs")
def model_costs(project_id: str | None = None, bench_run_id: str | None = None,
                eval_run_id: str | None = None, scope: str | None = None,
                limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    for identifier in (project_id, bench_run_id, eval_run_id):
        if identifier:
            try: uuid.UUID(identifier)
            except ValueError: raise HTTPException(422, "Invalid cost filter ID")
    if scope not in (None, "bench", "ordinary"):
        raise HTTPException(422, "Invalid cost scope")
    result = costs.report(project_id=project_id, bench_run_id=bench_run_id,
                          eval_run_id=eval_run_id, scope=scope, limit=limit, offset=offset)
    if eval_run_id:
        from mkb.exceptions import NotFoundError
        try:
            run = get_knowledge_base().benchmarks.eval_run(eval_run_id)
        except NotFoundError:
            raise HTTPException(404, "Evaluation not found")
        result["evaluation"] = {"api_calls": run.get("api_calls"), "cached_cases": run.get("cached_cases"), "state": run["state"]}
        expected = run.get("api_calls")
        if expected is not None and expected > result["summary"]["requests"]:
            result["summary"]["unrecorded_requests"] = expected - result["summary"]["requests"]
            result["summary"]["complete"] = False
    return result
