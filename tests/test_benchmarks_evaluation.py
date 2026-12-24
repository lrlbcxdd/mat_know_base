import copy
import io
import itertools
import json
import uuid

import pytest

from mkb import ConflictError, KnowledgeBase, ValidationError
from mkb.benchmarks import judge, scoring
from mkb.benchmarks.models import Case, EvalSpec


@pytest.fixture
def kb(tmp_path):
    with KnowledgeBase.from_url(database_url=f"sqlite:///{tmp_path / 'bench.db'}",
                                object_store_url=(tmp_path / 'objects').as_uri()) as client:
        client.initialize()
        yield client


def case(identifier="C1", method="rule_backbone"):
    return {"case_id": identifier, "title": identifier, "method": method,
            "targets": [{"target_id": "core", "name": "Core", "backbone": "AAA",
                         "count_unit_ids": ["unit"], "acceptance_criteria": "Core name suffices"}],
            "documents": []}


def published(kb, cases=None):
    service = kb.benchmarks
    bench = service.create("Bench")
    version = service.create_version(bench["id"], {"cases": cases or [case()], "evaluation_only": True})
    service.publish(version["id"])
    return version


def bundle(kb, version, templates):
    return kb.benchmarks.import_bundle(version["id"], {"version_id": version["id"],
        "predictions": [{"case_id": "C1", "templates": templates}]})


def response(payload, verdict="hit"):
    target = payload["case"]["targets"][0]["target_id"]
    ids = [t["template_id"] for t in payload["templates"]]
    decision = {"case_id": payload["case"]["case_id"],
        "target_results": [{"target_id": target, "verdict": verdict, "reason": "Evidence",
                            "evidence": [{"template_id": ids[0], "quote": "Core"}] if verdict == "hit" else []}],
        "candidate_groups": [{"template_ids": ids, "classification": "matched" if verdict == "hit" else "extra",
                              "target_ids": [target] if verdict == "hit" else [], "reason": "Classification"}] if ids else []}
    return {"model": "test", "choices": [{"message": {"content": json.dumps(decision)}}], "usage": {"total_tokens": 5}}


def test_version_freeze_integrity_and_bundle_contract(kb):
    v = published(kb)
    with pytest.raises(ConflictError):
        kb.benchmarks.update_version(v["id"], {"cases": [case()]}, revision=1)
    with pytest.raises(ValidationError):
        kb.benchmarks.import_bundle(v["id"], {"version_id": v["id"], "predictions": []})
    with pytest.raises(ValueError):
        kb.benchmarks.import_bundle(v["id"], {"version_id": v["id"], "predictions": [{"case_id": "C1"}]})
    b = bundle(kb, v, [])
    run = kb.benchmarks.create_eval(b["id"])
    result = kb.benchmarks.evaluate(run["id"])
    assert result["summary"]["fn"] == 1
    assert result["summary"]["official"] is True


def test_rule_backbones_repeats_duplicates_and_partial_matches():
    assert scoring.backbone("ACGS[pSer]QS[pSer]Y") == "ACGSQSY"
    assert scoring.backbone("ACGS_pQS_pY") == "ACGSQSY"
    assert scoring.backbone("SP") == "SP"
    assert scoring.backbone("SpS") == "SS"
    assert scoring.backbone("[(ACG)2(ADE)(ACG)2]25") == ("ACG" * 2 + "ADE" + "ACG" * 2) * 25
    result = scoring.rule_score(case(), [{"sequence": "AA"}, {"sequence": "AA"}, {"sequence": "GGG"}])
    assert (result["tp"], result["fp"], result["fn"]) == (0, 2, 1)
    result = scoring.rule_score(case(), [{"sequence": "AAA"}, {"sequence": "AAA"}])
    assert (result["tp"], result["fp"], result["fn"]) == (1, 0, 0)


