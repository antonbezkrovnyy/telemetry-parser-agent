import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from pathlib import Path
import uuid
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage
from temporalio import activity, workflow
from temporalio.client import WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from parser_agent.activities.decision import DecisionActivity
from parser_agent.activities.interpretation import InterpretationActivity
from parser_agent.cli import run_stage
from parser_agent.config import Settings
from parser_agent.contracts import (
    InitialInterpretation,
    ObservedValue,
    RawObservation,
    StageError,
    StageRequest,
)
from parser_agent.errors import StageFailure
from parser_agent.observability import ActivityLoggingInterceptor
from parser_agent.registry import Registry
from parser_agent.runtime import build_activities
from parser_agent.stage_definitions import STAGES, get_stage
from parser_agent.tools import tools_for_stage
from parser_agent.stage_workflow import StageWorkflow
from parser_agent import tools as agent_tools
from sandbox_workflows import NonRetryableFailureWorkflow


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


def test_stage_whitelist_matches_registered_activities(tmp_path):
    registry = Registry(tmp_path / "registry.db")
    try:
        _, activities = build_activities(settings(tmp_path), object(), registry)
        registered = {
            activity.__temporal_activity_definition.name
            for activity in activities
        }
        assert registered == set(STAGES)
    finally:
        registry.close()


def test_interpretation_has_only_probe_and_feedback_tools(tmp_path):
    registry = Registry(tmp_path / "registry.db")
    try:
        tools = tools_for_stage("interpretation", registry)
        assert {tool.name for tool in tools} == {"probe_format", "report_feedback"}
    finally:
        registry.close()


def test_coverage_binding_has_only_focused_read_and_execution_tools(tmp_path):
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


def test_web_search_is_disabled_by_default_and_requires_opt_in(tmp_path, monkeypatch):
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


def test_stage_arguments_reject_unknown_and_missing_names():
    definition = get_stage("decision.run")
    with pytest.raises(ValueError, match="Unknown stage arguments"):
        definition.parse_arguments({"unknown": 1})
    with pytest.raises(ValueError, match="Missing stage arguments"):
        definition.parse_arguments({})


def test_decision_stage_runs_alone_and_writes_result(tmp_path):
    async def execute():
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


def test_interpretation_stage_validates_and_writes_observed_occurrences(tmp_path):
    async def execute():
        settings_value = settings(tmp_path)
        registry = Registry(settings_value.database)
        interpretation = InterpretationActivity(object(), registry)
        output = tmp_path / "analysis.json"
        expected = InitialInterpretation(
            summary="Greeting",
            stable_identifiers=["greeting"],
            observed_values=[ObservedValue(
                value="hello",
                proposed_name="greeting",
                meaning="Greeting word",
                confidence="observed",
            )],
            search_query="greeting",
        )

        class FakeAgent:
            def invoke(self, input, config=None):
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
                            assert result.result["observed_values"][0]["occurrences"] == [
                                {"start": 0, "end": 5}
                            ]
        finally:
            registry.close()
        saved = json.loads(output.read_text(encoding="utf-8"))
        assert saved["observed_values"][0]["occurrences"] == [{"start": 0, "end": 5}]
        assert saved["observed_values"][0]["ambiguous_location"] is False

    asyncio.run(execute())


def test_invalid_stage_does_not_overwrite_existing_output(tmp_path):
    output = tmp_path / "result.json"
    output.write_text("previous", encoding="utf-8")

    async def execute():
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


def test_non_retryable_stage_failure_runs_once(tmp_path):
    calls = 0

    @activity.defn(name="test.non_retryable_stage")
    def fail() -> str:
        nonlocal calls
        calls += 1
        raise StageFailure(StageError(
            stage="test",
            code="permanent_failure",
            message="Permanent failure",
            retryable=False,
        ))

    async def execute():
        settings_value = settings(tmp_path)
        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment:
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


def test_searxng_is_preferred_and_uses_only_configured_endpoint(tmp_path, monkeypatch):
    registry = Registry(tmp_path / "registry.db")
    calls = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"results": [{
                "title": "Documentation",
                "url": "https://docs.example/spec",
                "content": "Untrusted snippet",
            }]}

    class FakeClient:
        def __init__(self, timeout):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url, params, headers):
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
            "results": [{
                "title": "Documentation",
                "url": "https://docs.example/spec",
                "snippet": "Untrusted snippet",
            }],
        }
        assert calls[0]["url"] == "http://searxng.internal:8080/search"
        assert calls[0]["params"] == {"q": "generic protocol documentation", "format": "json"}
        names = {tool.name for tool in tools_for_stage("specification", registry)}
        assert "searxng_search" in names
        assert "duckduckgo_search" not in names
    finally:
        registry.close()


def test_searxng_requires_web_opt_in(tmp_path, monkeypatch):
    monkeypatch.delenv("PARSER_AGENT_ENABLE_WEB_SEARCH", raising=False)
    monkeypatch.setenv("SEARXNG_BASE_URL", "http://searxng.internal:8080")
    with patch("parser_agent.tools.httpx2.Client") as client:
        result = agent_tools.searxng_search.invoke({"query": "generic"})
    assert result["error"] == "web_search_disabled"
    client.assert_not_called()
