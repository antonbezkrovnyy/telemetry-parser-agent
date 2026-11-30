from pathlib import Path
from typing import Literal, cast
from unittest.mock import patch

import pytest
from langchain_core.language_models import BaseChatModel

from parser_agent.activities.acceptance import AcceptanceActivity
from parser_agent.activities.coverage import CoverageActivity
from parser_agent.activities.decision import DecisionActivity
from parser_agent.activities.execution import ExecutionActivity
from parser_agent.activities.registry import RegistryActivity
from parser_agent.activities.research import ResearchActivity
from parser_agent.activities.review import ReviewActivity
from parser_agent.activities.revision import RevisionActivity
from parser_agent.activities.specification import SpecificationActivity
from parser_agent.activities.verification import VerificationActivity
from parser_agent.config import load_settings
from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    CandidateSet,
    CaptureSpan,
    CoverageBinding,
    CoverageBindingPlan,
    CoverageIssue,
    CoverageReport,
    FamilyDescription,
    GrokLayer,
    GrokPattern,
    InitialInterpretation,
    Observation,
    ObservedValue,
    ParserCandidate,
    ParserDefinition,
    ParserDescription,
    ParserResult,
    PipelineStage,
    ProvenanceSegment,
    RawObservation,
    RecordField,
    ResearchDecision,
    ResearchProposal,
    ReviewIssue,
    ReviewReport,
    ReviewRequest,
    RevisionPlan,
    SemanticSpecification,
    StructureLayer,
    VerificationReport,
)
from parser_agent.errors import StageFailure
from parser_agent.registry import Registry
from parser_agent.stage_definitions import get_stage, serialize_result
from parser_agent.tools import tools_for_stage


def parser_definition() -> ParserDefinition:
    return ParserDefinition(
        patterns=[
            GrokPattern(
                name="WORD",
                definition="[A-Za-z]+",
                description="Word",
                positive_examples=["event"],
                negative_examples=["123"],
            )
        ],
        layers=[GrokLayer(name="event", source="raw", pattern="%{WORD:msg_id}")],
    )


def specification(required: bool = True) -> SemanticSpecification:
    return SemanticSpecification(
        essence="Event",
        structure=[
            StructureLayer(path="$", format="text", role="envelope", confidence="observed"),
            StructureLayer(path="$.msg_id", format="word", role="value", confidence="observed"),
        ],
        record_schema=[
            RecordField(name="raw", category="dynamic", type="string", required=True, source="$"),
            RecordField(name="msg_id", category="dynamic", type="string", required=required, source="$.msg_id"),
        ],
    )


def candidate(parser: ParserDefinition | None = None, raw: str = "event") -> ParserCandidate:
    return ParserCandidate(
        parser=parser or parser_definition(),
        observations=[Observation(raw=raw)],
        family_description=FamilyDescription(
            summary="Event",
            event_semantics="Event",
            envelope_and_payload="Raw event",
            dispatch="event",
            applicability="Events",
            exclusions="Other",
        ),
        parser_description=ParserDescription(
            summary="Event parser",
            input_contract="Raw",
            layering="One layer",
            output_contract="msg_id",
            revision_reason="Test",
            regression_and_limitations="None",
        ),
    )


def analysis(
    requirement: Literal["required_output", "optional_output", "free_text", "unknown"] = "required_output",
) -> InitialInterpretation:
    return InitialInterpretation(
        summary="Event",
        stable_identifiers=["event"],
        observed_values=[
            ObservedValue(
                value="event",
                proposed_name="msg_id",
                meaning="Event id",
                confidence="observed",
                parser_requirement=requirement,
            )
        ],
        uncertainties=[],
        search_query="event",
    )


def review_request(verification: VerificationReport) -> ReviewRequest:
    spec = specification()
    return ReviewRequest(
        observation=RawObservation(raw="event"),
        analysis=analysis(),
        decision=ResearchDecision(kind="new_family", reason="Test"),
        specification=spec,
        candidate=candidate(),
        verification=verification,
    )


def test_contract_model_validators_reject_invalid_modes_and_spans() -> None:
    stage = PipelineStage(name="kv", codec="kv", source="raw")
    with pytest.raises(ValueError, match="Grok requires layers"):
        ParserDefinition(kind="grok", stages=[stage])
    with pytest.raises(ValueError, match="Pipeline requires stages"):
        ParserDefinition(kind="pipeline", layers=[GrokLayer(name="event", source="raw", pattern="x")])
    with pytest.raises(ValueError, match="provenance segment"):
        ProvenanceSegment(input_start=2, input_end=1, output_start=0, output_end=0)
    with pytest.raises(ValueError, match="capture span"):
        CaptureSpan(field="value", layer="raw", start=2, end=1, byte_start=0, byte_end=0)


