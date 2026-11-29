import asyncio
from typing import Any, Literal
from unittest.mock import AsyncMock, patch

import pytest

from parser_agent.contracts import (
    CandidateReference,
    CandidateSet,
    FamilyDescription,
    GrokLayer,
    InitialInterpretation,
    Observation,
    ParserCandidate,
    ParserDefinition,
    ParserDescription,
    RawObservation,
    RecordField,
    ResearchDecision,
    ResearchOutcome,
    ReviewIssue,
    ReviewReport,
    ReviewRequest,
    RevisionPlan,
    SemanticSpecification,
    StoredRevision,
    VerificationReport,
)
from parser_agent.errors import StageFailure
from parser_agent.workflow import ParserAgentWorkflow


def analysis() -> InitialInterpretation:
    return InitialInterpretation(summary="Event", search_query="event")


def specification() -> SemanticSpecification:
    return SemanticSpecification(
        essence="Event",
        structure=[],
        record_schema=[RecordField(name="msg_id", category="dynamic", type="string", required=True, source="$.msg_id")],
    )


def candidate() -> ParserCandidate:
    return ParserCandidate(
        parser=ParserDefinition(layers=[GrokLayer(name="event", source="raw", pattern="(?<msg_id>[A-Za-z]+)")]),
        observations=[Observation(raw="event")],
        family_description=FamilyDescription(
            summary="Event",
            event_semantics="Event",
            envelope_and_payload="Raw",
            dispatch="event",
            applicability="Events",
            exclusions="Other",
        ),
        parser_description=ParserDescription(
            summary="Parser",
            input_contract="Raw",
            layering="One layer",
            output_contract="msg_id",
            revision_reason="Test",
            regression_and_limitations="None",
        ),
    )


def decision(
    kind: Literal["reuse", "extend_layer", "new_variant", "new_family", "unknown"] = "new_family",
) -> ResearchDecision:
    return ResearchDecision(kind=kind, reason="Test")


async def model_execute(name: str, args: list[Any], result_type: Any) -> Any:
    if name == "interpretation.run":
        return analysis()
    if name == "specification.run":
        return specification()
    if name == "construction.run":
        return candidate()
    if name == "review.run":
        return ReviewReport(accepted=True, summary="Verified")
    raise AssertionError(name)


def plan() -> RevisionPlan:
    spec = specification()
    value = candidate()
    return RevisionPlan(
        family_id="family",
        revision=1,
        parser=value.parser,
        specification=spec,
        record_schema=spec.record_schema,
        evidence=["event"],
        family_description=value.family_description,
        parser_description=value.parser_description,
        verification=VerificationReport(ok=True),
    )


def test_progress_baseline_and_reference_helpers() -> None:
    workflow = ParserAgentWorkflow()
    progress = workflow.progress()
    assert progress.current_stage == "queued"
    assert workflow._coverage_for_decision([], decision()) is None
    with pytest.raises(StageFailure):
        workflow._reference(decision())
    reuse = ResearchDecision(kind="reuse", family_id="family", revision=1, reason="Reuse")
    assert workflow._reference(reuse) == CandidateReference(family_id="family", revision=1)
    assert asyncio.run(workflow._load_baseline(reuse)) is None


def test_model_iteration_limit_is_terminal() -> None:
    workflow = ParserAgentWorkflow()
    workflow._model_iterations = 8
    with pytest.raises(StageFailure) as failure:
        asyncio.run(workflow._model_execute("interpretation.run", [], InitialInterpretation))
    assert failure.value.error.code == "model_iteration_limit_exhausted"


def test_missing_reuse_coverage_is_terminal() -> None:
    workflow = ParserAgentWorkflow()
    reuse = ResearchDecision(kind="reuse", family_id="family", revision=1, reason="Reuse")
    with pytest.raises(StageFailure) as failure:
        asyncio.run(workflow._review_reuse(RawObservation(raw="event"), analysis(), reuse, []))
    assert failure.value.error.code == "missing_reuse_coverage"


