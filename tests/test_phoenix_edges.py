from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import LLMResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span as OpenTelemetrySpan

from parser_agent.config import Settings
from parser_agent.contracts import ResearchDecision
from parser_agent.phoenix import (
    PhoenixUsageCallbackHandler,
    activity_metadata,
    activity_trace,
    agent_trace,
    configure_phoenix,
    json_value,
    response_usage,
    set_span_messages,
    set_usage_attributes,
)


def settings(enabled: bool = True) -> Settings:
    return Settings(
        temporal_address="unused",
        temporal_namespace="default",
        task_queue="test",
        database=Path("unused.db"),
        model_name="model",
        model_base_url="http://unused",
        model_api_key=None,
        model_timeout_seconds=1,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
        phoenix_enabled=enabled,
        phoenix_project="project",
        phoenix_collector_endpoint="http://127.0.0.1:6006",
        phoenix_api_key="secret",
    )


def traced_callback() -> tuple[PhoenixUsageCallbackHandler, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return PhoenixUsageCallbackHandler("stage", "model", provider=provider), exporter


def test_phoenix_configuration_disabled_enabled_and_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("parser_agent.phoenix._provider", None)
    assert configure_phoenix(settings(False)) is None
    provider = TracerProvider()
    with patch("phoenix.otel.register", return_value=provider) as register:
        assert configure_phoenix(settings()) is provider
        assert configure_phoenix(settings()) is provider
    register.assert_called_once()
    assert register.call_args.kwargs["endpoint"] == "http://127.0.0.1:6006/v1/traces"
    assert register.call_args.kwargs["auto_instrument"] is False


def test_activity_metadata_inside_and_outside_temporal() -> None:
    assert activity_metadata("stage") == {"telemetry.stage": "stage"}
    info = SimpleNamespace(
        workflow_id="workflow",
        workflow_run_id="run",
        activity_type="activity",
        attempt=2,
    )
    with patch("parser_agent.phoenix.activity.info", return_value=info):
        assert activity_metadata("stage") == {
            "telemetry.stage": "stage",
            "telemetry.workflow_id": "workflow",
            "telemetry.workflow_run_id": "run",
            "telemetry.activity": "activity",
            "telemetry.attempt": 2,
        }


def test_json_value_covers_models_special_objects_and_scalars() -> None:
    decision = ResearchDecision(kind="new_family", reason="Test")

    class ModelDump:
        def model_dump(self) -> dict[str, str]:
            return {"value": "model"}

    class ToDict:
        def to_dict(self) -> dict[str, str]:
            return {"value": "dict"}

    class Repr:
        def __repr__(self) -> str:
            return "repr-value"

    assert json_value(decision)["kind"] == "new_family"
    assert json_value({"password": "secret", "items": (b"bytes", 1, None)}) == {
        "password": "[REDACTED]",
        "items": ["bytes", 1, None],
    }
    assert json_value(ModelDump()) == {"value": "model"}
    assert json_value(ToDict()) == {"value": "dict"}
    assert json_value(Repr()) == "repr-value"
    assert json_value(True) is True


def test_span_messages_and_activity_traces_cover_tool_calls() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    message = AIMessage(
        content="content",
        tool_calls=[{"name": "tool", "args": {"x": 1}, "id": "call"}],
    )
    with patch("parser_agent.phoenix._provider", provider):
        with agent_trace("stage", "model", {"input": message}) as span:
            assert span is not None
            set_span_messages(span, "messages", [[message], SimpleNamespace(role="custom", content="other")])
        info = SimpleNamespace(activity_type="activity")
        with activity_trace({"arg": 1}, info):
            pass
    kinds = [
        item.attributes["openinference.span.kind"] if item.attributes is not None else None
        for item in exporter.get_finished_spans()
    ]
    assert kinds == ["CHAIN", "CHAIN"]
    first_attributes = exporter.get_finished_spans()[0].attributes
    assert first_attributes is not None
    assert first_attributes["messages.0.message.tool_calls"]
    assert first_attributes["messages.1.message.role"] == "custom"


def test_callback_guards_and_llm_error_path() -> None:
    callback, exporter = traced_callback()
    callback.on_llm_end(LLMResult(generations=[]), run_id="missing")
    callback._start(None, [])
    callback.on_chat_model_start({}, [], run_id="run")
    callback.on_chat_model_start({}, [], run_id="run")
    callback.on_llm_error(RuntimeError("failure"), run_id="run")
    attributes = exporter.get_finished_spans()[0].attributes
    assert attributes is not None
    assert attributes["telemetry.error_type"] == "RuntimeError"
    assert attributes["exception.message"] == "failure"
    without_provider = PhoenixUsageCallbackHandler("stage", "model", provider=None)
    without_provider._start("run", [])
    assert without_provider._spans == {}


def test_response_usage_fallback_and_computed_total() -> None:
    class Span:
        def __init__(self) -> None:
            self.attributes: dict[str, Any] = {}

        def set_attribute(self, name: str, value: Any) -> None:
            self.attributes[name] = value

    response = SimpleNamespace(
        generations=[],
        llm_output={
            "token_usage": {
                "prompt_tokens": 3,
                "completion_tokens": 4,
                "prompt_tokens_details": {"cache_creation": 2},
                "completion_tokens_details": {"reasoning": 1},
            }
        },
    )
    usage, model_name = response_usage(response)
    assert model_name is None
    span = Span()
    set_usage_attributes(cast(OpenTelemetrySpan, span), usage)
    assert span.attributes["llm.token_count.total"] == 7
    assert span.attributes["llm.token_count.prompt_details.cache_write"] == 2
    assert span.attributes["llm.token_count.completion_details.reasoning"] == 1
    assert span.attributes["telemetry.token_usage_reported"] is True