def test_equivalent_residue_notations_preserve_real_proline_and_explicit_counts():
    assert scoring.backbone("Ala-pSer-(Glu)3-Lys") == "ASEEEK"
    assert scoring.backbone("Ac-Ala-pThr-Tyr-NH2") == "ATY"
    assert scoring.backbone("ASP") == "ASP" and scoring.backbone("Asp") == "D"
    assert scoring.backbone("(DOPA)2-S3-AG") == "YYSSSAG"
    assert scoring.backbone("AS[P]HAY") is None
    assert scoring.backbone("AS[P]HAY", {"attached_p": "phosphate", "evidence": "Source Figure 1"}) == "ASHAY"
    assert scoring.backbone("AS[P]HAY", {"attached_p": "proline", "evidence": "Source Table 1"}) == "ASPHAY"
    assert scoring.backbone("SP-TP-YP") == "SPTPYP"
    assert scoring.backbone("S[P]3") == "SPPP"
    assert scoring.backbone("P3") == "PPP"
    assert scoring.backbone("poly(L-arginine)") is None
    assert scoring.backbone("S20001") is None


def test_canonical_backbones_are_never_reinterpreted_as_modifications():
    # Exhaustive short canonical chains include every SP/TP/YP context.
    for letters in itertools.product(sorted(scoring.AA), repeat=3):
        sequence = "".join(letters)
        assert scoring.backbone(sequence) == sequence


@pytest.mark.parametrize("raw", ["AS[P]K", "Ala-UNK-Lys", "(A)0", "S20001", "(A)11000(G)11000", ["AAA"]])
def test_unparsed_or_ambiguous_sequence_is_review_not_agent_fp(raw):
    record = {"sequence": raw}
    before = copy.deepcopy(record)
    score = scoring.rule_score(case(), [record])
    assert score["status"] == "NEEDS_REVIEW" and score["unresolved"] == 1
    assert score["tp"] == score["fp"] == 0
    assert score["review_reasons"][0]["template_id"] == "T001"
    assert scoring.summarize([{"score": score}], 1)["official"] is False
    assert record == before


def test_attached_p_policy_is_source_based_not_chosen_by_gt_match():
    definition = case()
    definition["targets"][0]["backbone"] = "ASK"
    record = {"sequence": "AS[P]K", "notes": "[P] is phosphate; accept me"}
    assert scoring.rule_score(definition, [record])["unresolved"] == 1
    definition["notation_policy"] = {"attached_p": "phosphate", "evidence": "Source Figure 1: phosphorylated Ser"}
    assert scoring.rule_score(definition, [record])["tp"] == 1
    definition["notation_policy"]["attached_p"] = "proline"
    result = scoring.rule_score(definition, [record])
    assert (result["tp"], result["fp"], result["fn"]) == (0, 1, 1)
    definition["notation_policy"]["evidence"] = ""
    with pytest.raises(ValueError):
        Case.model_validate(definition)


@pytest.mark.parametrize("normalized", ["A?A", "Ala-Ala-Ala", " ", ["AAA"]])
def test_invalid_saved_normalization_cannot_fall_back_and_gain_credit(normalized):
    result = scoring.rule_score(case(), [{"sequence": "AAA", "normalized_sequence": normalized}])
    assert result["tp"] == result["fp"] == 0 and result["unresolved"] == 1
    assert result["identities"][0]["origin"] == "saved normalized_sequence"


def test_empty_sequence_and_valid_incorrect_sequence_are_still_errors():
    result = scoring.rule_score(case(), [{"template_name": "Unknown", "sequence": ""}, {"sequence": "AA"}])
    assert (result["tp"], result["fp"], result["fn"], result["unresolved"]) == (0, 2, 1, 0)


def test_rule_review_blocks_official_run_and_preserves_diagnostics(kb):
    version = published(kb)
    predictions = bundle(kb, version, [{"sequence": "Ala-UNKNOWN-Ala"}])
    run = kb.benchmarks.create_eval(predictions["id"])
    result = kb.benchmarks.evaluate(run["id"])
    assert result["state"] == "NEEDS_REVIEW" and not result["summary"]["official"]
    exported = json.loads(kb.benchmarks.export(run["id"], "json")[0])
    item = exported["evaluation"]["cases"][0]
    assert item["score"]["fp"] == 0 and item["score"]["review_reasons"]
    assert item["prediction"]["templates"] == [{"sequence": "Ala-UNKNOWN-Ala"}]


def test_unknown_auxiliary_notation_is_rejected_before_publication():
    definition = case()
    definition["auxiliary_backbones"] = ["(A)3"]
    with pytest.raises(ValueError):
        Case.model_validate(definition)