def test_stage_lookup_and_result_serialization_cover_all_forms() -> None:
    with pytest.raises(ValueError, match="Unknown stage"):
        get_stage("missing")
    model = ResearchDecision(kind="new_family", reason="Test")
    assert serialize_result(model) == model.model_dump(mode="json")
    assert serialize_result([model, "raw"]) == [model.model_dump(mode="json"), "raw"]
    assert serialize_result("raw") == "raw"


def test_load_settings_uses_documented_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "TEMPORAL_ADDRESS",
        "TEMPORAL_NAMESPACE",
        "PARSER_AGENT_TASK_QUEUE",
        "PARSER_AGENT_DB",
        "PHOENIX_ENABLED",
        "PHOENIX_PROJECT",
        "PHOENIX_COLLECTOR_ENDPOINT",
        "PHOENIX_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert settings.temporal_address == "127.0.0.1:7233"
    assert settings.temporal_namespace == "default"
    assert settings.task_queue == "parser-agent"
    assert settings.database == Path("parser_agent.db")
    assert settings.phoenix_enabled is False
    assert settings.phoenix_project == "parser-agent"
    assert settings.phoenix_collector_endpoint == "http://127.0.0.1:6006"
    assert settings.phoenix_api_key is None


def test_acceptance_missing_revision_and_unknown_feedback(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = AcceptanceActivity(registry)
    reference = CandidateReference(family_id="missing", revision=1)
    with pytest.raises(StageFailure):
        activity.reuse(reference, review_request(VerificationReport(ok=True)))
    decision = ResearchDecision(kind="unknown", reason="Insufficient evidence")
    with patch.object(activity, "_operation_id", return_value="test-operation"):
        outcome = activity.unknown(RawObservation(raw="raw"), analysis(), decision)
    assert outcome.status == "unknown"
    assert registry.list_feedback()["feedback"][0]["summary"] == "Insufficient evidence"
    registry.close()


def test_review_runner_rejects_inconsistent_reports(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    reviewer = ReviewActivity(cast(BaseChatModel, object()), registry)
    accepted_failure = ReviewReport(accepted=True, summary="Invalid")
    assert reviewer._review_issues(accepted_failure, review_request(VerificationReport(ok=False))) == [
        "accepted_review_overrides_verification_failure"
    ]
    accepted_with_issues = ReviewReport(
        accepted=True,
        summary="Invalid",
        issues=[ReviewIssue(area="parser", code="issue", message="Issue")],
    )
    assert reviewer._review_issues(accepted_with_issues, review_request(VerificationReport(ok=True))) == [
        "accepted_review_contains_issues"
    ]
    assert reviewer._review_issues(
        ReviewReport(accepted=False, summary="Invalid"), review_request(VerificationReport(ok=True))
    ) == ["rejected_review_requires_issues"]
    registry.close()


def test_execution_and_baseline_skip_or_fail_missing_revisions(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    reference = CandidateReference(family_id="missing", revision=1)
    candidates = CandidateSet(query="missing", candidates=[reference])
    assert ExecutionActivity(registry).run(RawObservation(raw="raw"), analysis(), candidates) == []
    with pytest.raises(StageFailure):
        RegistryActivity(registry).baseline(reference)
    registry.close()


def evidence_for_coverage() -> CandidateEvidence:
    return CandidateEvidence(
        candidate=CandidateReference(family_id="family", revision=1),
        matched=False,
        parser_result=ParserResult(ok=True, captures={"msg_id": "event"}),
        coverage=CoverageReport(ok=False),
    )


def test_coverage_binding_early_returns_and_missing_revision(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = CoverageActivity(cast(BaseChatModel, object()), registry)
    evidence = evidence_for_coverage()
    evidence.coverage.ok = True
    assert activity.bind(RawObservation(raw="event"), analysis(), evidence) is evidence
    evidence.coverage.ok = False
    evidence.validation_issues = ["invalid"]
    with pytest.raises(StageFailure):
        activity.bind(RawObservation(raw="event"), analysis(), evidence)
    evidence.validation_issues = []
    with pytest.raises(ValueError, match="revision_not_found"):
        activity.bind(RawObservation(raw="event"), analysis(), evidence)
    registry.close()


def test_decision_single_candidate_and_invalid_reuse_branches() -> None:
    activity = DecisionActivity()
    evidence = evidence_for_coverage()
    interpretation = analysis()
    interpretation.identifiers = ["family"]
    decision = activity.run(RawObservation(raw="event"), interpretation, [evidence])
    assert decision.kind == "new_variant"
    interpretation.identifiers = []
    evidence.parser_result.captures = {}
    assert activity.run(RawObservation(raw="event"), interpretation, [evidence]).kind == "new_family"
    evidence.parser_result.failed_layer = "payload"
    assert activity.run(RawObservation(raw="event"), interpretation, [evidence]).kind == "extend_layer"
    second = evidence_for_coverage()
    second.candidate = CandidateReference(family_id="other", revision=1)
    assert activity.run(RawObservation(raw="event"), interpretation, [evidence, second]).kind == "research"
    request = review_request(VerificationReport(ok=True))
    request.decision.family_id = None
    with pytest.raises(StageFailure):
        activity.from_reuse_review(request, ReviewReport(accepted=False, summary="Rejected"))


def test_specification_analysis_issues_and_raw_canonicalization(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = SpecificationActivity(cast(BaseChatModel, object()), registry)
    assert activity.analysis_issues(specification(required=False), analysis()) == [
        "required_output_contract_mismatch:msg_id"
    ]
    assert activity.analysis_issues(specification(), analysis(requirement="free_text")) == []
    missing_analysis = analysis()
    missing_analysis.observed_values[0].proposed_name = "other"
    assert activity.analysis_issues(specification(), missing_analysis) == ["observed_field_not_declared:other"]
    spec = specification()
    spec.structure.append(StructureLayer(path="$.other", format="text", role="value", confidence="observed"))
    spec.record_schema.append(
        RecordField(name="other", category="dynamic", type="string", required=False, source="$.missing")
    )
    assert activity.analysis_issues(spec, analysis()) == ["contract_source_mismatch:other:$.missing"]
    registry.close()


def test_verification_contract_early_exit_and_missing_reuse(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = VerificationActivity(registry)
    invalid_spec = specification(required=False)
    report = activity.run(RawObservation(raw="event"), analysis(), candidate(), invalid_spec)
    assert not report.ok
    assert "required_output_contract_mismatch:msg_id" in report.issues
    with pytest.raises(ValueError, match="revision_not_found"):
        activity.reuse(
            RawObservation(raw="event"),
            analysis(),
            CandidateReference(family_id="missing", revision=1),
        )
    registry.close()


def test_verification_contract_skips_free_text_and_checks_pipeline_and_grok_conflicts(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = VerificationActivity(registry)
    assert activity._contract_issues(candidate(), specification(), analysis(requirement="unknown")) == []
    missing_analysis = analysis()
    missing_analysis.observed_values[0].proposed_name = "other"
    assert activity._contract_issues(candidate(), specification(), missing_analysis) == [
        "observed_field_not_declared:other"
    ]
    pipeline = ParserDefinition(
        kind="pipeline",
        stages=[PipelineStage(name="event", codec="grok", source="raw", params={"pattern": "event", "patterns": {}})],
    )
    assert activity._contract_issues(candidate(pipeline), specification(), analysis()) == []
    registry.save_grok(
        GrokPattern(
            name="WORD",
            definition="DIFFERENT",
            description="Word",
            positive_examples=["DIFFERENT"],
            negative_examples=["event"],
        )
    )
    assert activity._contract_issues(candidate(), specification(), analysis()) == ["grok_registry_conflict:WORD"]
    registry.close()


def test_revision_rejects_unverified_and_generates_fallback_family_id() -> None:
    activity = RevisionActivity()
    with pytest.raises(StageFailure):
        activity.run(
            RawObservation(raw="event"),
            analysis(),
            ResearchDecision(kind="new_family", reason="Test"),
            specification(),
            candidate(),
            VerificationReport(ok=False, issues=["invalid"]),
        )
    interpretation = analysis()
    interpretation.stable_identifiers = []
    spec = specification()
    spec.essence = "Событие"
    plan = activity.run(
        RawObservation(raw="event"),
        interpretation,
        ResearchDecision(kind="new_family", reason="Test"),
        spec,
        candidate(),
        VerificationReport(ok=True),
    )
    assert plan.family_id.startswith("event-")
    assert plan.revision == 1


def test_coverage_plan_returns_assessment_issues(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = CoverageActivity(cast(BaseChatModel, object()), registry)
    evidence = evidence_for_coverage()
    evidence.parser_result.captures = {}
    issues = activity._plan_issues(
        CoverageBindingPlan(
            bindings=[
                CoverageBinding(
                    observed_name="msg_id",
                    record_fields=["missing"],
                    relation="exact",
                    reason="Invalid target",
                )
            ]
        ),
        RawObservation(raw="event"),
        analysis(),
        evidence,
        specification().record_schema,
        parser_definition(),
    )
    assert issues
    registry.close()


def test_research_proposal_contract_baseline_validation_and_tools(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    activity = ResearchActivity(cast(BaseChatModel, object()), registry)
    observation = RawObservation(raw="event")
    reference = CandidateReference(family_id="family", revision=1)
    spec = specification()
    current = candidate()
    proposal = ResearchProposal(
        decision=ResearchDecision(
            kind="new_variant",
            family_id="family",
            revision=1,
            baseline=reference,
            reason="Research selected a variant",
        ),
        specification=spec,
        candidate=current,
    )
    assert activity.proposal_issues(proposal, observation, analysis()) == ["research_baseline_not_found"]
    proposal.decision.revision = 2
    assert activity.proposal_issues(proposal, observation, analysis()) == [
        "research_baseline_decision_mismatch",
        "research_baseline_not_found",
    ]
    proposal.decision.baseline = None
    assert activity.proposal_issues(proposal, observation, analysis()) == ["research_baseline_required"]
    proposal.decision.baseline = reference
    proposal.decision.revision = 1
    current.observations[0].raw = "other"
    assert "research_raw_mismatch" in activity.proposal_issues(proposal, observation, analysis())
    current.observations[0].raw = "event"
    family, parser_description = current.family_description, current.parser_description
    registry.save_revision(
        RevisionPlan(
            family_id="family",
            revision=1,
            parser=parser_definition(),
            specification=spec,
            record_schema=spec.record_schema,
            evidence=["event"],
            family_description=family,
            parser_description=parser_description,
            verification=VerificationReport(ok=True),
        )
    )
    assert activity.proposal_issues(proposal, observation, analysis()) == []
    proposal.decision.kind = "new_family"
    assert activity.proposal_issues(proposal, observation, analysis()) == ["research_new_family_baseline_forbidden"]
    unknown = ResearchProposal(decision=ResearchDecision(kind="unknown", reason="Insufficient evidence"))
    assert activity.proposal_issues(unknown, observation, analysis()) == []
    with pytest.raises(ValueError, match="Unknown research forbids"):
        ResearchProposal(
            decision=ResearchDecision(kind="unknown", reason="Invalid"),
            specification=spec,
        )
    with pytest.raises(ValueError, match="Research proposal requires"):
        ResearchProposal(decision=ResearchDecision(kind="reuse", reason="Invalid"))
    with pytest.raises(ValueError, match="Actionable research requires"):
        ResearchProposal(decision=ResearchDecision(kind="new_family", reason="Invalid"))
    names = {tool.name for tool in tools_for_stage("research", registry)}
    assert "get_parser_baseline" in names
    assert "get_parser_family" not in names
    assert "evaluate_candidate" in names
    assert "save_grok_pattern" not in names
    assert "list_parser_families" not in names
    assert "semantic_search_parser_families" not in names
    assert "duckduckgo_search" not in names
    baseline_tool = next(tool for tool in tools_for_stage("research", registry) if tool.name == "get_parser_baseline")
    compact = baseline_tool.invoke({"family_id": "family", "revision": 1})["family"]
    assert "verification" not in compact
    assert "strategy" not in compact["specification"]
    assert "format_features" not in compact["specification"]
    assert "pitfalls" not in compact["specification"]
    assert compact["evidence"] == ["event"]
    assert compact["available_revisions"] == [1]
    assert baseline_tool.invoke({"family_id": "missing", "revision": 1}) == {"ok": False, "family": None}
    for stage in ("specification", "construction"):
        stage_names = {tool.name for tool in tools_for_stage(stage, registry)}
        assert "list_parser_families" not in stage_names
        assert "semantic_search_parser_families" not in stage_names
        assert "get_parser_family" not in stage_names
    detailed = evidence_for_coverage()
    detailed.record = {"raw": "event", "msg_id": "106100"}
    detailed.coverage.issues = [CoverageIssue(code="uncovered_observed_field", message="Repeated verbose message")]
    focused = ResearchActivity._evidence_json(detailed)
    assert "trace" not in focused
    assert "spans" not in focused
    assert '"raw":' not in focused
    assert "Repeated verbose message" not in focused
    assert "validation_issues" in focused
    registry.close()
