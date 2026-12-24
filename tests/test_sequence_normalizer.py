"""Regression checks for ambiguity handling and script-first write decisions."""

from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "examples/skills/sequence_normalizer/sequence_normalizer.py"
SPEC = importlib.util.spec_from_file_location("sequence_normalizer_regression", SCRIPT)
normalizer = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = normalizer
SPEC.loader.exec_module(normalizer)


def decide(monkeypatch, rows, *, collection="templates"):
    payload = {"projections": [{"projection_id": "test-projection", "data": {collection: rows}}]}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    output = io.StringIO()
    with redirect_stdout(output):
        normalizer.main()
    return json.loads(output.getvalue())


@pytest.mark.parametrize("raw", [
    "AS[pSer]G", "AS[pS]G", "AS(pSer)G", "AT[pThr]G", "AY[phosphotyrosine]G",
])
def test_adjacent_same_residue_ptm_requires_source_review(raw):
    result = normalizer.normalize_sequence(raw)
    assert not result.success
    assert any("Ambiguous modified residue" in warning for warning in result.warnings)


@pytest.mark.parametrize(("raw", "expected", "sites"), [
    ("pSer", "S", [1]),
    ("AS-[pSer]-G", "ASSG", [3]),  # Explicit separate S and phosphoserine.
    ("A[pSer]G", "ASG", [2]),
    ("ApThrG", "ATG", [2]),
    ("ApYG", "AYG", [2]),
    ("AGAGAGAGpSQpSY", "AGAGAGAGSQSY", [9, 11]),
    ("GSPSTY", "GSPSTY", []),  # Ordinary P/S letters must remain residues.
    ("[(AG)2S]3", "AGAGSAGAGSAGAGS", []),
    ("(AGS)8", "AGSAGSAGSAGSAGSAGSAGSAGS", []),
])
def test_unambiguous_inputs_keep_existing_supported_meaning(raw, expected, sites):
    result = normalizer.normalize_sequence(raw)
    assert result.success
    assert result.normalized_sequence == expected
    assert [mod["position"] for mod in result.modifications] == sites


def test_terminal_modifications_are_preserved():
    result = normalizer.normalize_sequence("Ac-pSer-Gly-NH2")
    assert result.success
    assert result.normalized_sequence == "SG"
    assert result.terminal_modifications == {
        "n_terminal": ["Acetylation"], "c_terminal": ["Amidation"],
    }


def test_complete_ptm_name_precedes_short_prefix():
    result = normalizer.normalize_sequence("ApTyrG")
    assert result.success
    assert result.normalized_sequence == "AYG"
    assert result.modifications == [{
        "position": 2, "residue": "Y", "type": "phosphorylation", "original": "pTyr",
    }]


@pytest.mark.parametrize(("raw", "expected", "sites"), [
    ("AGAGAGAGS_pQS_pY", "AGAGAGAGSQSY", [9, 11]),
    ("S_pS_pAKGA", "SSAKGA", [1, 2]),
    ("Ac-ASp-G-NH2", "ASG", [2]),
    ("AT_pGY_p", "ATGY", [2, 4]),
    ("Ac-PSer-PThr-PTyr-NH2", "STY", [1, 2, 3]),
    ("Ac-PHOSPHOSERINE-G-NH2", "SG", [1]),
    ("(SpQ)3", "SQSQSQ", [1, 3, 5]),
])
def test_explicit_ptm_notations_keep_backbone_and_sites(raw, expected, sites):
    result = normalizer.normalize_sequence(raw)
    assert result.success
    assert result.normalized_sequence == expected
    assert [m["position"] for m in result.modifications] == sites
    assert all(expected[m["position"] - 1] == m["residue"] for m in result.modifications)


def test_suffix_next_to_another_phosphorylatable_residue_still_requires_review():
    result = normalizer.normalize_sequence("AGAGAGAGSpQSpY")
    assert result.normalized_sequence == "AGAGAGAGSQSY"
    assert [m["position"] for m in result.modifications] == [9, 11]
    # SpY alone could mean Sp-Y or S-pY. The diagnostic candidate is not
    # sufficient evidence to commit a phosphorylation site automatically.
    assert not result.success