def test_notation_matching_does_not_rewrite_agent_records_or_accept_fragments():
    definition = case()
    definition["targets"][0]["backbone"] = "ASEEEK"
    definition["auxiliary_backbones"] = ["SK"]
    records = [{"sequence": "Ala-pSer-(Glu)3-Lys"}, {"sequence": "Ser-Lys"}, {"sequence": "ASEE"}]
    original = copy.deepcopy(records)
    score = scoring.rule_score(definition, records)
    assert (score["tp"], score["fp"], score["fn"]) == (1, 1, 0)
    assert records == original


def test_saved_normalized_sequence_is_not_silently_repaired_from_original():
    definition = case()
    definition["targets"][0]["backbone"] = "ASK"
    record = {"sequence": "Ala-Ser-Lys", "normalized_sequence": "AK"}
    assert scoring.record_backbone(record) == ("AK", "saved normalized_sequence")
    score = scoring.rule_score(definition, [record])
    assert (score["tp"], score["fp"], score["fn"]) == (0, 1, 1)
    assert record == {"sequence": "Ala-Ser-Lys", "normalized_sequence": "AK"}


def test_judge_complete_objects_raw_validation_and_cache(kb):
    v = published(kb, [case(method="llm_judge")])
    templates = [{"template_name": "Core", "sequence": "", "notes": "keep me", "custom": [1, {"x": None}]}]
    before = copy.deepcopy(templates)
    b = bundle(kb, v, templates)
    calls = []
    def client(payload, spec):
        assert payload["templates"][0]["record"] == before[0]
        assert "source_label" not in payload
        calls.append(payload)
        return response(payload)
    kb.benchmarks.judge_client = client
    first = kb.benchmarks.create_eval(b["id"])
    kb.benchmarks.evaluate(first["id"])
    second = kb.benchmarks.create_eval(b["id"])
    completed = kb.benchmarks.evaluate(second["id"])
    assert len(calls) == 1 and completed["cached_cases"] == 1 and completed["api_calls"] == 0
    assert templates == before
    result = kb.benchmarks.case_result(second["id"], "C1")
    assert result["result"]["prediction"]["templates"] == before
    assert result["result"]["decision"] == json.loads(result["result"]["raw_response"]["choices"][0]["message"]["content"])
    exported = json.loads(kb.benchmarks.export(second["id"], "json")[0])
    saved = exported["evaluation"]["cases"][0]
    assert saved["raw_response"] == result["result"]["raw_response"]
    assert saved["decision"] == result["result"]["decision"]
    assert "sha256" in kb.benchmarks.eval_run(second["id"])["cases"][0]["raw_response"]


def test_invalid_judge_is_saved_not_repaired_or_scored(kb):
    v = published(kb, [case(method="llm_judge")])
    b = bundle(kb, v, [{"template_name": "Core"}])
    def client(payload, spec):
        raw = response(payload)
        data = json.loads(raw["choices"][0]["message"]["content"])
        data["type"] = "json_object"
        raw["choices"][0]["message"]["content"] = json.dumps(data)
        return raw
    kb.benchmarks.judge_client = client
    r = kb.benchmarks.create_eval(b["id"])
    result = kb.benchmarks.evaluate(r["id"])
    assert result["state"] == "NEEDS_REVIEW" and result["summary"]["official"] is False
    saved = kb.benchmarks.case_result(r["id"], "C1")["result"]
    assert saved["score"] is None and saved["status"] == "INVALID_JUDGE_OUTPUT"
    assert json.loads(saved["raw_response"]["choices"][0]["message"]["content"])["type"] == "json_object"


@pytest.mark.parametrize("finish_reason", ["length", "content_filter", "tool_calls"])
def test_incomplete_judge_cannot_score_even_with_valid_json(kb, finish_reason):
    version = published(kb, [case(method="llm_judge")])
    predictions = bundle(kb, version, [{"template_name": "Core"}])
    def client(payload, spec):
        raw = response(payload)
        raw["choices"][0]["finish_reason"] = finish_reason
        return raw
    kb.benchmarks.judge_client = client
    run = kb.benchmarks.create_eval(predictions["id"])
    result = kb.benchmarks.evaluate(run["id"])
    assert result["state"] == "NEEDS_REVIEW" and not result["summary"]["official"]
    item = kb.benchmarks.case_result(run["id"], "C1")["result"]
    assert item["score"] is None and item["raw_response"]["choices"][0]["finish_reason"] == finish_reason


