"""Transport-independent, versioned benchmark contracts."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ObjectRef(Contract):
    bucket: Literal["benchmarks"]
    key: str = Field(pattern=r"^sha256/[0-9a-f]{2}/[0-9a-f]{64}$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0)


class Document(Contract):
    name: str = Field(min_length=1)
    kind: Literal["maintext", "supplement", "resource"] = "maintext"
    media_type: str = "text/markdown"
    object: ObjectRef

    @model_validator(mode="after")
    def safe_name(self):
        from pathlib import PurePosixPath
        path = PurePosixPath(self.name)
        if path.is_absolute() or ".." in path.parts or "\\" in self.name or str(path) == ".":
            raise ValueError("Document name must be a safe relative path")
        if self.kind != "resource" and len(path.parts) != 1:
            raise ValueError("Prepared text names must be basenames; resource names may contain folders")
        return self


class Target(BaseModel):
    model_config = ConfigDict(extra="allow")
    target_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    count_unit_ids: list[str] = Field(min_length=1)
    backbone: str | None = None
    acceptance_criteria: str = ""
    components: list[dict[str, Any]] = Field(default_factory=list)


class NotationPolicy(Contract):
    """Source-adjudicated notation, fixed before looking at predictions."""
    attached_p: Literal["ambiguous", "phosphate", "proline"] = "ambiguous"
    evidence: str = ""

    @model_validator(mode="after")
    def requires_evidence(self):
        if self.attached_p != "ambiguous" and not self.evidence.strip():
            raise ValueError("An attached [P] convention requires source evidence")
        return self


class Case(BaseModel):
    model_config = ConfigDict(extra="allow")
    case_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    method: Literal["rule_backbone", "llm_judge"]
    targets: list[Target] = Field(min_length=1)
    auxiliary_backbones: list[str] = Field(default_factory=list)
    auxiliary_policy: str = "仅GT明确允许的辅助对象中性处理。"
    documents: list[Document] = Field(default_factory=list)
    source_scope: str = "maintext_and_available_supplements"
    notation_policy: NotationPolicy = Field(default_factory=NotationPolicy)

    @model_validator(mode="after")
    def valid_targets(self):
        names = [d.name for d in self.documents]
        if len(names) != len(set(names)):
            raise ValueError("Document names must be unique within a case")
        ids = [t.target_id for t in self.targets]
        units = [u for t in self.targets for u in t.count_unit_ids]
        if len(ids) != len(set(ids)) or len(units) != len(set(units)):
            raise ValueError("Duplicate target/count-unit ID within a case")
        if self.method == "rule_backbone":
            bases = [t.backbone for t in self.targets]
            if any(not s or not set(s) <= set("ACDEFGHIKLMNPQRSTVWY") for s in bases):
                raise ValueError("Rule targets require complete canonical backbones")
            if len(set(bases)) != len(bases) or any(len(t.count_unit_ids) != 1 for t in self.targets):
                raise ValueError("Rule targets must be deduplicated by backbone")
            if any(not s or not set(s) <= set("ACDEFGHIKLMNPQRSTVWY") for s in self.auxiliary_backbones):
                raise ValueError("Rule auxiliary backbones must be complete canonical backbones")
        elif any(not t.acceptance_criteria.strip() for t in self.targets):
            raise ValueError("Judge targets require acceptance criteria")
        return self


class MeasurementTarget(Contract):
    target_id: str = Field(min_length=1)
    measurement: dict[str, Any]
    source_type: str = Field(min_length=1)
    lower: float = Field(gt=0, allow_inf_nan=False)
    upper: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_interval(self):
        from .ionics.values import triple, conductivity
        key = triple(self.measurement)
        if None in key or not conductivity(self.lower) <= key[2] <= conductivity(self.upper):
            raise ValueError("Expected a valid triple within its frozen conductivity interval")
        if self.source_type != "图读" and self.lower != self.upper:
            raise ValueError("Directly reported values require exact bounds")
        return self


class IonicCase(Contract):
    case_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    method: Literal["ionic_conductivity_v1"]
    targets: list[MeasurementTarget]
    documents: list[Document] = Field(default_factory=list)
    noncore: list[dict[str, Any]] = Field(default_factory=list)
    empty_reason: str = ""
    doi: str = ""

    @model_validator(mode="after")
    def validate_scope(self):
        if bool(self.targets) == bool(self.empty_reason.strip()):
            raise ValueError("Only a reviewed empty case must specify an empty_reason")
        for names in ([t.target_id for t in self.targets], [d.name for d in self.documents]):
            if len(names) != len(set(names)):
                raise ValueError("Duplicate measurement ID or document name")
        if any(x.get("status") not in ("辅助", "排除") for x in self.noncore):
            raise ValueError("Unexpected noncore status")
        return self


class Manifest(Contract):
    schema_version: Literal["1"] = "1"
    cases: list[Case | IonicCase] = Field(min_length=1)
    evaluation_only: bool = False
    description: str = ""

    @model_validator(mode="after")
    def unique_cases(self):
        if len({isinstance(c, IonicCase) for c in self.cases}) != 1:
            raise ValueError("Separate ionic and mineral benchmarks")
        ids = [c.case_id for c in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate case_id")
        return self


class Prediction(Contract):
    case_id: str
    status: Literal["COMPLETED", "NOT_RELEVANT", "FAILED", "CANCELLED", "INTERRUPTED"] = "COMPLETED"
    templates: list[dict[str, Any]]
    error: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)


class IonicPrediction(Contract):
    case_id: str
    status: Literal["COMPLETED", "NOT_RELEVANT", "FAILED", "CANCELLED", "INTERRUPTED"] = "COMPLETED"
    measurements: list[dict[str, Any]]
    error: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def explicit_empty(self):
        if self.status != "COMPLETED" and self.measurements:
            raise ValueError("Only completed ionic predictions may contain measurements")
        return self


class Bundle(Contract):
    schema_version: Literal["1"] = "1"
    version_id: str
    stage: Literal["initial", "final", "external"] = "external"
    source_label: str = "External result"
    predictions: list[Prediction | IonicPrediction]
    infer_run_id: str | None = None

    @model_validator(mode="after")
    def unique_predictions(self):
        ids = [p.case_id for p in self.predictions]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate prediction case_id")
        return self


class AgentSpec(Contract):
    space_id: str
    model: str = Field(min_length=1)
    mode: Literal["initial_only", "initial_and_postprocess"] = "initial_and_postprocess"
    tool_mode: Literal["closed_documents"] = "closed_documents"
    timeout_seconds: int = Field(default=120, ge=10, le=600)
    evaluate_after: bool = False
    eval_spec: EvalSpec | None = None


class EvalSpec(Contract):
    model: str = "openai/DeepSeek-V4.1-Flash-1017"
    temperature: float = 0
    max_tokens: int = Field(default=3000, ge=512, le=12000)
    timeout_seconds: int = Field(default=120, ge=10, le=600)
    reuse_judge: bool = True
    thinking: Literal["disabled", "enabled"] = "disabled"
    reasoning_effort: Literal["low", "high", "max"] = "high"
    scorer_version: Literal["core_backbone_v1"] = "core_backbone_v1"


AgentSpec.model_rebuild()
