"""File errors and errors that invalidate a persistent worker session."""


class PipelineError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class ContractError(PipelineError):
    def __init__(self, message: str):
        super().__init__("CONTRACT_ERROR", message)


class Cancelled(PipelineError):
    def __init__(self):
        super().__init__("CANCELLED", "Transcription was cancelled before publication.")


class TransientError(PipelineError):
    """Only explicitly identified transient failures may use the retry budget."""


class BatchOOM(PipelineError):
    def __init__(self):
        super().__init__("STT_OOM", "Insufficient GPU memory for the STT batch.")


class FatalWorkerError(PipelineError):
    def __init__(self, message: str):
        super().__init__("WORKER_FATAL", message)
