from typing import Dict

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # データベース
    DATABASE_URL: str = "sqlite+aiosqlite:///./food_connection.db"

    # 出力先
    OUTPUT_BASE_DIR: str = "../output"

    # Playwright設定
    PLAYWRIGHT_HEADLESS: bool = True
    PLAYWRIGHT_TIMEOUT: int = 60000  # ミリ秒（60秒: 重いページ対応）

    # 録画設定
    RECORDING_WIDTH: int = 1366
    RECORDING_HEIGHT: int = 768
    RECORDING_TARGET_DURATION: int = 27  # 秒
    RECORDING_FPS: int = 60

    # リトライ設定
    MAX_RETRIES: int = 3
    RETRY_BACKOFF_BASE: int = 2  # 指数バックオフの基数

    # セレクタ定義
    SELECTORS: Dict[str, Dict[str, str]] = {
        "list_page": {
            "shop_links": "a[href*='f-webdesign.biz/'][href$='/']:not([href*='category']):not([href*='page'])",
            "pagination": ".pagination a, .page-numbers"
        },
        "detail_page": {
            "shop_name": "listitem:last-child",
            "shop_url": "dt:contains('URL') + dd a",
            "shop_url_alt": "definition a[href^='http']:not([href*='f-webdesign'])"
        }
    }

    # セキュリティ
    ALLOWED_OUTPUT_DIR_PATTERN: str = r"^[a-zA-Z0-9_-]+$"
    ALLOWED_BASE_DIRS: list[str] = []  # パストラバーサル防止用の許可ディレクトリ（空の場合は制限なし = 後方互換）
    GRAPHQL_PLAYGROUND: bool = False  # GraphQL Playground（本番環境では無効推奨）

    # CORS設定
    FRONTEND_URL: str = "http://localhost:3000"

    # データベース詳細設定
    DB_ECHO: bool = False  # SQLAlchemy echo mode (SQL log output)

    # 同時実行制御
    MAX_CONCURRENT_JOBS: int = 3  # Maximum concurrent background jobs

    # 画像生成設定
    IMAGE_GENERATOR_MODEL: str = "claude"  # エンジン選択: "claude" or "gemini"
    GENERATOR_MODEL_ID: str = "claude-opus-4-8"  # Claude 生成モデルID（エイリアス。日付サフィックス無し）
    GENERATION_MAX_TOKENS: int = 64000  # Claude 生成の最大出力トークン数（16K超のためストリーミング必須）
    ANTHROPIC_API_KEY: str = ""  # Claude API キー
    GEMINI_API_KEY: str = ""  # Gemini API キー（オプション）
    IMAGE_QUALITY: int = 85  # JPEG圧縮品質（50-95）
    MAX_IMAGE_BASE64_SIZE: int = 3_600_000  # Base64最大サイズ（3.6MB）
    GENERATION_TIMEOUT: int = 900  # API呼び出しタイムアウト（秒）

    # 画像非破壊化ポリシー（task_004: クロップ廃止・品質下限・タイル化）
    MIN_JPEG_QUALITY: int = 80  # JPEG品質の下限（これ未満には劣化させずタイル分割する）
    MIN_IMAGE_SCALE: float = 0.9  # 縮小率の下限（これ未満には縮小せずタイル分割する）
    MAX_TILE_LONG_EDGE: int = 2576  # 1タイルの長辺上限（claude-opus-4-8 vision の縮小境界）
    MAX_TILES_PER_REQUEST: int = 8  # 1リクエストに含めるタイル数の上限（超過は異常に長大なページ）

    # 評価ハーネス設定（Replicator 精度計測）
    EVAL_VIEWPORT_WIDTH: int = 1366  # 生成HTMLレンダリング時のビューポート幅（px）
    EVAL_SECTION_COUNT: int = 6  # 視覚類似度のセクション分割数（境界指定が無い場合）

    # 閉ループ検証設定（task_010: VERIFYING_1..3 + strict tool use パッチ）
    MAX_VERIFY_ITERATIONS: int = 3  # 検証ループの最大周回数（VERIFYING_1..3 に対応）
    VERIFY_SECTION_THRESHOLD: float = 85.0  # 合格に必要なセクション別スコアの下限
    VERIFY_CFS_THRESHOLD: float = 85.0  # 合格に必要な CFS の下限
    PATCH_MAX_DELETED_LINES: int = 50  # 1周のパッチで許容する総削除行数の上限

    # ラチェット許容帯（task_010 修正: 局所パッチによるページ高さ微変→全セクションの
    # クロップ整列が微動して CFS 純増でも別セクションが 0.01pt 下がり全棄却される問題
    # の対策。マスク後視覚スコアの 1〜2pt はレイアウト微動の測定ノイズであり、
    # これを許容しないと能動修正が原理的に不可能になる）。
    RATCHET_CFS_ADOPT_MARGIN: float = 0.5  # 採用に必要な CFS 純増の下限（ノイズ的改善を除外）
    RATCHET_SECTION_TOLERANCE: float = 2.0  # セクション微減の許容（initial 基準の絶対フロア）

    # 実アセット供給設定（task_008: gpt-image-2 生成、picsum 全廃）
    ASSET_ENGINE: str = "gpt-image-2"  # "gpt-image-2"（Higgsfield経由生成） or "crop"（切出しのみ、生成無効化）
    MAX_ASSETS: int = 20  # 1ジョブあたりのアセット上限（超過分は面積の大きい順に採用）
    ASSET_GENERATION_TIMEOUT: int = 120  # Higgsfield 1画像あたりのタイムアウト（秒）
    HIGGSFIELD_MODEL_ID: str = "gpt_image_2"  # Higgsfield job_set_type
    ANALYSIS_MAX_DIMENSION: int = 7900  # 構造分析へ送る画像の最大辺長（Claude API の 8000px 制限に対する安全マージン）


settings = Settings()
