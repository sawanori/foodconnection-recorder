"""
Unified exception hierarchy for the application.

All custom exceptions should inherit from AppError so that
top-level error handlers can catch application-specific errors
in a single except clause.
"""


class AppError(Exception):
    """Base exception for all application errors."""
    pass


class ReplicationError(AppError):
    """Errors during site replication (generation, refinement, etc.)."""
    pass


class ValidationError(AppError):
    """Input validation errors (bad paths, invalid parameters, etc.)."""
    pass


class AIServiceError(AppError):
    """Errors from AI service calls (Claude API, Gemini API failures)."""
    pass


class FileOperationError(AppError):
    """File system operation errors (read/write failures, missing files)."""
    pass