def test_unknown_decision_short_circuits_workflow() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="unknown", reason="Unknown")
    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(return_value=(CandidateSet(query="event"), [], decision("unknown"))),
        ),
        patch.object(workflow, "_accept_unknown", AsyncMock(return_value=outcome)),
        patch.object(workflow, "_model_execute", AsyncMock(return_value=analysis())),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome


def test_opaque_analysis_is_repaired_before_successful_acceptance() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="created", family_id="family", revision=1)
    stored = StoredRevision(
        family_id="family",
        revision=1,
        revision_id=plan().revision_id,
        status="saved",
        content={},
        indexed=False,
    )
    verifications = iter(
        [
            VerificationReport(ok=False, issues=["extraction_quality:opaque_analysis:body"]),
            VerificationReport(ok=True),
        ]
    )

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "verification.run":
            return next(verifications)
        if name == "revision.run":
            return plan()
        if name == "registry.save":
            return stored
        if name == "acceptance.create":
            return outcome
        if name == "decision.classify":
            return decision()
        raise AssertionError(name)

    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(return_value=(CandidateSet(query="event"), [], decision())),
        ),
        patch.object(workflow, "_execute", execute),
        patch.object(workflow, "_model_execute", model_execute),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome
    assert workflow._repair_iteration == 2


def test_generic_verification_failures_exhaust_repairs() -> None:
    workflow = ParserAgentWorkflow()

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "verification.run":
            return VerificationReport(ok=False, issues=["parser:invalid"])
        if name == "decision.classify":
            return decision()
        raise AssertionError(name)

    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(return_value=(CandidateSet(query="event"), [], decision())),
        ),
        patch.object(workflow, "_execute", execute),
        patch.object(workflow, "_model_execute", model_execute),
        pytest.raises(StageFailure) as failure,
    ):
        asyncio.run(workflow.run(RawObservation(raw="event")))
    assert failure.value.error.code == "repair_limit_exhausted"


def reuse_decision() -> ResearchDecision:
    return ResearchDecision(kind="reuse", family_id="family", revision=1, reason="Reuse")


def reuse_request() -> ReviewRequest:
    return ReviewRequest(
        observation=RawObservation(raw="event"),
        analysis=analysis(),
        decision=reuse_decision(),
        specification=specification(),
        candidate=candidate(),
        verification=VerificationReport(ok=True),
        reuse=True,
    )


def test_accept_unknown_marks_workflow_completed() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="unknown", reason="Unknown")
    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(return_value=(CandidateSet(query="event"), [], decision("unknown"))),
        ),
        patch.object(workflow, "_model_execute", AsyncMock(return_value=analysis())),
        patch.object(workflow, "_execute", AsyncMock(return_value=outcome)),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome
    assert workflow._current_stage == "completed"


def test_analysis_repair_can_finish_as_unknown() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="unknown", reason="Unknown")
    decisions = iter([decision(), decision("unknown")])
    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(side_effect=lambda *args: (CandidateSet(query="event"), [], next(decisions))),
        ),
        patch.object(workflow, "_model_execute", model_execute),
        patch.object(
            workflow,
            "_execute",
            side_effect=lambda name, args, result_type: (
                VerificationReport(ok=False, issues=["extraction_quality:opaque_analysis:body"])
                if name == "verification.run"
                else outcome
            ),
        ),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome


def test_analysis_repair_can_return_to_accepted_reuse() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="reused", family_id="family", revision=1)
    decisions = iter([reuse_decision(), reuse_decision()])
    request = reuse_request()
    reviews = iter(
        [
            ReviewReport(
                accepted=False,
                summary="Analysis incomplete",
                issues=[ReviewIssue(area="analysis", code="missing", message="Missing")],
            ),
            ReviewReport(accepted=True, summary="Verified"),
        ]
    )

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "decision.from_reuse_review":
            return decision()
        if name == "acceptance.reuse":
            return outcome
        raise AssertionError(name)

    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(side_effect=lambda *args: (CandidateSet(query="event"), [], next(decisions))),
        ),
        patch.object(workflow, "_review_reuse", AsyncMock(side_effect=lambda *args: (request, next(reviews)))),
        patch.object(workflow, "_model_execute", model_execute),
        patch.object(workflow, "_execute", execute),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome


