"""Reject explicitly partial successful backbones only in seq_norm writes."""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from mkb.agents.tools.projection_review import _apply_projection_review_save
from mkb.services.normalization import sequence_normalization_error
from mkb.trace_context import trace_scope


def record(*, success=True, removed=None, modifications=None, groups=None):
    return {"normalized_sequence": "SSSSSAKAGA", "sequence_normalization": {
        "success": success, "normalized_sequence": "SSSSSAKAGA",
        "removed_noncanonical_residues": removed or [], "modifications": modifications or [], "removed_groups": groups or [],
    }}


@pytest.mark.parametrize("collection", ["templates", "functional_modules"])
@pytest.mark.parametrize("removed", [["DOPA"] * 4, [{"residue": "DOPA", "count": 4}], ["an unknown amino-acid residue"]])
def test_success_cannot_explicitly_remove_residues(collection, removed):
    error = sequence_normalization_error({}, {collection: [record(removed=removed)]})
    assert error and collection + "[0]" in error


@pytest.mark.parametrize("kind", ["non_standard_residue", "noncanonical_residue", "modified amino acid"])
def test_explicit_residue_exclusion_is_rejected_without_removed_list(kind):
    row = record(modifications=[{"type": kind, "residue": "a modified residue", "in_backbone": False}])
    assert sequence_normalization_error({}, {"templates": [row]})


def test_complete_parent_mapping_and_phosphorylation_are_allowed():
    full = record(modifications=[{"type": "non_standard_residue", "positions": [1, 2, 3, 4], "canonical_residue": "Y"}])
    full["normalized_sequence"] = full["sequence_normalization"]["normalized_sequence"] = "YYYYSSSSSAKAGA"
    phosphate = record(modifications=[{"type": "phosphorylation", "position": 2, "residue": "S"}])
    assert sequence_normalization_error({}, {"templates": [full, phosphate]}) is None


def test_annotation_terminal_groups_and_glycans_are_not_residue_deletions():
    row = record(groups=["Ac-", "[P] phosphate marker", "GlcNAc"], modifications=[{"type": "glycosylation", "in_backbone": False}])
    assert sequence_normalization_error({}, {"templates": [row]}) is None


def test_unresolved_diagnostics_are_not_marked_successful():
    assert sequence_normalization_error({}, {"templates": [record(success=False, removed=["unknown"])]}) is None


def test_unchanged_historical_partial_result_does_not_block_unrelated_edits():
    before = {"templates": [record(removed=["unknown"])]}
    after = deepcopy(before)
    after["templates"][0]["notes"] = "Unrelated provenance correction"
    assert sequence_normalization_error(before, after) is None


def test_guard_returns_error_before_any_database_write():
    class NoDatabaseAccess:
        def query(self, *_):
            pytest.fail("Invalid normalization must be rejected before database save")
    winner = SimpleNamespace(data={})
    data = {"templates": [record(removed=["unknown"])]}
    with trace_scope(processor_id="seq_norm"):
        outcome = _apply_projection_review_save(NoDatabaseAccess(), winner, data, "", datetime.now(timezone.utc))
    assert "error" in outcome


def test_guard_does_not_change_other_processors(monkeypatch):
    import mkb.agents.tools.projection_review as review
    def should_not_run(*_):
        pytest.fail("Other processors must not invoke seq_norm policy")
    monkeypatch.setattr(review, "sequence_normalization_error", should_not_run)
    class SpaceMissing:
        def query(self, *_): return self
        def filter_by(self, **_): return self
        def first(self): return None
    with trace_scope(processor_id="default"):
        outcome = _apply_projection_review_save(SpaceMissing(), SimpleNamespace(space_id="space", data={}), {}, "", datetime.now(timezone.utc))
    assert outcome == {"error": "Space space not found."}


def test_declared_phosphate_marker_cannot_be_an_extra_proline():
    row = record(modifications=[{"type": "ptm", "modification": "phosphoserine", "residue": "S", "position": 2, "source_token": "S<sup>P</sup>"}])
    row["sequence"] = "AS[P]APYGT"
    row["normalized_sequence"] = row["sequence_normalization"]["normalized_sequence"] = "ASPAPYGT"
    assert sequence_normalization_error({}, {"templates": [row]})
    row["normalized_sequence"] = row["sequence_normalization"]["normalized_sequence"] = "ASAPYGT"
    assert sequence_normalization_error({}, {"templates": [row]}) is None


def test_bare_bracketed_proline_is_not_unconditionally_phosphate():
    row = record()
    row["sequence"] = "AS[P]G"
    row["normalized_sequence"] = row["sequence_normalization"]["normalized_sequence"] = "ASPG"
    assert sequence_normalization_error({}, {"templates": [row]}) is None
    # A phosphoserine could coexist with a separately bracketed Pro; a site
    # alone is not proof that the source bracket is a phosphate annotation.
    row["sequence_normalization"]["modifications"] = [{"type": "phosphorylation", "residue": "S", "position": 2}]
    assert sequence_normalization_error({}, {"templates": [row]}) is None


def test_other_phosphorylation_notations_are_outside_marker_check():
    for raw in ["AS_pG", "ASpG", "A[pSer]G", "[(AS)2]3", "GlcNAc-AS(p)G"]:
        row = record(modifications=[{"type": "phosphorylation", "residue": "S", "position": 2}])
        row["sequence"] = raw
        assert sequence_normalization_error({}, {"templates": [row]}) is None


@pytest.mark.parametrize("key,token", [("source_token", "[P]"), ("original_source_token", "S[P]"), ("original_token", "S^P"), ("original", "S[P]")])
def test_source_token_fields_used_by_native_review_outputs(key, token):
    row = record(modifications=[{"modification_type": "phosphorylation", "residue": "S", "position": 2, key: token}])
    row["sequence"] = "AS[P]G"
    row["normalized_sequence"] = row["sequence_normalization"]["normalized_sequence"] = "ASPG"
    assert sequence_normalization_error({}, {"templates": [row]})
    row["normalized_sequence"] = row["sequence_normalization"]["normalized_sequence"] = "ASG"
    assert sequence_normalization_error({}, {"templates": [row]}) is None
