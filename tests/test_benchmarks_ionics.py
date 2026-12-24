"""Synthetic fixtures only. No papers, credentials, or provider requests."""
import io
import json
from copy import deepcopy

import pytest

from mkb import KnowledgeBase, ValidationError
from mkb.benchmarks.ionics import METHOD
from mkb.benchmarks.ionics.scoring import score, summarize
from mkb.benchmarks.ionics.values import formula, conductivity, temperature, diagnostics
from mkb.benchmarks.models import Manifest


def item(label, value, name="Li2O", temp="10", sample="", bounds=None):
    return dict(target_id=label, lower=bounds[0] if bounds else value,
                upper=bounds[1] if bounds else value, source_type="图读" if bounds else "表格",
                measurement=dict(composition=name, temperature=temp, conductivity=value, source="Table A",
                                 conductivity_type="total", total_conductivity=value, sample_condition=sample,
                                 value_basis="measured"))


def case(*items):
    return {"case_id": "test", "title": "Test", "method": METHOD, "targets": list(items),
            "noncore": [], "empty_reason": "" if items else "no EIS"}


def evaluate(c, *rows, status="COMPLETED"):
    return score(c, {"measurements": list(rows), "status": status})


def counts(s):
    return s["tp"], s["fp"], s["fn"]


def test_normalization_and_units():
    assert formula("Li₂ O") == formula("OLi2.0")
    assert formula("Li(PO4)2") == formula("LiP2O8")
    assert formula("2Li2O·P2O5") != formula("Li4P2O7")
    assert formula("2Li2O·P2O5") == formula("P2O5·2Li2O")
    assert formula("LLZO") is None
    assert conductivity("2 × 10⁻³ S/cm") == conductivity("2 mS cm⁻¹") == conductivity("0.2 S/m")
    assert conductivity("3 uS/cm") == conductivity("3e-6")
    assert temperature("283.15 K") == temperature("10 ℃")
    assert temperature("room temperature") == "RT" != temperature(25)
    assert temperature(0) == 0 and conductivity(0) is None


def test_fold_only_one_credited_unit_and_distinguish_repetitions():
    a,b = item("A", .03, sample="hot"), item("B", .03, sample="cold")
    c = case(a,b)
    for indices in [(a,), (b,), (a,b), (b,a)]:
        s = evaluate(c, *(x["measurement"] for x in indices))
        assert counts(s) == (1,0,0)
        assert s["alignment"][0]["ids"] == ["A","B"]
    assert counts(evaluate(c, a["measurement"], a["measurement"])) == (1,1,0)


def test_distinct_trial_conditions_can_be_shortened_without_penalty():
    c = case(item("A", .02, sample="700 ℃ 烧结，A"), item("B", .02, sample="800 ℃ 烧结，B"))
    a = dict(c["targets"][0]["measurement"], sample_condition="sintered at 700 °C")
    b = dict(a, sample_condition="800℃")
    assert counts(evaluate(c, a, b)) == (1,0,0)
    assert counts(evaluate(c, b, b)) == (1,1,0)


def test_interval_matching_uses_augmenting_paths():
    a,b = item("A", 2, bounds=(1,3)), item("B", 3, bounds=(2,4))
    for x,y in [(2,1), (1,2), (3,4)]:
        assert counts(evaluate(case(a,b), item("X",x)["measurement"], item("Y",y)["measurement"])) == (2,0,0)
    assert counts(evaluate(case(a), item("X",3.1)["measurement"])) == (0,1,1)


def test_swapped_values_and_condition_identity():
    a,b = item("A", .01, sample="a"), item("B", .02, sample="b")
    c = case(a,b)
    s = evaluate(c, dict(a["measurement"], conductivity=.02), dict(b["measurement"], conductivity=.01))
    assert counts(s) == (0,2,2) and s["fields"]["conductivity"]["tp"] == 0
    b["measurement"]["composition"] = "LiF"
    s = evaluate(c, dict(a["measurement"], conductivity=.02), dict(b["measurement"], conductivity=.01))
    assert counts(s) == (0,2,2) and s["fields"]["composition"]["tp"] == 2