@pytest.mark.parametrize(("raw", "backbone", "sites"), [
    ("AS[pSer]G", "ASSG", [3]),
    ("AT[pThr]G", "ATTG", [3]),
    ("AY[pTyr]G", "AYYG", [3]),
    ("AGAGAGAGS[pSer]QS[pSer]Y", "AGAGAGAGSSQSSY", [10, 13]),
])
def test_suffix_support_does_not_swallow_named_residue_after_bracket_expansion(raw, backbone, sites):
    result = normalizer.normalize_sequence(raw)
    assert not result.success
    assert result.normalized_sequence == backbone
    assert [m["position"] for m in result.modifications] == sites


def test_all_canonical_pairs_survive_formatting_and_terminal_modifications():
    for first in sorted(normalizer.CANONICAL):
        for second in sorted(normalizer.CANONICAL):
            sequence = first + second
            for raw in (sequence, first + "-" + second, f"Ac-{sequence}-NH2"):
                result = normalizer.normalize_sequence(raw)
                assert result.success, raw
                assert result.normalized_sequence == sequence, raw
                assert result.modifications == [], raw


def test_explicit_phosphorylation_preserves_every_canonical_neighbor_pair():
    for first in sorted(normalizer.CANONICAL):
        for last in sorted(normalizer.CANONICAL):
            for residue, name in (("S", "pSer"), ("T", "pThr"), ("Y", "pTyr")):
                for token in (name, residue + "_p"):
                    raw = f"Ac-{first}{token}{last}-NH2"
                    result = normalizer.normalize_sequence(raw)
                    assert result.success, raw
                    assert result.normalized_sequence == first + residue + last, raw
                    assert [(m["position"], m["residue"]) for m in result.modifications] == [(2, residue)], raw
                    assert result.terminal_modifications == {
                        "n_terminal": ["Acetylation"], "c_terminal": ["Amidation"],
                    }, raw


@pytest.mark.parametrize("sequence", ["PSER", "PTHR", "PTYR", "GSPSTY", "APYGT", "GPYPTAG"])
def test_canonical_blocks_do_not_become_phosphorylation(sequence):
    result = normalizer.normalize_sequence(f"Ac-{sequence}-NH2")
    assert result.success
    assert result.normalized_sequence == sequence
    assert result.modifications == []


@pytest.mark.parametrize("raw", ["AS[P]G", "AS(p)G", "AT[P]G", "AY(P)G", "ASpSG", "ATpYG"])
def test_ambiguous_phosphorylation_is_not_automatically_written(monkeypatch, raw):
    row = {"sequence": raw, "normalized_sequence": "ASG", "sequence_normalization": {"success": True}}
    before = deepcopy(row)
    decision = decide(monkeypatch, [row])
    assert decision["run_agent"] is True
    assert decision["patch"] is None
    assert decision["context"]["failed"][0]["write_deferred"] is True
    assert not decision["context"]["failed"][0]["result"]["success"]
    assert row == before


def test_dopa_repeat_stays_reviewable_and_does_not_save_partial_backbone(monkeypatch):
    row = {
        "sequence": "(DOPA)4-S5-AKAGA", "normalized_sequence": "YYYYSSSSSAKAGA",
        "sequence_normalization": {"success": True, "modifications": [{"type": "DOPA", "count": 4}]},
    }
    before = deepcopy(row)
    decision = decide(monkeypatch, [row])
    assert decision["run_agent"] is True
    assert decision["patch"] is None
    assert decision["context"]["failed"][0]["previous_sequence_normalization"] == before["sequence_normalization"]
    assert row == before


@pytest.mark.parametrize("collection,source_field", [
    ("templates", "sequence"), ("functional_modules", "amino_acid_sequence"),
])
def test_reviewed_phosphopeptide_is_not_overwritten(monkeypatch, collection, source_field):
    row = {
        source_field: "AGAGAGAGS[pSer]QS[pSer]Y",
        "normalized_sequence": "AGAGAGAGSQSY",
        "sequence_normalization": {
            "success": True, "normalized_sequence": "AGAGAGAGSQSY",
            "modifications": ["phosphoserine at position 9", "phosphoserine at position 11"],
        },
    }
    before = deepcopy(row)
    result = decide(monkeypatch, [row], collection=collection)
    assert result["run_agent"] is True
    assert result["patch"] is None
    assert row == before
    failed = result["context"]["failed"][0]
    assert failed["write_deferred"] is True
    assert failed["previous_normalized_sequence"] == before["normalized_sequence"]
    assert failed["previous_sequence_normalization"] == before["sequence_normalization"]
    assert failed["result"]["success"] is False


