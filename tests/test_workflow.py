import asyncio
import json
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from pydantic import BaseModel
from temporalio.client import WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from parser_agent.config import Settings
from parser_agent.contracts import (
    CandidateReference,
    CoverageBinding,
    CoverageBindingPlan,
    FamilyDescription,
    GrokLayer,
    GrokPattern,
    InitialInterpretation,
    Observation,
    ObservedValue,
    ParserCandidate,
    ParserDefinition,
    ParserDescription,
    RawObservation,
    RecordField,
    ResearchDecision,
    ResearchOutcome,
    ResearchProposal,
    ReviewIssue,
    ReviewReport,
    RevisionPlan,
    SemanticSpecification,
    StructureLayer,
    VerificationReport,
)
from parser_agent.evaluation import assess_candidate, confirm_analysis
from parser_agent.registry import Registry
from parser_agent.runtime import build_activities
from parser_agent.workflow import ParserAgentWorkflow

TRUNCATED = "<132>Feb 12 2023 13:00:30 host : %ASA-4-106100: ..."
FULL = "<132>Feb 12 2023 13:00:30 host : %ASA-4-106100: access-list CSM_FW_ACL_ denied tcp Outside/131.9.85.43(14015) -> PUB_DMZ/191.189.210.52(22) hit-cnt 1 first hit [0x6921d058, 0x00000000]"
FULL_SECOND = (
    FULL.replace("131.9.85.43", "182.67.171.242").replace("191.189.210.52", "215.75.79.189").replace("14015", "15000")
)


def observed(name: str, value: str, required: bool = True) -> ObservedValue:
    return ObservedValue(
        value=value,
        proposed_name=name,
        meaning=name.replace("_", " "),
        confidence="observed",
        parser_requirement="required_output" if required else "optional_output",
    )


def analysis(raw: str, values: list[ObservedValue], incomplete: bool = False) -> InitialInterpretation:
    result = InitialInterpretation(
        summary="ASA access-list event",
        identifiers=["%ASA-4-106100"],
        stable_identifiers=["%ASA-4-106100"],
        observed_values=[observed("msg_id", "106100")] if incomplete else values,
        action=None if incomplete else "denied",
        uncertainties=[],
        search_query="ASA 106100 access-list",
    )
    return confirm_analysis(result, raw)


def specification(values: list[ObservedValue]) -> SemanticSpecification:
    return SemanticSpecification(
        essence="ASA 106100 access-list verdict",
        structure=[
            StructureLayer(path="$", format="ASA syslog", role="envelope", confidence="observed"),
            *[
                StructureLayer(
                    path=f"$.{item.proposed_name}",
                    format="observed value",
                    role="value",
                    confidence="observed",
                )
                for item in values
            ],
        ],
        strategy=["Full Grok match with observed-value coverage"],
        record_schema=[
            RecordField(name="raw", category="dynamic", type="string", required=True, source="$"),
            *[
                RecordField(
                    name=item.proposed_name,
                    category="static" if item.proposed_name == "msg_id" else "dynamic",
                    type="string",
                    required=item.parser_requirement == "required_output",
                    source=f"$.{item.proposed_name}",
                )
                for item in values
            ],
        ],
    )


def descriptions() -> tuple[FamilyDescription, ParserDescription]:
    return (
        FamilyDescription(
            summary="ASA 106100",
            event_semantics="ACL verdict",
            envelope_and_payload="ASA syslog",
            dispatch="msg_id 106100",
            applicability="Observed ASA 106100 grammar",
            exclusions="Other message ids",
        ),
        ParserDescription(
            summary="Grok ASA parser",
            input_contract="Unchanged raw",
            layering="Explicit Grok layer",
            output_contract="Observed fields",
            revision_reason="Coverage correction",
            regression_and_limitations="Baseline evidence is re-executed",
        ),
    )


def pattern(name: str, definition: str, positive: str, negative: str) -> GrokPattern:
    return GrokPattern(
        name=name,
        definition=definition,
        description=name,
        positive_examples=[positive],
        negative_examples=[negative],
    )


