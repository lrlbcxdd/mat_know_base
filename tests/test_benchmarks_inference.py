"""Integration tests use only a dedicated, explicitly configured test database."""
import copy
import os
import uuid

import pytest
from sqlalchemy import create_engine, text, select, update
from sqlalchemy.engine import make_url

from mkb import KnowledgeBase, ValidationError
from mkb.benchmarks.scope import ScopedDatabase
from mkb.db.models import (Base, ResearchProject, ProjectGroup, Space, KnowledgeFrame, Asset,
    ProcessedAsset, ProjectAsset, Projection, ProjectionStatus, CustomSkill, PostProcessorScript, Feedback, BackgroundJob)


@pytest.fixture
def pg(tmp_path):
    url = os.environ.get("MKB_BENCH_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MKB_BENCH_TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    schema = "bench_test_" + uuid.uuid4().hex
    control = create_engine(url)
    with control.begin() as c:
        c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        c.execute(text(f'CREATE SCHEMA "{schema}"'))
        # Reproduce the migrated production enum, which has no PROCESSED value.
        c.execute(text(f"CREATE TYPE \"{schema}\".processing_status AS ENUM "
                       "('PENDING', 'STORED', 'EXTRACTED', 'GRAPHED', 'FAILED')"))
    scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema},public"}).render_as_string(hide_password=False)
    kb = KnowledgeBase.from_url(database_url=scoped_url, object_store_url=(tmp_path / "objects").as_uri())
    tables = [m.__table__ for m in (ResearchProject, ProjectGroup, Space, KnowledgeFrame, Asset,
        ProcessedAsset, ProjectAsset, Projection, CustomSkill, PostProcessorScript, Feedback, BackgroundJob)]
    Base.metadata.create_all(kb.database.engine, tables=tables)
    kb.benchmarks.initialize()
    try:
        yield kb
    finally:
        kb.close()
        with control.begin() as c:
            c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        control.dispose()


def setup_bench(pg):
    space_id, production_id = uuid.uuid4(), uuid.uuid4()
    with pg.database.transaction() as db:
        db.add(Space(space_id=space_id, name="Production", domain="test", purpose="freeform", version=1,
            extraction_schema={"type": "object", "properties": {"templates": {"type": "array"}}},
            system_prompt="Extract core templates", field_descriptions={}, review_allow_search=True,
            review_search_tools=["web"], review_trackable=True,
            post_processors=[{"id": "normalize", "name": "Normalize", "tool_groups": ["web", "reading"], "enabled": True}]))
        db.add(ResearchProject(project_id=production_id, label="Production", source_path="/production", file_count=0))
    bench = pg.benchmarks.create("test")
    obj = pg.benchmarks.add_document(b"# Paper\nThe synthesized sequence is AAA.")
    version = pg.benchmarks.create_version(bench["id"], {"cases": [
        {"case_id": identifier, "title": identifier, "method": "rule_backbone",
         "targets": [{"target_id": "core", "name": "core", "count_unit_ids": ["unit"], "backbone": "AAA"}],
         "documents": [{"name": "main.md", "object": obj}]} for identifier in ("C1", "C2")]})
    pg.benchmarks.publish(version["id"])
    return version, str(space_id), production_id


def fake_agents(monkeypatch, seen, fail_first=False):
    import mkb.agents.projection as initial
    import mkb.agents.projection_reviewer as review
    from mkb.agents.tools.projection import list_project_markdown_files
    from mkb.execution_context import current_execution

    async def extract(space_id, *, project_id, runtime, **kwargs):
        assert current_execution()["model"] == "test/model"
        listing = list_project_markdown_files(str(project_id), runtime=runtime)
        assert "error" not in listing
        with runtime.database.session() as db:
            assert len(db.query(ResearchProject).all()) == 1
            assert len(db.query(Space).all()) == 1
            frame = db.query(KnowledgeFrame).one()
            projection = Projection(projection_id=uuid.uuid4(), space_id=space_id, frame_id=frame.frame_id,
                status=ProjectionStatus.COMPLETED, space_version=1, source_type="markdown",
                data={"templates": [{"sequence": "AAA", "notes": "unchanged"}], "functional_modules": [{"sequence": "GGG"}]})
            db.add(projection); db.commit()
        seen.append(str(project_id))
        if fail_first and len(seen) == 1:
            raise RuntimeError("synthetic transient error")
        return {"status": "completed"}

    async def post(space_id, project_id, *, runtime, **kwargs):
        with runtime.database.session() as db:
            row = db.query(Projection).one()
            row.data = {"templates": [{"sequence": "AAA", "notes": "postprocessed"}]}
            row.status = ProjectionStatus.REVIEWED
            db.commit()
        return {"status": "completed"}
    monkeypatch.setattr(initial, "_run_projection_async", extract)
    monkeypatch.setattr(review, "_run_review_async", post)


