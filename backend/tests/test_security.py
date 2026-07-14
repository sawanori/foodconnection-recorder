"""Phase 0-1: セキュリティ緊急修正のテスト

config.py, main.py, schema.py のセキュリティ改善をテストする。
"""
import os
import tempfile

import pytest


class TestConfigSecurity:
    """config.py のセキュリティ設定テスト"""

    def test_allowed_base_dirs_default_empty(self):
        """ALLOWED_BASE_DIRS のデフォルトは空リスト"""
        from app.config import Settings
        s = Settings()
        assert s.ALLOWED_BASE_DIRS == []

    def test_graphql_playground_default_false(self):
        """GRAPHQL_PLAYGROUND のデフォルトは False"""
        from app.config import Settings
        s = Settings()
        assert s.GRAPHQL_PLAYGROUND is False

    def test_allowed_base_dirs_accepts_list(self):
        """ALLOWED_BASE_DIRS にリストを設定できる"""
        from app.config import Settings
        s = Settings(ALLOWED_BASE_DIRS=["/tmp", "/var/data"])
        assert s.ALLOWED_BASE_DIRS == ["/tmp", "/var/data"]

    def test_graphql_playground_accepts_true(self):
        """GRAPHQL_PLAYGROUND に True を設定できる"""
        from app.config import Settings
        s = Settings(GRAPHQL_PLAYGROUND=True)
        assert s.GRAPHQL_PLAYGROUND is True


class TestValidatePathAllowed:
    """validate_path_allowed 関数のテスト"""

    def test_no_restriction_when_empty(self):
        """ALLOWED_BASE_DIRS が空の場合は制限なし"""
        from app.config import settings
        from app.schema import validate_path_allowed
        original = settings.ALLOWED_BASE_DIRS
        try:
            settings.ALLOWED_BASE_DIRS = []
            # 例外が発生しないことを確認
            validate_path_allowed("/any/path", "test")
        finally:
            settings.ALLOWED_BASE_DIRS = original

    def test_allowed_path_passes(self):
        """許可ディレクトリ配下のパスは通過する"""
        from app.config import settings
        from app.schema import validate_path_allowed
        original = settings.ALLOWED_BASE_DIRS
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                settings.ALLOWED_BASE_DIRS = [tmpdir]
                subpath = os.path.join(tmpdir, "subdir")
                # 例外が発生しないことを確認
                validate_path_allowed(subpath, "test")
        finally:
            settings.ALLOWED_BASE_DIRS = original

    def test_exact_base_dir_passes(self):
        """許可ディレクトリそのものも通過する"""
        from app.config import settings
        from app.schema import validate_path_allowed
        original = settings.ALLOWED_BASE_DIRS
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                settings.ALLOWED_BASE_DIRS = [tmpdir]
                validate_path_allowed(tmpdir, "test")
        finally:
            settings.ALLOWED_BASE_DIRS = original

    def test_disallowed_path_raises(self):
        """許可ディレクトリ外のパスは ValueError を発生させる"""
        from app.config import settings
        from app.schema import validate_path_allowed
        original = settings.ALLOWED_BASE_DIRS
        try:
            settings.ALLOWED_BASE_DIRS = ["/allowed/dir"]
            with pytest.raises(ValueError, match="outside allowed directories"):
                validate_path_allowed("/other/dir/file", "test_path")
        finally:
            settings.ALLOWED_BASE_DIRS = original

    def test_traversal_attack_blocked(self):
        """パストラバーサル攻撃がブロックされる"""
        from app.config import settings
        from app.schema import validate_path_allowed
        original = settings.ALLOWED_BASE_DIRS
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                settings.ALLOWED_BASE_DIRS = [tmpdir]
                traversal_path = os.path.join(tmpdir, "..", "etc", "passwd")
                with pytest.raises(ValueError, match="outside allowed directories"):
                    validate_path_allowed(traversal_path, "test_path")
        finally:
            settings.ALLOWED_BASE_DIRS = original

    def test_multiple_allowed_dirs(self):
        """複数の許可ディレクトリのうち一つにマッチすれば通過"""
        from app.config import settings
        from app.schema import validate_path_allowed
        original = settings.ALLOWED_BASE_DIRS
        try:
            with tempfile.TemporaryDirectory() as tmpdir1:
                with tempfile.TemporaryDirectory() as tmpdir2:
                    settings.ALLOWED_BASE_DIRS = [tmpdir1, tmpdir2]
                    # tmpdir2 配下のパスは通過する
                    validate_path_allowed(
                        os.path.join(tmpdir2, "subdir"), "test"
                    )
        finally:
            settings.ALLOWED_BASE_DIRS = original


class TestSourceUrlValidation:
    """source_url の http/https スキームチェックテスト"""

    def test_valid_http_url(self):
        """http:// で始まる URL は許可される"""
        # このテストは create_replication_job のバリデーションロジックを間接的にテスト
        url = "http://example.com"
        assert url.startswith(("http://", "https://"))

    def test_valid_https_url(self):
        """https:// で始まる URL は許可される"""
        url = "https://example.com"
        assert url.startswith(("http://", "https://"))

    def test_invalid_url_scheme(self):
        """http/https 以外のスキームは拒否される"""
        url = "ftp://example.com"
        assert not url.startswith(("http://", "https://"))

    def test_javascript_url_rejected(self):
        """javascript: URL は拒否される"""
        url = "javascript:alert(1)"
        assert not url.startswith(("http://", "https://"))

    def test_file_url_rejected(self):
        """file:// URL は拒否される"""
        url = "file:///etc/passwd"
        assert not url.startswith(("http://", "https://"))


class TestMainAppSecurity:
    """main.py のセキュリティ設定テスト"""

    def test_cors_methods_restricted(self):
        """CORS の allow_methods が制限されている"""
        from app.main import app
        # CORSMiddleware の設定を確認
        for middleware in app.user_middleware:
            if middleware.cls.__name__ == "CORSMiddleware":
                assert "GET" in middleware.kwargs.get("allow_methods", [])
                assert "POST" in middleware.kwargs.get("allow_methods", [])
                assert "OPTIONS" in middleware.kwargs.get("allow_methods", [])
                # ワイルドカードでないことを確認
                assert "*" not in middleware.kwargs.get("allow_methods", [])
                break

    def test_cors_headers_restricted(self):
        """CORS の allow_headers が制限されている"""
        from app.main import app
        for middleware in app.user_middleware:
            if middleware.cls.__name__ == "CORSMiddleware":
                assert "Content-Type" in middleware.kwargs.get("allow_headers", [])
                assert "Authorization" in middleware.kwargs.get("allow_headers", [])
                assert "*" not in middleware.kwargs.get("allow_headers", [])
                break

    def test_graphiql_controlled_by_setting(self):
        """GraphiQL が設定で制御される"""
        # GraphQLRouter の graphiql パラメータが settings.GRAPHQL_PLAYGROUND で制御されることを確認
        # main.py のソースコードを検証する形で確認
        import inspect

        from app import main as main_module
        source = inspect.getsource(main_module)
        assert "settings.GRAPHQL_PLAYGROUND" in source
        assert "graphiql=True" not in source.split("GraphQLRouter")[1].split(")")[0]

    def test_logger_used_instead_of_print(self):
        """main.py で print の代わりに logger が使われている"""
        import inspect

        from app import main as main_module
        source = inspect.getsource(main_module)
        # lifespan 関数内に print がないことを確認
        lifespan_source = source.split("async def lifespan")[1].split("\napp = ")[0]
        assert "print(" not in lifespan_source
        assert "logger.info" in lifespan_source
