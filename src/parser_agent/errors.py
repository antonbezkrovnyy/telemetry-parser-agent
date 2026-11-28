from parser_agent.contracts import StageError


from temporalio.exceptions import ApplicationError

from parser_agent.contracts import StageError


class StageFailure(Exception):
    def __init__(self, error: StageError):
        super().__init__(error.message)
        self.error = error

    def as_application_error(self) -> ApplicationError:
        return ApplicationError(
            self.error.message,
            self.error.model_dump(mode="json"),
            non_retryable=not self.error.retryable,
        )
