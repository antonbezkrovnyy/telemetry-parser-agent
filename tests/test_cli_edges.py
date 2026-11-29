import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from temporalio.client import WorkflowHandle

from parser_agent.cli import (
    connect,
    execute,
    execute_stage,
    run_main,
    run_stage,
    serve,
    stage_main,
    wait_with_progress,
    worker_main,
)
from parser_agent.config import Settings
from parser_agent.contracts import ResearchOutcome, StageRequest, StageResult, WorkflowProgress


def settings() -> Settings:
    return Settings(
        temporal_address="127.0.0.1:7233",
        temporal_namespace="default",
        task_queue="test",
        database=Path("test.db"),
        model_name="model",
        model_base_url="http://unused",
        model_api_key=None,
        model_timeout_seconds=1,
        activity_timeout_seconds=180,
        max_stage_attempts=3,
    )


def test_connect_uses_pydantic_converter() -> None:
    client = object()
    with patch("parser_agent.cli.Client.connect", AsyncMock(return_value=client)) as connect_client:
        assert asyncio.run(connect(settings())) is client
    assert connect_client.await_args is not None
    assert connect_client.await_args.kwargs["namespace"] == "default"


def test_serve_runs_worker_and_closes_registry() -> None:
    registry = SimpleNamespace(close=Mock())

    class Worker:
        def __init__(self, client: Any, **kwargs: Any) -> None:
            self.kwargs = kwargs

        async def run(self) -> None:
            return None

    with (
        patch("parser_agent.cli.build_activities", return_value=(registry, [])),
        patch("parser_agent.cli.connect", AsyncMock(return_value=object())),
        patch("parser_agent.cli.Worker", Worker),
    ):
        asyncio.run(serve(settings()))
    registry.close.assert_called_once()


class Handle:
    def __init__(self, result: Any, query_error: bool = False) -> None:
        self.id = "workflow"
        self.result_value = result
        self.query_error = query_error
        self.queries = 0

    async def result(self) -> Any:
        return self.result_value

    async def query(self, query: Any) -> WorkflowProgress:
        self.queries += 1
        if self.query_error:
            raise RuntimeError("query unavailable")
        return WorkflowProgress(
            current_stage="stage",
            completed_stages=[],
            decision=None,
            repair_iteration=0,
        )


def test_wait_with_progress_returns_result_and_tolerates_query_failure() -> None:
    handle = Handle("result", query_error=True)
    assert asyncio.run(wait_with_progress(cast(WorkflowHandle[Any, str], handle))) == "result"
    assert handle.queries == 1


def test_wait_with_progress_cancels_pending_result_on_outer_cancellation() -> None:
    handle = Handle("unreachable")
    with (
        patch("parser_agent.cli.asyncio.wait", AsyncMock(side_effect=asyncio.CancelledError)),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(wait_with_progress(cast(WorkflowHandle[Any, str], handle)))


def test_execute_success_and_failure() -> None:
    outcome = ResearchOutcome(status="reused")
    client = SimpleNamespace(start_workflow=AsyncMock(return_value=Handle(outcome)))
    with (
        patch("parser_agent.cli.connect", AsyncMock(return_value=client)),
        patch("parser_agent.cli.wait_with_progress", AsyncMock(return_value=outcome)),
    ):
        result = asyncio.run(execute("raw", settings()))
    assert json.loads(result)["status"] == "reused"
    with (
        patch("parser_agent.cli.connect", AsyncMock(return_value=client)),
        patch("parser_agent.cli.wait_with_progress", AsyncMock(side_effect=RuntimeError("failed"))),
        pytest.raises(RuntimeError, match="failed"),
    ):
        asyncio.run(execute("raw", settings()))


def test_run_stage_writes_result_and_propagates_failure(tmp_path: Path) -> None:
    stage_result = StageResult(stage="decision.run", result={"kind": "new_family"})
    client = SimpleNamespace(start_workflow=AsyncMock(return_value=Handle(stage_result)))
    request = StageRequest(stage="decision.run", arguments={})
    output = tmp_path / "nested" / "result.json"
    with (
        patch("parser_agent.cli.wait_with_progress", AsyncMock(return_value=stage_result)),
    ):
        result = asyncio.run(run_stage(cast(Any, client), settings(), request, output))
    assert result is stage_result
    assert json.loads(output.read_text(encoding="utf-8")) == {"kind": "new_family"}
    with (
        patch("parser_agent.cli.wait_with_progress", AsyncMock(side_effect=RuntimeError("failed"))),
        pytest.raises(RuntimeError, match="failed"),
    ):
        asyncio.run(run_stage(cast(Any, client), settings(), request, tmp_path / "failed.json"))


def test_execute_stage_builds_typed_request(tmp_path: Path) -> None:
    expected = StageResult(stage="decision.run", result={})
    with (
        patch("parser_agent.cli.connect", AsyncMock(return_value=object())),
        patch("parser_agent.cli.run_stage", AsyncMock(return_value=expected)) as run,
    ):
        result = asyncio.run(execute_stage("decision.run", {"observation": {}}, tmp_path / "out.json", settings()))
    assert result is expected
    assert run.await_args is not None
    assert run.await_args.args[2].stage == "decision.run"


def test_worker_and_run_entrypoints(monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        patch("parser_agent.cli.configure_logging"),
        patch("parser_agent.cli.serve", AsyncMock()) as serve_call,
    ):
        worker_main()
    serve_call.assert_awaited_once()
    monkeypatch.setattr("sys.argv", ["parser-agent-run", "raw"])
    with (
        patch("parser_agent.cli.configure_logging"),
        patch("parser_agent.cli.execute", AsyncMock(return_value='{"status":"reused"}')) as execute_call,
        patch("builtins.print") as output,
    ):
        run_main()
    execute_call.assert_awaited_once()
    output.assert_called_once_with('{"status":"reused"}')


def test_stage_entrypoint_valid_and_invalid_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    input_path = tmp_path / "input.json"
    output_path = tmp_path / "output.json"
    input_path.write_text('{"observation": {}}', encoding="utf-8")
    result = StageResult(stage="decision.run", result={})
    monkeypatch.setattr(
        "sys.argv",
        ["parser-agent-stage", "decision.run", "--input", str(input_path), "--output", str(output_path)],
    )
    with (
        patch("parser_agent.cli.configure_logging"),
        patch("parser_agent.cli.execute_stage", AsyncMock(return_value=result)) as execute_call,
        patch("builtins.print"),
    ):
        stage_main()
    execute_call.assert_awaited_once()
    input_path.write_text("[]", encoding="utf-8")
    with (
        patch("parser_agent.cli.configure_logging"),
        patch("parser_agent.cli.execute_stage", AsyncMock()),
        pytest.raises(SystemExit),
    ):
        stage_main()