def test_isolated_stages_bundles_and_default_visibility(pg, monkeypatch):
    from mkb.adapters.repositories import SQLAlchemyCollectionRepository, SQLAlchemyExtractionSchemaRepository, SQLAlchemyProjectionRepository
    version, space_id, production = setup_bench(pg)
    seen = []
    fake_agents(monkeypatch, seen)
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    assert run["space_snapshot"]["definition"]["post_processors"][0]["tool_groups"] == ["reading"]
    completed = pg.benchmarks.infer(run["id"])
    assert completed["state"] == "COMPLETED" and len(seen) == 2
    result = pg.benchmarks.infer_run(run["id"])
    assert len(result["cases"]) == 2
    assert [s["stage"] for s in result["cases"][0]["snapshots"]] == ["initial", "post:normalize", "final"]
    initial = pg.benchmarks.bundle(completed["bundle_ids"]["initial"])["data"]
    final = pg.benchmarks.bundle(completed["bundle_ids"]["final"])["data"]
    assert initial["predictions"][0]["templates"][0]["notes"] == "unchanged"
    assert final["predictions"][0]["templates"][0]["notes"] == "postprocessed"
    assert len(final["predictions"][0]["templates"]) == 1
    with pg.database.session() as db:
        assert {a.status.value for a in db.query(Asset).all()} == {"STORED"}
    assert [p.id for p in SQLAlchemyCollectionRepository(pg.database).list(limit=1)] == [production]
    assert len(SQLAlchemyExtractionSchemaRepository(pg.database).list()) == 1
    assert SQLAlchemyProjectionRepository(pg.database).list() == []
    with pg.database.session() as db:
        assert db.query(Space).filter_by(space_id=uuid.UUID(space_id)).one().review_allow_search is True
        assert db.query(ResearchProject).filter_by(project_id=production).one().label == "Production"


def test_retry_only_failed_fresh_project_preserves_completed(pg, monkeypatch):
    version, space_id, _ = setup_bench(pg)
    seen = []
    fake_agents(monkeypatch, seen, fail_first=True)
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    first = pg.benchmarks.infer(run["id"])
    assert first["state"] == "PARTIAL"
    before = pg.benchmarks.infer_run(run["id"])
    successful = next(c for c in before["cases"] if c["state"] == "COMPLETED")
    with pytest.raises(ValidationError):
        pg.benchmarks.retry_infer(run["id"], [successful["case_id"]])
    pg.benchmarks.retry_infer(run["id"])
    second = pg.benchmarks.infer(run["id"])
    assert second["state"] == "COMPLETED" and len(seen) == 3 and len(set(seen)) == 3
    after = pg.benchmarks.infer_run(run["id"])
    assert len(after["cases"]) == 3
    assert next(c for c in after["cases"] if c["id"] == successful["id"]) == successful
    assert len(pg.benchmarks.bundles(version["id"])) == 4


def test_job_attachment_race_preserves_inference_job_and_single_attempts(pg, monkeypatch):
    version, space_id, _ = setup_bench(pg)
    seen = []
    fake_agents(monkeypatch, seen)
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    original = pg.benchmarks.repo.change
    job_id = str(uuid.uuid4())
    raced = False

    def change(kind, row, **kwargs):
        nonlocal raced
        if kind == "bench_infer_runs" and kwargs.get("state") == "RUNNING" and not raced:
            raced = True
            pg.benchmarks.attach_job(kind, row["id"], job_id)
        return original(kind, row, **kwargs)

    monkeypatch.setattr(pg.benchmarks.repo, "change", change)
    result = pg.benchmarks.infer(run["id"])
    assert raced and result["state"] == "COMPLETED" and result["job_id"] == job_id
    assert len(seen) == 2 and len(pg.benchmarks.infer_run(run["id"])["cases"]) == 2


