import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import uuid
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage
from temporalio.client import WorkflowFailureError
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
    StageRequest,
)
from parser_agent.registry import Registry
from parser_agent.runtime import build_activities
from parser_agent.stage_definitions import STAGES, get_stage
from parser_agent.tools import tools_for_stage
from parser_agent.stage_workflow import StageWorkflow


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
