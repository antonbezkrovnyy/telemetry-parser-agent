import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from langchain_core.callbacks import UsageMetadataCallbackHandler
from opentelemetry.trace import Span, Status, StatusCode, TracerProvider
from pydantic import BaseModel
from temporalio import activity

from parser_agent.config import Settings

_provider: TracerProvider | None = None
_provider_lock = threading.Lock()
_SECRET_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "password",
    "secret",
    "credentials",
    "access_token",
    "refresh_token",
    "id_token",
    "client_secret",
}
_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")


def configure_phoenix(settings: Settings) -> TracerProvider | None:
    global _provider
    if not settings.phoenix_enabled:
        return None
    with _provider_lock:
        if _provider is not None:
            return _provider
        from phoenix.otel import register

        endpoint = settings.phoenix_collector_endpoint.rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint = f"{endpoint}/v1/traces"
        _provider = register(
            project_name=settings.phoenix_project,
            endpoint=endpoint,
            protocol="http/protobuf",
            batch=True,
            auto_instrument=False,
            api_key=settings.phoenix_api_key,
            verbose=False,
        )
        return _provider


def current_provider() -> TracerProvider | None:
    return _provider


def activity_metadata(stage: str) -> dict[str, str | int]:
    metadata: dict[str, str | int] = {"telemetry.stage": stage}
    try:
        info = activity.info()
    except RuntimeError:
        return metadata
    metadata.update(
        {
            "telemetry.workflow_id": str(info.workflow_id),
            "telemetry.workflow_run_id": str(info.workflow_run_id),
            "telemetry.activity": str(info.activity_type),
            "telemetry.attempt": info.attempt,
        }
    )
    return metadata


def json_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return json_value(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]" if str(key).casefold() in _SECRET_KEYS else json_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "model_dump"):
        return json_value(value.model_dump())
    if hasattr(value, "to_dict"):
        return json_value(value.to_dict())
    return repr(value)


def payload_text(value: Any) -> str:
    if isinstance(value, str):
        return _BEARER.sub(r"\1[REDACTED]", value)
    return json.dumps(json_value(value), ensure_ascii=False, default=str)


def set_span_messages(span: Span, prefix: str, messages: Any) -> None:
    batches = messages if isinstance(messages, list) else [messages]
    index = 0
    for batch in batches:
        items = batch if isinstance(batch, list) else [batch]
        for message in items:
            role = getattr(message, "type", None) or getattr(message, "role", "unknown")
            content = getattr(message, "content", message)
            span.set_attribute(f"{prefix}.{index}.message.role", str(role))
            span.set_attribute(f"{prefix}.{index}.message.content", payload_text(content))
            tool_calls = getattr(message, "tool_calls", None)
            if tool_calls:
                span.set_attribute(
                    f"{prefix}.{index}.message.tool_calls",
                    payload_text(tool_calls),
                )
            index += 1


@contextmanager
def agent_trace(stage: str, model_name: str, input_payload: Any) -> Iterator[Span | None]:
    provider = current_provider()
    if provider is None:
        yield None
        return
    tracer = provider.get_tracer("parser_agent")
    with tracer.start_as_current_span(
        f"agent.{stage}",
        attributes={
            "openinference.span.kind": "CHAIN",
            "llm.model_name": model_name,
            "input.value": payload_text(input_payload),
            **activity_metadata(stage),
        },
    ) as span:
        yield span


@contextmanager
def tool_trace(tool_name: str, input_payload: Any = None) -> Iterator[Span | None]:
    provider = current_provider()
    if provider is None:
        yield None
        return
    tracer = provider.get_tracer("parser_agent")
    with tracer.start_as_current_span(
        f"tool.{tool_name}",
        attributes={
            "openinference.span.kind": "TOOL",
            "tool.name": tool_name,
            "input.value": payload_text(input_payload),
            **activity_metadata(tool_name),
        },
    ) as span:
        yield span


@contextmanager
def activity_trace(arguments: Any, info: Any) -> Iterator[Span | None]:
    provider = current_provider()
    if provider is None:
        yield None
        return
    tracer = provider.get_tracer("parser_agent")
    with tracer.start_as_current_span(
        f"activity.{info.activity_type}",
        attributes={
            "openinference.span.kind": "CHAIN",
            "input.value": payload_text(arguments),
            **activity_metadata(info.activity_type),
        },
    ) as span:
        yield span