def test_combined_inference_freezes_and_uses_independent_judge_profile(pg, monkeypatch):
    version, space_id, _ = setup_bench(pg)
    fake_agents(monkeypatch, [])
    profile = {"model": "test/judge", "thinking": "enabled", "max_tokens": 8192}
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model",
        "evaluate_after": True, "eval_spec": profile})
    profile["model"] = "changed-after-submit"
    result = pg.benchmarks.infer(run["id"])
    assert result["state"] == "COMPLETED"
    for identifier in result["eval_run_ids"]:
        evaluation = pg.benchmarks.eval_run(identifier)
        assert evaluation["spec"]["model"] == "test/judge"
        assert evaluation["spec"]["thinking"] == "enabled" and evaluation["spec"]["max_tokens"] == 8192
        assert evaluation["summary"]["tp"] == 2


def test_scope_denies_cross_case_queries_raw_sql_bulk_and_writes(pg, monkeypatch):
    version, space_id, production = setup_bench(pg)
    seen = []
    fake_agents(monkeypatch, seen)
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    pg.benchmarks.infer(run["id"])
    case = pg.benchmarks.infer_run(run["id"])["cases"][0]
    scope = ScopedDatabase(pg.database, project_id=uuid.UUID(case["project_id"]), frame_id=uuid.UUID(case["frame_id"]),
        space_id=uuid.UUID(case["space_id"]), asset_ids=list(map(uuid.UUID, case["asset_ids"])),
        processed_ids=list(map(uuid.UUID, case["processed_ids"])), active=lambda: None)
    with scope.session() as db:
        assert db.get(ResearchProject, production) is None
        assert db.execute(select(ResearchProject.project_id)).scalars().all() == [uuid.UUID(case["project_id"])]
        assert db.query(ResearchProject).filter_by(project_id=production).count() == 0
    with pytest.raises(PermissionError), scope.session() as db:
        db.execute(text("select * from bench_versions"))
    with pytest.raises(PermissionError), scope.session() as db:
        db.query(Projection).update({Projection.data: {}})
    with pytest.raises(PermissionError), scope.session() as db:
        row = db.query(Projection).one(); row.frame_id = uuid.uuid4(); db.commit()
    with pytest.raises(PermissionError), scope.session() as db:
        row = db.query(ResearchProject).one(); row.label = "changed"; db.commit()


def test_cancel_blocks_late_agent_write_and_no_publication(pg, monkeypatch):
    version, space_id, _ = setup_bench(pg)
    import mkb.agents.projection as initial
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    async def extract(space_id, *, runtime, **kwargs):
        with runtime.database.session() as db:
            frame = db.query(KnowledgeFrame).one()
            pg.benchmarks.cancel("infer", run["id"])
            frame.content = {"late": True}
            db.commit()
    monkeypatch.setattr(initial, "_run_projection_async", extract)
    from mkb.agents._utils import JobCancelled
    with pytest.raises(JobCancelled):
        pg.benchmarks.infer(run["id"])
    assert pg.benchmarks.infer_run(run["id"])["state"] == "CANCELLED"
    assert pg.benchmarks.bundles(version["id"]) == []
    with pg.database.session() as db:
        assert db.query(KnowledgeFrame).one().content == {}


def test_live_completed_count_survives_cancel_before_final_bundles(pg, monkeypatch):
    import mkb.agents.projection as initial
    from mkb.agents._utils import JobCancelled
    version, space_id, _ = setup_bench(pg)
    seen = []
    fake_agents(monkeypatch, seen)
    extract = initial._run_projection_async
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})

    async def cancel_second(*args, **kwargs):
        if seen:
            assert pg.benchmarks.infer_run(run["id"])["completed_cases"] == 1
            assert pg.benchmarks.infer_runs(version["id"])[0]["completed_cases"] == 1
            pg.benchmarks.cancel("infer", run["id"])
            raise JobCancelled()
        return await extract(*args, **kwargs)

    monkeypatch.setattr(initial, "_run_projection_async", cancel_second)
    with pytest.raises(JobCancelled):
        pg.benchmarks.infer(run["id"])
    stopped = pg.benchmarks.infer_run(run["id"])
    assert stopped["state"] == "CANCELLED" and stopped["completed_cases"] == 1
    assert pg.benchmarks.bundles(version["id"]) == []


