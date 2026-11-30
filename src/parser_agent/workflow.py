from datetime import timedelta
from typing import Any, TypeVar, cast

from temporalio import workflow
from temporalio.common import RetryPolicy

from parser_agent.contracts import (
    CandidateEvidence,
    CandidateReference,
    CandidateSet,
    CoverageReport,
    DecisionKind,
    InitialInterpretation,
    ParserBaseline,
    ParserCandidate,
    RawObservation,
    ResearchDecision,
    ResearchOutcome,
    ResearchProposal,
    ReviewIssue,
    ReviewReport,
    ReviewRequest,
    RevisionPlan,
    SemanticSpecification,
    StageError,
    StoredRevision,
    VerificationReport,
    WorkflowProgress,
)
from parser_agent.errors import StageFailure
from parser_agent.limits import input_size_error

ResultT = TypeVar("ResultT")
COVERAGE_BINDING_CANDIDATE_LIMIT = 2
DEFAULT_OBSERVATION = RawObservation(raw="default")


@workflow.defn(failure_exception_types=[StageFailure])
class ParserAgentWorkflow:
    @workflow.init
    def __init__(
        self,
        observation: RawObservation = DEFAULT_OBSERVATION,
        activity_timeout_seconds: float = 180.0,
        max_stage_attempts: int = 3,
    ) -> None:
        self._activity_timeout_seconds = activity_timeout_seconds
        self._max_stage_attempts = max_stage_attempts
        self._current_stage = "queued"
        self._completed_stages: list[str] = []
        self._decision: DecisionKind | None = None
        self._repair_iteration = 0
        self._model_iterations = 0

    @workflow.query
    def progress(self) -> WorkflowProgress:
        return WorkflowProgress(
            current_stage=self._current_stage,
            completed_stages=list(self._completed_stages),
            decision=self._decision,
            repair_iteration=self._repair_iteration,
        )

    @workflow.run
    async def run(
        self,
        observation: RawObservation = DEFAULT_OBSERVATION,
        activity_timeout_seconds: float = 180.0,
        max_stage_attempts: int = 3,
    ) -> ResearchOutcome:
        observation = RawObservation.model_validate(observation)
        if error := input_size_error(observation.raw):
            raise StageFailure(
                StageError(
                    stage="workflow",
                    code="input_too_large",
                    message=error,
                    retryable=False,
                )
            )
        analysis = await self._model_execute("interpretation.run", [observation, None, None], InitialInterpretation)
        _, evidence, decision = await self._evaluate_candidates(observation, analysis)
        coverage = self._coverage_for_decision(evidence, decision)
        self._decision = decision.kind

        if decision.kind == "unknown":
            return await self._accept_unknown(observation, analysis, decision)

        baseline = await self._load_baseline(decision)
        specification: SemanticSpecification | None = None
        candidate: ParserCandidate | None = None
        verification: VerificationReport | None = None
        review: ReviewReport | None = None
        align_specification = False

        if decision.kind == "reuse":
            request, review = await self._review_reuse(observation, analysis, decision, evidence)
            if review.accepted:
                return await self._accept_reuse(decision, request)
            decision = await self._execute("decision.from_reuse_review", [request, review], ResearchDecision)
            self._decision = decision.kind
            coverage = self._coverage_for_decision(evidence, decision)
            baseline = await self._load_baseline(decision)
            specification = request.specification
            candidate = request.candidate
            verification = request.verification
            align_specification = self._needs_specification_alignment(request)

        skip_construction = False
        if decision.kind == "research":
            proposal = await self._model_execute("research.run", [observation, analysis, evidence], ResearchProposal)
            decision = proposal.decision
            self._decision = decision.kind
            if decision.kind == "unknown":
                return await self._accept_unknown(observation, analysis, decision)
            baseline = await self._load_baseline(decision)
            coverage = self._coverage_for_decision(evidence, decision)
            specification = cast(SemanticSpecification, proposal.specification)
            candidate = cast(ParserCandidate, proposal.candidate)
            skip_construction = True

        for repair_iteration in range(1, 4):
            self._repair_iteration = repair_iteration
            if review and any(issue.area in {"analysis", "candidate_selection"} for issue in review.issues):
                analysis = await self._model_execute(
                    "interpretation.run", [observation, analysis, review], InitialInterpretation
                )
                _, evidence, decision = await self._evaluate_candidates(observation, analysis)
                coverage = self._coverage_for_decision(evidence, decision)
                self._decision = decision.kind
                if decision.kind == "unknown":
                    return await self._accept_unknown(observation, analysis, decision)
                baseline = await self._load_baseline(decision)
                skip_construction = False
                if decision.kind == "research":
                    proposal = await self._model_execute(
                        "research.run", [observation, analysis, evidence], ResearchProposal
                    )
                    decision = proposal.decision
                    self._decision = decision.kind
                    if decision.kind == "unknown":
                        return await self._accept_unknown(observation, analysis, decision)
                    baseline = await self._load_baseline(decision)
                    coverage = self._coverage_for_decision(evidence, decision)
                    specification = cast(SemanticSpecification, proposal.specification)
                    candidate = cast(ParserCandidate, proposal.candidate)
                    verification = None
                    align_specification = False
                    skip_construction = True
                elif decision.kind == "reuse":
                    request, review = await self._review_reuse(observation, analysis, decision, evidence)
                    if review.accepted:
                        return await self._accept_reuse(decision, request)
                    decision = await self._execute("decision.from_reuse_review", [request, review], ResearchDecision)
                    self._decision = decision.kind
                    coverage = self._coverage_for_decision(evidence, decision)
                    baseline = await self._load_baseline(decision)
                    specification = request.specification
                    candidate = request.candidate
                    verification = request.verification
                    align_specification = self._needs_specification_alignment(request)
                else:
                    specification = None
                    candidate = None
                    verification = None

            if (
                specification is None
                or align_specification
                or (review and any(issue.area == "specification" for issue in review.issues))
            ):
                specification = await self._model_execute(
                    "specification.run",
                    [observation, analysis, decision, specification, review],
                    SemanticSpecification,
                )
                candidate = None
                verification = None
                align_specification = False
                skip_construction = False

            if skip_construction:
                skip_construction = False
            else:
                candidate = await self._model_execute(
                    "construction.run",
                    [
                        observation,
                        analysis,
                        specification,
                        decision,
                        baseline,
                        candidate,
                        verification,
                        review,
                    ],
                    ParserCandidate,
                )
            verification = await self._execute(
                "verification.run",
                [observation, analysis, candidate, specification, baseline, coverage],
                VerificationReport,
            )
            if not verification.ok:
                specification_issues = [
                    issue
                    for issue in verification.issues
                    if issue.startswith(
                        (
                            "contract_source_mismatch:",
                            "observed_field_not_declared:",
                            "required_output_contract_mismatch:",
                            "unmaterialized_dynamic_field:",
                            "unproven_optional_field:",
                        )
                    )
                ]
                analysis_issues = [
                    issue for issue in verification.issues if issue.startswith("extraction_quality:opaque_analysis")
                ]
                if analysis_issues:
                    review = ReviewReport(
                        accepted=False,
                        summary="Deterministic verification found no observed coverage trust anchor",
                        issues=[ReviewIssue(area="analysis", code=issue, message=issue) for issue in analysis_issues],
                    )
                elif specification_issues:
                    review = ReviewReport(
                        accepted=False,
                        summary="Deterministic verification found specification coverage issues",
                        issues=[
                            ReviewIssue(area="specification", code=issue, message=issue)
                            for issue in specification_issues
                        ],
                    )
                else:
                    review = None
                continue

            request = ReviewRequest(
                observation=observation,
                analysis=analysis,
                decision=decision,
                specification=specification,
                candidate=candidate,
                verification=verification,
            )
            review = await self._model_execute("review.run", [request], ReviewReport)
            if not review.accepted:
                continue

            decision = await self._execute(
                "decision.classify", [decision, candidate, specification, baseline], ResearchDecision
            )
            self._decision = decision.kind
            plan = await self._execute(
                "revision.run",
                [observation, analysis, decision, specification, candidate, verification],
                RevisionPlan,
            )
            stored = await self._execute("registry.save", [plan], StoredRevision)
            outcome = await self._execute("acceptance.create", [stored], ResearchOutcome)
            self._current_stage = "completed"
            return outcome

        raise StageFailure(
            StageError(
                stage="workflow",
                code="repair_limit_exhausted",
                message="Research did not pass verification and independent review after three repair iterations",
                evidence=verification.issues if verification else [],
            )
        )

    async def _evaluate_candidates(
        self,
        observation: RawObservation,
        analysis: InitialInterpretation,
    ) -> tuple[CandidateSet, list[CandidateEvidence], ResearchDecision]:
        candidates = await self._execute("search.run", [observation, analysis], CandidateSet)
        evidence = await self._execute("execution.run", [observation, analysis, candidates], list[CandidateEvidence])
        binding_candidates = sorted(
            (
                item
                for item in evidence
                if item.parser_result.ok and not item.validation_issues and not item.coverage.ok
            ),
            key=lambda item: item.candidate.score or 0,
            reverse=True,
        )
        selected = {id(item) for item in binding_candidates[:COVERAGE_BINDING_CANDIDATE_LIMIT]}
        bound_evidence: list[CandidateEvidence] = []
        for item in evidence:
            if id(item) in selected:
                item = await self._model_execute("coverage.bind", [observation, analysis, item], CandidateEvidence)
            bound_evidence.append(item)
        evidence = bound_evidence
        decision = await self._execute("decision.run", [observation, analysis, evidence], ResearchDecision)
        return candidates, evidence, decision

    async def _load_baseline(self, decision: ResearchDecision) -> ParserBaseline | None:
        if decision.baseline is None:
            return None
        return await self._execute(
            "registry.baseline",
            [decision.baseline, decision.kind == "extend_layer"],
            ParserBaseline,
        )

    async def _review_reuse(
        self,
        observation: RawObservation,
        analysis: InitialInterpretation,
        decision: ResearchDecision,
        evidence: list[CandidateEvidence],
    ) -> tuple[ReviewRequest, ReviewReport]:
        reference = self._reference(decision)
        selected = next(
            (
                item
                for item in evidence
                if item.matched
                and item.candidate.family_id == reference.family_id
                and item.candidate.revision == reference.revision
            ),
            None,
        )
        if selected is None:
            raise StageFailure(
                StageError(
                    stage="workflow",
                    code="missing_reuse_coverage",
                    message="Reuse requires coverage evidence for the selected revision",
                )
            )
        request = await self._execute(
            "verification.reuse",
            [observation, analysis, reference, selected.coverage],
            ReviewRequest,
        )
        review = await self._model_execute("review.run", [request], ReviewReport)
        return request, review

    async def _accept_reuse(
        self,
        decision: ResearchDecision,
        request: ReviewRequest,
    ) -> ResearchOutcome:
        reference = self._reference(decision)
        outcome = await self._execute("acceptance.reuse", [reference, request], ResearchOutcome)
        self._current_stage = "completed"
        return outcome

    async def _accept_unknown(
        self,
        observation: RawObservation,
        analysis: InitialInterpretation,
        decision: ResearchDecision,
    ) -> ResearchOutcome:
        outcome = await self._execute("acceptance.unknown", [observation, analysis, decision], ResearchOutcome)
        self._current_stage = "completed"
        return outcome

    def _coverage_for_decision(
        self,
        evidence: list[CandidateEvidence],
        decision: ResearchDecision,
    ) -> CoverageReport | None:
        reference = decision.baseline
        if reference is None:
            return None
        selected = next(
            (
                item
                for item in evidence
                if item.candidate.family_id == reference.family_id and item.candidate.revision == reference.revision
            ),
            None,
        )
        return selected.coverage if selected is not None else None

    def _needs_specification_alignment(self, request: ReviewRequest) -> bool:
        schema_names = {field.name for field in request.specification.record_schema}
        return any(
            binding.get("observed_name") not in schema_names
            for result in request.verification.candidate
            for binding in (result.get("coverage") or {}).get("bindings", [])
        )

    def _reference(self, decision: ResearchDecision) -> CandidateReference:
        if not decision.family_id or decision.revision is None:
            raise StageFailure(
                StageError(
                    stage="workflow",
                    code="invalid_reuse_decision",
                    message="Reuse requires non-empty family_id and revision",
                )
            )
        return CandidateReference(
            family_id=decision.family_id,
            revision=decision.revision,
        )

    async def _model_execute(self, name: str, args: list[Any], result_type: type[ResultT]) -> ResultT:
        self._model_iterations += 1
        if self._model_iterations > 8:
            raise StageFailure(
                StageError(
                    stage="workflow",
                    code="model_iteration_limit_exhausted",
                    message="The workflow exceeded eight model invocations",
                    retryable=False,
                )
            )
        return await self._execute(name, args, result_type)

    async def _execute(self, name: str, args: list[Any], result_type: type[ResultT]) -> ResultT:
        self._current_stage = name
        result = await workflow.execute_activity(
            name,
            args=args,
            result_type=result_type,
            start_to_close_timeout=timedelta(seconds=self._activity_timeout_seconds),
            retry_policy=RetryPolicy(maximum_attempts=self._max_stage_attempts),
        )
        self._completed_stages.append(name)
        return cast(ResultT, result)
