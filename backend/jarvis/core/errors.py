"""Application errors. Each carries a stable machine-readable `code` and an HTTP status.

The API layer turns any JarvisError into: {"error": {"code": ..., "message": ...}}.
"""


class JarvisError(Exception):
    code = "internal_error"
    status_code = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class ChatValidationError(JarvisError):
    code = "invalid_request"
    status_code = 422


class OllamaError(JarvisError):
    """Base class for problems talking to the local Ollama server."""

    code = "ollama_error"
    status_code = 502


class OllamaUnavailableError(OllamaError):
    code = "ollama_unavailable"
    status_code = 503


class OllamaTimeoutError(OllamaError):
    code = "ollama_timeout"
    status_code = 504


class OllamaModelNotFoundError(OllamaError):
    code = "model_not_found"
    status_code = 404
