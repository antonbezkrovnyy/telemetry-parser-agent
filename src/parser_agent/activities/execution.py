from temporalio import activity

from parser_agent.contracts import (
    CandidateEvidence,
    CandidateSet,
    InitialInterpretation,
    ParserDefinition,
    RawObservation,
    RecordField,
)
from parser_agent.evaluation import assess_candidate
from parser_agent.registry import Registry


class ExecutionActivity:
    def __init__(self, registry: Registry):
        self.registry = registry

    @activity.defn(name="execution.run")
    def run(
        self,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        candidates: CandidateSet,
    ) -> list[CandidateEvidence]:
        results = []
        for reference in candidates.candidates:
            record = self.registry.get(reference.family_id, reference.revision)
            if record is None:
                continue
            parser = ParserDefinition.model_validate(record["parser"])
            record_schema = [RecordField.model_validate(field) for field in record["record_schema"]]
            results.append(
                assess_candidate(
                    reference.model_copy(update={"revision_id": record["revision_id"]}),
                    parser,
                    record_schema,
                    observation.raw,
                    interpretation,
                )
            )
        return results
