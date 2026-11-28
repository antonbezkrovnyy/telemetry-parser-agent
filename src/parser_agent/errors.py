from parser_agent.contracts import StageError


class StageFailure(Exception):
    def __init__(self, error: StageError):
        super().__init__(error.message)
        self.error = error
