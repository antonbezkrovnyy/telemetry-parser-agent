from temporalio import activity

from parser_agent.contracts import ReviewReport, ReviewRequest
from parser_agent.llm import JsonModel, invoke_json
from parser_agent.registry import Registry
from parser_agent.tools import tools_for_stage


class ReviewActivity:
    def __init__(self, model: JsonModel, registry: Registry):
        self.model = model
        self.registry = registry

    @activity.defn(name="review.run")
    def run(self, request: ReviewRequest) -> ReviewReport:
        system = (
            "Independently review a parser result or a proposed reuse. You did not construct the candidate. "
            "Find missing observed semantics, false reuse, catch-all coverage gaps, incorrect static/dynamic "
            "classification, unsupported values, optional-field mistakes and baseline regressions. "
            "Coverage bindings are evidence claims, not proof: verify their relation against actual values and "
            "observed/stored meanings. Different names are acceptable; value-only or ambiguous mappings are not. "
            "Only confidence=observed values with required_output/optional_output require deterministic coverage; "
            "hypothesis/inferred values remain uncertainties and are not missing-coverage proof by themselves. "
            "Use only the supplied request and the focused read/execution tools to reproduce claims. "
            "Do not perform open-ended research, registry exploration or web search. Re-execute the supplied "
            "candidate at most once, then return the review with the evidence already available. "
            "Never trust prose or search scores. "
            "You cannot override a deterministic verification failure and cannot save anything. "
            "accepted=true is allowed only when verification.ok=true and every observed value is covered. "
            "If rejected, assign every issue to analysis, specification, parser or candidate_selection and "
            "provide concrete evidence. Return unknown rather than guessing when evidence is insufficient."
        )
        return invoke_json(
            self.model,
            system,
            request.model_dump_json(),
            ReviewReport,
            "review",
            tools=tools_for_stage("review", self.registry),
            recursion_limit=12,
            validator=lambda report: self._review_issues(report, request),
        )

    def _review_issues(self, report: ReviewReport, request: ReviewRequest) -> list[str]:
        if report.accepted and not request.verification.ok:
            return ["accepted_review_overrides_verification_failure"]
        if report.accepted and report.issues:
            return ["accepted_review_contains_issues"]
        if not report.accepted and not report.issues:
            return ["rejected_review_requires_issues"]
        return []