def old_parser() -> ParserDefinition:
    return ParserDefinition(
        patterns=[
            pattern("MSG_ID", "106100", "106100", "106101"),
            pattern("BODY", "[\\s\\S]+", "...", ""),
        ],
        layers=[
            GrokLayer(
                name="asa",
                source="raw",
                pattern="<132>Feb 12 2023 13:00:30 host : %ASA-4-%{MSG_ID:msg_id}: %{BODY:body}",
            )
        ],
        constraints=[
            {
                "field": "msg_id",
                "equals": "106100",
                "description": "Stable message id",
            }
        ],
    )


def full_parser() -> ParserDefinition:
    return ParserDefinition(
        patterns=[
            pattern("MSG_ID", "106100", "106100", "106101"),
            pattern("ACTION", "denied|permitted", "denied", "allowed"),
            pattern("PROTOCOL", "tcp|udp|icmp", "tcp", "xyz"),
            pattern("IP", "[0-9.]+", "10.1.1.1", "host"),
            pattern("PORT", "[0-9]+", "22", "ssh"),
            pattern("HIT_COUNT", "[0-9]+", "1", "one"),
        ],
        layers=[
            GrokLayer(
                name="asa",
                source="raw",
                pattern=(
                    "<132>Feb 12 2023 13:00:30 host : %ASA-4-%{MSG_ID:msg_id}: "
                    "access-list CSM_FW_ACL_ %{ACTION:action} %{PROTOCOL:protocol} "
                    "Outside/%{IP:src_ip}\\(%{PORT:src_port}\\) -> "
                    "PUB_DMZ/%{IP:dst_ip}\\(%{PORT:dst_port}\\) "
                    "hit-cnt %{HIT_COUNT:hit_count} first hit [\\s\\S]+"
                ),
            )
        ],
        constraints=[
            {
                "field": "msg_id",
                "equals": "106100",
                "description": "Stable message id",
            }
        ],
    )


def candidate(parser: ParserDefinition, raw: str, values: list[ObservedValue]) -> ParserCandidate:
    family, parser_description = descriptions()
    return ParserCandidate(
        parser=parser,
        observations=[
            Observation(
                raw=raw,
                expected={item.proposed_name: item.value for item in values},
            )
        ],
        family_description=family,
        parser_description=parser_description,
    )


def seed(
    registry: Registry,
    family_id: str,
    raw: str,
    parser: ParserDefinition,
    values: list[ObservedValue],
) -> None:
    family, parser_description = descriptions()
    spec = specification(values)
    plan = RevisionPlan(
        family_id=family_id,
        revision=1,
        parser=parser,
        specification=spec,
        record_schema=spec.record_schema,
        evidence=[raw],
        family_description=family,
        parser_description=parser_description,
        verification=VerificationReport(ok=True),
    )
    registry.save_revision(plan)


class FakeAgent:
    def __init__(self, response: BaseModel) -> None:
        self.response = response

    def invoke(self, input: Any, config: Any = None) -> dict[str, list[AIMessage]]:
        return {"messages": [AIMessage(content=self.response.model_dump_json())]}


def fake_factory(
    initial_analysis: InitialInterpretation,
    corrected_analysis: InitialInterpretation,
    spec: SemanticSpecification,
    new_candidate: ParserCandidate,
    reviews: list[ReviewReport],
    binding_plan: CoverageBindingPlan | None = None,
    research_proposal: ResearchProposal | list[ResearchProposal] | None = None,
) -> Callable[..., FakeAgent]:
    review_iter = iter(reviews)
    research_iter = iter(research_proposal) if isinstance(research_proposal, list) else None

    def factory(model: Any, tools: Any, middleware: Any, system_prompt: str) -> FakeAgent:
        if "independent evidence analysis" in system_prompt:
            return FakeAgent(initial_analysis)
        if "Resolve observed-value coverage bindings" in system_prompt:
            return FakeAgent(binding_plan or CoverageBindingPlan())
        if "Resolve ambiguous existing candidates" in system_prompt:
            response = next(research_iter) if research_iter is not None else research_proposal
            assert isinstance(response, ResearchProposal)
            return FakeAgent(response)
        if "semantic event specification" in system_prompt:
            return FakeAgent(spec)
        if "Construct an executable parser" in system_prompt:
            return FakeAgent(new_candidate)
        if "Independently review" in system_prompt:
            return FakeAgent(next(review_iter))
        raise AssertionError(system_prompt)

    return factory


