import logging
import time
from typing import Any

from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from parser_agent.errors import StageFailure
from parser_agent.phoenix import activity_trace, payload_text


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
        with activity_trace(input.args, info) as trace_span:
            try:
                result = await self.next.execute_activity(input)
            except StageFailure as error:
                if trace_span is not None:
                    trace_span.set_attribute(
                        "output.value",
                        payload_text(error.error.model_dump(mode="json")),
                    )
                logger.error(
                    "event=failed activity=%s workflow_id=%s run_id=%s attempt=%s duration_ms=%s error_code=%s retryable=%s",
                    *context,
                    round((time.monotonic() - started) * 1000),
                    error.error.code,
                    error.error.retryable,
                )
                raise error.as_application_error() from error
            except Exception as error:
                if trace_span is not None:
                    trace_span.set_attribute("output.value", payload_text(str(error)))
                logger.error(
                    "event=failed activity=%s workflow_id=%s run_id=%s attempt=%s duration_ms=%s error_type=%s",
                    *context,
                    round((time.monotonic() - started) * 1000),
                    type(error).__name__,
                )
                raise
            if trace_span is not None:
                trace_span.set_attribute("output.value", payload_text(result))
            logger.info(
                "event=completed activity=%s workflow_id=%s run_id=%s attempt=%s duration_ms=%s",
                *context,
                round((time.monotonic() - started) * 1000),
            )
            return result
