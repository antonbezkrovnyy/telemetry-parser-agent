from temporalio import activity

from parser_agent.contracts import InitialInterpretation, RawObservation, ReviewReport, StageError
from parser_agent.errors import StageFailure
from parser_agent.evaluation import analysis_contract_issues, confirm_analysis
from parser_agent.limits import input_size_error
from parser_agent.llm import JsonModel, invoke_json
from parser_agent.registry import Registry
from parser_agent.tools import tools_for_stage


class InterpretationActivity:
    def __init__(self, model: JsonModel, registry: Registry):
        self.model = model
        self.registry = registry

    @activity.defn(name="interpretation.run")
    def run(
        self,
        observation: RawObservation,
        previous_analysis: InitialInterpretation | None = None,
        review: ReviewReport | None = None,
    ) -> InitialInterpretation:
        if error := input_size_error(observation.raw):
            raise StageFailure(
                StageError(
                    stage="interpretation",
                    code="input_too_large",
                    message=error,
                    retryable=False,
                )
            )
        system = (
            "Build an independent evidence analysis as a tool-using ReAct agent. "
            "Do not design a final parser and do not save revisions. "
            "List every semantically relevant observed value in observed_values with an exact raw value, "
            "proposed_name, meaning, confidence and parser_requirement. proposed_name must be a capture-safe "
            "source identifier matching [A-Za-z_][A-Za-z0-9_]*, never a dotted taxonomy name or @field. "
            "Never calculate offsets yourself; leave occurrences empty because the runner locates values after "
            "the model response. Never invent values or semantic meanings. "
            "Use stable_identifiers only for stable event keys, never IP, timestamps, ports or hashes. "
            "Do not use Grok, parser execution, registry search or web research at this stage. "
            "Use probe_format only if its deterministic structural evidence is useful, and never repeat it. "
            "Do not perform open-ended research; finish as soon as the evidence analysis is complete. "
            "Mark ambiguous locations or meanings in uncertainties and use report_feedback for persistent limitations. "
            "Build search_query from event meaning rather than noisy values. "
            "If a previous review has analysis issues, correct those issues without repeating confirmed work."
        )
        human = "\n".join(
            [
                observation.model_dump_json(),
                previous_analysis.model_dump_json() if previous_analysis else "null",
                review.model_dump_json() if review else "null",
            ]
        )
        analysis = invoke_json(
            self.model,
            system,
            human,
            InitialInterpretation,
            "interpretation",
            tools=tools_for_stage("interpretation", self.registry),
            validator=lambda value: analysis_contract_issues(value, observation.raw),
        )
        return confirm_analysis(analysis, observation.raw)
