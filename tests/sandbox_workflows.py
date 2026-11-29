from datetime import timedelta
from typing import cast

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class NonRetryableFailureWorkflow:
    @workflow.run
    async def run(self) -> str:
        return cast(
            str,
            await workflow.execute_activity(
                "test.non_retryable_stage",
                result_type=str,
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=RetryPolicy(maximum_attempts=3),
            ),
        )