def test_real_adk_tool_loop_initial_review_and_eval_without_network(pg, monkeypatch, tmp_path):
    """Exercise the actual agents/tools/ADK runner, replacing only the model."""
    import json
    import re
    from pydantic import PrivateAttr
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from google.genai import types
    import mkb.agents.projection as initial
    import mkb.agents.projection_reviewer as reviewer

    monkeypatch.setenv("MKB_AGENT_TRACE_DIR", str(tmp_path / "traces"))
    requests = []

    class Scripted(BaseLlm):
        phase: str
        _step: int = PrivateAttr(default=0)
        _ids: dict = PrivateAttr(default_factory=dict)

        async def generate_content_async(self, llm_request, stream=False):
            serialized = llm_request.model_dump_json(exclude_none=True)
            assert "count_unit_ids" not in serialized
            requests.append(self.phase)
            last = llm_request.contents[-1]
            texts = " ".join(p.text or "" for c in llm_request.contents for p in c.parts or [])
            responses = [p.function_response for p in last.parts or [] if p.function_response]
            response = responses[0].response if responses else None
            if response:
                assert "error" not in response, response
            step = self._step; self._step += 1
            if self.phase == "initial":
                if step == 0:
                    self._ids["project"] = re.search(r"Extract structured data for project ([0-9a-f-]{36})", texts)[1]
                    self._ids["projection"] = re.search(r"The projection ID is ([0-9a-f-]{36})", texts)[1]
                    name, args = "list_project_markdown_files", {"project_id": self._ids["project"]}
                elif step == 1:
                    name, args = "read_project_markdown_file", {"asset_id": response["files"][0]["asset_id"]}
                elif step == 2:
                    assert "AAA" in json.dumps(response)
                    name, args = "save_projection", {"projection_id": self._ids["projection"], "data": {"templates": [{"sequence": "AAA", "template_name": "Core"}]}}
                else:
                    yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Completed")]))
                    return
            else:
                if step == 0:
                    name, args = "get_all_projections_for_review", {
                        "space_id": re.search(r"Review all projections for space ([0-9a-f-]{36})", texts)[1],
                        "project_id": re.search(r"and project ([0-9a-f-]{36})", texts)[1]}
                elif step == 1:
                    projection = response["projections"][0]
                    name, args = "save_reviewed_projection", {"winning_projection_id": projection["projection_id"],
                        "data": projection["data"], "review_notes": "Synthetic checked result"}
                else:
                    yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Reviewed")]))
                    return
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]))

    monkeypatch.setattr(initial, "create_llm", lambda *_: Scripted(model="synthetic", phase="initial"))
    monkeypatch.setattr(reviewer, "create_llm", lambda *_: Scripted(model="synthetic", phase="review"))
    version, space_id, _ = setup_bench(pg)
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model", "evaluate_after": True})
    result = pg.benchmarks.infer(run["id"])
    assert result["state"] == "COMPLETED", [c.get("error") for c in pg.benchmarks.infer_run(run["id"])["cases"]]
    assert len(result["eval_run_ids"]) == 2
    assert all(pg.benchmarks.eval_run(i)["summary"]["f1"] == 1 for i in result["eval_run_ids"])
    assert requests.count("initial") == 8 and requests.count("review") == 6
    traces = list((tmp_path / "traces").glob("*/metadata.json"))
    assert len(traces) == 6
    assert all(json.loads(p.read_text())["bench_run_id"] == run["id"] for p in traces)


def test_frozen_script_uses_captured_bytes_and_skips_agent(pg, monkeypatch, tmp_path):
    import mkb.agents.projection_reviewer as reviewer
    from mkb.config import settings
    monkeypatch.setattr(settings, "allow_uploaded_python", True)
    version, space_id, _ = setup_bench(pg)
    script_id = uuid.uuid4()
    script = tmp_path / "normalize.py"
    script.write_text("import json,sys\np=json.load(sys.stdin)\nprint(json.dumps({'run_agent':False,'patch':{'winning_projection_id':p['projections'][0]['projection_id'],'updates':[{'path':'templates[0].normalized_sequence','value':'AAA'}]}}))")
    with pg.database.transaction() as db:
        db.add(PostProcessorScript(script_id=script_id, name="Frozen script", filename="normalize.py", storage_path=str(script)))
        space = db.get(Space, uuid.UUID(space_id))
        space.post_processors = [{"id": "normalize", "name": "Normalize", "enabled": True, "script": {"script_id": str(script_id)}}]
    original_review = reviewer._run_review_async
    fake_agents(monkeypatch, [])
    monkeypatch.setattr(reviewer, "_run_review_async", original_review)
    monkeypatch.setattr(reviewer, "create_llm", lambda *_: pytest.fail("Script-only processor must not request a model"))
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    script.write_text("raise RuntimeError('mutated after snapshot')")
    result = pg.benchmarks.infer(run["id"])
    assert result["state"] == "COMPLETED", pg.benchmarks.infer_run(run["id"])
    records = pg.benchmarks.bundle(result["bundle_ids"]["final"])["data"]["predictions"]
    assert all(p["templates"][0]["normalized_sequence"] == "AAA" for p in records)


