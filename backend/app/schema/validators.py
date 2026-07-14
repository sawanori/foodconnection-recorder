"""Validation functions for schema inputs."""
import os
import re

from app.config import settings


def validate_dir_name(dir_name: str) -> bool:
    """Validate directory name.

    Allows absolute paths or relative paths (alphanumeric, hyphens, underscores only).
    Rejects relative paths containing ``..`` to prevent path traversal attacks.
    """
    # Reject empty strings
    if not dir_name or not dir_name.strip():
        return False

    # For absolute paths, check for path traversal
    if os.path.isabs(dir_name):
        # Reject if .. is present in the path
        if '..' in dir_name:
            return False
        return True
    else:
        # For relative paths, only allow alphanumeric, hyphens, underscores
        pattern = r"^[a-zA-Z0-9_-]+$"
        return bool(re.match(pattern, dir_name))


def validate_path_allowed(path: str, description: str = "path") -> None:
    """Check that *path* is under one of the allowed base directories.

    When ``ALLOWED_BASE_DIRS`` is empty the check is skipped for backward
    compatibility.
    """
    allowed = settings.ALLOWED_BASE_DIRS
    if not allowed:
        return  # No restriction
    resolved = os.path.realpath(path)
    for base in allowed:
        base_resolved = os.path.realpath(base)
        if resolved.startswith(base_resolved + os.sep) or resolved == base_resolved:
            return
    raise ValueError(
        f"{description} is outside allowed directories. "
        f"Allowed: {allowed}"
    )