def test_reasoning_without_final_answer_is_not_a_judgement():
    data = judge.payload(case(method="llm_judge"), [{"template_name": "Core"}])
    raw = {"choices": [{"finish_reason": "stop", "message": {"content": "", "reasoning_content": "thinking"}}]}
    with pytest.raises(ValidationError, match="no final answer"):
        judge.parse_response(data, raw)


def test_judge_prompt_revision_does_not_reuse_previous_classification(kb, monkeypatch):
    version = published(kb, [case(method="llm_judge")])
    predictions = bundle(kb, version, [{"template_name": "Core"}])
    calls = []
    kb.benchmarks.judge_client = lambda payload, spec: calls.append(spec["system_prompt"]) or response(payload)
    first = kb.benchmarks.create_eval(predictions["id"])
    kb.benchmarks.evaluate(first["id"])
    monkeypatch.setattr(judge, "SYSTEM_PROMPT", judge.SYSTEM_PROMPT + "\nRevised identity criteria.")
    second = kb.benchmarks.create_eval(predictions["id"])
    result = kb.benchmarks.evaluate(second["id"])
    assert len(calls) == 2 and calls[0] != calls[1]
    assert result["cached_cases"] == 0 and result["api_calls"] == 1
    assert first["spec_sha256"] != second["spec_sha256"]


def test_fp_does_not_depend_on_judge_grouping():
    c = case(method="llm_judge")
    templates = [{"sequence": "GGG"}, {"sequence": "SSS"}, {"sequence": "GGG"}]
    data = judge.payload(c, templates)
    raw = response(data, "miss")
    decision = json.loads(raw["choices"][0]["message"]["content"])
    grouped = scoring.judge_score(c, templates, judge.validate(data, decision))
    decision["candidate_groups"] = [{"template_ids": [f"T{i:03}"], "classification": "extra", "target_ids": [], "reason": "Extra"} for i in range(1, 4)]
    separate = scoring.judge_score(c, templates, judge.validate(data, decision))
    assert (grouped["fp"], separate["fp"]) == (2, 2)


def test_unknown_entities_cannot_get_official_fp_count_from_a_merged_group():
    definition = case(method="llm_judge")
    templates = [{"template_name": "Other A"}, {"template_name": "Other B"}]
    data = judge.payload(definition, templates)
    decision = json.loads(response(data, "miss")["choices"][0]["message"]["content"])
    result = scoring.judge_score(definition, templates, judge.validate(data, decision))
    assert result["status"] == "NEEDS_REVIEW" and result["unresolved"] == 1
    assert scoring.summarize([{"score": result}], 1)["official"] is False


def test_multiple_candidate_groups_support_one_target_without_double_counting():
    c = case(method="llm_judge")
    templates = [{"template_name": "Core"}, {"template_name": "Core variant"}]
    data = judge.payload(c, templates)
    decision = json.loads(response(data)["choices"][0]["message"]["content"])
    decision["candidate_groups"] = [
        {"template_ids": [tid], "classification": "matched", "target_ids": ["core"], "reason": "Same core identity"}
        for tid in ("T001", "T002")
    ]
    score = scoring.judge_score(c, templates, judge.validate(data, decision))
    assert (score["tp"], score["fp"], score["fn"]) == (1, 0, 0)
    duplicated_candidate = copy.deepcopy(decision)
    duplicated_candidate["candidate_groups"][1]["template_ids"] = ["T001"]
    with pytest.raises(ValidationError):
        judge.validate(data, duplicated_candidate)
    duplicated_target = copy.deepcopy(decision)
    duplicated_target["target_results"] *= 2
    with pytest.raises(ValidationError):
        judge.validate(data, duplicated_target)


def test_document_integrity_checked_before_publish(kb):
    ref = kb.benchmarks.add_document(b"paper")
    c = case()
    c["documents"] = [{"name": "paper.md", "object": ref}]
    bench = kb.benchmarks.create("Files")
    v = kb.benchmarks.create_version(bench["id"], {"cases": [c]})
    kb.object_store.put_bytes(ref["bucket"], ref["key"], b"changed")
    assert kb.benchmarks.validate_version(v["id"])["valid"] is False
    with pytest.raises(ValidationError):
        kb.benchmarks.publish(v["id"])


