from temporalio import activity

from parser_agent.contracts import (
    CandidateReference,
    Observation,
    ParserBaseline,
    ParserDefinition,
    RevisionPlan,
    StageError,
    StoredRevision,
)
from parser_agent.errors import StageFailure
from parser_agent.registry import Registry


class RegistryActivity:
    def __init__(self, registry: Registry):
        self.registry = registry

    @activity.defn(name="registry.baseline")
    def baseline(
        self,
        reference: CandidateReference,
        require_backward_compatibility: bool | None = False,
    ) -> ParserBaseline:
        record = self.registry.get(reference.family_id, reference.revision)
        if record is None:
            raise StageFailure(
                StageError(
                    stage="registry",
                    code="baseline_not_found",
                    message="The selected baseline revision does not exist",
                    evidence=[reference.model_dump_json()],
                )
            )
        parser = ParserDefinition.model_validate(record["parser"])
        return ParserBaseline(
            revision_id=record["revision_id"],
            kind=parser.kind,
            require_backward_compatibility=bool(require_backward_compatibility),
            layers=parser.layers,
            patterns={pattern.name: pattern.definition for pattern in parser.patterns},
            stages=parser.stages,
            record_schema=record["record_schema"],
            observations=[
                Observation(raw=raw)
                for raw in self.registry.baseline_evidence(
                    reference.family_id,
                    reference.revision,
                    include_history=bool(require_backward_compatibility),
                )
            ],
            constraints=parser.constraints,
        )

    @activity.defn(name="registry.save")
    def save(self, plan: RevisionPlan) -> StoredRevision:
        return self.registry.save_revision(plan)
