from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from unittest.mock import patch

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from parser_agent.contracts import InitialInterpretation
from parser_agent.errors import StageFailure
from parser_agent.llm import _invoke_json, _strip_code_fence, invoke_json


def interpretation() -> InitialInterpretation:
    return InitialInterpretation(summary="Event", search_query="event")


class SequenceAgent:
    def __init__(self, responses: list[AIMessage]) -> None:
        self.responses = iter(responses)
        self.calls = 0

    def invoke(self, input: Any, config: Any = None) -> dict[str, list[AIMessage]]:
        self.calls += 1
        return {"messages": [next(self.responses)]}


class Span:
    def __init__(self) -> None:
        self.attributes: dict[str, Any] = {}

    def set_attribute(self, name: str, value: Any) -> None:
        self.attributes[name] = value


def test_semantic_validation_is_retried_until_valid() -> None:
    agent = SequenceAgent(
        [
            AIMessage(content=interpretation().model_dump_json()),
            AIMessage(content=interpretation().model_dump_json()),
        ]
    )
    calls = 0

    def validator(value: InitialInterpretation) -> list[str]:
        nonlocal calls
        calls += 1
        return ["invalid"] if calls == 1 else []

    with patch("parser_agent.llm.create_agent", return_value=agent):
        result = _invoke_json(
            cast(BaseChatModel, object()),
            "system",
            "human",
            InitialInterpretation,
            "review",
            validator=validator,
        )
    assert result.summary == "Event"
    assert agent.calls == 2
    assert calls == 2


def test_non_text_and_invalid_responses_exhaust_final_attempts() -> None:
    agent = SequenceAgent(
        [
            AIMessage(content="not-json"),
            AIMessage(content=[{"type": "text", "text": "not-a-string"}]),
            AIMessage(content="{}"),
        ]
    )
    with (
        patch("parser_agent.llm.create_agent", return_value=agent),
        pytest.raises(StageFailure) as failure,
    ):
        _invoke_json(cast(BaseChatModel, object()), "system", "human", InitialInterpretation, "review")
    assert failure.value.error.code == "invalid_model_response"
    assert agent.calls == 3


def test_validation_error_details_are_preserved_without_input() -> None:
    agent = SequenceAgent([AIMessage(content="{}") for _ in range(3)])
    with (
        patch("parser_agent.llm.create_agent", return_value=agent),
        pytest.raises(StageFailure) as failure,
    ):
        _invoke_json(cast(BaseChatModel, object()), "system", "human", InitialInterpretation, "review")
    assert "missing" in failure.value.error.evidence[0]


def test_invoke_json_records_result_in_trace_span() -> None:
    agent = SequenceAgent([AIMessage(content=f"```json\n{interpretation().model_dump_json()}\n```")])
    span = Span()

    @contextmanager
    def trace(stage: str, model_name: str, input_payload: Any) -> Iterator[Span]:
        yield span

    with (
        patch("parser_agent.llm.create_agent", return_value=agent),
        patch("parser_agent.llm.agent_trace", trace),
    ):
        result = invoke_json(cast(BaseChatModel, object()), "system", "human", InitialInterpretation, "review")
    assert result.summary == "Event"
    assert "output.value" in span.attributes


def test_strip_code_fence_handles_closed_unclosed_and_plain_text() -> None:
    assert _strip_code_fence("```json\n{}\n```") == "{}"
    assert _strip_code_fence("```json\n{}") == "{}"
    assert _strip_code_fence(" plain ") == "plain"