def test_freeze_project_verifies_registered_bundle_hash_and_resources(pg, tmp_path):
    import hashlib
    from mkb.db.models import ProcessingType, ProcessingStatus
    _, _, production = setup_bench(pg)
    root = tmp_path / "paper"; root.mkdir(); (root / "images").mkdir()
    content, image = b"# Body\nAAA", b"synthetic image bytes"
    (root / "body.md").write_bytes(content); (root / "images/figure.png").write_bytes(image)
    checksum = hashlib.sha256(content); checksum.update(b"images/figure.png"); checksum.update(hashlib.sha256(image).digest())
    asset_id = uuid.uuid4()
    with pg.database.transaction() as db:
        db.add(Asset(asset_id=asset_id, sha256="a" * 64, filename="source.pdf", mime_type="application/pdf", size_bytes=1,
            s3_bucket="raw", s3_key="unused", status=ProcessingStatus.STORED))
        db.add(ProjectAsset(project_id=production, asset_id=asset_id))
        db.add(ProcessedAsset(asset_id=asset_id, processing_type=ProcessingType.MARKDOWN, output_format="md",
            s3_bucket="processed", s3_key="unused/body.md", sha256=checksum.hexdigest(), size_bytes=len(content),
            raw_asset_hash="a" * 64, conversion_metadata={"local_dir": str(root), "primary_relpath": "body.md", "artifact_files": ["images/figure.png"]}))
    frozen = pg.benchmarks.freeze_project(production)
    assert len(frozen["documents"]) == 2
    assert frozen["sources"][0]["verified_hash_formats"] == ["processor_bundle"]
    (root / "images/figure.png").write_bytes(b"tampered")
    assert pg.benchmarks.repo.read(frozen["documents"][1]["object"]) == image
    with pytest.raises(ValidationError):
        pg.benchmarks.freeze_project(production)


def test_global_job_cancel_is_checked_before_agent_commit(pg, monkeypatch):
    from mkb.agents._utils import JobCancelled
    import mkb.agents.projection as initial
    version, space_id, _ = setup_bench(pg)
    run = pg.benchmarks.create_infer(version["id"], {"space_id": space_id, "model": "test/model"})
    job_id = uuid.uuid4()
    with pg.database.transaction() as db:
        db.add(BackgroundJob(job_id=job_id, kind="bench_infer", label="Synthetic", status="RUNNING"))
    pg.benchmarks.attach_job("bench_infer_runs", run["id"], str(job_id))
    async def extract(*_, runtime, **kwargs):
        with runtime.database.session() as db:
            frame = db.query(KnowledgeFrame).one()
            with pg.database.transaction() as other:
                job = other.get(BackgroundJob, job_id); job.cancel_requested = True
            frame.content = {"late": "must not commit"}
            db.commit()
    monkeypatch.setattr(initial, "_run_projection_async", extract)
    with pytest.raises(JobCancelled):
        pg.benchmarks.infer(run["id"])
    with pg.database.session() as db:
        assert db.query(KnowledgeFrame).one().content == {}
    assert pg.benchmarks.infer_run(run["id"])["state"] == "CANCELLED"


