"""Upstream-style error model: HTTP status + {code, message, error} body."""


class ApiError(Exception):
    def __init__(self, status: int, message: str, error: str = "bad_request"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.error = error

    def body(self) -> dict:
        return {"code": self.status, "message": self.message, "error": self.error}


def bad_request(message: str) -> ApiError:
    return ApiError(400, message, "bad_request")


def not_found(message: str = "not found") -> ApiError:
    return ApiError(404, message, "not_found")


def provider_unavailable(message: str) -> ApiError:
    return ApiError(503, message, "provider_unavailable")
