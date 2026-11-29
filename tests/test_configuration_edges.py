import asyncio
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, patch

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from temporalio import workflow as temporal_workflow

from parser_agent.config import Settings
from parser_agent.contracts import (
    InitialInterpretation,
    ResearchDecision,
    StageRequest,
)
from parser_agent.llm import _invoke_json, make_model
from parser_agent.stage_workflow import StageWorkflow
from parser_agent.workflow import ParserAgentWorkflow


def test_workflow_uses_configured_timeout_and_attempts() -> None:
    workflow = ParserAgentWorkflow(activity_timeout_seconds=42, max_stage_attempts=7)
    with patch.object(
        temporal_workflow,
        "execute_activity",
        AsyncMock(return_value=InitialInterpretation(summary="Event", search_query="event")),
    ) as execute:
        asyncio.run(workflow._execute("test", [], InitialInterpretation))
    assert execute.await_args is not None
    assert execute.await_args.kwargs["start_to_close_timeout"].total_seconds() == 42
    assert execute.await_args.kwargs["retry_policy"].maximum_attempts == 7


def test_stage_workflow_uses_request_timeout_and_attempts() -> None:
    request = StageRequest(
        stage="decision.run",
        arguments={
            "observation": {"raw": "event"},
            "interpretation": {"summary": "Event", "search_query": "event"},
            "evidence": [],
        },
        activity_timeout_seconds=42,
        max_stage_attempts=7,
    )
    outcome = ResearchDecision(kind="new_family", reason="No candidates")
    with patch.object(temporal_workflow, "execute_activity", AsyncMock(return_value=outcome)) as execute:
        result = asyncio.run(StageWorkflow().run(request))
    assert result.stage == "decision.run"
    assert execute.await_args is not None
    assert execute.await_args.kwargs["start_to_close_timeout"].total_seconds() == 42
    assert execute.await_args.kwargs["retry_policy"].maximum_attempts == 7


def test_model_uses_configured_http_timeout() -> None:
    settings = Settings(
        temporal_address="unused",
        temporal_namespace="default",
        task_queue="test",
        database=Path("unused.db"),
        model_name="model",
        model_base_url="http://unused",
        model_api_key="unused",
        model_timeout_seconds=42,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
    )
    model = cast(Any, make_model(settings))
    assert model.root_client.timeout.connect == 42


def test_heartbeat_is_sent_with_stage_and_attempt() -> None:
    class Agent:
        def invoke(self, input: Any, config: Any = None) -> dict[str, list[AIMessage]]:
            return {
                "messages": [
                    AIMessage(content=InitialInterpretation(summary="Event", search_query="event").model_dump_json())
                ]
            }

    with (
        patch("parser_agent.llm.create_agent", return_value=Agent()),
        patch("parser_agent.llm.activity.heartbeat") as heartbeat,
    ):
        result = _invoke_json(
            cast(BaseChatModel, object()),
            "system",
            "human",
            InitialInterpretation,
            "review",
        )
    assert result.summary == "Event"
    heartbeat.assert_called_once_with({"stage": "review", "attempt": 1})
