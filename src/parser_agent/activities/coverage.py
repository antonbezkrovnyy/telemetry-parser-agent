import json

from temporalio import activity

from parser_agent.contracts import (
    CandidateEvidence,
    CoverageBindingPlan,
    InitialInterpretation,
    ParserDefinition,
    RawObservation,
    RecordField,
    StageError,
)
from parser_agent.errors import StageFailure
from parser_agent.evaluation import apply_coverage_bindings, assess_coverage
from parser_agent.llm import JsonModel, invoke_json
from parser_agent.registry import Registry
from parser_agent.tools import tools_for_stage


class CoverageActivity:
    def __init__(self, model: JsonModel, registry: Registry):
        self.model = model
        self.registry = registry

    @activity.defn(name="coverage.bind")
    def bind(
        self,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        evidence: CandidateEvidence,
    ) -> CandidateEvidence:
        if evidence.coverage.ok:
            return evidence
        if not evidence.parser_result.ok or evidence.validation_issues:
            raise StageFailure(StageError(
                stage="coverage.bind",
                code="coverage_binding_not_applicable",
                message="Coverage binding requires successful parser execution and output validation",
            ))
        record = self.registry.get(evidence.candidate.family_id, evidence.candidate.revision)
        if record is None:
            raise ValueError("revision_not_found")
        parser = ParserDefinition.model_validate(record["parser"])
        record_schema = [
            RecordField.model_validate(field) for field in record["record_schema"]
        ]
        system = (
            "Resolve observed-value coverage bindings for exactly one already executed parser candidate. "
            "Different proposed and stored field names are acceptable only when the observed meaning and "
            "stored field semantics justify the mapping. Never bind by value alone, especially when values repeat. "
            "Use only the supplied candidate and focused read/execution tools; no web, save, feedback or open search. "
            "Do not change the parser, schema, required flags or observed values and do not decide acceptance. "
            "Return bindings only for values that did not already match a same-named field exactly. "
            "Each observed value and each record field may occur in at most one binding. "
            "Use exact for one equal materialized value, contains for one explicitly justified component of a "
            "composite observed value, and decomposes for at least two distinct materialized components. "
            "Omit any mapping that cannot be proven; an incomplete plan is safer than a guessed binding. "
            "The runner checks actual values and rejects undeclared, duplicate, optional-for-required and "
            "value-mismatched bindings."
        )
        human = json.dumps({
            "observation": observation.model_dump(mode="json"),
            "observed_values": [
                item.model_dump(mode="json")
                for item in interpretation.observed_values
                if item.confidence == "observed"
                and item.parser_requirement in {"required_output", "optional_output"}
            ],
            "candidate": evidence.candidate.model_dump(mode="json"),
            "parser": parser.model_dump(mode="json"),
            "record_schema": [field.model_dump(mode="json") for field in record_schema],
            "parser_result": evidence.parser_result.model_dump(
                mode="json", exclude={"trace"}
            ),
            "record": {
                name: value for name, value in evidence.record.items() if name != "raw"
            },
            "coverage": evidence.coverage.model_dump(mode="json"),
        }, ensure_ascii=False)
        plan = invoke_json(
            self.model,
            system,
            human,
            CoverageBindingPlan,
            "coverage.bind",
            tools=tools_for_stage("coverage", self.registry),
            validator=lambda value: self._plan_issues(
                value,
                observation,
                interpretation,
                evidence,
                record_schema,
                parser,
            ),
        )
        return apply_coverage_bindings(
            evidence,
            interpretation,
            record_schema,
            parser.constraints,
            observation.raw,
            plan.bindings,
        )

    def _plan_issues(
        self,
        plan: CoverageBindingPlan,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        evidence: CandidateEvidence,
        record_schema: list[RecordField],
        parser: ParserDefinition,
    ) -> list[str]:
        coverage = assess_coverage(
            interpretation,
            evidence.parser_result,
            record_schema,
            parser.constraints,
            observation.raw,
            plan.bindings,
        )
        bound_fields = {
            field_name
            for binding in plan.bindings
            for field_name in binding.record_fields
        }
        return [
            issue.message
            for issue in coverage.issues
            if issue.code.startswith("binding_")
            or issue.code == "duplicate_coverage_binding"
            or (
                issue.code == "required_output_contract_mismatch"
                and issue.field in bound_fields
            )
        ]
