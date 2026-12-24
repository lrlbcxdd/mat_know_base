"""Canonical graph/projection identity, evidence, merge, and patch rules."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


def canonical_label(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def relation_identity(source: Any, relation: Any, target: Any) -> tuple[str, str, str]:
    return canonical_label(source), canonical_label(relation), canonical_label(target)


def unique_strings(values: Any) -> list[str]:
    items = values if isinstance(values, list) else ([] if values is None else [values])
    result: list[str] = []
    seen: set[str] = set()
    for value in items:
        text = str(value).strip()
        key = canonical_label(text)
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def preserve_evidence(*groups: list[dict] | None, limit: int = 50) -> list[dict]:
    """Union evidence records without losing distinct paper/path/snippet provenance."""
    result: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    for group in groups:
        for raw in group or []:
            if not isinstance(raw, dict):
                continue
            item = {key: str(raw.get(key) or "").strip() for key in ("project_id", "frame_id", "field_path", "snippet")}
            item = {key: value for key, value in item.items() if value}
            identity = tuple(item.get(key, "") for key in ("project_id", "frame_id", "field_path", "snippet"))
            if item and identity not in seen:
                seen.add(identity)
                result.append(item)
    return result[:limit]


def merge_aliases(canonical: str, *alias_groups: Any) -> list[str]:
    aliases = unique_strings([item for group in alias_groups for item in unique_strings(group)])
    canonical_key = canonical_label(canonical)
    return [alias for alias in aliases if canonical_label(alias) != canonical_key]


def parse_patch_path(path: str) -> list[str | int]:
    parts: list[str | int] = []
    token = ""
    index = 0
    while index < len(path):
        char = path[index]
        if char == ".":
            if token:
                parts.append(token)
                token = ""
        elif char == "[":
            if token:
                parts.append(token)
                token = ""
            close = path.find("]", index)
            value = path[index + 1:close].strip() if close >= 0 else ""
            if close < 0 or not value.isdigit():
                raise ValueError(f"Invalid patch path {path!r}")
            parts.append(int(value))
            index = close
        else:
            token += char
        index += 1
    if token:
        parts.append(token)
    if not parts:
        raise ValueError("Patch path cannot be empty")
    return parts


def set_patch_value(data: Any, path: str, value: Any) -> None:
    parts = parse_patch_path(path)
    current = data
    for part in parts[:-1]:
        if isinstance(part, int):
            if not isinstance(current, list) or part >= len(current):
                raise ValueError(f"Path {path!r} index {part} is out of range")
            current = current[part]
        else:
            if not isinstance(current, dict):
                raise ValueError(f"Path {path!r} expected an object before {part!r}")
            current = current.setdefault(part, {})
    last = parts[-1]
    if isinstance(last, int):
        if not isinstance(current, list) or last >= len(current):
            raise ValueError(f"Path {path!r} index {last} is out of range")
        current[last] = deepcopy(value)
    elif isinstance(current, dict):
        current[last] = deepcopy(value)
    else:
        raise ValueError(f"Path {path!r} expected an object before {last!r}")


def _attached_phosphate_error(row: dict, metadata: dict) -> str | None:
    """Check a simple raw chain when PTM metadata explicitly resolves [P].

    A bare [P] is NOT assigned a universal meaning. A matching declared site
    AND an explicit original/source token must identify the phosphate marker.
    Other notation/repeats are outside this narrow consistency check.
    """
    raw = row.get("sequence", row.get("amino_acid_sequence"))
    if not isinstance(raw, str) or "[" not in raw:
        return None
    canonical = "ACDEFGHIKLMNPQRSTVWY"
    if not re.fullmatch(rf"(?:[{canonical}]|\[[Pp]\])+", raw):
        return None
    sites = set()
    for modification in metadata.get("modifications") or []:
        if not isinstance(modification, dict):
            continue
        labels = " ".join(
            str(modification.get(key) or "")
            for key in ("type", "modification_type", "name", "modification", "one_letter")
        )
        if "phosph" not in labels.lower() and modification.get("one_letter") not in ("pS", "pT", "pY"):
            continue
        residue = modification.get("residue") or modification.get("parent_residue")
        position = modification.get("position")
        source_tokens = {
            str(modification.get(key) or "").strip()
            for key in ("source_token", "original", "original_token", "original_source_token")
        }
        tokens = {
            "[P]", "[p]", f"{residue}[P]", f"{residue}[p]",
            f"{residue}<sup>P</sup>", f"{residue}<sup>p</sup>",
            f"{residue}^P", f"{residue}^p",
        }
        if residue in ("S", "T", "Y") and str(position).isdigit() and source_tokens & tokens:
            sites.add((int(position), residue))
    output, resolved = [], False
    for token in re.findall(rf"[{canonical}]|\[[Pp]\]", raw):
        if token.startswith("["):
            if output and (len(output), output[-1]) in sites:
                resolved = True
                continue
            output.append("P")
        else:
            output.append(token)
    if resolved and row.get("normalized_sequence") != "".join(output):
        return (
            "Declared phosphorylation resolves the attached [P] as a modification, "
            "not an extra residue, but normalized_sequence disagrees with that "
            f"source-derived backbone ({len(output)} residues). Recheck the saved "
            "string, retaining all real residues and the declared modification sites. "
            "No changes were saved."
        )
    return None


def sequence_normalization_error(before: Any, after: Any) -> str | None:
    """Reject explicit partial-success contradictions in changed seq_norm rows.

    This checks declared residue loss, not biological completeness inferred from
    arbitrary notation. Terminal groups/annotations are not amino-acid residues.
    Unchanged historical rows and failure diagnostics are left alone.
    """
    if not isinstance(after, dict):
        return None
    before = before if isinstance(before, dict) else {}
    for collection in ("templates", "functional_modules"):
        old_rows = before.get(collection) or []
        for index, row in enumerate(after.get(collection) or []):
            if not isinstance(row, dict):
                continue
            previous = (
                old_rows[index]
                if index < len(old_rows) and isinstance(old_rows[index], dict) else {}
            )
            keys = ("normalized_sequence", "sequence_normalization")
            if all(previous.get(key) == row.get(key) for key in keys):
                continue
            metadata = row.get("sequence_normalization")
            if not isinstance(metadata, dict) or metadata.get("success") is not True:
                continue
            excluded = metadata.get("removed_noncanonical_residues")
            for modification in metadata.get("modifications") or []:
                if not isinstance(modification, dict):
                    continue
                kind = str(modification.get("type") or "").lower()
                if modification.get("in_backbone") is False and ("residue" in kind or "amino" in kind):
                    excluded = True
            if excluded:
                return (
                    f"{collection}[{index}]: seq_norm success=true cannot omit amino-acid "
                    "residues from the parent backbone. Preserve each position using an "
                    "established parent-residue mapping and record the modification. "
                    "If a parent identity is unresolved, leave normalized_sequence empty "
                    "and report success=false. No changes were saved."
                )
            phosphate_error = _attached_phosphate_error(row, metadata)
            if phosphate_error:
                return f"{collection}[{index}]: {phosphate_error}"
    return None
