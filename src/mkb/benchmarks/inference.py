"""Frozen, closed-document inference using the existing MKB agents."""
from __future__ import annotations

import copy
import hashlib
import uuid
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from mkb.exceptions import ConflictError, ValidationError
from mkb.execution_context import frozen_execution
from mkb.trace_context import trace_scope

from .models import digest
from .ionics import table
from .ionics.values import diagnostics
from .service import view


def safe_path(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name:
        raise ValidationError("Document/resource names must be safe relative paths")
    return path


def snapshot_space(owner, spec):
    from mkb.db.models import Space, CustomSkill, PostProcessorScript
    from mkb.spaces.registry import _normalize_post_processors
    with owner.database.session() as session:
        space = session.query(Space).filter_by(space_id=uuid.UUID(spec["space_id"])).first()
        if not space or space.name.startswith("__bench__"):
            raise ValidationError("Choose an existing source Space")
        fields = ("name", "description", "domain", "purpose", "extraction_schema", "system_prompt",
                  "field_descriptions", "review_prompt", "review_trackable", "version")
        values = {field: copy.deepcopy(getattr(space, field)) for field in fields}
        processors = _normalize_post_processors(space.post_processors, legacy_defaults={
            "review_prompt": space.review_prompt, "review_allow_search": space.review_allow_search,
            "review_search_tools": space.review_search_tools})
        skills, scripts = {}, {}
        for processor in processors:
            processor["original_tool_groups"] = processor["tool_groups"]
            processor["tool_groups"] = ["reading"]
            if spec["mode"] == "initial_only" or not processor.get("enabled", True):
                continue
            for identifier in processor.get("skill_ids", []):
                query = session.query(CustomSkill)
                try:
                    skill = query.filter_by(skill_id=uuid.UUID(identifier)).first()
                except ValueError:
                    skill = query.filter_by(slug=identifier).first()
                if skill is None:
                    raise ValidationError(f"Missing attached skill: {identifier}")
                files = []
                root = Path(skill.storage_path).resolve()
                if root.is_dir():
                    for path in sorted(root.rglob("*")):
                        if path.is_file():
                            if path.is_symlink() or not path.resolve().is_relative_to(root):
                                raise ValidationError("Skill file escapes its source folder")
                            files.append({"name": str(path.relative_to(root)), "object": owner.benchmarks.add_document(path.read_bytes())})
                skills[identifier] = {"name": skill.name, "slug": skill.slug, "skill_md": skill.skill_md, "files": files}
            config = processor.get("script")
            if config:
                from mkb.post_processors.registry import _require_uploaded_python_opt_in
                _require_uploaded_python_opt_in()
                script = session.query(PostProcessorScript).filter_by(script_id=uuid.UUID(config["script_id"])).first()
                from mkb.runtime_sql import script_bytes
                if script is None:
                    raise ValidationError("Attached post-processor script is unavailable")
                scripts[config["script_id"]] = {"script_id": config["script_id"], "name": script.name,
                    "filename": script.filename, "object": owner.benchmarks.add_document(script_bytes(session, script))}
        values.update(post_processors=processors, review_allow_search=False, review_search_tools=[])
        # Retain only files used by this runner; never credentials or runtime settings.
        code_root = Path(__file__).parents[1]
        files = ("agents/projection.py", "agents/projection_reviewer.py", "agents/runner.py", "agents/_utils.py", "agents/tools/vision.py", "agents/tools/reading.py", "runtime_sql.py", "execution_context.py", "skills/registry.py", "agents/prompts/projection.py",
                 "agents/prompts/projection_review.py", "agents/tools/projection.py", "agents/tools/projection_review.py",
                 "spaces/schema_utils.py", "spaces/registry.py", "post_processors/registry.py", "benchmarks/inference.py", "benchmarks/scope.py",
                 "benchmarks/ionics/__init__.py", "benchmarks/ionics/values.py")
        from mkb.runtime_settings import get_setting
        from mkb.config import settings
        execution = {"retry_count": int(get_setting("agent_retry_count")),
                     "vision_model": settings.vision_model or spec["model"], "max_llm_calls": 40}
        return {"source_space_id": str(space.space_id), "definition": values, "skills": skills, "scripts": scripts,
                "execution": execution,
                "code_hashes": {name: hashlib.sha256((code_root / name).read_bytes()).hexdigest() for name in files},
                "tool_policy": "closed_documents; reading only; no external lookup or production results"}


def create_workspace(service, run_id, case, attempt_no, snapshot):
    from mkb.db.models import (ResearchProject, Space, KnowledgeFrame, ProjectAsset, Asset,
                               ProcessedAsset, ProcessingStatus, ProcessingType, FrameStatus)
    from .scope import ScopedDatabase, ScopedObjects
    project_id, frame_id = uuid.uuid4(), uuid.uuid4()
    run = service.repo.get("bench_infer_runs", run_id)["payload"]
    space_id = uuid.UUID(run["validation_space_id"])
    assets, processed, allowed = [], [], set()
    resources = [doc for doc in case["documents"] if doc["kind"] == "resource"]
    with service.owner.database.transaction() as session:
        session.add(ResearchProject(project_id=project_id, label=case["title"], source_path=f"bench://{run_id}/{project_id}",
            metadata_={"bench_run_id": run_id, "case_id": case["case_id"], "attempt_no": attempt_no},
            file_count=len(case["documents"])))
        session.add(KnowledgeFrame(frame_id=frame_id, project_id=project_id, status=FrameStatus.PENDING, content={}))
        for index, doc in enumerate(case["documents"]):
            if doc["kind"] == "resource":
                continue
            name = str(safe_path(doc["name"]))
            data = service.repo.read(doc["object"])
            if doc["media_type"] not in ("text/markdown", "text/plain"):
                raise ValidationError("Inference requires prepared Markdown/text; run document preparation before publishing")
            asset = session.query(Asset).filter_by(sha256=doc["object"]["sha256"]).first()
            if asset is None:
                asset = Asset(asset_id=uuid.uuid4(), sha256=doc["object"]["sha256"], filename=name,
                    mime_type=doc["media_type"], size_bytes=len(data), s3_bucket=doc["object"]["bucket"],
                    # Match normal ingestion: the Asset is stored; its parsed
                    # Markdown is represented by the ProcessedAsset below.
                    # Older migrated databases also lack a PROCESSED enum value.
                    s3_key=doc["object"]["key"], status=ProcessingStatus.STORED, metadata_={"bench_input": True})
                session.add(asset)
                session.flush()
            if asset.asset_id not in assets:
                assets.append(asset.asset_id)
                session.add(ProjectAsset(project_id=project_id, asset_id=asset.asset_id))
            prefix = f"runs/{run_id}/{project_id}/{index}"
            key = f"{prefix}/{name}"
            service.owner.object_store.put_bytes("benchmarks", key, data)
            allowed.add(("benchmarks", key))
            allowed.add((asset.s3_bucket, asset.s3_key))
            artifacts = []
            artifact_checksums = {}
            for resource in resources:
                rel = str(safe_path(resource["name"]))
                if (case["method"] == "ionic_conductivity_v1" and rel.startswith("pages/")
                        and not rel.startswith(f"pages/{name}/")):
                    continue
                resource_key = f"{prefix}/{rel}"
                resource_data = service.repo.read(resource["object"])
                service.owner.object_store.put_bytes("benchmarks", resource_key, resource_data)
                artifact_checksums[rel] = hashlib.sha256(resource_data).digest()
                allowed.add(("benchmarks", resource_key))
                artifacts.append(rel)
            processed_id = uuid.uuid4()
            processed.append(processed_id)
            checksum = hashlib.sha256(data)
            for rel, sha in sorted(artifact_checksums.items()):
                checksum.update(rel.encode())
                checksum.update(sha)
            session.add(ProcessedAsset(processed_asset_id=processed_id, asset_id=asset.asset_id,
                processing_type=ProcessingType.MARKDOWN, output_format="md", s3_bucket="benchmarks", s3_key=key,
                sha256=checksum.hexdigest(), size_bytes=len(data), raw_asset_hash=asset.sha256,
                conversion_metadata={"artifact_files": artifacts, "primary_relpath": name, "bench_run_id": run_id}))
    return {"project_id": str(project_id), "frame_id": str(frame_id), "space_id": str(space_id),
            "asset_ids": [str(v) for v in assets], "processed_ids": [str(v) for v in processed], "object_keys": sorted(allowed)}


def _freeze_dependencies(service, snapshot, root):
    skills, scripts = {}, {}
    for identifier, info in snapshot["skills"].items():
        folder = root / "skills" / hashlib.sha256(identifier.encode()).hexdigest()
        for file in info["files"]:
            path = folder / str(safe_path(file["name"]))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(service.repo.read(file["object"]))
        skills[identifier] = {"instruction": f"## {info['name']} ({info['slug']})\nSource folder: {folder}\n\n{info['skill_md'].strip()}"}
    for identifier, info in snapshot["scripts"].items():
        path = root / "scripts" / f"{identifier}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(service.repo.read(info["object"]))
        scripts[identifier] = {**info, "path": str(path)}
    return skills, scripts


def run_agent(service, agent, snapshot, workspace, checkpoint, progress, active):
    """No case targets, reference predictions, or GT are accepted by this function."""
    from mkb.agents._utils import run_async_sync
    from mkb.agents.projection import _run_projection_async
    from mkb.agents.projection_reviewer import _run_review_async
    from mkb.agents.runtime import AgentRuntime
    from .scope import ScopedDatabase, ScopedObjects
    database = ScopedDatabase(service.owner.database, project_id=uuid.UUID(workspace["project_id"]),
        frame_id=uuid.UUID(workspace["frame_id"]), space_id=uuid.UUID(workspace["space_id"]),
        asset_ids=[uuid.UUID(v) for v in workspace["asset_ids"]],
        processed_ids=[uuid.UUID(v) for v in workspace["processed_ids"]], active=active, fence=active)
    runtime = AgentRuntime(database, ScopedObjects(service.owner.object_store, map(tuple, workspace["object_keys"]), active))
    with TemporaryDirectory(prefix="mkb-bench-") as temporary:
        skills, scripts = _freeze_dependencies(service, snapshot, Path(temporary))
        with frozen_execution(model=agent["model"], timeout_seconds=agent["timeout_seconds"], skills=skills, scripts=scripts, **snapshot["execution"]):
            result = run_async_sync(_run_projection_async(uuid.UUID(workspace["space_id"]),
                project_id=uuid.UUID(workspace["project_id"]), source_type="markdown", model=agent["model"],
                runtime=runtime, progress_callback=progress))
            initial = checkpoint("initial", result)
            if initial["status"] != "NOT_RELEVANT" and agent["mode"] == "initial_and_postprocess":
                # The existing reviewer records script-only and agent-backed stages.
                for processor in snapshot["definition"]["post_processors"]:
                    if not processor.get("enabled", True):
                        continue
                    result = run_async_sync(_run_review_async(uuid.UUID(workspace["space_id"]), uuid.UUID(workspace["project_id"]),
                        reviewer_id=processor["id"], model=agent["model"], runtime=runtime, progress_callback=progress))
                    checkpoint("post:" + processor["id"], result)
            return checkpoint("final", result)


def read_prediction(service, workspace, result, field="templates"):
    from mkb.db.models import Projection
    with service.owner.database.session() as session:
        rows = session.query(Projection).filter_by(frame_id=uuid.UUID(workspace["frame_id"]),
            space_id=uuid.UUID(workspace["space_id"])).filter(Projection.deleted_at.is_(None), Projection.superseded_by_id.is_(None)).all()
        records = [{"projection_id": str(p.projection_id), "status": p.status.value, "data": copy.deepcopy(p.data),
                    "agent_notes": p.agent_notes, "review_notes": p.review_notes} for p in rows]
    completed = [r for r in records if r["status"] in ("COMPLETED", "REVIEWED")]
    if str(result.get("status", "")).lower() in ("error", "failed", "unknown"):
        raise RuntimeError("Agent stage failed: " + str(result.get("message", result.get("status")))[:300])
    if not completed and not any(r["status"] == "NOT_RELEVANT" for r in records):
        raise RuntimeError("Agent did not save a completed or NOT_RELEVANT projection")
    items = []
    for record in completed:
        data = record["data"]
        if not isinstance(data, dict) or not isinstance(data.get(field), list):
            raise RuntimeError(f"Projection lacks {field} array; incompatible Space schema")
        if not all(isinstance(row, dict) for row in data[field]):
            raise RuntimeError(f"Invalid {field} record")
        items.extend(data[field])
    return {"status": "COMPLETED" if completed else "NOT_RELEVANT", field: items,
            **({"diagnostics": diagnostics(items)} if field == "measurements" else {}),
            "projections": records, "agent_result": result}


def _latest(service, run_id):
    latest = {}
    for row in service.repo.list("bench_infer_cases", parent=run_id, limit=10000):
        old = latest.get(row["payload"]["case_id"])
        if old is None or row["payload"]["attempt_no"] > old["payload"]["attempt_no"]:
            latest[row["payload"]["case_id"]] = row
    return latest


def retry(service, row, case_ids):
    failed = {key for key, value in _latest(service, row["id"]).items() if value["state"] != "COMPLETED"}
    all_ids = {c["case_id"] for c in service._published(row["payload"]["version_id"])["manifest"]["cases"]}
    failed |= all_ids - set(_latest(service, row["id"]))
    selected = set(case_ids) if case_ids is not None else failed
    if not selected or not selected <= failed:
        raise ValidationError("Retry may only select failed/interrupted/not-started cases")
    payload = {**row["payload"], "retry_case_ids": sorted(selected), "generation": str(uuid.uuid4())}
    payload.pop("job_id", None)
    return view(service.repo.change("bench_infer_runs", row, payload=payload, state="QUEUED"))


def execute(service, run_id, callback=None):
    from mkb.db.models import Space
    row = service.repo.get("bench_infer_runs", run_id)
    if row["state"] != "QUEUED":
        raise ConflictError("Inference is not queued")
    generation = str(uuid.uuid4())
    payload = {**row["payload"], "generation": generation}
    snapshot, agent = payload["space_snapshot"], payload["agent"]
    if digest({"agent": agent, "space": snapshot}) != payload["agent_sha256"]:
        raise ConflictError("Frozen agent snapshot integrity check failed")
    code_root = Path(__file__).parents[1]
    if any(hashlib.sha256((code_root / name).read_bytes()).hexdigest() != sha for name, sha in snapshot["code_hashes"].items()):
        raise ConflictError("Agent code changed after this run was queued; create a new inference run")
    if "validation_space_id" not in payload:
        space_id = uuid.uuid4()
        definition = copy.deepcopy(snapshot["definition"])
        definition["name"] = "__bench__" + run_id
        for processor in definition["post_processors"]:
            processor.pop("original_tool_groups", None)
        with service.owner.database.transaction() as session:
            session.add(Space(space_id=space_id, **definition))
        payload["validation_space_id"] = str(space_id)
    row = service._claim_run("bench_infer_runs", row, generation=generation,
                             validation_space_id=payload["validation_space_id"])
    payload = row["payload"]

    def active(transaction_session=None):
        if transaction_session is None:
            current = service.repo.get("bench_infer_runs", run_id)
        else:
            from sqlalchemy import select
            from .repository import TABLES
            table = TABLES["bench_infer_runs"]
            current = transaction_session.connection().execute(select(table).where(table.c.id == run_id).with_for_update()).mappings().one()
            # Serialize commits against both Bench cancellation and the global Jobs panel.
            job_id = current["payload"].get("job_id")
            if job_id:
                from mkb.db.models import BackgroundJob
                job = transaction_session.connection().execute(select(BackgroundJob.__table__).where(
                    BackgroundJob.job_id == uuid.UUID(job_id)).with_for_update()).mappings().first()
                if job and (job["cancel_requested"] or job["status"] in ("CANCELLED", "CANCELLING", "INTERRUPTED")):
                    from mkb.agents._utils import JobCancelled
                    raise JobCancelled()
        if current["state"] == "CANCELLED":
            from mkb.agents._utils import JobCancelled
            raise JobCancelled()
        if current["state"] != "RUNNING" or current["payload"].get("generation") != generation:
            raise InterruptedError("Bench run was cancelled, interrupted or replaced")

    version = service._published(payload["version_id"])
    field = table(version["manifest"])
    latest = _latest(service, run_id)
    selected = set(payload.get("retry_case_ids", [c["case_id"] for c in version["manifest"]["cases"]]))
    current_case = None
    try:
        for case in version["manifest"]["cases"]:
            if case["case_id"] not in selected:
                continue
            active()
            previous = latest.get(case["case_id"])
            if previous and previous["state"] == "COMPLETED":
                continue
            attempt = previous["payload"]["attempt_no"] + 1 if previous else 1
            current_case = service.repo.create("bench_infer_cases", {"case_id": case["case_id"],
                "attempt_no": attempt, "snapshots": []}, parent=run_id, slot=f"{case['case_id']}:{attempt}", state="RUNNING")
            try:
                workspace = create_workspace(service, run_id, case, attempt, snapshot)
                current_case = service.repo.change("bench_infer_cases", current_case, payload={**current_case["payload"], **workspace})

                def progress(event):
                    active()
                    service._emit(run_id, "bench_infer_runs", callback, event.get("message", "Running case"),
                                  case_id=case["case_id"], project_id=workspace["project_id"],
                                  attempt_no=attempt, agent_stage=event.get("stage"))

                def checkpoint(stage, result):
                    nonlocal current_case
                    progress({"message": f"{case['case_id']} · {stage}"})
                    prediction = read_prediction(service, workspace, result, field)
                    item = {"stage": stage, "object": service.repo.put_json(prediction)}
                    current_case = service.repo.change("bench_infer_cases", current_case,
                        payload={**current_case["payload"], "snapshots": current_case["payload"]["snapshots"] + [item]},
                        guard=("bench_infer_runs", run_id, ("RUNNING",)))
                    return prediction

                with trace_scope(bench_run_id=run_id, case_id=case["case_id"], attempt_no=attempt,
                                 project_ids=[workspace["project_id"]], space_id=workspace["space_id"]):
                    client = service.inference_client or run_agent
                    client(service, agent, snapshot, workspace, checkpoint, progress, active)
                active()
                if not any(s["stage"] == "final" for s in current_case["payload"]["snapshots"]):
                    raise RuntimeError("Inference did not publish a final checkpoint")
                current_case = service.repo.change("bench_infer_cases", current_case, state="COMPLETED",
                    guard=("bench_infer_runs", run_id, ("RUNNING",)))
            except Exception as exc:
                active()
                current_case = service.repo.change("bench_infer_cases", current_case, state="FAILED",
                    payload={**current_case["payload"], "error": f"{type(exc).__name__}: {exc}"[:500]})
            current_case = None
        active()
        latest = _latest(service, run_id)
        bundle_ids = {}
        for stage in ("initial", "final"):
            predictions = []
            for case in version["manifest"]["cases"]:
                saved = latest.get(case["case_id"])
                record = saved["payload"] if saved else {}
                item = next((s for s in record.get("snapshots", []) if s["stage"] == stage), None)
                # A failed later postprocessor must not erase a valid initial snapshot.
                valid = item and (stage == "initial" or saved["state"] == "COMPLETED")
                data = service.repo.read_json(item["object"]) if valid else {"status": "FAILED", field: []}
                predictions.append({"case_id": case["case_id"], "status": data["status"], field: data[field],
                    "error": None if valid else record.get("error", "No completed attempt"),
                    "provenance": {"infer_case_id": saved["id"] if saved else None, "attempt_no": record.get("attempt_no"),
                                   "project_id": record.get("project_id"), "snapshot": item}})
            result = service.import_bundle(payload["version_id"], {"version_id": payload["version_id"], "stage": stage,
                "source_label": f"{agent['model']} · {stage}", "infer_run_id": run_id, "predictions": predictions})
            bundle_ids[stage] = result["id"]
        active()
        done = sum(r["state"] == "COMPLETED" for r in latest.values())
        state = "COMPLETED" if done == len(version["manifest"]["cases"]) else "PARTIAL"
        result = service._set_state("bench_infer_runs", run_id, "EVALUATING" if agent["evaluate_after"] else state,
                                    bundle_ids=bundle_ids, completed_cases=done)
        if agent["evaluate_after"]:
            # Same worker, independent persisted EvalRun; GT is only opened by evaluation.
            evaluations = [service.create_eval(b, agent.get("eval_spec"))["id"] for b in bundle_ids.values()]
            service._set_state("bench_infer_runs", run_id, "EVALUATING", eval_run_ids=evaluations)
            for identifier in evaluations:
                service._emit(run_id, "bench_infer_runs", callback, "Evaluating inference bundle")
                service.evaluate(identifier, callback)
            result = service._set_state("bench_infer_runs", run_id, state)
        return result
    except BaseException as exc:
        state = "CANCELLED" if type(exc).__name__ in ("JobCancelled", "CancelledError") else "INTERRUPTED" if isinstance(exc, InterruptedError) else "FAILED"
        if current_case and current_case["state"] == "RUNNING":
            try:
                service.repo.change("bench_infer_cases", current_case, state=state)
            except ConflictError:
                pass
        current = service.repo.get("bench_infer_runs", run_id)
        if current["state"] in ("RUNNING", "EVALUATING") and current["payload"].get("generation") == generation:
            service.repo.change("bench_infer_runs", current, state=state,
                payload={**current["payload"], "error": f"{type(exc).__name__}: {exc}"[:500]})
        raise
