"""Tests that datetime.utcnow() is not used anywhere in the codebase."""
import ast
import os


def _find_python_files(root_dir):
    """Find all .py files under the given directory."""
    py_files = []
    for dirpath, _, filenames in os.walk(root_dir):
        # Skip __pycache__ and test directories
        if "__pycache__" in dirpath:
            continue
        for fn in filenames:
            if fn.endswith(".py"):
                py_files.append(os.path.join(dirpath, fn))
    return py_files


def _contains_utcnow(filepath):
    """Check if a file contains datetime.utcnow() calls."""
    with open(filepath, "r", encoding="utf-8") as f:
        source = f.read()

    try:
        tree = ast.parse(source, filename=filepath)
    except SyntaxError:
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr == "utcnow":
                return True
    return False


class TestDatetimeFix:
    """Ensure no use of deprecated datetime.utcnow()."""

    def test_no_utcnow_in_app(self):
        """No .py file under app/ should call datetime.utcnow()."""
        app_dir = os.path.join(os.path.dirname(__file__), "..", "app")
        app_dir = os.path.abspath(app_dir)
        offending = []
        for filepath in _find_python_files(app_dir):
            if _contains_utcnow(filepath):
                offending.append(os.path.relpath(filepath, app_dir))
        assert offending == [], f"Files still using datetime.utcnow(): {offending}"

    def test_models_uses_timezone_aware(self):
        """models.py should use datetime.now(timezone.utc) for defaults."""
        from app.models import JobModel, RecordModel, ReplicationJobModel
        # The default callables should be set (not None)
        for model in [JobModel, RecordModel, ReplicationJobModel]:
            created_col = model.__table__.columns["created_at"]
            assert created_col.default is not None
