from temporalio import activity

from parser_agent.contracts import CandidateReference, CandidateSet, InitialInterpretation, RawObservation
from parser_agent.registry import Registry


class SearchActivity:
    def __init__(self, registry: Registry):
        self.registry = registry

    @activity.defn(name="search.run")
    def run(self, observation: RawObservation, interpretation: InitialInterpretation) -> CandidateSet:
        result = self.registry.search(interpretation.search_query)
        if result.candidates:
            return result
        latest = self.registry.latest()
        return CandidateSet(
            query=interpretation.search_query,
            candidates=[
                CandidateReference(family_id=item["family_id"], revision=item["revision"])
                for item in latest
            ],
        )
