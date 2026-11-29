import hashlib
import re
import unicodedata

from temporalio import activity

from parser_agent.contracts import (
    InitialInterpretation,
    ParserCandidate,
    RawObservation,
    ResearchDecision,
    RevisionPlan,
    SemanticSpecification,
    StageError,
    VerificationReport,
)
from parser_agent.errors import StageFailure


class RevisionActivity:
    @activity.defn(name="revision.run")
    def run(
        self,
        observation: RawObservation,
        interpretation: InitialInterpretation,
        decision: ResearchDecision,
        specification: SemanticSpecification,
        candidate: ParserCandidate,
        verification: VerificationReport,
    ) -> RevisionPlan:
        if not verification.ok:
            raise StageFailure(
                StageError(
                    stage="revision",
                    code="unverified_candidate",
                    message="A candidate cannot be saved before successful verification",
                    evidence=verification.issues,
                )
            )
        family_id = decision.family_id or self._new_family_id(interpretation, specification)
        evidence = list(dict.fromkeys([observation.raw, *(item.raw for item in candidate.observations)]))
        return RevisionPlan(
            family_id=family_id,
            revision=(decision.revision or 0) + 1,
            parser=candidate.parser,
            specification=specification,
            record_schema=specification.record_schema,
            evidence=evidence,
            family_description=candidate.family_description,
            parser_description=candidate.parser_description,
            verification=verification,
        )

    def _new_family_id(
        self,
        interpretation: InitialInterpretation,
        specification: SemanticSpecification,
    ) -> str:
        identity = "|".join(sorted(interpretation.stable_identifiers)) or specification.essence
        ascii_identity = unicodedata.normalize("NFKD", identity).encode("ascii", "ignore").decode()
        stem = re.sub(r"[^a-z0-9]+", "-", ascii_identity.casefold()).strip("-")[:64]
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
        return f"{stem or 'event'}-{digest}"
