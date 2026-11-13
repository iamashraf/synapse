"""What a model client raises. Messages are a class name or a status code, never a response body."""


class ModelUnavailable(Exception):
    """A transient failure (connection, timeout, 429, 5xx) after the SDK's retries. The message is the class name."""


class ModelRejected(Exception):
    """The provider refused the request (4xx) or answered without what was needed. A harness bug, never an outage."""

    def __init__(self, detail: int | str):
        super().__init__(f"status {detail}" if isinstance(detail, int) else detail)
        self.status_code = detail if isinstance(detail, int) else None