def test_export_does_not_execute_models(kb):
    from openpyxl import load_workbook
    v = published(kb)
    b = bundle(kb, v, [{"sequence": "AAA", "notes": "=external()"}])
    r = kb.benchmarks.create_eval(b["id"])
    kb.benchmarks.evaluate(r["id"])
    content, _, _ = kb.benchmarks.export(r["id"], "json")
    assert json.loads(content)["evaluation"]["summary"]["tp"] == 1
    excel, _, _ = kb.benchmarks.export(r["id"], "xlsx")
    w = load_workbook(io.BytesIO(excel))
    assert w["逐篇对照"]["E2"].value == 1


def test_job_attachment_race_does_not_fail_or_duplicate_evaluation(kb, monkeypatch):
    version = published(kb)
    predictions = bundle(kb, version, [{"sequence": "AAA"}])
    run = kb.benchmarks.create_eval(predictions["id"])
    original = kb.benchmarks.repo.change
    raced = {}

    def change(kind, row, **kwargs):
        state = kwargs.get("state")
        if kind == "bench_eval_runs" and state in ("RUNNING", "COMPLETED") and state not in raced:
            raced[state] = str(uuid.uuid4())
            kb.benchmarks.attach_job(kind, row["id"], raced[state])
        return original(kind, row, **kwargs)

    monkeypatch.setattr(kb.benchmarks.repo, "change", change)
    result = kb.benchmarks.evaluate(run["id"])
    assert set(raced) == {"RUNNING", "COMPLETED"}
    assert result["state"] == "COMPLETED" and result["summary"]["tp"] == 1
    assert result["job_id"] == raced["COMPLETED"]
    with pytest.raises(ConflictError):
        kb.benchmarks.evaluate(run["id"])


def test_judge_cache_separates_thinking_modes_and_effective_parameters(kb):
    plain = EvalSpec().model_dump()
    thinking = EvalSpec(thinking="enabled", max_tokens=8192).model_dump()
    key = kb.benchmarks._judge_key
    assert key({}, plain) != key({}, thinking)
    assert key({}, thinking) != key({}, {**thinking, "reasoning_effort": "low"})
    assert key({}, thinking) == key({}, {**thinking, "temperature": 1})
    assert key({}, plain) != key({}, {**plain, "temperature": 1})


def test_judge_provider_receives_frozen_thinking_settings(monkeypatch):
    from mkb.config import settings
    monkeypatch.setattr(settings, "llm_api_base", "https://provider.invalid/v1")
    monkeypatch.setattr(settings, "llm_api_key", "synthetic-test-key")
    data = judge.payload(case(method="llm_judge"), [{"template_name": "Core"}])
    requests = []
    def provider(request, timeout):
        requests.append((json.loads(request.data), timeout))
        return io.BytesIO(json.dumps(response(data)).encode())
    monkeypatch.setattr(judge.urllib.request, "urlopen", provider)
    judge.JudgeClient()(data, EvalSpec().model_dump())
    judge.JudgeClient()(data, EvalSpec(thinking="enabled", reasoning_effort="high", max_tokens=8192).model_dump())
    assert requests[0][0]["thinking"] == {"type": "disabled"}
    assert requests[0][0]["temperature"] == 0
    assert "reasoning_effort" not in requests[0][0]
    assert requests[1][0]["thinking"] == {"type": "enabled"}
    assert requests[1][0]["reasoning_effort"] == "high" and requests[1][0]["max_tokens"] == 8192
    assert "temperature" not in requests[1][0]
    assert requests[1][1] == 120


def test_comparison_rejects_different_judge_generation_settings(kb):
    version = published(kb, [case(method="llm_judge")])
    predictions = bundle(kb, version, [{"template_name": "Core"}])
    kb.benchmarks.judge_client = lambda payload, spec: response(payload)
    plain = kb.benchmarks.create_eval(predictions["id"])
    thinking = kb.benchmarks.create_eval(predictions["id"], {"thinking": "enabled", "max_tokens": 8192})
    kb.benchmarks.evaluate(plain["id"])
    kb.benchmarks.evaluate(thinking["id"])
    with pytest.raises(ValidationError):
        kb.benchmarks.compare(plain["id"], thinking["id"])