class PhoenixUsageCallbackHandler(UsageMetadataCallbackHandler):
    def __init__(self, stage: str, model_name: str, provider: TracerProvider | None = None):
        super().__init__()
        self.stage = stage
        self.model_name = model_name
        self.provider = provider or current_provider()
        self._spans: dict[Any, dict[str, Any]] = {}

    def on_chat_model_start(self, serialized: dict[str, Any], messages: list[Any], **kwargs: Any) -> None:
        self._start(kwargs.get("run_id"), messages)

    def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], **kwargs: Any) -> None:
        self._start(kwargs.get("run_id"), prompts)

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        super().on_llm_end(response, **kwargs)
        context = self._spans.pop(kwargs.get("run_id"), None)
        if context is None:
            return
        span = context["span"]
        usage, model_name = response_usage(response)
        if model_name:
            span.set_attribute("llm.model_name", model_name)
        set_usage_attributes(span, usage)
        generations = getattr(response, "generations", [])
        if generations and generations[0]:
            message = generations[0][0].message
            span.set_attribute("output.value", payload_text(message.content))
            set_span_messages(span, "llm.output_messages", [message])
        span.set_status(Status(StatusCode.OK))
        context["manager"].__exit__(None, None, None)

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        context = self._spans.pop(kwargs.get("run_id"), None)
        if context is None:
            return
        span = context["span"]
        span.set_attribute("telemetry.error_type", type(error).__name__)
        span.set_attribute("exception.message", payload_text(str(error)))
        span.set_status(Status(StatusCode.ERROR, type(error).__name__))
        context["manager"].__exit__(type(error), error, error.__traceback__)

    def _start(self, run_id: Any, input_messages: Any) -> None:
        if self.provider is None or run_id is None or run_id in self._spans:
            return
        tracer = self.provider.get_tracer("parser_agent")
        manager = tracer.start_as_current_span(
            "llm.chat_completion",
            attributes={
                "openinference.span.kind": "LLM",
                "llm.model_name": self.model_name,
                "llm.provider": "openai-compatible",
                "llm.invocation_parameters": json.dumps(
                    {
                        "streaming": True,
                        "temperature": 0,
                    }
                ),
                "input.value": payload_text(input_messages),
                **activity_metadata(self.stage),
            },
        )
        span = manager.__enter__()
        set_span_messages(span, "llm.input_messages", input_messages)
        self._spans[run_id] = {"manager": manager, "span": span}


def response_usage(response: Any) -> tuple[dict[str, Any], str | None]:
    model_name: str | None = None
    try:
        generation = response.generations[0][0]
        message = generation.message
        usage = message.usage_metadata or {}
        model_name = message.response_metadata.get("model_name")
    except (IndexError, AttributeError):
        usage = {}
    if not usage:
        token_usage = (response.llm_output or {}).get("token_usage", {})
        usage = {
            "input_tokens": token_usage.get("prompt_tokens"),
            "output_tokens": token_usage.get("completion_tokens"),
            "total_tokens": token_usage.get("total_tokens"),
            "input_token_details": token_usage.get("prompt_tokens_details", {}),
            "output_token_details": token_usage.get("completion_tokens_details", {}),
        }
    return usage, model_name


def set_usage_attributes(span: Span, usage: dict[str, Any]) -> None:
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    total_tokens = usage.get("total_tokens")
    if total_tokens is None and input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
    for name, value in (
        ("llm.token_count.prompt", input_tokens),
        ("llm.token_count.completion", output_tokens),
        ("llm.token_count.total", total_tokens),
    ):
        if value is not None:
            span.set_attribute(name, value)
    span.set_attribute(
        "telemetry.token_usage_reported",
        any(value is not None for value in (input_tokens, output_tokens, total_tokens)),
    )
    input_details = usage.get("input_token_details") or {}
    output_details = usage.get("output_token_details") or {}
    for source, name in (("cache_read", "cache_read"), ("cache_creation", "cache_write")):
        if input_details.get(source) is not None:
            span.set_attribute(f"llm.token_count.prompt_details.{name}", input_details[source])
    if output_details.get("reasoning") is not None:
        span.set_attribute(
            "llm.token_count.completion_details.reasoning",
            output_details["reasoning"],
        )
