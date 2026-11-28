import json
import logging
from collections.abc import Callable
from typing import Protocol

import httpx2
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langchain_deepseek import ChatDeepSeek
from langgraph.errors import GraphRecursionError
from pydantic import BaseModel, ValidationError
from temporalio.exceptions import ApplicationError

from parser_agent.config import Settings
from parser_agent.contracts import StageError
from parser_agent.errors import StageFailure
from parser_agent.tools import handle_tool_errors


logger = logging.getLogger("parser_agent.llm")

AGENT_RECURSION_LIMIT = 30
FINAL_RESPONSE_ATTEMPTS = 3


class JsonModel(Protocol):
    def invoke(self, messages: list) -> object:
        ...


def make_model(settings: Settings) -> JsonModel:
    return ChatDeepSeek(
        model=settings.model_name,
        base_url=settings.model_base_url,
        api_key=settings.model_api_key,
        temperature=0,
        timeout=httpx2.Timeout(None),
        streaming=True,
    )


def invoke_json(
    model: JsonModel,
    system: str,
    human: str,
    schema: type[BaseModel],
    stage: str,
    tools: list | None = None,
    validator: Callable[[BaseModel], list[str]] | None = None,
    recursion_limit: int = AGENT_RECURSION_LIMIT,
) -> BaseModel:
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
    messages = [HumanMessage(content=human)]
    last_error = None
    for response_attempt in range(1, FINAL_RESPONSE_ATTEMPTS + 1):
        try:
            final_state = agent.invoke(
                {"messages": messages},
                config={"recursion_limit": recursion_limit},
            )
        except GraphRecursionError as error:
            raise ApplicationError(
                f"Agent recursion limit reached in {stage}: {recursion_limit}",
                non_retryable=True,
            ) from error
        state_messages = final_state["messages"]
        content = next(
            (
                message.content
                for message in reversed(state_messages)
                if message.type == "ai" and message.content
            ),
            None,
        )
        try:
            if not isinstance(content, str):
                raise ValueError("Model returned no textual final response")
            value = schema.model_validate_json(_strip_code_fence(content))
            if validator is not None:
                issues = validator(value)
                if issues:
                    raise ValueError(json.dumps({
                        "error": "semantic_contract_validation_failed",
                        "issues": issues,
                    }, ensure_ascii=False))
            return value
        except (ValidationError, ValueError) as error:
            last_error = error
            logger.warning(
                "event=invalid_final_response stage=%s attempt=%s max_attempts=%s",
                stage,
                response_attempt,
                FINAL_RESPONSE_ATTEMPTS,
            )
            if response_attempt == FINAL_RESPONSE_ATTEMPTS:
                break
            messages = [
                *state_messages,
                HumanMessage(content=json.dumps({
                    "ok": False,
                    "error": "invalid_final_response",
                    "message": str(error),
                    "recovery": (
                        "Do not repeat research or tool calls. Return only the complete corrected "
                        "final JSON object matching the supplied schema."
                    ),
                }, ensure_ascii=False)),
            ]
    raise StageFailure(StageError(
        stage=stage,
        code="invalid_model_response",
        message="Model response does not match the required schema after correction attempts",
        evidence=[json.dumps(
            last_error.errors(include_input=False),
            ensure_ascii=False,
            default=str,
        ) if isinstance(last_error, ValidationError) else type(last_error).__name__],
        recovery="Correct the prompt, tools or model configuration",
        retryable=True,
    ))


def _strip_code_fence(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text