def test_measurement_pipeline_isolated_and_scored_by_stage(pg, monkeypatch):
    import mkb.agents.projection as initial
    import mkb.agents.projection_reviewer as review
    from mkb.benchmarks.ionics import METHOD

    service = pg.benchmarks
    sid = uuid.uuid4()
    with pg.database.transaction() as db:
        db.add(Space(space_id=sid, name="Synthetic ionic", domain="test", purpose="tabular_database",
                     version=1, extraction_schema={"measurements": {"type": "list"}},
                     system_prompt="Extract samples", field_descriptions={}, review_trackable=True,
                     post_processors=[{"id": "check", "name": "Review", "tool_groups": ["reading"]}]))
    obj = service.add_document(b"# Synthetic experimental sample")
    row = {"composition": "LiF", "temperature": "10", "conductivity": .01}
    c = {"case_id": "X", "title": "Synthetic paper", "method": METHOD,
         "targets": [{"target_id": "secret-unit-id", "measurement": row, "source_type": "table",
                      "lower": .01, "upper": .01}],
         "documents": [{"name": "paper.md", "object": obj}]}
    vid = service.create_version(service.create("Synthetic")["id"], {"cases": [c]})["id"]
    service.publish(vid)

    async def extract(space_id, *, runtime, **kwargs):
        assert "secret-unit-id" not in str(kwargs)
        with runtime.database.session() as db:
            frame = db.query(KnowledgeFrame).one()
            db.add(Projection(projection_id=uuid.uuid4(), space_id=space_id, frame_id=frame.frame_id,
                              status=ProjectionStatus.COMPLETED, space_version=1, source_type="markdown",
                              data={"measurements": [dict(row, temperature="RT")]}))
            db.commit()
        return {"status": "completed"}

    async def post(space_id, project_id, *, runtime, **kwargs):
        with runtime.database.session() as db:
            projection = db.query(Projection).one()
            projection.data = {"measurements": [row]}
            projection.status = ProjectionStatus.REVIEWED
            db.commit()
        return {"status": "completed"}

    monkeypatch.setattr(initial, "_run_projection_async", extract)
    monkeypatch.setattr(review, "_run_review_async", post)
    run = service.create_infer(vid, {"space_id": str(sid), "model": "test", "evaluate_after": True})
    result = service.infer(run["id"])
    assert result["state"] == "COMPLETED"
    scores = [service.eval_run(v)["summary"] for v in result["eval_run_ids"]]
    assert [(s["tp"], s["fp"], s["fn"]) for s in scores] == [(0,1,1),(1,0,0)]
    final = service.bundle(result["bundle_ids"]["final"])["data"]["predictions"][0]
    assert final["measurements"] == [row] and "templates" not in final


def test_mineral_v27_install_and_verify(pg, monkeypatch, tmp_path):
    from pathlib import Path
    from scripts import mineral_v27
    from mkb.post_processors import registry

    monkeypatch.setattr(registry, "SCRIPTS_ROOT", tmp_path / "scripts")
    monkeypatch.setattr(registry.settings, "allow_uploaded_python", False)
    with pg.database.session() as session:
        with pytest.raises(PermissionError):
            mineral_v27.install_or_check(session, install=True)
        assert not session.query(Space).count()
        monkeypatch.setattr(registry.settings, "allow_uploaded_python", True)
        mineral_v27.install_or_check(session, install=True)
        mineral_v27.install_or_check(session, install=True)
        mineral_v27.install_or_check(session)
        installed = session.query(Space).one()
        script = session.query(PostProcessorScript).one()
        assert installed.post_processors[-1]["script"]["script_id"] == str(script.script_id)
        assert installed.version == 1
        assert installed.review_trackable is False
        assert installed.review_allow_search is True
        assert "study_role" in installed.extraction_schema["templates"]["item_schema"]
        registered = Path(script.storage_path)
        assert registered.read_bytes() == mineral_v27.SCRIPT.read_bytes()
        registered.write_bytes(b"# changed")
        with pytest.raises(ValueError, match="post_processors"):
            mineral_v27.install_or_check(session, install=True)
        assert registered.read_bytes() == b"# changed"
        registered.write_bytes(mineral_v27.SCRIPT.read_bytes())
        installed.system_prompt = "Locally edited"
        session.flush()
        with pytest.raises(ValueError, match="system_prompt"):
            mineral_v27.install_or_check(session, install=True)
        assert installed.system_prompt == "Locally edited"


def test_mineral_v27_failed_verification_rolls_back(pg, monkeypatch, tmp_path):
    from scripts import mineral_v27
    from mkb.post_processors import registry

    monkeypatch.setattr(registry, "SCRIPTS_ROOT", tmp_path / "scripts")
    monkeypatch.setattr(registry.settings, "allow_uploaded_python", True)

    def fail(*args):
        raise ValueError("Simulated verification failure")

    monkeypatch.setattr(mineral_v27, "verify", fail)
    with pg.database.session() as session:
        with pytest.raises(ValueError, match="Simulated"):
            mineral_v27.install_or_check(session, install=True)
        assert not session.query(Space).count()
        assert not session.query(PostProcessorScript).count()
        assert not list(registry.SCRIPTS_ROOT.iterdir())


