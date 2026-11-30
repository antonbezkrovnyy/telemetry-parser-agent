from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, TypeAdapter

from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    CandidateSet,
    CoverageReport,
    InitialInterpretation,
    ParserBaseline,
    ParserCandidate,
    RawObservation,
    ResearchDecision,
    ResearchOutcome,
    ResearchProposal,
    ReviewReport,
    ReviewRequest,
    RevisionPlan,
    SemanticSpecification,
    StoredRevision,
    VerificationReport,
)

_MISSING = object()


@dataclass(frozen=True)
class ArgumentDefinition:
    name: str
    value_type: Any
    default: Any = _MISSING


@dataclass(frozen=True)
class StageDefinition:
    name: str
    arguments: tuple[ArgumentDefinition, ...]
    result_type: Any

    def parse_arguments(self, values: dict[str, Any]) -> list[Any]:
        expected = {argument.name: argument for argument in self.arguments}
        unknown = sorted(set(values) - set(expected))
        if unknown:
            raise ValueError(f"Unknown stage arguments: {unknown}")
        missing = [
            argument.name for argument in self.arguments if argument.default is _MISSING and argument.name not in values
        ]
        if missing:
            raise ValueError(f"Missing stage arguments: {missing}")
        parsed = []
        for argument in self.arguments:
            value = values.get(argument.name, argument.default)
            parsed.append(TypeAdapter(argument.value_type).validate_python(value))
        return parsed


def argument(name: str, value_type: Any, optional: bool = False) -> ArgumentDefinition:
    return ArgumentDefinition(name, value_type, None if optional else _MISSING)


STAGES = {
    definition.name: definition
    for definition in [
        StageDefinition(
            "interpretation.run",
            (
                argument("observation", RawObservation),
                argument("previous_analysis", InitialInterpretation | None, True),
                argument("review", ReviewReport | None, True),
            ),
            InitialInterpretation,
        ),
        StageDefinition(
            "search.run",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
            ),
            CandidateSet,
        ),
        StageDefinition(
            "execution.run",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("candidates", CandidateSet),
            ),
            list[CandidateEvidence],
        ),
        StageDefinition(
            "coverage.bind",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("evidence", CandidateEvidence),
            ),
            CandidateEvidence,
        ),
        StageDefinition(
            "decision.run",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("evidence", list[CandidateEvidence]),
            ),
            ResearchDecision,
        ),
        StageDefinition(
            "decision.from_reuse_review",
            (
                argument("request", ReviewRequest),
                argument("review", ReviewReport),
            ),
            ResearchDecision,
        ),
        StageDefinition(
            "decision.classify",
            (
                argument("decision", ResearchDecision),
                argument("candidate", ParserCandidate),
                argument("specification", SemanticSpecification),
                argument("baseline", ParserBaseline | None, True),
            ),
            ResearchDecision,
        ),
        StageDefinition(
            "research.run",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("evidence", list[CandidateEvidence]),
            ),
            ResearchProposal,
        ),
        StageDefinition(
            "specification.run",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("decision", ResearchDecision),
                argument("previous_specification", SemanticSpecification | None, True),
                argument("review", ReviewReport | None, True),
            ),
            SemanticSpecification,
        ),
        StageDefinition(
            "construction.run",
            (
                argument("observation", RawObservation),
                argument("analysis", InitialInterpretation),
                argument("specification", SemanticSpecification),
                argument("decision", ResearchDecision),
                argument("baseline", ParserBaseline | None, True),
                argument("previous_candidate", ParserCandidate | None, True),
                argument("previous_verification", VerificationReport | None, True),
                argument("review", ReviewReport | None, True),
            ),
            ParserCandidate,
        ),
        StageDefinition(
            "verification.run",
            (
                argument("observation", RawObservation),
                argument("analysis", InitialInterpretation),
                argument("candidate", ParserCandidate),
                argument("specification", SemanticSpecification),
                argument("baseline", ParserBaseline | None, True),
                argument("coverage", CoverageReport | None, True),
            ),
            VerificationReport,
        ),
        StageDefinition(
            "verification.reuse",
            (
                argument("observation", RawObservation),
                argument("analysis", InitialInterpretation),
                argument("reference", CandidateReference),
                argument("coverage", CoverageReport | None, True),
            ),
            ReviewRequest,
        ),
        StageDefinition("review.run", (argument("request", ReviewRequest),), ReviewReport),
        StageDefinition(
            "revision.run",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("decision", ResearchDecision),
                argument("specification", SemanticSpecification),
                argument("candidate", ParserCandidate),
                argument("verification", VerificationReport),
            ),
            RevisionPlan,
        ),
        StageDefinition(
            "registry.baseline",
            (
                argument("reference", CandidateReference),
                argument("require_backward_compatibility", bool | None, True),
            ),
            ParserBaseline,
        ),
        StageDefinition("registry.save", (argument("plan", RevisionPlan),), StoredRevision),
        StageDefinition(
            "acceptance.reuse",
            (
                argument("reference", CandidateReference),
                argument("request", ReviewRequest),
            ),
            ResearchOutcome,
        ),
        StageDefinition("acceptance.create", (argument("stored", StoredRevision),), ResearchOutcome),
        StageDefinition(
            "acceptance.unknown",
            (
                argument("observation", RawObservation),
                argument("interpretation", InitialInterpretation),
                argument("decision", ResearchDecision),
            ),
            ResearchOutcome,
        ),
    ]
}


def get_stage(name: str) -> StageDefinition:
    try:
        return STAGES[name]
    except KeyError as error:
        raise ValueError(f"Unknown stage: {name}") from error


def serialize_result(result: Any) -> Any:
    if isinstance(result, BaseModel):
        return result.model_dump(mode="json")
    if isinstance(result, list):
        return [item.model_dump(mode="json") if isinstance(item, BaseModel) else item for item in result]
    return result
