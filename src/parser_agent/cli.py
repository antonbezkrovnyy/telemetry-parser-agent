import argparse
import asyncio
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import Any, TypeVar

from temporalio.client import Client, WorkflowHandle
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Worker

from parser_agent.config import Settings, load_settings
from parser_agent.contracts import RawObservation, StageRequest, StageResult
from parser_agent.observability import ActivityLoggingInterceptor, configure_logging
from parser_agent.runtime import build_activities
from parser_agent.stage_definitions import STAGES
from parser_agent.stage_workflow import StageWorkflow
from parser_agent.workflow import ParserAgentWorkflow

logger = logging.getLogger("parser_agent.cli")
ResultT = TypeVar("ResultT")


async def connect(settings: Settings) -> Client:
    return await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        data_converter=pydantic_data_converter,
    )


async def serve(settings: Settings) -> None:
    registry, activities = build_activities(settings)
    try:
        client = await connect(settings)
        with ThreadPoolExecutor() as activity_executor:
            worker = Worker(
                client,
                task_queue=settings.task_queue,
                workflows=[ParserAgentWorkflow, StageWorkflow],
                activities=activities,
                activity_executor=activity_executor,
                interceptors=[ActivityLoggingInterceptor()],
            )
            logger.info(
                "event=worker_started task_queue=%s temporal_address=%s",
                settings.task_queue,
                settings.temporal_address,
            )
            await worker.run()
            logger.info("event=worker_stopped task_queue=%s", settings.task_queue)
    finally:
        registry.close()


async def wait_with_progress(handle: WorkflowHandle[Any, ResultT], progress_query: Any = None) -> ResultT:
    result_task = asyncio.create_task(handle.result())
    previous_progress = None
    query_error_logged = False
    progress_query = progress_query or ParserAgentWorkflow.progress
    try:
        while True:
            try:
                progress = await asyncio.wait_for(handle.query(progress_query), timeout=2)
                current_progress = (
                    progress.current_stage,
                    tuple(progress.completed_stages),
                    progress.decision,
                    progress.repair_iteration,
                )
                if current_progress != previous_progress:
                    logger.info(
                        "workflow_id=%s current_stage=%s completed_stages=%s decision=%s repair_iteration=%s",
                        handle.id,
                        progress.current_stage,
                        ",".join(progress.completed_stages) or "none",
                        progress.decision or "none",
                        progress.repair_iteration,
                    )
                    previous_progress = current_progress
            except Exception:
                if not query_error_logged:
                    logger.debug("Progress query is temporarily unavailable", exc_info=True)
                    query_error_logged = True
            done, _ = await asyncio.wait({result_task}, timeout=2)
            if done:
                return result_task.result()
    finally:
        if not result_task.done():
            result_task.cancel()
            with suppress(asyncio.CancelledError):
                await result_task


async def execute(raw: str, settings: Settings) -> str:
    client = await connect(settings)
    workflow_id = f"parser-agent-{uuid.uuid4()}"
    handle = await client.start_workflow(
        ParserAgentWorkflow.run,
        args=[RawObservation(raw=raw), settings.activity_timeout_seconds, settings.max_stage_attempts],
        id=workflow_id,
        task_queue=settings.task_queue,
    )
    logger.info("event=workflow_started workflow_id=%s", workflow_id)
    try:
        result = await wait_with_progress(handle)
    except Exception:
        logger.exception("event=workflow_failed workflow_id=%s", workflow_id)
        raise
    logger.info(
        "event=workflow_completed workflow_id=%s status=%s",
        workflow_id,
        result.status,
    )
    return result.model_dump_json(indent=2)


async def run_stage(
    client: Client,
    settings: Settings,
    request: StageRequest,
    output: Path,
) -> StageResult:
    workflow_id = f"parser-stage-{request.stage.replace('.', '-')}-{uuid.uuid4()}"
    handle = await client.start_workflow(
        StageWorkflow.run,
        request,
        id=workflow_id,
        task_queue=settings.task_queue,
    )
    logger.info("event=stage_started stage=%s workflow_id=%s", request.stage, workflow_id)
    try:
        result = await wait_with_progress(handle, StageWorkflow.progress)
    except Exception:
        logger.exception("event=stage_failed stage=%s workflow_id=%s", request.stage, workflow_id)
        raise
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result.result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    logger.info(
        "event=stage_completed stage=%s workflow_id=%s output=%s",
        request.stage,
        workflow_id,
        output.resolve(),
    )
    return result


async def execute_stage(
    stage: str,
    arguments: dict[str, Any],
    output: Path,
    settings: Settings,
) -> StageResult:
    client = await connect(settings)
    request = StageRequest(
        stage=stage,
        arguments=arguments,
        activity_timeout_seconds=settings.activity_timeout_seconds,
        max_stage_attempts=settings.max_stage_attempts,
    )
    return await run_stage(client, settings, request, output)


def worker_main() -> None:
    configure_logging()
    asyncio.run(serve(load_settings()))


def run_main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Run one telemetry parser research workflow")
    parser.add_argument("raw", help="One complete raw telemetry record")
    args = parser.parse_args()
    print(asyncio.run(execute(args.raw, load_settings())))


def stage_main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description="Run exactly one parser agent stage")
    parser.add_argument("stage", choices=sorted(STAGES))
    parser.add_argument("--input", required=True, type=Path, help="UTF-8 JSON object with named arguments")
    parser.add_argument("--output", required=True, type=Path, help="Destination for the stage result JSON")
    args = parser.parse_args()
    arguments = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(arguments, dict):
        parser.error("Input must be a JSON object with named stage arguments")
    result = asyncio.run(execute_stage(args.stage, arguments, args.output, load_settings()))
    print(f"Stage: {result.stage}")
    print(f"Result: {args.output.resolve()}")
