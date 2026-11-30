from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from parser_agent.revisions import canonical_revision_id


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceConfig(ContractModel):
    default_year: int | None = Field(default=None, ge=1, le=9999)
    timezone: str | None = None


class RawObservation(ContractModel):
    raw: str = Field(min_length=1)
    source: SourceConfig = Field(default_factory=SourceConfig)
    target: str = "research"


class ValueOccurrence(ContractModel):
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class ObservedValue(ContractModel):
    value: str = Field(min_length=1)
    proposed_name: str = Field(min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    meaning: str = Field(min_length=1)
    confidence: Literal["observed", "inferred", "hypothesis"]
    parser_requirement: Literal["required_output", "optional_output", "free_text", "unknown"] = "required_output"
    occurrences: list[ValueOccurrence] = Field(default_factory=list)
    ambiguous_location: bool = False


class InitialInterpretation(ContractModel):
    summary: str = Field(min_length=1)
    envelope: str | None = None
    payload: str | None = None
    identifiers: list[str] = Field(default_factory=list)
    stable_identifiers: list[str] = Field(default_factory=list)
    observed_values: list[ObservedValue] = Field(default_factory=list)
    participants: list[str] = Field(default_factory=list)
    action: str | None = None
    result: str | None = None
    uncertainties: list[str] = Field(default_factory=list)
    search_query: str = Field(min_length=1)


class CandidateReference(ContractModel):
    family_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    revision_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    score: float | None = None


class CandidateSet(ContractModel):
    query: str = Field(min_length=1)
    candidates: list[CandidateReference] = Field(default_factory=list)


class StructureLayer(ContractModel):
    path: str = Field(min_length=1)
    format: str = Field(min_length=1)
    role: Literal["envelope", "payload", "value"]
    transform: str | None = None
    confidence: Literal["observed", "inferred", "hypothesis"]


class RecordField(ContractModel):
    name: str = Field(min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    category: Literal["static", "dynamic"]
    type: str = Field(min_length=1)
    required: bool
    source: str = Field(min_length=1)


class FormatFeature(ContractModel):
    property: str = Field(min_length=1)
    implication: str = Field(min_length=1)


class Pitfall(ContractModel):
    name: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)
    remediation: str = Field(min_length=1)


class GrokPattern(ContractModel):
    name: str = Field(min_length=1)
    definition: str = Field(min_length=1)
    description: str = Field(min_length=1)
    positive_examples: list[str] = Field(default_factory=list)
    negative_examples: list[str] = Field(default_factory=list)


class GrokLayer(ContractModel):
    name: str = Field(min_length=1)
    source: str = Field(min_length=1)
    pattern: str = Field(min_length=1)


class FieldConstraint(ContractModel):
    field: str = Field(min_length=1)
    equals: str | int | float | bool | None = None
    allowed_when: dict[str, list[str]] = Field(default_factory=dict)
    required_when: dict[str, list[str]] = Field(default_factory=dict)
    description: str = Field(min_length=1)


class PipelineStage(ContractModel):
    name: str = Field(min_length=1)
    codec: Literal["grok", "cef", "csv", "kv", "json", "xml", "leef", "cee", "syslog", "base64", "percent"]
    source: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class ParserDefinition(ContractModel):
    kind: Literal["grok", "pipeline"] = "grok"
    patterns: list[GrokPattern] = Field(default_factory=list)
    layers: list[GrokLayer] = Field(default_factory=list)
    stages: list[PipelineStage] = Field(default_factory=list)
    constraints: list[FieldConstraint] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_mode(self) -> Self:
        if self.kind == "grok" and (not self.layers or self.stages):
            raise ValueError("Grok requires layers and forbids stages")
        if self.kind == "pipeline" and (not self.stages or self.layers or self.patterns):
            raise ValueError("Pipeline requires stages and forbids layers/patterns")
        return self


class ProvenanceSegment(ContractModel):
    input_start: int = Field(ge=0)
    input_end: int = Field(ge=0)
    output_start: int = Field(ge=0)
    output_end: int = Field(ge=0)

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.input_end < self.input_start or self.output_end < self.output_start:
            raise ValueError("provenance segment end must not precede start")
        return self


class CaptureSpan(ContractModel):
    field: str = Field(min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    layer: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    byte_start: int = Field(ge=0)
    byte_end: int = Field(ge=0)
    verbatim: bool = True
    segments: list[ProvenanceSegment] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.end < self.start or self.byte_end < self.byte_start:
            raise ValueError("capture span end must not precede start")
        return self


class ParserResult(ContractModel):
    ok: bool
    captures: dict[str, str] = Field(default_factory=dict)
    spans: list[CaptureSpan] = Field(default_factory=list)
    residual: str = ""
    error: str | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    failed_layer: str | None = None


class CoverageIssue(ContractModel):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    evidence_value: str | None = None
    field: str | None = None


class CoverageBinding(ContractModel):
    observed_name: str = Field(min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    record_fields: list[str] = Field(min_length=1)
    relation: Literal["exact", "contains", "decomposes"]
    reason: str = Field(min_length=1)


class CoverageBindingPlan(ContractModel):
    bindings: list[CoverageBinding] = Field(default_factory=list)


class CoverageReport(ContractModel):
    ok: bool
    covered_fields: list[str] = Field(default_factory=list)
    issues: list[CoverageIssue] = Field(default_factory=list)
    bindings: list[CoverageBinding] = Field(default_factory=list)


class CandidateEvidence(ContractModel):
    candidate: CandidateReference
    matched: bool
    parser_result: ParserResult
    coverage: CoverageReport
    record: dict[str, str] = Field(default_factory=dict)
    validation_issues: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


DecisionKind = Literal["reuse", "extend_layer", "new_variant", "new_family", "research", "unknown"]


class ResearchDecision(ContractModel):
    kind: DecisionKind
    family_id: str | None = None
    revision: int | None = Field(default=None, ge=1)
    baseline: CandidateReference | None = None
    reason: str = Field(min_length=1)


class SemanticSpecification(ContractModel):
    essence: str = Field(min_length=1)
    structure: list[StructureLayer] = Field(default_factory=list)
    strategy: list[str] = Field(default_factory=list)
    record_schema: list[RecordField] = Field(default_factory=list)
    format_features: list[FormatFeature] = Field(default_factory=list)
    pitfalls: list[Pitfall] = Field(default_factory=list)


class Observation(ContractModel):
    raw: str = Field(min_length=1)
    expected: dict[str, str | int | float | bool] = Field(default_factory=dict)


class ParserBaseline(ContractModel):
    revision_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    kind: Literal["grok", "pipeline"] = "grok"
    require_backward_compatibility: bool = False
    layers: list[GrokLayer] = Field(default_factory=list)
    patterns: dict[str, str] = Field(default_factory=dict)
    stages: list[PipelineStage] = Field(default_factory=list)
    record_schema: list[RecordField] = Field(default_factory=list)
    observations: list[Observation] = Field(default_factory=list)
    constraints: list[FieldConstraint] = Field(default_factory=list)


class FamilyDescription(ContractModel):
    summary: str = Field(min_length=1)
    event_semantics: str = Field(min_length=1)
    envelope_and_payload: str = Field(min_length=1)
    dispatch: str = Field(min_length=1)
    applicability: str = Field(min_length=1)
    exclusions: str = Field(min_length=1)


class ParserDescription(ContractModel):
    summary: str = Field(min_length=1)
    input_contract: str = Field(min_length=1)
    layering: str = Field(min_length=1)
    output_contract: str = Field(min_length=1)
    revision_reason: str = Field(min_length=1)
    regression_and_limitations: str = Field(min_length=1)


class ParserCandidate(ContractModel):
    parser: ParserDefinition
    observations: list[Observation] = Field(min_length=1)
    family_description: FamilyDescription
    parser_description: ParserDescription


class ResearchProposal(ContractModel):
    decision: ResearchDecision
    specification: SemanticSpecification | None = None
    candidate: ParserCandidate | None = None

    @model_validator(mode="after")
    def check_proposal(self) -> Self:
        if self.decision.kind == "unknown":
            if self.specification is not None or self.candidate is not None:
                raise ValueError("Unknown research forbids specification and candidate")
            return self
        if self.decision.kind not in {"extend_layer", "new_variant", "new_family"}:
            raise ValueError("Research proposal requires extend_layer, new_variant, new_family or unknown")
        if self.specification is None or self.candidate is None:
            raise ValueError("Actionable research requires specification and candidate")
        return self


class VerificationReport(ContractModel):
    ok: bool
    candidate: list[dict[str, Any]] = Field(default_factory=list)
    baseline: list[dict[str, Any]] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class ReviewIssue(ContractModel):
    area: Literal["analysis", "specification", "parser", "candidate_selection"]
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    evidence: list[str] = Field(default_factory=list)


class ReviewReport(ContractModel):
    accepted: bool
    summary: str = Field(min_length=1)
    issues: list[ReviewIssue] = Field(default_factory=list)


class ReviewRequest(ContractModel):
    observation: RawObservation
    analysis: InitialInterpretation
    decision: ResearchDecision
    specification: SemanticSpecification
    candidate: ParserCandidate
    verification: VerificationReport
    reuse: bool = False


class RevisionPlan(ContractModel):
    family_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    revision_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    parser: ParserDefinition
    specification: SemanticSpecification
    record_schema: list[RecordField]
    evidence: list[str] = Field(min_length=1)
    family_description: FamilyDescription
    parser_description: ParserDescription
    verification: VerificationReport

    @model_validator(mode="after")
    def assign_revision_id(self) -> Self:
        content = {
            "parser": self.parser.model_dump(mode="json"),
            "specification": self.specification.model_dump(mode="json"),
            "record_schema": [field.model_dump(mode="json") for field in self.record_schema],
            "family_description": self.family_description.model_dump(mode="json"),
            "parser_description": self.parser_description.model_dump(mode="json"),
        }
        computed = canonical_revision_id(content)
        if self.revision_id is not None and self.revision_id != computed:
            raise ValueError("revision_id_content_mismatch")
        self.revision_id = computed
        return self


class StoredRevision(ContractModel):
    family_id: str = Field(min_length=1)
    revision: int = Field(ge=1)
    revision_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["saved", "unchanged"]
    content: dict[str, Any]
    indexed: bool


class Response(ContractModel):
    essence: str = Field(min_length=1)
    structure: list[StructureLayer] = Field(default_factory=list)
    strategy: list[str] = Field(default_factory=list)
    record_schema: list[RecordField] = Field(default_factory=list)
    format_features: list[FormatFeature] = Field(default_factory=list)
    pitfalls: list[Pitfall] = Field(default_factory=list)
    parser: ParserDefinition


class ResearchOutcome(ContractModel):
    status: Literal["reused", "created", "unknown", "failed"]
    response: Response | None = None
    family_id: str | None = None
    revision: int | None = None
    revision_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    research_id: int | None = None
    reason: str | None = None
    error: str | None = None


class WorkflowProgress(ContractModel):
    current_stage: str = "queued"
    completed_stages: list[str] = Field(default_factory=list)
    decision: DecisionKind | None = None
    repair_iteration: int = Field(default=0, ge=0)


class StageRequest(ContractModel):
    stage: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    activity_timeout_seconds: float = Field(default=180.0, gt=0)
    max_stage_attempts: int = Field(default=3, ge=1)


class StageResult(ContractModel):
    stage: str = Field(min_length=1)
    result: Any


class StageError(ContractModel):
    stage: str = Field(min_length=1)
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    evidence: list[str] = Field(default_factory=list)
    recovery: str | None = None
    retryable: bool = False
