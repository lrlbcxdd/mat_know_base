"""Benchmark application service shared by CLI, SDK and Web."""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from pathlib import Path

from mkb.exceptions import ConflictError, NotFoundError, ValidationError

from . import ionics, judge, scoring
from .ionics import scoring as ionic_scoring
from .models import AgentSpec, Bundle, EvalSpec, Manifest, canonical, digest
from .repository import Repository


def view(row):
    payload = copy.deepcopy(row["payload"])
    manifest = payload.get("manifest")
    if manifest and ionics.table(manifest) == "measurements":
        payload["unit_counts"] = {case["case_id"]: len(ionic_scoring.units(case)) for case in manifest["cases"]}
    return {**payload, "id": row["id"], "state": row["state"],
            "revision": row["revision"], "created_at": row["created_at"], "updated_at": row["updated_at"]}


class Benchmarks:
    def __init__(self, owner):
        self.owner = owner
        self.repo = Repository(owner.database, owner.object_store)
        self.judge_client = judge.JudgeClient()
        self.inference_client = None

    def initialize(self):
        self.repo.initialize()

    def create(self, name, description=""):
        if not name.strip():
            raise ValidationError("Benchmark name is required")
        return view(self.repo.create("benchmarks", {"name": name.strip(), "description": description}, state="ACTIVE"))

    def list(self, include_archived=False):
        from .curation import visible
        return [view(r) for r in visible(self.repo.list("benchmarks"), include_archived)]

    def versions(self, benchmark_id, include_archived=False):
        from .curation import visible
        self.repo.get("benchmarks", benchmark_id)
        return [view(r) for r in visible(self.repo.list("bench_versions", parent=benchmark_id), include_archived)]

    def create_version(self, benchmark_id, manifest):
        self.repo.get("benchmarks", benchmark_id)
        data = Manifest.model_validate(manifest).model_dump()
        versions = self.versions(benchmark_id, include_archived=True)
        number = max((v["version"] for v in versions), default=0) + 1
        return view(self.repo.create("bench_versions", {"benchmark_id": benchmark_id,
            "version": number, "manifest": data}, parent=benchmark_id, slot=str(number)))

    def version(self, identifier):
        return view(self.repo.get("bench_versions", identifier))

    def update_version(self, identifier, manifest, revision):
        row = self.repo.get("bench_versions", identifier)
        if row["state"] != "DRAFT" or row["revision"] != revision:
            raise ConflictError("Only the current draft revision can be edited")
        data = {**row["payload"], "manifest": Manifest.model_validate(manifest).model_dump()}
        return view(self.repo.change("bench_versions", row, payload=data))

    def validate_version(self, identifier):
        version = self.version(identifier)
        manifest = Manifest.model_validate(version["manifest"])
        errors, warnings = [], []
        for case in manifest.cases:
            if case.documents and not any(d.kind != "resource" and d.media_type in ("text/markdown", "text/plain") for d in case.documents):
                errors.append(f"{case.case_id}: no prepared text document")
            if not case.documents:
                (warnings if manifest.evaluation_only else errors).append(f"{case.case_id}: no frozen documents")
            for doc in case.documents:
                try:
                    self.repo.read(doc.object.model_dump())
                except Exception:
                    errors.append(f"{case.case_id}: unavailable/corrupt document {doc.name}")
        return {"valid": not errors, "errors": errors, "warnings": warnings,
                "case_count": len(manifest.cases), "rule_cases": sum(c.method != "llm_judge" for c in manifest.cases),
                "judge_cases": sum(c.method == "llm_judge" for c in manifest.cases),
                "answer_units": sum(len(ionic_scoring.units(c.model_dump())) if c.method == ionics.METHOD
                                    else sum(len(t.count_unit_ids) for t in c.targets) for c in manifest.cases),
                "can_infer": not errors and all(c.documents for c in manifest.cases) and not manifest.evaluation_only}

    def publish(self, identifier):
        row = self.repo.get("bench_versions", identifier)
        if row["state"] != "DRAFT":
            raise ConflictError("Version is already published")
        check = self.validate_version(identifier)
        if not check["valid"]:
            raise ValidationError("; ".join(check["errors"]))
        payload = {**row["payload"], "manifest_sha256": digest(row["payload"]["manifest"])}
        return view(self.repo.change("bench_versions", row, payload=payload, state="PUBLISHED"))

    def add_document(self, data: bytes):
        if not data or len(data) > 100 * 1024 * 1024:
            raise ValidationError("Document must be nonempty and at most 100 MiB")
        return self.repo.put(data)

    def _published(self, identifier):
        version = self.version(identifier)
        if version["state"] != "PUBLISHED":
            raise ConflictError("Publish the benchmark version before running it")
        if digest(version["manifest"]) != version["manifest_sha256"]:
            raise ConflictError("Published benchmark was modified")
        return version

    def freeze_project(self, project_id):
        from .sources import freeze_project
        return freeze_project(self, project_id)

    def import_bundle(self, version_id, data):
        version = self._published(version_id)
        bundle = Bundle.model_validate(data)
        expected = {c["case_id"] for c in version["manifest"]["cases"]}
        if bundle.version_id != version_id or {p.case_id for p in bundle.predictions} != expected:
            raise ValidationError("Result bundle case IDs/version differ from the benchmark")
        raw = bundle.model_dump()
        table = ionics.table(version["manifest"])
        if any(table not in pred for pred in raw["predictions"]):
            raise ValidationError(f"Expected {table} for this benchmark")
        return view(self.repo.create("bench_prediction_bundles", {"version_id": version_id,
            "stage": bundle.stage, "source_label": bundle.source_label, "infer_run_id": bundle.infer_run_id,
            "object": self.repo.put_json(raw), "sha256": digest(raw)}, parent=version_id, state="COMPLETED"))

    def bundles(self, version_id, include_archived=False):
        from .curation import visible
        return [view(r) for r in visible(self.repo.list("bench_prediction_bundles", parent=version_id), include_archived)]

    def archive(self, kind, identifier, archived=True, reason=""):
        from .curation import archive
        return view(archive(self, kind, identifier, archived, reason))

    def configure_presentation(self, version_id, specification):
        from .curation import configure_presentation
        return view(configure_presentation(self, version_id, specification))

    def bundle(self, identifier):
        row = view(self.repo.get("bench_prediction_bundles", identifier))
        data = self.repo.read_json(row["object"])
        if digest(data) != row["sha256"]:
            raise ConflictError("Result bundle integrity check failed")
        return {**row, "data": data}

    def _judge_key(self, data, spec):
        thinking = spec.get("thinking", "disabled")
        signature = {"payload": data, "prompt": judge.SYSTEM_PROMPT,
                     "model": spec["model"], "temperature": spec["temperature"] if thinking == "disabled" else None,
                     "max_tokens": spec["max_tokens"], "thinking": thinking, "schema": "judge_v2"}
        if thinking == "enabled":
            signature["reasoning_effort"] = spec.get("reasoning_effort", "high")
        return digest(signature)

    def register_judge_cache(self, case, templates, raw_response, spec=None):
        """Explicit local migration of verified historical responses, not an HTTP input."""
        spec = EvalSpec.model_validate(spec or {}).model_dump()
        data = judge.payload(case, templates)
        decision = judge.parse_response(data, raw_response)
        key = self._judge_key(data, spec)
        return self.repo.create("bench_eval_cases", {"case_id": case["case_id"], "judge_key": key,
            "judge_input": self.repo.put_json(data), "raw_response": self.repo.put_json(raw_response),
            "decision": self.repo.put_json(decision), "cache_origin": "imported_historical_response"},
            parent=str(uuid.UUID(int=0)), state="COMPLETED")

    def create_eval(self, bundle_id, spec=None, request_key=None):
        bundle = self.bundle(bundle_id)
        version = self._published(bundle["version_id"])
        specification = EvalSpec.model_validate(spec or {}).model_dump()
        snapshot = {**specification, "system_prompt": judge.SYSTEM_PROMPT,
                    "judge_contract_hash": hashlib.sha256(Path(judge.__file__).read_bytes()).hexdigest(),
                    "scorer_hash": hashlib.sha256(Path(scoring.__file__).read_bytes()).hexdigest()}
        if ionics.table(version["manifest"]) == "measurements":
            snapshot = {"scorer_version": ionics.METHOD, "scorer_hash": ionics.scorer_hash()}
        return self._new_run("bench_eval_runs", {"bundle_id": bundle_id, "version_id": bundle["version_id"],
            "spec": snapshot, "spec_sha256": digest(snapshot)}, bundle["version_id"], request_key)

    def _new_run(self, kind, payload, parent, request_key):
        key = str(request_key or uuid.uuid4())
        existing = [r for r in self.repo.list(kind, parent=parent) if r["slot"] == key]
        if existing:
            if any(existing[0]["payload"].get(k) != v for k, v in payload.items()):
                raise ConflictError("Idempotency key already used for a different run")
            return view(existing[0])
        try:
            return view(self.repo.create(kind, payload, parent=parent, slot=key, state="QUEUED"))
        except ConflictError:
            existing = [r for r in self.repo.list(kind, parent=parent) if r["slot"] == key]
            if existing:
                if any(existing[0]["payload"].get(k) != v for k, v in payload.items()):
                    raise ConflictError("Idempotency key already used for a different run")
                return view(existing[0])
            raise

    def attach_job(self, kind, identifier, job_id):
        for _ in range(5):
            row = self.repo.get(kind, identifier)
            if row["payload"].get("job_id") == job_id:
                return view(row)
            try:
                return view(self.repo.change(kind, row, payload={**row["payload"], "job_id": job_id}))
            except ConflictError:
                continue
        raise ConflictError("Could not attach job to run")

    def _claim_run(self, kind, row, **values):
        """Claim exactly once, tolerating concurrent attachment of its Job ID."""
        for _ in range(5):
            if row["state"] != "QUEUED":
                raise ConflictError("Run is no longer queued")
            try:
                return self.repo.change(kind, row, state="RUNNING", payload={**row["payload"], **values})
            except ConflictError:
                row = self.repo.get(kind, row["id"])
        raise ConflictError("Could not claim benchmark run")

    def _emit(self, run_id, kind, callback, message, **payload):
        row = self.repo.get(kind, run_id)
        if row["state"] == "CANCELLED":
            from mkb.agents._utils import JobCancelled
            raise JobCancelled()
        if row["state"] == "INTERRUPTED":
            raise InterruptedError("Run is no longer active")
        if callback:
            callback({"message": message, "stage": "bench", "payload": {"run_id": run_id, **payload}})

    def _set_state(self, kind, identifier, state, **values):
        for _ in range(5):
            row = self.repo.get(kind, identifier)
            if row["state"] in ("CANCELLED", "INTERRUPTED") and row["state"] != state:
                raise InterruptedError("Run has already been stopped")
            try:
                return view(self.repo.change(kind, row, state=state, payload={**row["payload"], **values}))
            except ConflictError:
                continue
        raise ConflictError("Could not update benchmark run state")

    def cancel(self, kind, identifier):
        table = "bench_infer_runs" if kind == "infer" else "bench_eval_runs"
        row = self.repo.get(table, identifier)
        if row["state"] not in ("QUEUED", "RUNNING", "EVALUATING"):
            raise ConflictError("Run is not active")
        self.repo.change(table, row, state="CANCELLED")
        if kind == "infer":
            for evaluation in row["payload"].get("eval_run_ids", []):
                if self.repo.get("bench_eval_runs", evaluation)["state"] in ("QUEUED", "RUNNING"):
                    self.cancel("eval", evaluation)
        for child in self.repo.list("bench_infer_cases" if kind == "infer" else "bench_eval_cases", parent=identifier):
            if child["state"] == "RUNNING":
                try:
                    self.repo.change("bench_infer_cases" if kind == "infer" else "bench_eval_cases", child, state="CANCELLED")
                except ConflictError:
                    pass
        return row["payload"].get("job_id")

    def compare(self, left_id, right_id):
        left, right = self.eval_run(left_id), self.eval_run(right_id)
        if left["version_id"] != right["version_id"]:
            raise ValidationError("Comparison requires the same frozen benchmark version")
        if left["spec"].get("scorer_version") == ionics.METHOD:
            if left["spec"] != right["spec"]:
                raise ValidationError("Comparison requires the same ionic scorer")
        elif (any(left["spec"][key] != right["spec"][key] for key in ("scorer_hash", "judge_contract_hash", "system_prompt"))
                or self._judge_key({}, left["spec"]) != self._judge_key({}, right["spec"])):
            raise ValidationError("Comparison requires the same scorer, Judge model, prompt and generation settings")
        a, b = {c["case_id"]: c for c in left["cases"]}, {c["case_id"]: c for c in right["cases"]}
        return {"left": left, "right": right, "cases": [{"case_id": c["case_id"],
            "title": c["title"], "left": a.get(c["case_id"], {}).get("score"),
            "right": b.get(c["case_id"], {}).get("score")} for c in self.version(left["version_id"])["manifest"]["cases"]]}

    def evaluate(self, run_id, progress_callback=None):
        row = self.repo.get("bench_eval_runs", run_id)
        if row["state"] != "QUEUED":
            raise ConflictError("Evaluation is not queued; create a new evaluation to re-score")
        specification = row["payload"]["spec"]
        if specification.get("scorer_version") == ionics.METHOD:
            if specification["scorer_hash"] != ionics.scorer_hash():
                raise ConflictError("Ionic scoring changed since queuing")
        elif (specification["scorer_hash"] != hashlib.sha256(Path(scoring.__file__).read_bytes()).hexdigest()
                or specification["judge_contract_hash"] != hashlib.sha256(Path(judge.__file__).read_bytes()).hexdigest()):
            raise ConflictError("Scoring code changed after this evaluation was queued; create a new evaluation")
        row = self._claim_run("bench_eval_runs", row)
        run = row["payload"]
        version = self._published(run["version_id"])
        bundle = self.bundle(run["bundle_id"])["data"]
        predictions = {p["case_id"]: p for p in bundle["predictions"]}
        results = []
        calls = reused = 0
        pending_row = pending_result = None
        try:
            for case in version["manifest"]["cases"]:
                self._emit(run_id, "bench_eval_runs", progress_callback, f"Evaluating {case['case_id']}", case_id=case["case_id"])
                prediction = predictions[case["case_id"]]
                result = {"case_id": case["case_id"], "method": case["method"], "prediction": prediction,
                          "score": None, "cached": False, "status": "RUNNING"}
                result_row = self.repo.create("bench_eval_cases", result, parent=run_id, slot=case["case_id"], state="RUNNING")
                pending_row, pending_result = result_row, result
                try:
                    if case["method"] == ionics.METHOD:
                        score = ionic_scoring.score(case, prediction)
                    elif prediction["status"] not in ("COMPLETED", "NOT_RELEVANT"):
                        count = sum(len(t["count_unit_ids"]) for t in case["targets"])
                        score = scoring.finish(dict(tp=0, fp=0, fn=count, gold_count=count, matched=[],
                            missing=[u for t in case["targets"] for u in t["count_unit_ids"]], extra=[], ignored=[],
                            unresolved=0, status="INFER_FAILED"))
                    elif case["method"] == "rule_backbone":
                        score = scoring.rule_score(case, prediction["templates"])
                    else:
                        data = judge.payload(case, prediction["templates"])
                        key = self._judge_key(data, run["spec"])
                        cached = self.repo.cached_judge(key) if run["spec"]["reuse_judge"] else None
                        result.update(judge_key=key, judge_input=self.repo.put_json(data))
                        from mkb.agent_traces import TraceRecorder
                        recorder = TraceRecorder(app_name="bench_judge", agent_name="Bench Judge", session_id=run_id,
                            message="Judge complete templates against frozen GT", source="judge", event_format="progress",
                            context={"eval_run_id": run_id, "case_id": case["case_id"], "stage": "bench_judge"})
                        result["trace_id"] = recorder.trace_id
                        try:
                            recorder.record_progress({"stage": "judge_request", "payload": data})
                            if cached:
                                original = cached["payload"]
                                raw = self.repo.read_json(original["raw_response"])
                                result.update(cached=True, raw_response=original["raw_response"], cache_source=cached["id"])
                                reused += 1
                            else:
                                calls += 1
                                from mkb.trace_context import trace_scope
                                recorder.annotate(cost_recording="requests_v1")
                                with trace_scope(trace_id=recorder.trace_id, eval_run_id=run_id,
                                                 case_id=case["case_id"], stage="bench_judge"):
                                    raw = self.judge_client(data, run["spec"])
                                result["raw_response"] = self.repo.put_json(raw)
                            recorder.record_progress({"stage": "judge_response", "payload": raw, "cached": bool(cached)})
                            decision = judge.parse_response(data, raw)
                            result["decision"] = self.repo.put_json(decision)
                            result["usage"] = raw.get("usage")
                            score = scoring.judge_score(case, prediction["templates"], decision)
                            recorder.finish(score["status"], output={"score": score, "cached": bool(cached)})
                        except BaseException as exc:
                            recorder.finish("FAILED", error=f"{type(exc).__name__}: {exc}"[:500])
                            raise
                    result.update(score=score, status=score["status"])
                except Exception as exc:
                    result.update(status="INVALID_JUDGE_OUTPUT" if case["method"] == "llm_judge" else "FAILED",
                                  error=f"{type(exc).__name__}: {exc}"[:500])
                self._emit(run_id, "bench_eval_runs", progress_callback, f"Scored {case['case_id']}", case_id=case["case_id"])
                self.repo.change("bench_eval_cases", result_row, payload=result,
                                 state="COMPLETED" if result["status"] in ("COMPLETED", "INFER_FAILED") else result["status"],
                                 guard=("bench_eval_runs", run_id, ("RUNNING",)))
                results.append(result)
                pending_row = pending_result = None
            cases = version["manifest"]["cases"]
            summary = (ionic_scoring.summarize(results, cases) if cases[0]["method"] == ionics.METHOD
                       else scoring.summarize(results, len(cases)))
            state = "COMPLETED" if summary["official"] else "NEEDS_REVIEW"
            return self._set_state("bench_eval_runs", run_id, state, summary=summary, api_calls=calls, cached_cases=reused)
        except BaseException as exc:
            state = "CANCELLED" if type(exc).__name__ in ("JobCancelled", "CancelledError") else "INTERRUPTED" if isinstance(exc, InterruptedError) else "FAILED"
            current = self.repo.get("bench_eval_runs", run_id)
            if pending_row is not None:
                child = self.repo.get("bench_eval_cases", pending_row["id"])
                # Retain a late raw response for audit, but never publish a late score.
                if child["state"] != "COMPLETED":
                    try:
                        self.repo.change("bench_eval_cases", child, state=state,
                            payload={**pending_result, "score": None, "status": state})
                    except ConflictError:
                        pass
            if current["state"] == "RUNNING":
                self._set_state("bench_eval_runs", run_id, state, error=f"{type(exc).__name__}: {exc}"[:500])
            for child in self.repo.list("bench_eval_cases", parent=run_id):
                if child["state"] == "RUNNING":
                    try:
                        self.repo.change("bench_eval_cases", child, state=state)
                    except ConflictError:
                        pass
            raise

    def eval_run(self, identifier):
        result = self._run_view("bench_eval_runs", self.repo.get("bench_eval_runs", identifier))
        result["cases"] = [view(r) for r in reversed(self.repo.list("bench_eval_cases", parent=identifier))]
        return result

    def eval_runs(self, version_id, include_archived=False):
        from .curation import visible
        return [self._run_view("bench_eval_runs", r) for r in visible(self.repo.list("bench_eval_runs", parent=version_id), include_archived)]

    def _run_view(self, kind, row):
        job_id = row["payload"].get("job_id")
        getter = getattr(self.owner.jobs, "get", None)
        if row["state"] in ("QUEUED", "RUNNING", "EVALUATING") and job_id and callable(getter):
            job = getter(job_id)
            if job is not None and (job.cancel_requested or job.status in ("CANCELLED", "INTERRUPTED", "FAILED")):
                state = "CANCELLED" if job.cancel_requested or job.status == "CANCELLED" else job.status
                try:
                    row = self.repo.change(kind, row, state=state)
                except ConflictError:
                    row = self.repo.get(kind, row["id"])
        result = view(row)
        if kind == "bench_infer_runs":
            # Derive live progress from the latest durable attempt of each case.
            # The final payload count is only written after the whole run ends.
            latest = {}
            for child in self.repo.list("bench_infer_cases", parent=row["id"], limit=10000):
                payload = child["payload"]
                old = latest.get(payload["case_id"])
                if old is None or payload["attempt_no"] > old["payload"]["attempt_no"]:
                    latest[payload["case_id"]] = child
            result["completed_cases"] = sum(child["state"] == "COMPLETED" for child in latest.values())
        return result

    def case_result(self, eval_id, case_id):
        run = self.eval_run(eval_id)
        result = next((c for c in run["cases"] if c["case_id"] == case_id), None)
        if result is None:
            raise NotFoundError("Case result not found")
        case = next(c for c in self.version(run["version_id"])["manifest"]["cases"] if c["case_id"] == case_id)
        for key in ("judge_input", "raw_response", "decision"):
            if key in result:
                result[key] = self.repo.read_json(result[key])
        return {"case": case, "result": result}

    def infer_runs(self, version_id, include_archived=False):
        from .curation import linked_inference, visible
        rows = visible(self.repo.list("bench_infer_runs", parent=version_id), include_archived)
        return [self._run_view("bench_infer_runs", r) for r in linked_inference(self, version_id, rows)]

    def create_infer(self, version_id, agent, request_key=None):
        version = self._published(version_id)
        check = self.validate_version(version_id)
        if not check["can_infer"]:
            raise ValidationError("Inference requires all frozen document objects")
        from .inference import snapshot_space
        spec = AgentSpec.model_validate(agent).model_dump()
        space = snapshot_space(self.owner, spec)
        schema = space["definition"]["extraction_schema"]
        if ionics.table(version["manifest"]) not in schema.get("properties", schema):
            raise ValidationError("Space schema does not match this benchmark")
        return self._new_run("bench_infer_runs", {"version_id": version_id, "agent": spec,
            "space_snapshot": space, "agent_sha256": digest({"agent": spec, "space": space})}, version_id, request_key)

    def infer(self, run_id, progress_callback=None):
        from .inference import execute
        return execute(self, run_id, progress_callback)

    def infer_run(self, identifier):
        result = self._run_view("bench_infer_runs", self.repo.get("bench_infer_runs", identifier))
        result["cases"] = [view(r) for r in reversed(self.repo.list("bench_infer_cases", parent=identifier))]
        for item in result["cases"]:
            item["snapshots"] = [{**s, "data": self.repo.read_json(s["object"])} for s in item.get("snapshots", [])]
        return result

    def retry_infer(self, identifier, case_ids=None):
        row = self.repo.get("bench_infer_runs", identifier)
        if row["state"] not in ("FAILED", "PARTIAL", "CANCELLED", "INTERRUPTED"):
            raise ConflictError("Only failed/interrupted inference can be resumed")
        from .inference import retry
        return retry(self, row, case_ids)

    def recover_interrupted(self):
        count = 0
        for kind in ("bench_infer_runs", "bench_eval_runs"):
            for row in self.repo.list(kind):
                if row["state"] in ("QUEUED", "RUNNING", "EVALUATING"):
                    self.repo.change(kind, row, state="INTERRUPTED")
                    child_kind = "bench_infer_cases" if kind == "bench_infer_runs" else "bench_eval_cases"
                    for child in self.repo.list(child_kind, parent=row["id"]):
                        if child["state"] == "RUNNING":
                            self.repo.change(child_kind, child, state="INTERRUPTED")
                    count += 1
        return count

    def export(self, eval_id, format="json"):
        from .reports import export
        return export(self, eval_id, format)