def settings(tmp_path: Path) -> Settings:
    return Settings(
        temporal_address="unused",
        temporal_namespace="default",
        task_queue=f"test-{uuid.uuid4()}",
        database=tmp_path / "registry.db",
        model_name="fake",
        model_base_url="http://unused",
        model_api_key=None,
        model_timeout_seconds=1,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
    )


async def execute_with_activities(
    settings_value: Settings,
    registry: Registry,
    raw: str,
    factory: Callable[..., FakeAgent],
) -> ResearchOutcome:
    _, activities = build_activities(settings_value, cast(BaseChatModel, object()), registry)
    async with await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter) as environment:
        with ThreadPoolExecutor() as executor:
            async with Worker(
                environment.client,
                task_queue=settings_value.task_queue,
                workflows=[ParserAgentWorkflow],
                activities=activities,
                activity_executor=executor,
            ):
                from unittest.mock import patch

                with patch("parser_agent.llm.create_agent", factory):
                    return await environment.client.execute_workflow(
                        ParserAgentWorkflow.run,
                        RawObservation(raw=raw),
                        id=f"test-{uuid.uuid4()}",
                        task_queue=settings_value.task_queue,
                    )


def test_catchall_cannot_reuse_record_with_uncovered_fields() -> None:
    values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    evidence = assess_candidate(
        CandidateReference(family_id="asa-4-106100", revision=1),
        old_parser(),
        specification([observed("msg_id", "106100")]).record_schema,
        FULL,
        analysis(FULL, values),
    )
    assert evidence.parser_result.ok
    assert not evidence.matched
    assert not evidence.coverage.ok
    assert "observed_field_not_declared" in {issue.code for issue in evidence.coverage.issues}


def test_reuse_review_routes_missing_semantics_to_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    old_values = [observed("msg_id", "106100")]
    full_values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    seed(registry, "asa-4-106100", FULL, old_parser(), old_values)
    initial = analysis(FULL, old_values, incomplete=True)
    corrected = analysis(FULL, full_values)
    reviews = [
        ReviewReport(
            accepted=False,
            summary="Raw contains uncovered ACL fields",
            issues=[
                ReviewIssue(
                    area="analysis",
                    code="missing_observed_values",
                    message="Analyze action, protocol and endpoints",
                )
            ],
        ),
        ReviewReport(accepted=True, summary="All observed values are covered"),
    ]
    factory = fake_factory(
        initial, corrected, specification(full_values), candidate(full_parser(), FULL, full_values), reviews
    )
    # The first analysis must be corrected only after the review.
    original_factory = factory
    analysis_calls = 0

    def stateful_factory(model: Any, tools: Any, middleware: Any, system_prompt: str) -> FakeAgent:
        nonlocal analysis_calls
        if "independent evidence analysis" in system_prompt:
            analysis_calls += 1
            return FakeAgent(initial if analysis_calls == 1 else corrected)
        return original_factory(model, tools, middleware, system_prompt)

    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL, stateful_factory))
    assert result.status == "created"
    assert result.revision == 2
    assert analysis_calls == 2
    assert registry.evidence_for("asa-4-106100", 2) == [FULL]
    registry.close()


