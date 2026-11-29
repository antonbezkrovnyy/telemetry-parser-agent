import asyncio
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Self, cast
from unittest.mock import patch

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from sandbox_workflows import NonRetryableFailureWorkflow
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from parser_agent import tools as agent_tools
from parser_agent.activities.decision import DecisionActivity
from parser_agent.activities.interpretation import InterpretationActivity
from parser_agent.activities.specification import SpecificationActivity
from parser_agent.activities.verification import VerificationActivity
from parser_agent.cli import run_stage
from parser_agent.config import Settings
from parser_agent.contracts import (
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
    SemanticSpecification,
    StageError,
    StageRequest,
    StructureLayer,
)
from parser_agent.errors import StageFailure
from parser_agent.observability import ActivityLoggingInterceptor
from parser_agent.registry import Registry
from parser_agent.runtime import build_activities
from parser_agent.stage_definitions import STAGES, get_stage
from parser_agent.stage_workflow import StageWorkflow
from parser_agent.tools import tools_for_stage


def settings(tmp_path: Path) -> Settings:
    return Settings(
        temporal_address="unused",
        temporal_namespace="default",
        task_queue=f"stage-test-{uuid.uuid4()}",
        database=tmp_path / "registry.db",
        model_name="fake",
        model_base_url="http://unused",
        model_api_key=None,
        model_timeout_seconds=1,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
    )


