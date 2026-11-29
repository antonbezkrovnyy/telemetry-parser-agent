from temporalio import activity

from parser_agent.contracts import (
    CandidateReference,
    CoverageReport,
    InitialInterpretation,
    Observation,
    ParserBaseline,
    ParserCandidate,
    ParserDefinition,
    RawObservation,
    ResearchDecision,
    ReviewRequest,
    SemanticSpecification,
    VerificationReport,
)
from parser_agent.evaluation import evaluate_candidate, execute_parser
from parser_agent.parsing import grok
from parser_agent.registry import Registry


class VerificationActivity:
    def __init__(self, registry: Registry):
        self.registry = registry

    @activity.defn(name="verification.run")
    def run(
        self,
        observation: RawObservation,
        analysis: InitialInterpretation,
        candidate: ParserCandidate,
        specification: SemanticSpecification,
        baseline: ParserBaseline | None = None,
        coverage: CoverageReport | None = None,
    ) -> VerificationReport:
        issues = self._contract_issues(candidate, specification, analysis)
        if issues:
            return VerificationReport(ok=False, issues=issues)
        verification = evaluate_candidate(
            candidate.parser,
            specification.record_schema,
            candidate.observations,
            baseline,
            analysis,
            observation.raw,
            coverage.bindings if coverage is not None else None,
        )
        anchor_issues = self._payload_anchor_issues(candidate, specification, analysis, observation.raw)
        verification.issues.extend(anchor_issues)
        verification.ok = verification.ok and not anchor_issues
        return verification

    @activity.defn(name="verification.reuse")
    def reuse(
        self,
        observation: RawObservation,
        analysis: InitialInterpretation,
        reference: CandidateReference,
        coverage: CoverageReport | None = None,
    ) -> ReviewRequest:
        record = self.registry.get(reference.family_id, reference.revision)
        if record is None:
            raise ValueError("revision_not_found")
        parser = ParserDefinition.model_validate(record["parser"])
        specification = SemanticSpecification.model_validate(record["specification"])
        candidate = ParserCandidate(
            parser=parser,
            observations=[Observation(raw=observation.raw)],
            family_description=record["family_description"],
            parser_description=record["parser_description"],
        )
        verification = evaluate_candidate(
            parser,
            specification.record_schema,
            candidate.observations,
            analysis=analysis,
            analysis_raw=observation.raw,
            coverage_bindings=coverage.bindings if coverage is not None else None,
        )
        anchor_issues = self._payload_anchor_issues(candidate, specification, analysis, observation.raw)
        verification.issues.extend(anchor_issues)
        verification.ok = verification.ok and not anchor_issues
        return ReviewRequest(
            observation=observation,
            analysis=analysis,
            decision=ResearchDecision(
                kind="reuse",
                family_id=reference.family_id,
                revision=reference.revision,
                reason="Existing parser passed execution and observed-value coverage",
            ),
            specification=specification,
            candidate=candidate,
            verification=verification,
            reuse=True,
        )

    def _contract_issues(
        self,
        candidate: ParserCandidate,
        specification: SemanticSpecification,
        analysis: InitialInterpretation,
    ) -> list[str]:
        paths = {layer.path for layer in specification.structure}
        schema = {field.name: field for field in specification.record_schema}
        issues = [
            f"contract_source_mismatch:{field.name}:{field.source}"
            for field in specification.record_schema
            if field.category == "dynamic" and field.source not in paths
        ]
        for item in analysis.observed_values:
            if item.confidence != "observed" or item.parser_requirement in {"free_text", "unknown"}:
                continue
            field = schema.get(item.proposed_name)
            if field is None:
                issues.append(f"observed_field_not_declared:{item.proposed_name}")
            elif item.parser_requirement == "required_output" and not field.required:
                issues.append(f"required_output_contract_mismatch:{item.proposed_name}")
        if candidate.parser.kind != "grok":
            return issues
        issues.extend(
            f"grok_pattern_validation_failed:{issue}" for issue in grok.validate_patterns(candidate.parser.patterns)
        )
        for pattern in candidate.parser.patterns:
            existing = self.registry.get_grok(pattern.name)
            if existing["ok"] and existing["pattern"]["definition"] != pattern.definition:
                issues.append(f"grok_registry_conflict:{pattern.name}")
        return issues

    def _payload_anchor_issues(
        self,
        candidate: ParserCandidate,
        specification: SemanticSpecification,
        analysis: InitialInterpretation,
        raw: str,
    ) -> list[str]:
        issues = []
        positive = execute_parser(candidate.parser, raw)
        positive_valid = grok.validate_result(positive, specification.record_schema, candidate.parser.constraints)["ok"]
        dispatch = candidate.family_description.dispatch
        constrained_observations = {
            (constraint.field, str(constraint.equals))
            for constraint in candidate.parser.constraints
            if constraint.equals is not None
            and any(
                item.proposed_name == constraint.field
                and item.value == str(constraint.equals)
                and item.confidence == "observed"
                for item in analysis.observed_values
            )
        }
        for anchor in analysis.stable_identifiers:
            negative_raw = raw.replace(anchor, "\x00" * len(anchor)) if anchor else raw
            negative = execute_parser(candidate.parser, negative_raw)
            negative_valid = grok.validate_result(
                negative,
                specification.record_schema,
                candidate.parser.constraints,
            )["ok"]
            if not anchor or anchor not in raw or not positive_valid or negative_raw == raw or negative_valid:
                issues.append(f"payload_anchor_missing:{anchor}")
            elif anchor not in dispatch and not any(
                value in anchor and value in dispatch for _, value in constrained_observations
            ):
                issues.append(f"payload_anchor_incoherent:{anchor}")
        return issues