def test_accepted_reuse_appends_new_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "182.67.171.242"),
        observed("src_port", "15000"),
        observed("dst_ip", "215.75.79.189"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    original_values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    seed(registry, "asa-4-106100", FULL, full_parser(), original_values)
    current_analysis = analysis(FULL_SECOND, values)
    factory = fake_factory(
        current_analysis,
        current_analysis,
        specification(values),
        candidate(full_parser(), FULL_SECOND, values),
        [ReviewReport(accepted=True, summary="Complete reuse")],
    )
    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL_SECOND, factory))
    assert result.status == "reused"
    assert result.revision == 1
    assert registry.evidence_for("asa-4-106100", 1) == [FULL, FULL_SECOND]
    registry.close()


def test_reuse_binds_semantic_alias_and_rechecks_it_before_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    original_values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    aliased_values = [
        observed("access_decision" if item.proposed_name == "action" else item.proposed_name, item.value)
        for item in [
            observed("msg_id", "106100"),
            observed("action", "denied"),
            observed("protocol", "tcp"),
            observed("src_ip", "182.67.171.242"),
            observed("src_port", "15000"),
            observed("dst_ip", "215.75.79.189"),
            observed("dst_port", "22"),
            observed("hit_count", "1"),
        ]
    ]
    seed(registry, "asa-4-106100", FULL, full_parser(), original_values)
    current_analysis = analysis(FULL_SECOND, aliased_values)
    binding_plan = CoverageBindingPlan(
        bindings=[
            CoverageBinding(
                observed_name="access_decision",
                record_fields=["action"],
                relation="exact",
                reason="Both fields denote the access-control decision",
            )
        ]
    )
    factory = fake_factory(
        current_analysis,
        current_analysis,
        specification(original_values),
        candidate(full_parser(), FULL_SECOND, original_values),
        [ReviewReport(accepted=True, summary="Verified semantic binding")],
        binding_plan,
    )
    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL_SECOND, factory))
    assert result.status == "reused"
    assert result.revision == 1
    assert registry.evidence_for("asa-4-106100", 1) == [FULL, FULL_SECOND]
    row = registry.connection.execute(
        "SELECT coverage_json FROM parser_evidence WHERE family_id=? AND raw=?",
        ("asa-4-106100", FULL_SECOND),
    ).fetchone()
    verification = json.loads(row[0])
    coverage = verification["candidate"][0]["coverage"]
    assert coverage["ok"] is True
    assert coverage["covered_fields"] == [
        "action",
        "dst_ip",
        "dst_port",
        "hit_count",
        "msg_id",
        "protocol",
        "src_ip",
        "src_port",
    ]
    assert coverage["bindings"] == [binding_plan.bindings[0].model_dump(mode="json")]
    registry.close()


def test_rejected_alias_reuse_aligns_specification_before_first_construction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    original_values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    aliased_values = [
        observed("access_decision" if item.proposed_name == "action" else item.proposed_name, item.value)
        for item in [
            observed("msg_id", "106100"),
            observed("action", "denied"),
            observed("protocol", "tcp"),
            observed("src_ip", "182.67.171.242"),
            observed("src_port", "15000"),
            observed("dst_ip", "215.75.79.189"),
            observed("dst_port", "22"),
            observed("hit_count", "1"),
        ]
    ]
    seed(registry, "asa-4-106100", FULL, full_parser(), original_values)
    corrected_parser = full_parser().model_copy(deep=True)
    corrected_parser.layers[0].pattern = corrected_parser.layers[0].pattern.replace(
        "%{ACTION:action}", "%{ACTION:access_decision}"
    )
    binding_plan = CoverageBindingPlan(
        bindings=[
            CoverageBinding(
                observed_name="access_decision",
                record_fields=["action"],
                relation="exact",
                reason="Both fields denote the access-control decision",
            )
        ]
    )
    reviews = [
        ReviewReport(
            accepted=False,
            summary="The existing description needs correction",
            issues=[
                ReviewIssue(
                    area="parser",
                    code="instance_specific_family_description",
                    message="Replace current endpoint values with stable family semantics",
                )
            ],
        ),
        ReviewReport(accepted=True, summary="Aligned candidate is verified"),
    ]
    current_analysis = analysis(FULL_SECOND, aliased_values)
    events = []
    original_factory = fake_factory(
        current_analysis,
        current_analysis,
        specification(aliased_values),
        candidate(corrected_parser, FULL_SECOND, aliased_values),
        reviews,
        binding_plan,
    )

    def tracking_factory(model: Any, tools: Any, middleware: Any, system_prompt: str) -> FakeAgent:
        if "independent evidence analysis" in system_prompt:
            events.append("interpretation")
        elif "Resolve observed-value coverage bindings" in system_prompt:
            events.append("coverage")
        elif "semantic event specification" in system_prompt:
            events.append("specification")
        elif "Construct an executable parser" in system_prompt:
            events.append("construction")
        elif "Independently review" in system_prompt:
            events.append("review")
        return original_factory(model, tools, middleware, system_prompt)

    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL_SECOND, tracking_factory))
    assert result.status == "created"
    assert result.revision == 2
    assert events == [
        "interpretation",
        "coverage",
        "review",
        "specification",
        "construction",
        "review",
    ]
    revision = registry.get("asa-4-106100", 2)
    assert revision is not None
    assert "access_decision" in {field["name"] for field in revision["record_schema"]}
    assert registry.evidence_for("asa-4-106100", 1) == [FULL]
    registry.close()


