import json
import logging
from collections.abc import Callable
from contextlib import suppress
from typing import Any, TypeAlias, TypeVar

import httpx2
from langchain.agents import create_agent
from langchain.agents.middleware.types import InputAgentState
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_deepseek import ChatDeepSeek
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, ValidationError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from parser_agent.config import Settings
from parser_agent.contracts import StageError
from parser_agent.errors import StageFailure
from parser_agent.phoenix import (
    PhoenixUsageCallbackHandler,
    agent_trace,
    configure_phoenix,
    payload_text,
)
from parser_agent.tools import handle_tool_errors

logger = logging.getLogger("parser_agent.llm")

AGENT_RECURSION_LIMIT = 30
FINAL_RESPONSE_ATTEMPTS = 3


JsonModel: TypeAlias = BaseChatModel
ModelT = TypeVar("ModelT", bound=BaseModel)


def make_model(settings: Settings) -> JsonModel:
    configure_phoenix(settings)
    return ChatDeepSeek.model_validate(
        {
            "model": settings.model_name,
            "base_url": settings.model_base_url,
            "api_key": settings.model_api_key,
            "temperature": 0,
            "timeout": httpx2.Timeout(settings.model_timeout_seconds),
            "streaming": True,
            "stream_usage": True,
        }
    )


def invoke_json(
    model: JsonModel,
    system: str,
    human: str,
    schema: type[ModelT],
    stage: str,
    tools: list[Any] | None = None,
    validator: Callable[[ModelT], list[str]] | None = None,
    recursion_limit: int = AGENT_RECURSION_LIMIT,
) -> ModelT:
    model_name = str(getattr(model, "model_name", getattr(model, "model", "unknown")))
    usage_callback = UsageMetadataCallbackHandler()
    phoenix_callback = PhoenixUsageCallbackHandler(stage, model_name)
    with agent_trace(stage, model_name, {"system": system, "input": human}) as trace_span:
        try:
            result = _invoke_json(
                model,
                system,
                human,
                schema,
                stage,
                tools,
                validator,
                recursion_limit,
                callbacks=[usage_callback, phoenix_callback],
            )
            if trace_span is not None:
                trace_span.set_attribute("output.value", payload_text(result))
            return result
        finally:
            usage = usage_callback.usage_metadata
            logger.info(
                "event=token_usage stage=%s reported=%s models=%s",
                stage,
                bool(usage),
                json.dumps(usage, ensure_ascii=False, default=str),
            )


def _invoke_json(
    model: JsonModel,
    system: str,
    human: str,
    schema: type[ModelT],
    stage: str,
    tools: list[Any] | None = None,
    validator: Callable[[ModelT], list[str]] | None = None,
    recursion_limit: int = AGENT_RECURSION_LIMIT,
    callbacks: list[Any] | None = None,
) -> ModelT:
    schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    agent = create_agent(
        model,
        tools=tools or [],
        middleware=[handle_tool_errors],
        system_prompt=(
            f"{system}\nAfter completing the stage, return only JSON without markdown "
            f"conforming to this schema:\n{schema_json}"
        ),
    )
    messages: list[AnyMessage | dict[str, Any]] = [HumanMessage(content=human)]
    last_error = None
    for response_attempt in range(1, FINAL_RESPONSE_ATTEMPTS + 1):
        with suppress(RuntimeError):
            activity.heartbeat({"stage": stage, "attempt": response_attempt})
        try:
            final_state = agent.invoke(
                InputAgentState(messages=messages),
                config=RunnableConfig(
                    recursion_limit=recursion_limit,
                    callbacks=callbacks or [],
                ),
            )
        except GraphRecursionError as error:
            raise ApplicationError(
                f"Agent recursion limit reached in {stage}: {recursion_limit}",
                non_retryable=True,
            ) from error
        state_messages = final_state["messages"]
        content = next(
            (message.content for message in reversed(state_messages) if message.type == "ai" and message.content),
            None,
        )
        try:
            if not isinstance(content, str):
                raise TypeError("Model returned no textual final response")
            value = schema.model_validate_json(_strip_code_fence(content))
            if validator is not None:
                issues = validator(value)
                if issues:
                    raise ValueError(
                        json.dumps(
                            {
                                "error": "semantic_contract_validation_failed",
                                "issues": issues,
                            },
                            ensure_ascii=False,
                        )
                    )
            return value
        except (ValidationError, ValueError, TypeError) as error:
            last_error = error
            logger.warning(
                "event=invalid_final_response stage=%s attempt=%s max_attempts=%s",
                stage,
                response_attempt,
                FINAL_RESPONSE_ATTEMPTS,
            )
            if response_attempt < FINAL_RESPONSE_ATTEMPTS:
                messages = [
                    *state_messages,
                    HumanMessage(
                        content=json.dumps(
                            {
                                "ok": False,
                                "error": "invalid_final_response",
                                "message": str(error),
                                "recovery": (
                                    "Do not repeat research or tool calls. Return only the complete corrected "
                                    "final JSON object matching the supplied schema."
                                ),
                            },
                            ensure_ascii=False,
                        )
                    ),
                ]
    raise StageFailure(
        StageError(
            stage=stage,
            code="invalid_model_response",
            message="Model response does not match the required schema after correction attempts",
            evidence=[
                json.dumps(
                    last_error.errors(include_input=False),
                    ensure_ascii=False,
                    default=str,
                )
                if isinstance(last_error, ValidationError)
                else type(last_error).__name__
            ],
            recovery="Correct the prompt, tools or model configuration",
            retryable=True,
        )
    )


def _strip_code_fence(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text
