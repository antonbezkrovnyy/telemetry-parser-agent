import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput

from parser_agent.contracts import StageError
from parser_agent.errors import StageFailure
from parser_agent.observability import (
    ActivityLoggingInterceptor,
    LoggingActivityInboundInterceptor,
    configure_logging,
)


class Span:
    def __init__(self) -> None:
        self.attributes: dict[str, Any] = {}

    def set_attribute(self, name: str, value: Any) -> None:
        self.attributes[name] = value


class Next(ActivityInboundInterceptor):
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        if self.error is not None:
            raise self.error
        return self.result


def execute(next_activity: Next) -> Any:
    interceptor = LoggingActivityInboundInterceptor(next_activity)
    info = SimpleNamespace(
        activity_type="test.activity",
        workflow_id="workflow",
        workflow_run_id="run",
        attempt=1,
    )
    span = Span()

    @contextmanager
    def trace(arguments: Any, activity_info: Any) -> Iterator[Span]:
        yield span

    input_value = cast(ExecuteActivityInput, SimpleNamespace(args=[]))
    with (
        patch("parser_agent.observability.activity.info", return_value=info),
        patch("parser_agent.observability.activity_trace", trace),
    ):
        result = asyncio.run(interceptor.execute_activity(input_value))
    return result, span


def test_logging_configuration_and_interceptor_factory() -> None:
    with patch("parser_agent.observability.logging.basicConfig") as basic:
        configure_logging()
    basic.assert_called_once()
    interceptor = ActivityLoggingInterceptor()
    assert isinstance(interceptor.intercept_activity(Next()), LoggingActivityInboundInterceptor)


def test_interceptor_success_records_output() -> None:
    result, span = execute(Next(result={"ok": True}))
    assert result == {"ok": True}
    assert "output.value" in span.attributes


def test_interceptor_stage_failure_becomes_application_error() -> None:
    failure = StageFailure(
        StageError(
            stage="test",
            code="permanent",
            message="Permanent",
            retryable=False,
        )
    )
    with pytest.raises(ApplicationError) as error:
        execute(Next(error=failure))
    assert error.value.non_retryable is True


def test_interceptor_reraises_unexpected_error() -> None:
    with pytest.raises(RuntimeError, match="unexpected"):
        execute(Next(error=RuntimeError("unexpected")))