def test_required_output_change_creates_variant_with_baseline_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    original_values = [
        observed("msg_id", "106100"),
        observed("action", "denied", required=False),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    corrected_values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "182.67.171.242"),
        observed("src_port", "15000"),
        observed("dst_ip", "215.75.79.189"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    seed(registry, "asa-4-106100", FULL, full_parser(), original_values)
    current_analysis = analysis(FULL_SECOND, corrected_values)
    current_analysis.uncertainties = ["Opaque trailing hashes have no established semantic role"]
    factory = fake_factory(
        current_analysis,
        current_analysis,
        specification(corrected_values),
        candidate(full_parser(), FULL_SECOND, corrected_values),
        [ReviewReport(accepted=True, summary="Required output correction is verified")],
    )
    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL_SECOND, factory))
    assert result.status == "created"
    assert result.family_id == "asa-4-106100"
    assert result.revision == 2
    assert registry.evidence_for("asa-4-106100", 1) == [FULL]
    assert registry.evidence_for("asa-4-106100", 2) == [FULL_SECOND]
    old_record = registry.get("asa-4-106100", 1)
    new_record = registry.get("asa-4-106100", 2)
    assert old_record is not None
    assert new_record is not None
    old_action = next(field for field in old_record["record_schema"] if field["name"] == "action")
    new_action = next(field for field in new_record["record_schema"] if field["name"] == "action")
    assert old_action["required"] is False
    assert new_action["required"] is True
    assert new_record["verification"]["baseline"]
    registry.close()


def test_repair_exhaustion_is_terminal_workflow_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    current_analysis = analysis(FULL, values)
    factory = fake_factory(
        current_analysis,
        current_analysis,
        specification(values),
        candidate(old_parser(), FULL, values),
        [],
    )
    try:
        with pytest.raises(WorkflowFailureError):
            asyncio.run(
                asyncio.wait_for(
                    execute_with_activities(settings(tmp_path), registry, FULL, factory),
                    timeout=20,
                )
            )
        assert registry.latest() == []
    finally:
        registry.close()