def test_portable_runtime_roundtrip(pg, monkeypatch):
    from io import BytesIO
    from mkb import runtime_sql, costs, agent_traces
    import mkb.db.engine as engine
    from mkb.post_processors import registry
    from mkb.config import settings

    monkeypatch.setattr(engine, 'sync_engine', pg.database.engine)
    monkeypatch.setattr(registry, 'SyncSessionLocal', pg.database.session)
    monkeypatch.setattr(runtime_sql, '_detected', False)
    monkeypatch.setattr(settings, 'runtime_storage', 'postgres')
    with pytest.raises(RuntimeError, match='migration'):
        runtime_sql.activate(pg.database)
    with pg.database.engine.begin() as c:
        c.exec_driver_sql(runtime_sql.DDL)
        c.exec_driver_sql("INSERT INTO mkb_portable_release VALUES (1,'{}')")
    monkeypatch.setattr(settings, "object_store_backend", "file")
    with pytest.raises(RuntimeError, match="BACKEND"):
        runtime_sql.activate(pg.database)
    monkeypatch.setattr(settings, "object_store_backend", "sql")
    monkeypatch.setattr(settings, "runtime_storage", "auto")
    runtime_sql.activate(pg.database)
    assert runtime_sql.enabled()
    recorder = agent_traces.TraceRecorder(app_name="test", agent_name="example",
        session_id="1", message="input", event_format="progress")
    recorder.record_progress({"stage":"tool_call", "password":"sensitive"})
    recorder.record_progress("next")
    recorder.finish("COMPLETED", output="result")
    trace = agent_traces.read_trace(recorder.trace_id)
    assert trace["event_count"] == 2 and trace["events"][1]["message"] == "next"
    assert trace["output"] == "result" and "sensitive" not in str(trace)
    summary, = agent_traces.list_traces()
    assert summary["has_agent_events"] and "output" not in summary
    for _ in range(2):
        request = costs.begin("example", "test")
        costs.usage(request, {"prompt_tokens": 10, "completion_tokens": 4}, provider_id="same")
        costs.finish(request)
    assert costs.report()["total"] == 1
    monkeypatch.setattr(settings, "allow_uploaded_python", False)
    with pytest.raises(PermissionError):
        registry.create_script("test.py", BytesIO())
    monkeypatch.setattr(settings, "allow_uploaded_python", True)
    script = registry.create_script("test.py", BytesIO(b"""print('{"run_agent":false}')"""))
    assert registry.run_script(script, {})["run_agent"] is False
    with pg.database.engine.begin() as c:
        c.exec_driver_sql("UPDATE mkb_script_sources SET body='invalid'")
    with pytest.raises(ValueError, match="corrupt"):
        registry.run_script(script, {})
    registry.delete_script(script["script_id"])
    assert registry.list_scripts() == []


def test_portable_no_local_fallback(pg, tmp_path):
    from types import SimpleNamespace
    from mkb.adapters.object_store import SqlObjectStore
    from mkb.agents.tools.vision import _read_artifact_bytes
    from mkb.agents.tools.reading import _read_processed_bytes
    from mkb.processors.coordinator import _processed_bundle_exists
    from mkb.benchmarks.scope import ScopedObjects
    store = SqlObjectStore(pg.database)
    store.put_bytes("processed", "dir/doc.md", b"sql")
    store.put_bytes("processed", "dir/img.jpg", b"db-image")
    row = SimpleNamespace(s3_key="dir/doc.md", s3_bucket="processed", conversion_metadata={
        "local_dir": str(tmp_path), "primary_relpath":"doc.md", "artifact_files":["img.jpg"]})
    assert _processed_bundle_exists(row, store)
    runtime = SimpleNamespace(object_store=ScopedObjects(store, [("processed", "dir/img.jpg")], lambda: None))
    (tmp_path / "img.jpg").write_bytes(b"wrong")
    (tmp_path / "doc.md").write_bytes(b"wrong")
    assert _read_artifact_bytes(row, "img.jpg", runtime=runtime) == b"db-image"
    with pytest.raises(PermissionError):
        _read_processed_bytes(row, runtime)
