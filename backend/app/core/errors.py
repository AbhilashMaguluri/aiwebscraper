from __future__ import annotations


class AppError(Exception):
    status_code = 400
    error_code = "APP_ERROR"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ValidationAppError(AppError):
    status_code = 422
    error_code = "VALIDATION_ERROR"


class ResourceNotFoundError(AppError):
    status_code = 404
    error_code = "NOT_FOUND"


class ConflictError(AppError):
    status_code = 409
    error_code = "CONFLICT"


class ServiceUnavailableError(AppError):
    status_code = 503
    error_code = "SERVICE_UNAVAILABLE"


class RetryableDependencyError(AppError):
    status_code = 502
    error_code = "DEPENDENCY_ERROR"


class CircuitBreakerOpenError(ServiceUnavailableError):
    error_code = "CIRCUIT_OPEN"
