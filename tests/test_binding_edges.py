import asyncio
from typing import Any
from unittest.mock import patch

from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    CandidateSet,
    CoverageBinding,
    CoverageReport,
    GrokLayer,
    InitialInterpretation,
    Observation,
    ObservedValue,
    ParserDefinition,
    ParserResult,
    RawObservation,
    RecordField,
    ResearchDecision,
)
from parser_agent.evaluation import evaluate_candidate
from parser_agent.workflow import ParserAgentWorkflow


def evidence(family_id: str, score: float) -> CandidateEvidence:
    return CandidateEvidence(
        candidate=CandidateReference(family_id=family_id, revision=1, score=score),
        matched=False,
        parser_result=ParserResult(ok=True, captures={"msg_id": "event"}),
        coverage=CoverageReport(ok=False),
    )


def test_coverage_bind_is_limited_to_two_highest_scored_candidates() -> None:
    workflow = ParserAgentWorkflow()
    candidates = [evidence("low", 0.1), evidence("high", 0.9), evidence("middle", 0.5)]
    selected_families: list[str] = []

    async def model_execute(name: str, args: list[Any], result_type: Any) -> Any:
        selected_families.append(args[2].candidate.family_id)
        return args[2]

    async def execute(name: str, args: list[Any], result_type: Any) -> Any:
        if name == "search.run":
            return CandidateSet(query="event", candidates=[item.candidate for item in candidates])
        if name == "execution.run":
            return candidates
        if name == "decision.run":
            return ResearchDecision(kind="new_family", reason="No match")
        raise AssertionError(name)

    with (
        patch.object(workflow, "_execute", execute),
        patch.object(workflow, "_model_execute", model_execute),
    ):
        asyncio.run(
            workflow._evaluate_candidates(
                RawObservation(raw="event"), InitialInterpretation(summary="Event", search_query="event")
            )
        )
    assert selected_families == ["high", "middle"]


def test_inherited_binding_is_dropped_when_observed_name_exists_in_new_schema() -> None:
    parser = ParserDefinition(
        layers=[GrokLayer(name="event", source="raw", pattern="(?<alias>[A-Za-z]+) (?<msg_id>[A-Za-z]+)")]
    )
    schema = [
        RecordField(name="alias", category="dynamic", type="string", required=True, source="$.alias"),
        RecordField(name="msg_id", category="dynamic", type="string", required=True, source="$.msg_id"),
    ]
    analysis = InitialInterpretation(
        summary="Event",
        observed_values=[
            ObservedValue(value="event", proposed_name="alias", meaning="Alias", confidence="observed"),
            ObservedValue(value="event", proposed_name="msg_id", meaning="Message id", confidence="observed"),
        ],
        search_query="event",
    )
    binding = CoverageBinding(
        observed_name="alias",
        record_fields=["msg_id"],
        relation="exact",
        reason="Historical alias",
    )
    report = evaluate_candidate(
        parser,
        schema,
        [Observation(raw="event event")],
        analysis=analysis,
        analysis_raw="event event",
        coverage_bindings=[binding],
    )
    assert report.ok, report.model_dump_json()
    assert report.candidate[0]["coverage"]["bindings"] == []
