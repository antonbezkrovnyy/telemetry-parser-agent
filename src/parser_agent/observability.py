import logging
import time
from typing import Any

from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor


logger = logging.getLogger("parser_agent.activity")


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


class ActivityLoggingInterceptor(Interceptor):
    def intercept_activity(
        self,
        next: ActivityInboundInterceptor,
    ) -> ActivityInboundInterceptor:
        return LoggingActivityInboundInterceptor(next)


class LoggingActivityInboundInterceptor(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        info = activity.info()
        context = (
            info.activity_type,
            info.workflow_id,
            info.workflow_run_id,
            info.attempt,
        )
        logger.info(
            "event=started activity=%s workflow_id=%s run_id=%s attempt=%s",
            *context,
        )
        started = time.monotonic()
        try:
            result = await self.next.execute_activity(input)
        except Exception:
            logger.exception(
                "event=failed activity=%s workflow_id=%s run_id=%s attempt=%s duration_ms=%s",
                *context,
                round((time.monotonic() - started) * 1000),
            )
            raise
        logger.info(
            "event=completed activity=%s workflow_id=%s run_id=%s attempt=%s duration_ms=%s",
            *context,
            round((time.monotonic() - started) * 1000),
        )
        return result