def test_conflicting_old_value_is_reviewed_but_not_permanently_locked(monkeypatch):
    row = {"sequence": "AG", "normalized_sequence": "AA", "sequence_normalization": {}}
    result = decide(monkeypatch, [row])
    assert result["run_agent"] is True
    assert result["patch"] is None
    failed = result["context"]["failed"][0]
    assert failed["result"]["normalized_sequence"] == "AG"
    assert any("conflicts" in w for w in failed["result"]["warnings"])
    # Once source review resolves the old value, re-normalizing is a safe no-op.
    row["normalized_sequence"] = "AG"
    resolved = decide(monkeypatch, [row])
    assert resolved["run_agent"] is False
    assert len(resolved["patch"]["updates"]) == 2


def test_safe_rows_still_save_while_failed_rows_keep_both_fields(monkeypatch):
    result = decide(monkeypatch, [
        {"sequence": "AG", "normalized_sequence": "AG"},
        {"sequence": "AS[pSer]G", "normalized_sequence": "ASG", "sequence_normalization": {"success": True}},
        {"sequence": ""},
    ])
    assert result["run_agent"] is True
    assert {u["path"] for u in result["patch"]["updates"]} == {
        "templates[0].normalized_sequence", "templates[0].sequence_normalization",
    }
    assert len(result["context"]["failed"]) == 1


def test_repeat_notation_in_legacy_field_is_not_a_backbone_conflict(monkeypatch):
    result = decide(monkeypatch, [{"sequence": "(AG)3", "normalized_sequence": "(AG)3"}])
    assert result["run_agent"] is False
    values = {u["path"]: u["value"] for u in result["patch"]["updates"]}
    assert values["templates[0].normalized_sequence"] == "AGAGAG"


def test_failed_glycopeptide_candidate_does_not_replace_saved_ptm_metadata(monkeypatch):
    row = {
        "sequence": "GlcNAc-AGAGAGAGAG-ES(p)GAS(p)",
        "normalized_sequence": "AGAGAGAGAGESGAS",
        "sequence_normalization": {"success": True, "modifications": ["pSer12", "pSer15"]},
    }
    result = decide(monkeypatch, [row])
    assert result["run_agent"] is True
    assert result["patch"] is None
    assert result["context"]["failed"][0]["previous_sequence_normalization"] == row["sequence_normalization"]


def test_script_stdin_stdout_contract():
    payload = {"projections": [{"projection_id": "p", "data": {"templates": [
        {"sequence": "AS[pSer]G", "normalized_sequence": "ASG"},
    ]}}]}
    run = subprocess.run(
        [sys.executable, str(SCRIPT)], input=json.dumps(payload),
        capture_output=True, text=True, check=True,
    )
    result = json.loads(run.stdout)
    assert result["run_agent"] is True
    assert result["patch"] is None
    assert "NOT patched" in result["context"]["review_instructions"]


def test_mineral_release_is_pinned_and_checks_its_script(monkeypatch, tmp_path):
    import hashlib
    from scripts import mineral_v27

    assert hashlib.sha256(mineral_v27.RECIPE.read_bytes()).hexdigest() == (
        "9e0cb394462b5cff3c66b7dcaa1d98b18076957816e4d06a60b49f4f0f0e122a"
    )
    space, code = mineral_v27.load_release()
    assert code == SCRIPT.read_bytes()
    assert "script_id" not in space["post_processors"][2]["script"]
    bad = tmp_path / "bad.py"
    bad.write_bytes(b"# not the expected content")
    monkeypatch.setattr(mineral_v27, "SCRIPT", bad)
    with pytest.raises(ValueError, match="checksum"):
        mineral_v27.load_release()