def test_stage_whitelist_matches_registered_activities(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    try:
        _, activities = build_activities(settings(tmp_path), cast(BaseChatModel, object()), registry)
        registered = {getattr(activity, "__temporal_activity_definition").name for activity in activities}
        assert registered == set(STAGES)
    finally:
        registry.close()


def test_interpretation_has_only_probe_and_feedback_tools(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    try:
        tools = tools_for_stage("interpretation", registry)
        assert {tool.name for tool in tools} == {"probe_format", "report_feedback"}
    finally:
        registry.close()


def test_coverage_binding_has_only_focused_read_and_execution_tools(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    try:
        tools = tools_for_stage("coverage", registry)
        assert {tool.name for tool in tools} == {
            "locate_value",
            "execute_grok",
            "execute_grok_parser",
            "validate_grok_result",
            "execute_pipeline_parser",
            "validate_pipeline_result",
            "get_parser_family",
            "get_parser_research",
        }
    finally:
        registry.close()


def test_web_search_is_disabled_by_default_and_requires_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = Registry(tmp_path / "registry.db")
    try:
        monkeypatch.delenv("PARSER_AGENT_ENABLE_WEB_SEARCH", raising=False)
        names = {tool.name for tool in tools_for_stage("specification", registry)}
        assert "duckduckgo_search" not in names
        result = agent_tools.duckduckgo_search.invoke({"query": "sensitive raw value"})
        assert result["error"] == "web_search_disabled"
        monkeypatch.setenv("PARSER_AGENT_ENABLE_WEB_SEARCH", "true")
        names = {tool.name for tool in tools_for_stage("specification", registry)}
        assert "duckduckgo_search" in names
    finally:
        registry.close()


def test_stage_arguments_reject_unknown_and_missing_names() -> None:
    definition = get_stage("decision.run")
    with pytest.raises(ValueError, match="Unknown stage arguments"):
        definition.parse_arguments({"unknown": 1})
    with pytest.raises(ValueError, match="Missing stage arguments"):
        definition.parse_arguments({})


def test_decision_stage_runs_alone_and_writes_result(tmp_path: Path) -> None:
    async def execute() -> None:
        settings_value = settings(tmp_path)
        registry = Registry(settings_value.database)
        decision = DecisionActivity()
        output = tmp_path / "decision.json"
        try:
            async with await WorkflowEnvironment.start_time_skipping(
                data_converter=pydantic_data_converter
            ) as environment:
                with ThreadPoolExecutor() as executor:
                    async with Worker(
                        environment.client,
                        task_queue=settings_value.task_queue,
                        workflows=[StageWorkflow],
                        activities=[decision.run],
                        activity_executor=executor,
                    ):
                        request = StageRequest(
                            stage="decision.run",
                            arguments={
                                "observation": {"raw": "hello"},
                                "interpretation": {"summary": "Greeting", "search_query": "greeting"},
                                "evidence": [],
                            },
                        )
                        result = await run_stage(environment.client, settings_value, request, output)
                        assert result.result["kind"] == "new_family"
        finally:
            registry.close()
        saved = json.loads(output.read_text(encoding="utf-8"))
        assert saved == {
            "kind": "new_family",
            "family_id": None,
            "revision": None,
            "baseline": None,
            "reason": "No existing candidate is available",
        }

    asyncio.run(execute())


def test_verification_stage_enforces_payload_anchor_coherence(tmp_path: Path) -> None:
    def candidate(anchor: str, dispatch: str) -> ParserCandidate:
        return ParserCandidate(
            parser=ParserDefinition(
                patterns=[
                    GrokPattern(
                        name="ANCHOR",
                        definition=anchor,
                        description="Stable event key",
                        positive_examples=[anchor],
                        negative_examples=["DIFFERENT"],
                    )
                ],
                layers=[GrokLayer(name="event", source="raw", pattern="%{ANCHOR:msg_id}")],
            ),
            observations=[Observation(raw=anchor, expected={"msg_id": anchor})],
            family_description=FamilyDescription(
                summary="Anchor event",
                event_semantics="Anchor event",
                envelope_and_payload="Raw anchor",
                dispatch=dispatch,
                applicability="Anchor records",
                exclusions="Other anchors",
            ),
            parser_description=ParserDescription(
                summary="Anchor parser",
                input_contract="Raw anchor",
                layering="One layer",
                output_contract="msg_id",
                revision_reason="Anchor validation",
                regression_and_limitations="No baseline",
            ),
        )

    async def execute() -> None:
        settings_value = settings(tmp_path)
        registry = Registry(settings_value.database)
        verification = VerificationActivity(registry)
        analysis = InitialInterpretation(
            summary="Expected event",
            stable_identifiers=["EXPECTED"],
            observed_values=[
                ObservedValue(
                    value="EXPECTED",
                    proposed_name="msg_id",
                    meaning="Stable event key",
                    confidence="observed",
                )
            ],
            search_query="expected",
        )
        specification = SemanticSpecification(
            essence="Anchor event",
            structure=[
                StructureLayer(
                    path="$.msg_id",
                    format="string",
                    role="value",
                    confidence="observed",
                )
            ],
            record_schema=[
                RecordField(
                    name="msg_id",
                    category="dynamic",
                    type="string",
                    required=True,
                    source="$.msg_id",
                )
            ],
        )
        try:
            async with await WorkflowEnvironment.start_time_skipping(
                data_converter=pydantic_data_converter
            ) as environment:
                with ThreadPoolExecutor() as executor:
                    async with Worker(
                        environment.client,
                        task_queue=settings_value.task_queue,
                        workflows=[StageWorkflow],
                        activities=[verification.run],
                        activity_executor=executor,
                    ):

                        async def verify(name: str, candidate_value: ParserCandidate) -> dict[str, Any]:
                            request = StageRequest(
                                stage="verification.run",
                                arguments={
                                    "observation": {"raw": "EXPECTED"},
                                    "analysis": analysis.model_dump(mode="json"),
                                    "candidate": candidate_value.model_dump(mode="json"),
                                    "specification": specification.model_dump(mode="json"),
                                },
                            )
                            result = await run_stage(
                                environment.client,
                                settings_value,
                                request,
                                tmp_path / f"{name}.json",
                            )
                            return cast(dict[str, Any], result.result)

                        valid = await verify("valid", candidate("EXPECTED", "EXPECTED"))
                        assert valid["ok"] is True
                        unpinned = candidate("EXPECTED", "EXPECTED")
                        unpinned.parser.patterns[0].definition = "[\\s\\S]+"
                        unpinned.parser.patterns[0].negative_examples = [""]
                        missing = await verify("missing", unpinned)
                        assert "payload_anchor_missing:EXPECTED" in missing["issues"]
                        incoherent = await verify("incoherent", candidate("EXPECTED", "OTHER"))
                        assert "payload_anchor_incoherent:EXPECTED" in incoherent["issues"]
        finally:
            registry.close()

    asyncio.run(execute())


def test_interpretation_stage_validates_and_writes_observed_occurrences(tmp_path: Path) -> None:
    async def execute() -> None:
        settings_value = settings(tmp_path)
        registry = Registry(settings_value.database)
        interpretation = InterpretationActivity(cast(BaseChatModel, object()), registry)
        output = tmp_path / "analysis.json"
        expected = InitialInterpretation(
            summary="Greeting",
            stable_identifiers=["greeting"],
            observed_values=[
                ObservedValue(
                    value="hello",
                    proposed_name="greeting",
                    meaning="Greeting word",
                    confidence="observed",
                )
            ],
            search_query="greeting",
        )

        class FakeAgent:
            def invoke(self, input: Any, config: Any = None) -> dict[str, list[AIMessage]]:
                return {"messages": [AIMessage(content=expected.model_dump_json())]}

        try:
            async with await WorkflowEnvironment.start_time_skipping(
                data_converter=pydantic_data_converter
            ) as environment:
                with ThreadPoolExecutor() as executor:
                    async with Worker(
                        environment.client,
                        task_queue=settings_value.task_queue,
                        workflows=[StageWorkflow],
                        activities=[interpretation.run],
                        activity_executor=executor,
                    ):
                        with patch("parser_agent.llm.create_agent", return_value=FakeAgent()):
                            request = StageRequest(
                                stage="interpretation.run",
                                arguments={"observation": {"raw": "hello world"}},
                            )
                            result = await run_stage(environment.client, settings_value, request, output)
                            assert result.result["observed_values"][0]["occurrences"] == [{"start": 0, "end": 5}]
        finally:
            registry.close()
        saved = json.loads(output.read_text(encoding="utf-8"))
        assert saved["observed_values"][0]["occurrences"] == [{"start": 0, "end": 5}]
        assert saved["observed_values"][0]["ambiguous_location"] is False

    asyncio.run(execute())


def test_specification_canonicalizes_single_raw_message(tmp_path: Path) -> None:
    registry = Registry(tmp_path / "registry.db")
    specification = SemanticSpecification(
        essence="Raw event",
        structure=[StructureLayer(path="$", format="text", role="envelope", confidence="observed")],
        record_schema=[RecordField(name="raw_message", category="dynamic", type="string", required=True, source="$")],
    )
    try:
        with patch("parser_agent.activities.specification.invoke_json", return_value=specification):
            result = SpecificationActivity(cast(BaseChatModel, object()), registry).run(
                RawObservation(raw="record"),
                InitialInterpretation(summary="Raw event", search_query="raw"),
                ResearchDecision(kind="new_family", reason="No candidate"),
            )
        assert result.record_schema[0].name == "raw"
        assert result.record_schema[0].source == "$"
        specification.record_schema = [
            RecordField(name="msg_id", category="dynamic", type="string", required=True, source="$.msg_id")
        ]
        specification.structure = [StructureLayer(path="$.msg_id", format="text", role="value", confidence="observed")]
        with patch("parser_agent.activities.specification.invoke_json", return_value=specification):
            unchanged = SpecificationActivity(cast(BaseChatModel, object()), registry).run(
                RawObservation(raw="record"),
                InitialInterpretation(summary="Raw event", search_query="raw"),
                ResearchDecision(kind="new_family", reason="No candidate"),
            )
        assert unchanged.record_schema[0].name == "msg_id"
    finally:
        registry.close()


def test_invalid_stage_does_not_overwrite_existing_output(tmp_path: Path) -> None:
    output = tmp_path / "result.json"
    output.write_text("previous", encoding="utf-8")

    async def execute() -> None:
        settings_value = settings(tmp_path)
        registry = Registry(settings_value.database)
        try:
            async with await WorkflowEnvironment.start_time_skipping(
                data_converter=pydantic_data_converter
            ) as environment:
                with ThreadPoolExecutor() as executor:
                    async with Worker(
                        environment.client,
                        task_queue=settings_value.task_queue,
                        workflows=[StageWorkflow],
                        activities=[DecisionActivity().run],
                        activity_executor=executor,
                    ):
                        request = StageRequest(
                            stage="decision.run",
                            arguments={"unexpected": 1},
                        )
                        with pytest.raises(WorkflowFailureError):
                            await run_stage(environment.client, settings_value, request, output)
        finally:
            registry.close()

    asyncio.run(execute())
    assert output.read_text(encoding="utf-8") == "previous"


def test_non_retryable_stage_failure_runs_once(tmp_path: Path) -> None:
    calls = 0

    @activity.defn(name="test.non_retryable_stage")
    def fail() -> str:
        nonlocal calls
        calls += 1
        raise StageFailure(
            StageError(
                stage="test",
                code="permanent_failure",
                message="Permanent failure",
                retryable=False,
            )
        )

    async def execute() -> None:
        settings_value = settings(tmp_path)
        async with await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter) as environment:
            with ThreadPoolExecutor() as executor:
                async with Worker(
                    environment.client,
                    task_queue=settings_value.task_queue,
                    workflows=[NonRetryableFailureWorkflow],
                    activities=[fail],
                    activity_executor=executor,
                    interceptors=[ActivityLoggingInterceptor()],
                ):
                    with pytest.raises(WorkflowFailureError):
                        await environment.client.execute_workflow(
                            NonRetryableFailureWorkflow.run,
                            id=f"test-{uuid.uuid4()}",
                            task_queue=settings_value.task_queue,
                        )

    asyncio.run(execute())
    assert calls == 1


def test_searxng_is_preferred_and_uses_only_configured_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = Registry(tmp_path / "registry.db")
    calls: list[dict[str, Any]] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "results": [
                    {
                        "title": "Documentation",
                        "url": "https://docs.example/spec",
                        "content": "Untrusted snippet",
                    }
                ]
            }

    class FakeClient:
        def __init__(self, timeout: float) -> None:
            self.timeout = timeout

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str, params: dict[str, str], headers: dict[str, str]) -> FakeResponse:
            calls.append({"url": url, "params": params, "headers": headers})
            return FakeResponse()

    try:
        monkeypatch.setenv("PARSER_AGENT_ENABLE_WEB_SEARCH", "true")
        monkeypatch.setenv("SEARXNG_BASE_URL", "http://searxng.internal:8080/")
        monkeypatch.delenv("SEARXNG_API_KEY", raising=False)
        with patch("parser_agent.tools.httpx2.Client", FakeClient):
            result = agent_tools.searxng_search.invoke({"query": "generic protocol documentation"})
        assert result == {
            "ok": True,
            "provider": "searxng",
            "untrusted_content": True,
            "results": [
                {
                    "title": "Documentation",
                    "url": "https://docs.example/spec",
                    "snippet": "Untrusted snippet",
                }
            ],
        }
        assert calls[0]["url"] == "http://searxng.internal:8080/search"
        assert calls[0]["params"] == {"q": "generic protocol documentation", "format": "json"}
        names = {tool.name for tool in tools_for_stage("specification", registry)}
        assert "searxng_search" in names
        assert "duckduckgo_search" not in names
    finally:
        registry.close()


def test_searxng_requires_web_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PARSER_AGENT_ENABLE_WEB_SEARCH", raising=False)
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://searxng.internal:8080")
    with patch("parser_agent.tools.httpx2.Client") as client:
        result = agent_tools.searxng_search.invoke({"query": "generic"})
    assert result["error"] == "web_search_disabled"
    client.assert_not_called()
