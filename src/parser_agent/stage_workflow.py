from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from parser_agent.contracts import StageRequest, StageResult, WorkflowProgress
from parser_agent.stage_definitions import get_stage, serialize_result


@workflow.defn
class StageWorkflow:
    def __init__(self) -> None:
        self._current_stage = "queued"
        self._completed_stages: list[str] = []

    @workflow.query
    def progress(self) -> WorkflowProgress:
        return WorkflowProgress(
            current_stage=self._current_stage,
            completed_stages=list(self._completed_stages),
        )

    @workflow.run
    async def run(self, request: StageRequest) -> StageResult:
        try:
            definition = get_stage(request.stage)
            arguments = definition.parse_arguments(request.arguments)
        except ValueError as error:
            raise ApplicationError(str(error), non_retryable=True) from error
        self._current_stage = request.stage
        result = await workflow.execute_activity(
            request.stage,
            args=arguments,
            result_type=definition.result_type,
            start_to_close_timeout=timedelta(seconds=request.activity_timeout_seconds),
            retry_policy=RetryPolicy(maximum_attempts=request.max_stage_attempts),
        )
        self._completed_stages.append(request.stage)
        self._current_stage = "completed"
        return StageResult(
            stage=request.stage,
            result=serialize_result(result),
        )
