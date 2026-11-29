import json
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from parser_agent.phoenix import PhoenixUsageCallbackHandler, tool_trace


def traced_callback() -> tuple[PhoenixUsageCallbackHandler, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    callback = PhoenixUsageCallbackHandler(
        "interpretation",
        "deepseek/deepseek-flash",
        provider=provider,
    )
    return callback, exporter


def test_phoenix_records_actual_token_usage_with_model_content() -> None:
    callback, exporter = traced_callback()
    message = AIMessage(
        content="secret raw output",
        response_metadata={"model_name": "deepseek/deepseek-flash"},
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 25,
            "total_tokens": 125,
            "input_token_details": {"cache_read": 60},
            "output_token_details": {"reasoning": 10},
        },
    )
    response = LLMResult(generations=[[ChatGeneration(message=message)]])
    callback.on_chat_model_start({}, [], run_id="run-1")
    callback.on_llm_end(response, run_id="run-1")
    assert callback.usage_metadata["deepseek/deepseek-flash"]["total_tokens"] == 125
    span = exporter.get_finished_spans()[0]
    assert span.attributes is not None
    attributes = dict(span.attributes)
    assert attributes["openinference.span.kind"] == "LLM"
    assert attributes["llm.token_count.prompt"] == 100
    assert attributes["llm.token_count.completion"] == 25
    assert attributes["llm.token_count.total"] == 125
    assert attributes["llm.token_count.prompt_details.cache_read"] == 60
    assert attributes["llm.token_count.completion_details.reasoning"] == 10
    assert attributes["telemetry.token_usage_reported"] is True
    assert attributes["input.value"] == "[]"
    assert attributes["output.value"] == "secret raw output"
    assert attributes["llm.output_messages.0.message.content"] == "secret raw output"


def test_phoenix_marks_missing_usage_as_unreported() -> None:
    callback, exporter = traced_callback()
    response = LLMResult(
        generations=[
            [
                ChatGeneration(
                    message=AIMessage(
                        content="result",
                        response_metadata={"model_name": "deepseek/deepseek-flash"},
                    )
                )
            ]
        ],
    )
    callback.on_chat_model_start({}, [], run_id="run-2")
    callback.on_llm_end(response, run_id="run-2")
    assert callback.usage_metadata == {}
    raw_attributes = exporter.get_finished_spans()[0].attributes
    assert raw_attributes is not None
    attributes = dict(raw_attributes)
    assert attributes["telemetry.token_usage_reported"] is False
    assert "llm.token_count.total" not in attributes


def test_phoenix_supports_openai_style_usage_fallback() -> None:
    callback, exporter = traced_callback()
    response = LLMResult(
        generations=[[ChatGeneration(message=AIMessage(content="result"))]],
        llm_output={
            "token_usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            }
        },
    )
    callback.on_chat_model_start({}, [], run_id="run-3")
    callback.on_llm_end(response, run_id="run-3")
    raw_attributes = exporter.get_finished_spans()[0].attributes
    assert raw_attributes is not None
    attributes = dict(raw_attributes)
    assert attributes["llm.token_count.prompt"] == 10
    assert attributes["llm.token_count.completion"] == 5
    assert attributes["llm.token_count.total"] == 15


def test_tool_span_captures_arguments_and_results() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    from unittest.mock import patch

    with (
        patch("parser_agent.phoenix._provider", provider),
        tool_trace("execute_grok", {"raw": "raw content"}) as span,
    ):
        assert span is not None
        span.set_attribute("output.value", '{"ok": true}')
    raw_attributes = exporter.get_finished_spans()[0].attributes
    assert raw_attributes is not None
    attributes: dict[str, Any] = dict(raw_attributes)
    assert attributes["openinference.span.kind"] == "TOOL"
    assert attributes["tool.name"] == "execute_grok"
    assert json.loads(attributes["input.value"]) == {"raw": "raw content"}
    assert attributes["output.value"] == '{"ok": true}'


def test_model_requests_stream_usage_from_provider() -> None:
    from pathlib import Path

    from parser_agent.config import Settings
    from parser_agent.llm import make_model

    settings = Settings(
        temporal_address="unused",
        temporal_namespace="default",
        task_queue="test",
        database=Path("unused.db"),
        model_name="deepseek/deepseek-flash",
        model_base_url="http://unused",
        model_api_key="unused",
        model_timeout_seconds=1,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
    )
    assert getattr(make_model(settings), "stream_usage", False) is True


def test_full_payload_capture_still_redacts_credentials() -> None:
    from parser_agent.phoenix import payload_text

    payload = payload_text(
        {
            "api_key": "secret-api-key",
            "nested": {"authorization": "Bearer secret-token"},
            "token_count": 125,
        }
    )
    assert "secret-api-key" not in payload
    assert "secret-token" not in payload
    assert json.loads(payload)["nested"]["authorization"] == "[REDACTED]"
    assert json.loads(payload)["token_count"] == 125
