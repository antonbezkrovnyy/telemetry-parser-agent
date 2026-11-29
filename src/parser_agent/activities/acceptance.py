from typing import Any

from temporalio import activity

from parser_agent.contracts import (
    CandidateReference,
    InitialInterpretation,
    ParserDefinition,
    RawObservation,
    ResearchDecision,
    ResearchOutcome,
    Response,
    ReviewRequest,
    SemanticSpecification,
    StageError,
    StoredRevision,
)
from parser_agent.errors import StageFailure
from parser_agent.registry import Registry


class AcceptanceActivity:
    def __init__(self, registry: Registry):
        self.registry = registry

    @activity.defn(name="acceptance.reuse")
    def reuse(self, reference: CandidateReference, request: ReviewRequest) -> ResearchOutcome:
        record = self.registry.get(reference.family_id, reference.revision)
        if record is None:
            raise StageFailure(
                StageError(
                    stage="acceptance",
                    code="revision_not_found",
                    message="The revision selected for reuse no longer exists",
                    evidence=[reference.model_dump_json()],
                )
            )
        response = self._response(record)
        research_id = self.registry.save_research(
            response.model_dump(mode="json"),
            self._operation_id("research"),
        )
        self.registry.record_evidence(
            reference.family_id,
            reference.revision,
            request.observation.raw,
            research_id,
            request.verification.model_dump(mode="json"),
        )
        return ResearchOutcome(
            status="reused",
            response=response,
            family_id=reference.family_id,
            revision=reference.revision,
            revision_id=record["revision_id"],
            research_id=research_id,
        )

    @activity.defn(name="acceptance.create")
    def create(self, stored: StoredRevision) -> ResearchOutcome:
        response = self._response(stored.content)
        research_id = self.registry.save_research(
            response.model_dump(mode="json"),
            self._operation_id("research"),
        )
        for raw in stored.content["evidence"]:
            self.registry.record_evidence(
                stored.family_id,
                stored.revision,
                raw,
                research_id,
                stored.content["verification"],
            )
        return ResearchOutcome(
            status="created",
            response=response,
            family_id=stored.family_id,
            revision=stored.revision,
            revision_id=stored.revision_id,
            research_id=research_id,
        )

    @activity.defn(name="acceptance.unknown")
    def unknown(
        self,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        decision: ResearchDecision,
    ) -> ResearchOutcome:
        evidence = [observation.raw, decision.reason, *interpretation.uncertainties]
        self.registry.report_feedback(
            stage="decision",
            category="insufficient_evidence",
            summary=decision.reason,
            evidence=evidence,
            operation_id=self._operation_id("feedback"),
        )
        return ResearchOutcome(status="unknown", reason=decision.reason)

    def _response(self, record: dict[str, Any]) -> Response:
        specification = SemanticSpecification.model_validate(record["specification"])
        return Response(
            **specification.model_dump(),
            parser=ParserDefinition.model_validate(record["parser"]),
        )

    def _operation_id(self, suffix: str) -> str:
        return f"{activity.info().workflow_run_id}:{suffix}"
