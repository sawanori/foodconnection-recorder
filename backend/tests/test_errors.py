"""Tests for the unified error hierarchy in app/errors.py."""


class TestErrorHierarchy:
    """Verify the exception class hierarchy and attributes."""

    def test_app_error_is_base(self):
        """AppError should be the base for all custom exceptions."""
        from app.errors import AppError
        err = AppError("test")
        assert isinstance(err, Exception)
        assert str(err) == "test"

    def test_replication_error_inherits_app_error(self):
        from app.errors import AppError, ReplicationError
        err = ReplicationError("repl fail")
        assert isinstance(err, AppError)

    def test_validation_error_inherits_app_error(self):
        from app.errors import AppError, ValidationError
        err = ValidationError("bad input")
        assert isinstance(err, AppError)

    def test_ai_service_error_inherits_app_error(self):
        from app.errors import AIServiceError, AppError
        err = AIServiceError("claude down")
        assert isinstance(err, AppError)

    def test_file_operation_error_inherits_app_error(self):
        from app.errors import AppError, FileOperationError
        err = FileOperationError("no such file")
        assert isinstance(err, AppError)

    def test_existing_recorder_error_still_accessible(self):
        """The existing errors in services/errors.py should still work."""
        from app.services.errors import NetworkError, RecorderError
        err = NetworkError("timeout")
        assert isinstance(err, RecorderError)
        assert err.retryable is True

    def test_errors_carry_message(self):
        """All error classes should pass through the message."""
        from app.errors import (
            AIServiceError,
            AppError,
            FileOperationError,
            ReplicationError,
            ValidationError,
        )
        for cls in [AppError, ReplicationError, ValidationError, AIServiceError, FileOperationError]:
            err = cls("msg")
            assert str(err) == "msg"
