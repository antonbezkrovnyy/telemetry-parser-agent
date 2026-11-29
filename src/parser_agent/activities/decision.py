from temporalio import activity

from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    InitialInterpretation,
    ParserBaseline,
    ParserCandidate,
    RawObservation,
    ResearchDecision,
    ReviewReport,
    ReviewRequest,
    SemanticSpecification,
    StageError,
)
from parser_agent.errors import StageFailure
from parser_agent.evaluation import classify_change


class DecisionActivity:
    @activity.defn(name="decision.run")
    def run(
        self,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        evidence: list[CandidateEvidence],
    ) -> ResearchDecision:
        matched = [item for item in evidence if item.matched]
        families = {item.candidate.family_id for item in matched}
        if len(families) > 1:
            return ResearchDecision(
                kind="unknown",
                reason="Multiple families accepted the same record; manual disambiguation is required",
            )
        if matched:
            selected = matched[0].candidate
            return ResearchDecision(
                kind="reuse",
                family_id=selected.family_id,
                revision=selected.revision,
                reason="An existing revision fully matched the record",
            )
        if not evidence:
            return ResearchDecision(
                kind="new_family",
                reason="No existing candidate is available",
            )
        if len(evidence) == 1:
            candidate = evidence[0]
            coverage_codes = {issue.code for issue in candidate.coverage.issues}
            if (
                candidate.parser_result.ok
                and not candidate.validation_issues
                and candidate.coverage.covered_fields
                and coverage_codes == {"required_output_contract_mismatch"}
            ):
                return ResearchDecision(
                    kind="new_variant",
                    family_id=candidate.candidate.family_id,
                    revision=candidate.candidate.revision,
                    baseline=candidate.candidate,
                    reason="The existing grammar has proven coverage, but the required output contract changed",
                )
        if interpretation.uncertainties:
            if all(not item.parser_result.captures for item in evidence):
                return ResearchDecision(
                    kind="new_family",
                    reason="No candidate provides reusable captures; a new grammar is required",
                )
            return ResearchDecision(
                kind="unknown",
                reason="Existing candidates did not match and interpretation retains uncertainty",
            )
        if len(evidence) == 1:
            candidate = evidence[0]
            if candidate.candidate.family_id in interpretation.identifiers:
                return ResearchDecision(
                    kind="new_variant",
                    family_id=candidate.candidate.family_id,
                    revision=candidate.candidate.revision,
                    baseline=candidate.candidate,
                    reason="The event identifier is shared, but the existing grammar did not match",
                )
            if candidate.parser_result.captures or candidate.parser_result.failed_layer:
                return ResearchDecision(
                    kind="extend_layer",
                    family_id=candidate.candidate.family_id,
                    revision=candidate.candidate.revision,
                    baseline=candidate.candidate,
                    reason="One existing family provides a partial grammar match",
                )
        return ResearchDecision(
            kind="new_family",
            reason="No candidate provides a safe reusable grammar",
        )

    @activity.defn(name="decision.from_reuse_review")
    def from_reuse_review(
        self,
        request: ReviewRequest,
        review: ReviewReport,
    ) -> ResearchDecision:
        if not request.decision.family_id or request.decision.revision is None:
            raise StageFailure(
                StageError(
                    stage="decision",
                    code="invalid_reuse_decision",
                    message="Reuse review conversion requires family_id and revision",
                )
            )
        reference = CandidateReference(
            family_id=request.decision.family_id,
            revision=request.decision.revision,
        )
        return ResearchDecision(
            kind="extend_layer",
            family_id=reference.family_id,
            revision=reference.revision,
            baseline=reference,
            reason=f"Reuse rejected by independent review: {review.summary}",
        )

    @activity.defn(name="decision.classify")
    def classify(
        self,
        decision: ResearchDecision,
        candidate: ParserCandidate,
        specification: SemanticSpecification,
        baseline: ParserBaseline | None,
    ) -> ResearchDecision:
        kind = classify_change(candidate.parser, specification.record_schema, baseline)
        return decision.model_copy(
            update={
                "kind": kind,
                "reason": f"Change classified from the verified baseline diff: {kind}",
            }
        )