def test_rt_auxiliary_review_and_empty_outcomes():
    a = item("A", .01, temp="RT")
    c = case(a)
    c["noncore"] = [dict(a["measurement"], status="辅助", temperature="20")]
    assert counts(evaluate(c, dict(a["measurement"], temperature="20"))) == (0,0,1)
    assert counts(evaluate(c, dict(a["measurement"], temperature=25))) == (0,1,1)
    assert evaluate(case())["empty_correct"] == 1
    assert evaluate(case(), status="FAILED")["empty_correct"] == 0
    assert evaluate(case(), status="NOT_RELEVANT")["empty_correct"] == 0
    assert evaluate(case(), a["measurement"])["unresolved"] == 1
    assert evaluate(c, status="NOT_RELEVANT")["fn"] == 1
    assert evaluate(c, status="FAILED")["status"] == "INFER_FAILED"
    neg = case()
    neg["noncore"].append(dict(a["measurement"], status="排除"))
    assert evaluate(neg,a["measurement"])["empty_correct"] == 0
    assert evaluate(neg,a["measurement"])["status"] == "COMPLETED"


def test_macro_and_micro_and_empty_separation():
    a,b = item("A", .01), item("B", .02)
    cases = [case(a,b), case(a), case()]
    outputs = [evaluate(cases[0], a["measurement"], b["measurement"]), evaluate(cases[1]), evaluate(cases[2])]
    summary = summarize([dict(score=s, prediction=dict(status="COMPLETED")) for s in outputs], cases)
    assert summary["macro_f1"] == .5 and summary["f1"] == .8
    assert summary["full_hit_rate"] == .5 and summary["empty_accuracy"] == 1
    assert summary["sources"]["表格"]["total"] == 3


def test_validators_do_not_mutate_or_invent_evidence():
    row = item("A", .01)["measurement"]
    bad = dict(row, total_conductivity=.02)
    saved = deepcopy(bad)
    assert diagnostics([bad])["issues"] and bad == saved
    for c in [dict(case(),empty_reason=""),case(item("A",1,bounds=(2,3))),
              case(item("A",1),item("A",2))]:
        with pytest.raises(ValueError):
            Manifest(cases=[c])


def test_eval_only_export_and_isolation(tmp_path):
    with KnowledgeBase.from_url(database_url=f"sqlite:///{tmp_path / 'test.db'}",
                                object_store_url=(tmp_path/"objects").as_uri()) as kb:
        kb.initialize()
        svc = kb.benchmarks
        svc.judge_client = lambda *_: pytest.fail("unexpected model call")
        a = item("A", .01)
        v = svc.create_version(svc.create("synthetic")["id"],
            dict(evaluation_only=True,cases=[case(a),dict(case(),case_id="none")]))
        assert svc.validate_version(v["id"])["answer_units"] == 1
        svc.publish(v["id"])
        bundle = dict(version_id=v["id"],predictions=[dict(case_id="test",measurements=[a["measurement"]]),
                                                     dict(case_id="none",measurements=[])])
        with pytest.raises(ValidationError):
            svc.import_bundle(v["id"],dict(bundle,predictions=[dict(case_id=c,templates=[]) for c in ("test","none")]))
        bid = svc.import_bundle(v["id"],bundle)["id"]
        out = svc.evaluate(svc.create_eval(bid)["id"])
        assert out["state"] == "COMPLETED" and out["api_calls"] == 0 and out["summary"]["tp"] == 1
        assert svc.compare(out["id"],out["id"])["left"]["summary"]["empty_correct"] == 1
        assert json.loads(svc.export(out["id"])[0])["evaluation"]["summary"]["macro_f1"] == 1
        import openpyxl
        workbook = openpyxl.load_workbook(io.BytesIO(svc.export(out["id"],"xlsx")[0]))
        assert workbook["实验记录对照"]["D2"].value == "TP"