def test_second_rejected_reuse_enters_construction() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="created", family_id="family", revision=1)
    stored = StoredRevision(
        family_id="family",
        revision=1,
        revision_id=plan().revision_id,
        status="saved",
        content={},
        indexed=False,
    )
    decisions = iter([reuse_decision(), reuse_decision()])
    request = reuse_request()
    reviews = iter(
        [
            ReviewReport(
                accepted=False,
                summary="Analysis incomplete",
                issues=[ReviewIssue(area="analysis", code="missing", message="Missing")],
            ),
            ReviewReport(
                accepted=False,
                summary="Reuse grammar differs",
                issues=[ReviewIssue(area="parser", code="different", message="Different")],
            ),
            ReviewReport(accepted=True, summary="Verified"),
        ]
    )

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "decision.from_reuse_review":
            return decision()
        if name == "verification.run":
            return VerificationReport(ok=True)
        if name == "revision.run":
            return plan()
        if name == "registry.save":
            return stored
        if name == "acceptance.create":
            return outcome
        if name == "decision.classify":
            return decision()
        raise AssertionError(name)

    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(side_effect=lambda *args: (CandidateSet(query="event"), [], next(decisions))),
        ),
        patch.object(workflow, "_review_reuse", AsyncMock(side_effect=lambda *args: (request, next(reviews)))),
        patch.object(workflow, "_model_execute", model_execute),
        patch.object(workflow, "_execute", execute),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome


def test_specification_issue_is_repaired_before_acceptance() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="created", family_id="family", revision=1)
    stored = StoredRevision(
        family_id="family",
        revision=1,
        revision_id=plan().revision_id,
        status="saved",
        content={},
        indexed=False,
    )
    verifications = iter(
        [
            VerificationReport(ok=False, issues=["required_output_contract_mismatch:msg_id"]),
            VerificationReport(ok=True),
        ]
    )

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "verification.run":
            return next(verifications)
        if name == "revision.run":
            return plan()
        if name == "registry.save":
            return stored
        if name == "acceptance.create":
            return outcome
        if name == "decision.classify":
            return decision()
        raise AssertionError(name)

    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(return_value=(CandidateSet(query="event"), [], decision())),
        ),
        patch.object(workflow, "_execute", execute),
        patch.object(workflow, "_model_execute", model_execute),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome
    assert workflow._repair_iteration == 2


def test_rejected_review_consumes_repair_iteration() -> None:
    workflow = ParserAgentWorkflow()
    outcome = ResearchOutcome(status="created", family_id="family", revision=1)
    stored = StoredRevision(
        family_id="family",
        revision=1,
        revision_id=plan().revision_id,
        status="saved",
        content={},
        indexed=False,
    )
    reviews = iter(
        [
            ReviewReport(
                accepted=False,
                summary="Parser needs correction",
                issues=[ReviewIssue(area="parser", code="invalid", message="Invalid")],
            ),
            ReviewReport(accepted=True, summary="Verified"),
        ]
    )

    async def models(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "review.run":
            return next(reviews)
        return await model_execute(name, args, result_type)

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "verification.run":
            return VerificationReport(ok=True)
        if name == "revision.run":
            return plan()
        if name == "registry.save":
            return stored
        if name == "acceptance.create":
            return outcome
        if name == "decision.classify":
            return decision()
        raise AssertionError(name)

    with (
        patch.object(
            workflow,
            "_evaluate_candidates",
            AsyncMock(return_value=(CandidateSet(query="event"), [], decision())),
        ),
        patch.object(workflow, "_execute", execute),
        patch.object(workflow, "_model_execute", models),
    ):
        result = asyncio.run(workflow.run(RawObservation(raw="event")))
    assert result is outcome
    assert workflow._repair_iteration == 2
