from collections.abc import Callable, Sequence
from typing import Any

from parser_agent.activities import (
    AcceptanceActivity,
    ConstructionActivity,
    CoverageActivity,
    DecisionActivity,
    ExecutionActivity,
    InterpretationActivity,
    RegistryActivity,
    ResearchActivity,
    ReviewActivity,
    RevisionActivity,
    SearchActivity,
    SpecificationActivity,
    VerificationActivity,
)
from parser_agent.config import Settings
from parser_agent.llm import JsonModel, make_model
from parser_agent.registry import Registry


def build_activities(
    settings: Settings,
    model: JsonModel | None = None,
    registry: Registry | None = None,
) -> tuple[Registry, Sequence[Callable[..., Any]]]:
    registry = registry or Registry(settings.database)
    language_model = model or make_model(settings)
    interpretation = InterpretationActivity(language_model, registry)
    search = SearchActivity(registry)
    execution = ExecutionActivity(registry)
    coverage = CoverageActivity(language_model, registry)
    decision = DecisionActivity()
    research = ResearchActivity(language_model, registry)
    specification = SpecificationActivity(language_model, registry)
    construction = ConstructionActivity(language_model, registry)
    verification = VerificationActivity(registry)
    review = ReviewActivity(language_model, registry)
    revision = RevisionActivity()
    registry_activity = RegistryActivity(registry)
    acceptance = AcceptanceActivity(registry)
    activities: list[Callable[..., Any]] = [
        interpretation.run,
        search.run,
        execution.run,
        coverage.bind,
        decision.run,
        decision.from_reuse_review,
        decision.classify,
        research.run,
        specification.run,
        construction.run,
        verification.run,
        verification.reuse,
        review.run,
        revision.run,
        registry_activity.baseline,
        registry_activity.save,
        acceptance.reuse,
        acceptance.create,
        acceptance.unknown,
    ]
    return registry, activities