def test_react_research_selects_baseline_and_skips_separate_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    old_values = [observed("msg_id", "106100")]
    values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    seed(registry, "asa-4-106100", FULL, old_parser(), old_values)
    current_analysis = analysis(FULL, values)
    current_analysis.uncertainties = ["Baseline selection requires grammar research"]
    spec = specification(values)
    proposal = ResearchProposal(
        decision=ResearchDecision(
            kind="new_variant",
            family_id="asa-4-106100",
            revision=1,
            baseline=CandidateReference(family_id="asa-4-106100", revision=1),
            reason="The ReAct researcher selected the existing event family",
        ),
        specification=spec,
        candidate=candidate(full_parser(), FULL, values),
    )
    factory = fake_factory(
        current_analysis,
        current_analysis,
        spec,
        candidate(full_parser(), FULL, values),
        [
            ReviewReport(
                accepted=False,
                summary="Candidate selection must be repeated",
                issues=[
                    ReviewIssue(
                        area="candidate_selection",
                        code="repeat_research",
                        message="Repeat baseline research with corrected analysis",
                    )
                ],
            ),
            ReviewReport(accepted=True, summary="Research proposal is verified"),
        ],
        research_proposal=proposal,
    )
    calls: list[str] = []

    def tracking_factory(model: Any, tools: Any, middleware: Any, system_prompt: str) -> FakeAgent:
        if "Resolve ambiguous existing candidates" in system_prompt:
            calls.append("research")
        if "semantic event specification" in system_prompt:
            calls.append("specification")
        if "Construct an executable parser" in system_prompt:
            calls.append("construction")
        return factory(model, tools, middleware, system_prompt)

    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL, tracking_factory))
    assert result.status == "created"
    assert result.family_id == "asa-4-106100"
    assert result.revision == 2
    assert calls == ["research", "research"]
    assert registry.evidence_for("asa-4-106100", 2) == [FULL]
    registry.close()


def test_react_research_can_return_unknown_without_creating_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    old_values = [observed("msg_id", "106100")]
    values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    seed(registry, "asa-4-106100", FULL, old_parser(), old_values)
    current_analysis = analysis(FULL, values)
    current_analysis.uncertainties = ["Evidence is insufficient"]
    proposal = ResearchProposal(decision=ResearchDecision(kind="unknown", reason="No baseline can be selected safely"))
    factory = fake_factory(
        current_analysis,
        current_analysis,
        specification(values),
        candidate(full_parser(), FULL, values),
        [],
        research_proposal=proposal,
    )
    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL, factory))
    assert result.status == "unknown"
    assert result.reason == "No baseline can be selected safely"
    assert registry.get("asa-4-106100", 2) is None
    registry.close()


def test_react_research_unknown_after_candidate_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EMBED_API_MODEL", "EMBED_API_BASE_URL", "EMBED_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    registry = Registry(tmp_path / "registry.db")
    old_values = [observed("msg_id", "106100")]
    values = [
        observed("msg_id", "106100"),
        observed("action", "denied"),
        observed("protocol", "tcp"),
        observed("src_ip", "131.9.85.43"),
        observed("src_port", "14015"),
        observed("dst_ip", "191.189.210.52"),
        observed("dst_port", "22"),
        observed("hit_count", "1"),
    ]
    seed(registry, "asa-4-106100", FULL, old_parser(), old_values)
    current_analysis = analysis(FULL, values)
    current_analysis.uncertainties = ["Candidate selection requires research"]
    spec = specification(values)
    actionable = ResearchProposal(
        decision=ResearchDecision(
            kind="new_variant",
            family_id="asa-4-106100",
            revision=1,
            baseline=CandidateReference(family_id="asa-4-106100", revision=1),
            reason="Initial research proposal",
        ),
        specification=spec,
        candidate=candidate(full_parser(), FULL, values),
    )
    unknown = ResearchProposal(
        decision=ResearchDecision(kind="unknown", reason="Repeated research found no safe baseline")
    )
    factory = fake_factory(
        current_analysis,
        current_analysis,
        spec,
        candidate(full_parser(), FULL, values),
        [
            ReviewReport(
                accepted=False,
                summary="Repeat candidate selection",
                issues=[
                    ReviewIssue(
                        area="candidate_selection",
                        code="repeat_research",
                        message="Repeat research before acceptance",
                    )
                ],
            )
        ],
        research_proposal=[actionable, unknown],
    )
    result = asyncio.run(execute_with_activities(settings(tmp_path), registry, FULL, factory))
    assert result.status == "unknown"
    assert result.reason == "Repeated research found no safe baseline"
    assert registry.get("asa-4-106100", 2) is None
    registry.close()
