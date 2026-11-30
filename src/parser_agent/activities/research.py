import json
from typing import cast

from temporalio import activity

from parser_agent.activities.specification import SpecificationActivity
from parser_agent.contracts import (
    CandidateEvidence,
    InitialInterpretation,
    ParserCandidate,
    RawObservation,
    ResearchProposal,
    SemanticSpecification,
)
from parser_agent.llm import JsonModel, invoke_json
from parser_agent.registry import Registry
from parser_agent.tools import tools_for_stage


class ResearchActivity:
    def __init__(self, model: JsonModel, registry: Registry):
        self.model = model
        self.registry = registry
        self.specification = SpecificationActivity(model, registry)

    @activity.defn(name="research.run")
    def run(
        self,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        evidence: list[CandidateEvidence],
    ) -> ResearchProposal:
        system = (
            "Resolve ambiguous existing candidates and construct a parser as a tool-using ReAct agent. "
            "Return a complete ResearchProposal or unknown when evidence is insufficient. Do not save Families "
            "or Grok definitions. Use only the supplied CandidateEvidence as the candidate set; do not enumerate "
            "the whole registry. Use exact get_parser_baseline/get_parser_research reads for those references. "
            "Semantic scores only rank candidates; inspect and execute every plausible baseline unchanged before "
            "choosing it. Select a baseline from actual grammar and observed evidence, "
            "never from score or static identifier similarity alone. Use extend_layer for a minimal layer change, "
            "new_variant for the same event class with a different grammar, and new_family only for a genuinely "
            "new event class. Cover every observed required_output and optional_output with exact schema names "
            "and values. The first candidate observation must contain observation.raw verbatim; never invent "
            "observations. Build a complete Grok or pipeline candidate without catch-all acceptance, execute and "
            "validate it, then evaluate it on all observations and the selected baseline evidence. For extend_layer "
            "the returned candidate itself must fullmatch every historical observation under the returned schema. "
            "For new_variant evaluate the returned candidate on new observations and the previous parser on the "
            "selected baseline evidence: a specialized variant need not parse historical variants because historical "
            "fallback preserves them. Correct every "
            "tool-reported failure before returning. Baseline selection is a hypothesis until independent "
            "verification, review and content classification; do not claim that a search result proves reuse."
        )
        human = "\n".join(
            [
                observation.model_dump_json(),
                interpretation.model_dump_json(),
                *[self._evidence_json(item) for item in evidence],
            ]
        )
        return invoke_json(
            self.model,
            system,
            human,
            ResearchProposal,
            "research",
            tools=tools_for_stage("research", self.registry),
            validator=lambda proposal: self.proposal_issues(proposal, observation, interpretation),
        )

    @staticmethod
    def _evidence_json(evidence: CandidateEvidence) -> str:
        result = evidence.parser_result
        coverage = evidence.coverage
        return json.dumps(
            {
                "candidate": evidence.candidate.model_dump(mode="json"),
                "matched": evidence.matched,
                "parser_result": {
                    "ok": result.ok,
                    "captures": result.captures,
                    "residual": result.residual,
                    "error": result.error,
                    "failed_layer": result.failed_layer,
                },
                "coverage": {
                    "ok": coverage.ok,
                    "covered_fields": coverage.covered_fields,
                    "issues": [
                        {
                            "code": issue.code,
                            "field": issue.field,
                            "evidence_value": issue.evidence_value,
                        }
                        for issue in coverage.issues
                    ],
                    "bindings": [binding.model_dump(mode="json") for binding in coverage.bindings],
                },
                "record": {name: value for name, value in evidence.record.items() if name != "raw"},
                "validation_issues": evidence.validation_issues,
            },
            ensure_ascii=False,
        )

    def proposal_issues(
        self,
        proposal: ResearchProposal,
        observation: RawObservation,
        interpretation: InitialInterpretation,
    ) -> list[str]:
        if proposal.decision.kind == "unknown":
            return []
        specification = cast(SemanticSpecification, proposal.specification)
        candidate = cast(ParserCandidate, proposal.candidate)
        issues = self.specification.analysis_issues(specification, interpretation)
        decision = proposal.decision
        if decision.kind in {"extend_layer", "new_variant"}:
            reference = decision.baseline
            if reference is None:
                issues.append("research_baseline_required")
            else:
                if decision.family_id != reference.family_id or decision.revision != reference.revision:
                    issues.append("research_baseline_decision_mismatch")
                if self.registry.get(reference.family_id, reference.revision) is None:
                    issues.append("research_baseline_not_found")
        if decision.kind == "new_family" and decision.baseline is not None:
            issues.append("research_new_family_baseline_forbidden")
        if candidate.observations[0].raw != observation.raw:
            issues.append("research_raw_mismatch")
        return issues
