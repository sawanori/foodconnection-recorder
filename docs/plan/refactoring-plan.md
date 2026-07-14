# Food Connection Recorder リファクタリング計画書 v3

**作成日**: 2026-02-24
**最終更新**: 2026-02-24 (Gemini 3 Pro Preview レビュー反映)
**総コード量**: 約9,150行（Backend: 7,580行 / Frontend: 1,570行）

**レビュー実施**: Opus 4.6 (セキュリティ/パフォーマンス), Gemini 2.5 Pro (アーキテクチャ), Opus 4.6 (設計パターン), **Gemini 3 Pro Preview (実現可能性/過剰設計検証)**

---

## 1. 現状分析

### 1.1 プロジェクト概要

Web実績ページの自動巡回・録画 + スクリーンショットからのサイト複製（HTML/CSS/JS生成）システム。

| レイヤー | 技術 | バージョン |
|---------|------|-----------|
| Backend | FastAPI + Strawberry GraphQL | 0.104 / 0.216 |
| Frontend | Next.js + Apollo Client | 14.0 / 3.8 |
| DB | SQLite (aiosqlite) | - |
| AI | Claude Vision API + Gemini | anthropic>=0.40 |
| Browser | Playwright | 1.40 |
| CSS | Tailwind CSS | 3.3 |

### 1.2 アーキテクチャ構成図（現状）

```
frontend/ (Next.js App Router)
├── app/page.tsx          ← エントリポイント（タブ切替のみ）
├── components/           ← 6コンポーネント（全て'use client'）
└── lib/graphql/          ← クエリ/ミューテーション定義

backend/ (FastAPI)
├── app/main.py           ← CORS, GraphQL Router
├── app/schema.py         ← GraphQLスキーマ（580行の巨大ファイル）
├── app/models.py         ← SQLAlchemy モデル
├── app/services/
│   ├── job_runner.py     ← 録画ジョブ実行
│   ├── replicator_runner.py ← 複製ジョブ実行（1,305行の巨大ファイル）
│   └── replicator/       ← AI生成モジュール群（10ファイル, 4,325行）
└── app/config.py         ← pydantic-settings
```

---

## 2. 特定された問題点

### 2.1 致命的 - セキュリティ（修正必須）

| # | 問題 | 対象ファイル | 影響 |
|---|------|-------------|------|
| S1 | **`input_folder` にパストラバーサル検証なし** | `schema.py:443-446`, `replicator_runner.py:149-277` | `os.path.isdir()` のみで任意のシステムディレクトリ（`/etc/`, `/root/` 等）が指定可能。サーバー上の任意PNG/HTML/txtファイルが読み取られる。 |
| S2 | **`output_dir` 経由の任意書き込み** | `schema.py:215-221`, `replicator_runner.py:694-756` | `validate_dir_name()` が絶対パスを許可するため、`/tmp/evil` 等に `index.html`, `styles.css`, `script.js` を書き込み可能。`create_replication_job` ではバリデーション自体が未適用。 |
| S3 | **GraphQL認証・認可が一切存在しない** | `main.py:47-53`, `schema.py` 全体 | 全 Query/Mutation/Subscription が無認証。`graphiql=True` により本番でもPlaygroundが公開。**※ローカルツール想定のため、認証は将来課題に降格（Gemini 3指摘）。graphiql制御のみ本Phase。** |
| S4 | **GraphQLにDepth/Rate Limitingなし** | `main.py:47-53` | **※ローカルツール（localhost）想定のため、Depth Limiter / Rate Limitingは過剰対策（Gemini 3指摘）。将来の公開時に対応。** |

### 2.2 致命的 - 構造（修正必須）

| # | 問題 | 対象ファイル | 影響 |
|---|------|-------------|------|
| C1 | **`schema.py` が God Object 化** | `schema.py` (580行) | Query/Mutation/Subscription + 変換関数 + バリデーション + ビジネスロジック（subprocess, glob操作）が1ファイルに凝縮。責務分離が完全に崩壊。 |
| C2 | **`replicator_runner.py` が肥大化** | `replicator_runner.py` (1,305行) | ファイルI/O、画像処理、API呼び出し、プロンプト構築、JSON解析、ステータス管理が1クラスに。単一責任原則違反。 |
| C3 | **DB セッション管理の散在** | `replicator_runner.py` 全体 | 同一ジョブ実行内で `get_session()` が7回以上開閉される。同じ `job_id` で同じクエリを4回発行。 |
| C4 | **テストが存在しない** | プロジェクト全体 | `test_connection.py`（接続テストのみ）のみ。リファクタリング時の安全網がない。 |
| C5 | **Enum の三重定義** | `models.py` + `schema.py` | `JobStatus` / `RecordStatus` / `ReplicationStatus` がmodels.pyとschema.pyで個別に定義。同期ミスのリスク。 |
| C6 | **Repository/Service Layer パターンの不在** | Backend全体 | GraphQLリゾルバがサービスを直接生成・呼び出し。DBアクセスが各所に散在し、テスタビリティとDIが困難。 |

### 2.3 重要 - パフォーマンス

| # | 問題 | 対象ファイル | 影響 |
|---|------|-------------|------|
| P1 | **async メソッド内の同期ファイルI/O** | `replicator_runner.py` 全体 | `Image.open()`, `open()` による同期I/Oが15箇所以上。数MBの画像処理中にイベントループ全体がブロック。 |
| P2 | **`_analyze_screenshot_structure` で同期APIクライアント使用** | `replicator_runner.py:852` | `self.image_generator.client.messages.create()` が同期 `anthropic.Anthropic` のメソッド。`post_generation_url_refinement` では正しく `AsyncAnthropic` を使用しており不整合。 |
| P3 | **同じ画像を4回以上オープン** | `replicator_runner.py:82,415,465,917` | 同一ジョブ内で同じスクリーンショットを4回 `Image.open()` + デコード。大画像で顕著なオーバーヘッド。 |
| P4 | **`asyncio.create_task` が Fire-and-Forget** | `schema.py:408,508` | タスク参照が保持されず、GC回収・例外消失・シャットダウン時の不正終了リスク。 |

### 2.4 重要 - 品質

| # | 問題 | 対象ファイル | 影響 |
|---|------|-------------|------|
| H1 | **プロンプト文字列がコードに埋め込み** | `base_image_generator.py`, `replicator_runner.py` | 数百行のプロンプトテンプレートが直接埋め込み。変数展開に `{` / `}` エスケープ問題も存在。 |
| H2 | **重複コード: 画像圧縮ロジック** | `base_image_generator.py` | `_compress_and_encode` と `_compress_and_encode_with_validation` が同様の処理を重複実装。 |
| H3 | **重複コード: ファイル検索パターン** | `replicator_runner.py`, `schema.py` | PNG検索パターンが `create_replication_job` と `_find_screenshot` で重複。 |
| H4 | **`image_generator.py` と `claude_image_generator.py` の関係が不明瞭** | `replicator/` | `ImageGenerator`(545行) は旧実装の残骸と推測。 |
| H5 | **エラーハンドリングの一貫性欠如** | 全体 | `print()` と `logger` が混在（`job_runner.py` に `print()` 11箇所、`logger` 0箇所）。カスタム例外がモジュール毎にバラバラ。 |
| H6 | **`datetime.utcnow()` 使用（非推奨）** | `models.py` | Python 3.12で非推奨。 |
| H7 | **`select_directory` がGraphQL Query内でOSダイアログを同期呼び出し** | `schema.py:281-323` | Queryの責務を逸脱（Read操作であるべき場所でOS副作用）。120秒ブロック。 |
| H8 | **pyproject.toml と requirements.txt の依存不整合** | `backend/` | 5パッケージが `requirements.txt` にのみ存在。 |
| H9 | **CORS設定が過度に広い** | `main.py:38-44` | `allow_methods=["*"]`, `allow_headers=["*"]` は不必要。GraphQL APIなら `POST`/`OPTIONS` のみで十分。 |
| H10 | **AI生成HTMLのXSSリスク** | `replicator_runner.py:749-756` | AI生成HTML/CSS/JSが無サニタイズでファイル書き込み。プロンプトインジェクション経由の悪意あるスクリプト埋め込みリスク。 |
| H11 | **DBマイグレーションツール未導入** | `migration_add_screenshot_path.sql` | スキーマ変更が手書きSQL。Alembicなどのバージョン管理ツールが必要。 |
| H12 | **`source_url` のバリデーション不在** | `schema.py:141,481` | `create_single_url_job` には `http://`/`https://` チェックがあるが、`source_url` にはない不整合。プロンプトインジェクションのベクターとなりうる。 |

### 2.5 改善推奨（保守性向上）

| # | 問題 | 対象 | 影響 |
|---|------|------|------|
| M1 | **型ヒントの不足** | Backend全体 | 関数の引数/戻り値に型ヒントが欠落。 |
| M2 | **フロントエンドにESLint/Prettier未設定** | Frontend | コードスタイルの統一が未担保。 |
| M3 | **環境変数の重複定義** | `config.py` | `IMAGE_GENERATOR_MODEL` と `IMAGE_GENERATOR` が重複。 |
| M4 | **PubSubのメモリリーク** | `pubsub.py` | Queue未削除 + `asyncio.Queue()` にサイズ制限なし + サブスクライバー数制限なし。 |
| M5 | **DB echo=True がハードコード** | `database.py:10` | 本番でもSQLログ出力。 |
| M6 | **フロントエンドの型定義不足** | `frontend/types/` | GraphQL Code Generator未導入。 |
| M7 | **Makefileが最小限** | `Makefile` | lint, test, format等の開発コマンド未定義。 |
| M8 | **`MAX_CONCURRENT_JOBS` がハードコード** | `replicator_runner.py:25-26` | `config.py` に移すべき。 |
| M9 | **DBエンジンにプール設定なし** | `database.py:8-12` | `pool_size`, `max_overflow`, `pool_recycle` が未設定。 |
| M10 | **DI機構の欠如** | Backend全体 | サービスが直接インスタンス化（`JobRunner()`, `ReplicatorRunner()`）。テスト時のモック差し替えが困難。 |
| M11 | **Settings がグローバルシングルトン** | `config.py:60` | モジュールインポート時に即座にインスタンス化。テスト時の設定差し替えに `monkeypatch` が必要。 |
| M12 | **フロントエンドのエラー通知が `alert()`** | `JobForm.tsx`, `ReplicationForm.tsx` | ユーザー体験として不十分。トースト通知等が望ましい。 |
| M13 | **CI/CDパイプライン未構築** | プロジェクト全体 | PR時の自動テスト/Lint/型チェックが未設定。 |

---

## 3. リファクタリング計画

### Phase 0: 安全網とセキュリティ基盤の構築（最優先）

**目標**: リファクタリングを安全に進めるための基盤整備 + 致命的セキュリティ問題の修正。

#### Task 0-1: セキュリティ緊急修正（S1, S2, H9, H12 対応）
- **対象**: `schema.py`, `config.py`, `main.py`
- **作業内容**:
  - **パス制限**: `config.py` に `ALLOWED_BASE_DIRS: list[str] = []` を追加。`input_folder` / `output_dir` を許可ディレクトリ配下に制限するバリデーション関数を実装。
  - **`create_replication_job`**: `output_dir` に `validate_dir_name()` 適用（現在は空文字チェックのみ）。
  - **`source_url` バリデーション**: `http://` / `https://` スキームチェックを追加。
  - **GraphQL Playground制御**:
    - `graphiql` を環境変数で制御: `GRAPHQL_PLAYGROUND: bool = False`
    - ~~Depth Limiter / Rate Limiting~~ → **ローカルツール想定のため将来課題に降格**（Gemini 3指摘: localhostアクセスでDoS対策は過剰。公開時に追加。）
  - **CORS最小化**: `allow_methods=["POST", "OPTIONS"]`, `allow_headers=["Content-Type"]` に制限。
  - **APIキー管理**: `ANTHROPIC_API_KEY` が空の場合に起動時警告。ログ出力からのマスキング。
- **見積り**: 小〜中規模（Depth/Rate Limiting削除により工数減）
- **理由**: パストラバーサルと任意書き込みはローカルツールでも危険なため、他の全作業に先行。

#### Task 0-2: テスト基盤の構築（C4 対応）
- **対象**: `backend/tests/` 新規作成
- **作業内容**:
  - pytest + pytest-asyncio の設定（`conftest.py`, テスト用DB設定）
  - **モック戦略**（Gemini 3指摘: Playwright/AI APIのモック方針がないとテスト実行不可能）:
    - **Playwright**: `unittest.mock.AsyncMock` で `browser.new_page()`, `page.goto()`, `page.screenshot()` をモック。テスト用にPNG fixture準備。
    - **AI API (Anthropic/Gemini)**: `respx` (httpxモック) または `unittest.mock.patch` で API応答を固定JSONで返すモック。テスト用レスポンスfixture (`tests/fixtures/ai_responses/`) に保存。
    - **ファイルシステム**: `tmp_path` fixture を使用し、テスト用一時ディレクトリで入出力を検証。
  - **キャラクターゼーションテスト**: `ReplicatorRunner` の現状の入出力を記録するスナップショットテスト（リグレッション検出用）
  - 主要なGraphQLエンドポイントの統合テスト（最低限のCRUD）
  - テスト実行コマンドを `Makefile` に追加
  - **テスト保守方針**（Gemini 3指摘: リファクタ中にテストが壊れる問題）:
    - キャラクターゼーションテストは「リファクタ前の動作記録」として割り切り、Phase 1完了後に再録する
    - GraphQL統合テストはAPIレベル（入力→出力）で書き、内部実装に依存しない
    - 各Phaseの最初にテストの壊れを確認・修正する時間を確保
- **見積り**: 中規模

#### Task 0-3: 開発ツールチェーンの整備（M2, M7, M13 対応）
- **対象**: プロジェクトルート
- **作業内容**:
  - Backend: `ruff` (linter + formatter) 導入、`pyproject.toml` に設定追加
  - Backend: `mypy` (型チェック) 導入
  - Frontend: ESLint + Prettier 設定
  - `Makefile` に lint/format/type-check/test コマンド追加
  - **GitHub Actions CI**: PR時に自動でテスト・Lint・型チェックを実行するワークフロー作成
- **見積り**: 小〜中規模

#### Task 0-4: 依存関係の正規化 + DBマイグレーション基盤（H8, H11 対応）
- **対象**: `backend/pyproject.toml`, `backend/requirements.txt`
- **作業内容**:
  - `pyproject.toml` に全依存を統合（`anthropic`, `Pillow`, `numpy`, `scipy`, `scikit-learn`, `Jinja2`）
  - `requirements.txt` は `pyproject.toml` から自動生成する方式に変更
  - 非推奨の `IMAGE_GENERATOR` 設定を削除
  - **Alembic導入**: 初期マイグレーションの生成。今後のスキーマ変更をコードで管理。
- **見積り**: 中規模

---

### Phase 1: バックエンドの構造分離

**目標**: 巨大ファイルを責務ごとに分割し、Repository層を導入してテスタビリティを確保する。

#### Task 1-1: DB操作ヘルパーモジュールの導入（C6 対応）
- **対象**: `backend/app/` 新規作成
- **作業内容**:
  ```
  backend/app/db_helpers.py   ← DB操作関数を集約（単一ファイル）
  ```
  - **Gemini 3指摘への対応**: 7,500行規模のプロジェクトに正式なRepository層（インターフェース + 実装クラス + DI）は過剰。代わりに**DB操作ヘルパー関数モジュール**として導入。
  - `get_session()` + `select()` ボイラープレートを関数として集約:
    ```python
    # db_helpers.py
    async def get_replication_job(job_id: str) -> ReplicationJobModel | None: ...
    async def update_replication_status(job_id: str, status: ReplicationStatus, **kwargs): ...
    async def get_job(job_id: str) -> JobModel | None: ...
    async def create_replication_job(**kwargs) -> ReplicationJobModel: ...
    ```
  - `replicator_runner.py` / `job_runner.py` / `schema.py` からの直接DB操作を段階的にヘルパー経由に移行
  - テスト時は `monkeypatch` で関数単位でモック差し替え可能（インターフェース不要）
  - **将来**: プロジェクトが大規模化した際に正式なRepository + DI パターンに昇格可能
- **見積り**: 小〜中規模（正式Repository層より軽量）
- **依存**: Task 0-2（テスト基盤が先に必要）

#### Task 1-2: `schema.py` の分割（C1 対応）
- **対象**: `backend/app/schema.py` (580行)
- **分割先**:
  ```
  backend/app/schema/
  ├── __init__.py        ← schema変数をエクスポート
  ├── types.py           ← GraphQL型定義（Job, Record, ReplicationJob等）
  ├── enums.py           ← Enum定義（モデルEnumと統合）
  ├── inputs.py          ← Input型定義
  ├── queries.py         ← Query リゾルバ
  ├── mutations.py       ← Mutation リゾルバ（DBヘルパー経由でDB操作）
  ├── subscriptions.py   ← Subscription リゾルバ
  └── converters.py      ← Model→Type変換関数
  ```
  - **`select_directory` の扱い**（Gemini 3指摘: Query→Mutationは**破壊的変更**であり、「スキーマは変更しない」との方針と矛盾）:
    - **Phase 1ではファイル分割のみ**: `select_directory` は `queries.py` に残す（既存フロントとの互換維持）
    - **Phase 4でクライアントサイド移行**: `<input webkitdirectory>` 方式に全面移行し、サーバーからOS GUIダイアログ呼び出し自体を廃止（→Task 4-4として新設）
    - Query→Mutation移動は中途半端な対応（Gemini 3指摘の通り）であり、どうせ廃止するなら互換を保ったまま移行する
- **見積り**: 中規模

#### Task 1-3: Enum の統一（C5 対応）
- **対象**: `models.py`, `schema.py`
- **作業内容**:
  - `models.py` のPython Enumを正とする
  - `schema/enums.py` で `@strawberry.enum` としてラップ
  - 三重定義を解消
  - **データ整合性チェック**: 既存DB内のEnum値とコードの文字列値の照合スクリプト作成
- **見積り**: 小規模

#### Task 1-4: `replicator_runner.py` の分割（C2 対応）
- **対象**: `backend/app/services/replicator_runner.py` (1,305行)
- **分割先**:
  ```
  backend/app/services/
  ├── replicator_runner.py         ← オーケストレーション（run, _execute のみ, ~150行）
  ├── replicator/
  │   ├── file_resolver.py         ← ファイル検索ロジック（~200行）
  │   ├── analysis.py              ← 画像分析（_analyze_screenshot_structure, ~100行）
  │   └── refinement.py            ← リファインメント処理（_refine_generated_code, post_generation, ~300行）
  ```
  - **旧案からの変更**: `file_saver.py`（90行1メソッド）と `status_manager.py`（30行1メソッド）は粒度が細かすぎるため、`db_helpers.py` に統合
  - **画像分析を独立**: `_analyze_screenshot_structure` はリファインメントとは異なるAI分析の責務のため `analysis.py` に分離
- **見積り**: 中規模

#### Task 1-5: DB セッション管理の改善（C3 対応）
- **対象**: `replicator_runner.py` の各メソッド
- **作業内容**:
  - `_execute` メソッドで最初にジョブ情報を1回取得し、`JobContext` dataclass として各メソッドに渡す
  - 各ヘルパーメソッドからDB直接アクセスを除去
  - ステータス更新は `db_helpers.py` 経由に集約
  - **画像キャッシュ**: `ImageContext` dataclass を導入し、画像を1回ロードして使い回す
    ```python
    @dataclass
    class ImageContext:
        path: str
        width: int
        height: int
        is_full_page: bool
        pil_image: Image.Image
    ```
- **見積り**: 中規模

#### Task 1-6: ファイル検索パターンの共通化（H3 対応）
- **対象**: `schema.py`, `replicator_runner.py`
- **作業内容**:
  - `file_resolver.py` にファイル検索ロジックを集約
  - 分割後の `schema/mutations.py` の `create_replication_job` からも共通関数を呼び出す
  - **パスバリデーション**: 許可ディレクトリ外へのアクセスを拒否する検証を組み込み
- **見積り**: 小規模

---

### Phase 2: コード品質の向上

**目標**: 重複コード除去、一貫性あるエラーハンドリング、プロンプト管理の分離、非同期I/O修正。

#### Task 2-1: プロンプトのJinja2テンプレート化（H1 対応）
- **対象**: `base_image_generator.py`, `replicator_runner.py`, `multi_section_generator.py`
- **作業内容**:
  ```
  backend/app/services/replicator/prompts/
  ├── system.j2
  ├── generate.j2
  ├── refine.j2
  ├── fix_code.j2
  ├── section_first.j2
  ├── section_middle.j2
  ├── section_last.j2
  ├── analysis.j2
  └── url_refinement.j2
  ```
  - **`.txt` ではなく Jinja2 (`.j2`)を採用する理由**:
    - プロンプト内に `{` / `}` が多用される（CSS, JSON例示）ため、`str.format()` ではエスケープが煩雑
    - 条件分岐（HTMLコンテンツ有無、動画有無）がプロンプト構築で必要
    - `replicator_runner.py:536-545` のような動的プロンプト追加がテンプレート内で表現可能
  - プロンプトローダーユーティリティの作成
  - Pythonコードからプロンプト文字列を除去
- **見積り**: 中規模

#### Task 2-2: 同期I/Oの非同期化（P1, P2 対応）
- **対象**: `replicator_runner.py` 全体
- **作業内容**:
  - `aiofiles` 導入: `open()` → `aiofiles.open()` に置換（15箇所以上）
  - PIL操作の非同期化: `Image.open()` → `asyncio.to_thread(Image.open, ...)` でラップ
  - `_analyze_screenshot_structure` の同期APIクライアント呼び出し → `AsyncAnthropic` に統一
  - `select_directory` の `subprocess.run` → `asyncio.create_subprocess_exec` に変更
- **見積り**: 中規模

#### Task 2-3: バックグラウンドタスク管理（P4 対応）
- **対象**: `schema.py:408,508`, `main.py` (lifespan)
- **Gemini 3指摘への対応**: カスタム `TaskManager` は車輪の再発明。ただし `Starlette BackgroundTasks` はWebSocket/GraphQL subscriptionとの統合が複雑で、本プロジェクトでは `asyncio.create_task` が適切。
- **採用方針**: `asyncio.TaskGroup` (Python 3.11+) を活用した最小限のラッパー
- **作業内容**:
  - **タスク参照の保持**: 現状の `asyncio.create_task()` 呼びっぱなしを修正
    ```python
    # main.py のモジュールレベル
    _background_tasks: set[asyncio.Task] = set()

    def create_background_task(coro, *, name: str | None = None) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
        return task

    async def cancel_all_tasks():
        for task in _background_tasks:
            task.cancel()
        await asyncio.gather(*_background_tasks, return_exceptions=True)
    ```
  - `lifespan` のshutdown処理で `cancel_all_tasks()` を呼び出し
  - `asyncio.create_task(runner.run(id))` → `create_background_task(runner.run(id), name=f"job-{id}")` に変更
  - **専用クラス（`TaskManager`）は不要** — モジュールレベル関数で十分（Gemini 3指摘の趣旨に沿う）
- **見積り**: 小規模

#### Task 2-4: 画像圧縮ロジックの統一（H2 対応）
- **対象**: `base_image_generator.py`
- **作業内容**:
  - `_compress_and_encode` を削除（旧実装）
  - `_compress_and_encode_with_validation` を唯一の圧縮メソッドとして残す
  - メソッド名を `_compress_and_encode` にリネーム
- **見積り**: 小規模

#### Task 2-5: 旧コードの削除（H4 対応）
- **対象**: `replicator/image_generator.py` (545行), `replicator/claude_generator.py` (334行)
- **作業内容**:
  - `find_referencing_symbols` で使用箇所を調査
  - 未使用であれば削除（`ClaudeImageGenerator` が後継）
- **見積り**: 小規模

#### Task 2-6: エラーハンドリングの統一（H5 対応）
- **対象**: 全バックエンドファイル
- **作業内容**:
  - `errors.py` にすべてのカスタム例外を集約:
    ```python
    class AppError(Exception): ...
    class NetworkError(AppError): ...
    class FileSystemError(AppError): ...
    class GenerationError(AppError): ...
    class ScrapingError(AppError): ...
    class VerificationError(AppError): ...
    class SecurityError(AppError): ...   # NEW: パスバリデーション失敗等
    ```
  - `print()` を全て `logger` に置換（`job_runner.py` の11箇所含む）
  - `main.py` の `print()` 2箇所（lifespan内）も `logger` に置換
- **見積り**: 小規模

#### Task 2-7: `datetime.utcnow()` の修正（H6 対応）
- **対象**: `models.py`, `replicator_runner.py:534,786`
- **作業内容**:
  - `datetime.utcnow()` → `datetime.now(timezone.utc)` に置換
- **見積り**: 極小

#### Task 2-8: 設定とDB接続の改善（M5, M8, M9, M3 対応）
- **対象**: `database.py`, `config.py`, `replicator_runner.py`
- **作業内容**:
  - `config.py`:
    - `DB_ECHO: bool = False` 追加
    - `MAX_CONCURRENT_REPLICATION_JOBS: int = 2` 追加（`replicator_runner.py` からハードコード移動）
    - `GRAPHQL_PLAYGROUND: bool = False` 追加
    - `IMAGE_GENERATOR` (deprecated) 削除
  - `database.py`:
    - `echo=settings.DB_ECHO` に変更
    - 接続プール設定追加: `pool_size=5`, `max_overflow=10`, `pool_recycle=3600`
- **見積り**: 小規模

---

### Phase 3: 安定性とリソース管理の改善

**目標**: 長期運用時のメモリ安定性とリソース管理を確保する。

#### Task 3-1: PubSub の堅牢化（M4 対応）
- **対象**: `pubsub.py`
- **作業内容**:
  - **Queue サイズ制限**: `asyncio.Queue(maxsize=100)` に変更
  - **サブスクライバー数制限**: ジョブあたり最大10接続。超過時はエラー。
  - **publish の非ブロック化**: `await queue.put()` → `queue.put_nowait()` + `try/except asyncio.QueueFull` でキュー溢れ時にログ出力
  - **クリーンアップ関数**: `cleanup_job(job_id)` を追加。`JobRunner` / `ReplicatorRunner` の完了処理から呼び出し。
- **見積り**: 小規模

---

### Phase 4: フロントエンドの改善

**目標**: 型安全性の向上、コード重複除去、ユーザー体験の改善。

#### Task 4-1: ディレクトリ選択ロジックの共通Hook化
- **対象**: `JobForm.tsx`, `ReplicationForm.tsx`
- **作業内容**:
  - `hooks/useDirectorySelector.ts` カスタムHookを作成
  - 両フォームで共通利用（`queryCountRef` パターンの重複除去）
- **見積り**: 小規模

#### Task 4-2: GraphQL型の自動生成（M6 対応）
- **対象**: `frontend/types/`
- **作業内容**:
  - `graphql-codegen` 導入
  - スキーマからTypeScript型を自動生成
  - 手動型定義の削除
- **見積り**: 中規模

#### Task 4-3: エラーハンドリング改善（M12 対応）
- **対象**: `JobForm.tsx`, `ReplicationForm.tsx`
- **作業内容**:
  - `alert()` → トースト通知コンポーネントに置換
  - エラーバウンダリの追加
- **見積り**: 小規模

#### Task 4-4: `select_directory` のクライアントサイド移行（H7 根本解決）
- **対象**: `schema.py`(queries), `JobForm.tsx`, `ReplicationForm.tsx`
- **Gemini 3指摘**: サーバーからOS GUIダイアログ (`osascript`) を呼ぶ設計は根本的に問題。`webkitdirectory` を使ったブラウザ側ディレクトリ選択に移行すべき。**Query→Mutationへの中途半端な移動ではなく、この方式の廃止自体を優先。**
- **作業内容**:
  - フロントエンドで `<input type="file" webkitdirectory>` を使ったディレクトリ選択UIを実装
  - 選択されたファイルリスト（パス一覧）をバックエンドに送信する方式に変更
  - バックエンドの `select_directory` Query/resolver を **非推奨 (deprecated)** マークし、新方式と並行稼働
  - 新方式で安定動作を確認後、旧 `select_directory` を削除
  - **注意**: `webkitdirectory` はChrome/Edge/Safari対応。Firefoxでは `allowdirs` が別途必要。
- **見積り**: 中規模

---

## 4. 実行優先順位とスケジュール

```
Phase 0 (安全網+セキュリティ)  ████████████████
  0-1 セキュリティ緊急修正    ████████ (Depth/Rate Limit削除で軽量化)
  0-2 テスト基盤+モック戦略   ██████████
  0-3 ツールチェーン+CI       ██████
  0-4 依存正規化+Alembic      ████

Phase 1 (構造分離)               ██████████████████████████
  1-1 DBヘルパーモジュール       ██████ (Repository層→軽量化)
  1-2 schema分割                 ████████ (select_directoryはQueryに残す)
  1-3 Enum統一                   ████
  1-4 runner分割                 ██████████
  1-5 DBセッション改善           ██████████
  1-6 ファイル検索共通化         ████

Phase 2 (品質向上)                     ████████████████████████
  2-1 プロンプトJinja2化               ██████████
  2-2 同期I/O非同期化                  ██████████
  2-3 タスク参照保持                   ██ (TaskManager→関数で十分)
  2-4 画像圧縮統一                     ██
  2-5 旧コード削除                     ████
  2-6 エラーハンドリング               ████
  2-7 datetime修正                     █
  2-8 設定・DB接続改善                 ████

Phase 3 (安定性)                             ██████
  3-1 PubSub堅牢化                          ██████

Phase 4 (フロントエンド)                           ██████████████
  4-1 Hook共通化                                   ████
  4-2 GraphQL型自動生成                            ████████
  4-3 エラーハンドリング改善                       ████
  4-4 select_directoryクライアント移行             ██████████
```

### 推奨実行順序

1. **Phase 0** → 必ず最初。セキュリティ修正 + テスト安全網。**0-1(セキュリティ)は最優先。**
2. **Phase 1** → Repository層を先に導入してから構造分割。テスタビリティを確保してから大規模変更。
3. **Phase 2** → Phase 1の分割後に各モジュール内の品質向上。同期I/O修正はパフォーマンスに直結。
4. **Phase 3 + 4** → 並行可能。影響範囲が小さい。

---

## 5. リスクと注意事項

| リスク | 軽減策 |
|--------|--------|
| GraphQLスキーマ変更でフロントエンドが壊れる | Phase 1-2では型/フィールドを変更せず、ファイル分割のみ行う。**`select_directory` はQuery→Mutation移動しない**（Gemini 3指摘: 破壊的変更）|
| DB マイグレーション問題 | Task 0-4でAlembic導入。models.pyの構造は変更しない |
| AI生成品質の低下 | Task 2-1でプロンプトの内容は変更せず、テンプレート化のみ行う |
| テスト作成のコスト | キャラクターゼーションテスト（入出力スナップショット）から着手 |
| **テストがリファクタ中に壊れる** | キャラクターゼーションテストは「リファクタ前の動作記録」として割り切り。**各Phase開始時にテスト修正タイムを確保**。GraphQL統合テストはAPIレベルで書き内部実装に依存させない（Gemini 3指摘）|
| Enum統一時の既存データ不整合 | Task 1-3でDB内既存値の照合スクリプトを先に実行 |
| セキュリティ修正による既存動作の変更 | 許可ディレクトリを設定可能にし、既存利用パターンを壊さない |
| **過剰設計（YAGNI違反）** | Repository層→DBヘルパー関数に簡素化。TaskManager→モジュール関数に。Depth/Rate Limiter→ローカルツール想定で将来課題に。**7,500行規模に適切な抽象レベルを維持**（Gemini 3指摘）|
| 長時間実行タスクのプロセス分離 | タスク参照保持で改善。タスクキュー（Celery等）は将来課題として記録 |
| **Pydantic V2マイグレーション** | `pydantic-settings` がV2対応か確認。`from pydantic import BaseSettings` → `from pydantic_settings import BaseSettings` の変更が必要な場合あり（Gemini 3指摘）|

---

## 6. リファクタリング後の目標アーキテクチャ

```
backend/app/
├── main.py                    ← アプリケーションエントリ（CORS最小化、GraphQL保護追加）
├── config.py                  ← 設定（セキュリティ設定追加）
├── database.py                ← DB設定（プール設定、echo制御）
├── models.py                  ← SQLAlchemyモデル + 正規Enum定義
├── errors.py                  ← 統一例外階層（SecurityError追加）
├── db_helpers.py              ← NEW: DB操作ヘルパー関数（軽量Repository代替）
│
├── schema/                    ← GraphQLスキーマ（分割後）
│   ├── __init__.py
│   ├── types.py
│   ├── enums.py
│   ├── inputs.py
│   ├── queries.py
│   ├── mutations.py           ← DBヘルパー経由でDB操作
│   ├── subscriptions.py
│   └── converters.py
│
├── services/
│   ├── job_runner.py          ← 録画ジョブ（print→logger、DBヘルパー経由）
│   ├── replicator_runner.py   ← 複製オーケストレーション（~150行に縮小）
│   ├── scraper.py
│   ├── recorder.py
│   ├── pubsub.py              ← 堅牢化済み（サイズ制限、クリーンアップ）
│   ├── csv_exporter.py
│   └── replicator/
│       ├── __init__.py
│       ├── base_image_generator.py  ← 圧縮ロジック統一済み
│       ├── claude_image_generator.py
│       ├── gemini_image_generator.py
│       ├── multi_section_generator.py
│       ├── design_extractor.py
│       ├── verifier.py
│       ├── file_resolver.py     ← NEW: ファイル検索 + パスバリデーション
│       ├── analysis.py          ← NEW: 画像構造分析
│       ├── refinement.py        ← NEW: リファインメント処理
│       └── prompts/             ← NEW: Jinja2テンプレート
│           ├── loader.py        ← テンプレートローダー
│           ├── system.j2
│           ├── generate.j2
│           └── ...
│
├── migrations/                  ← NEW: Alembic マイグレーション
│   ├── env.py
│   └── versions/
│
└── tests/                       ← NEW: テストスイート
    ├── conftest.py
    ├── test_schema.py
    ├── test_replicator.py
    └── test_security.py         ← NEW: セキュリティテスト

frontend/
├── hooks/
│   └── useDirectorySelector.ts  ← NEW: 共通Hook
├── components/                  ← 既存（Hook利用、alert→toast）
├── lib/graphql/
│   └── __generated__/           ← NEW: GraphQL Codegen出力
└── ...
```

---

## 7. 成功指標

| 指標 | 現状 | 目標 |
|------|------|------|
| セキュリティ脆弱性（致命的） | 4件 (S1-S4) | 0件 |
| 最大ファイル行数 | 1,305行 (`replicator_runner.py`) | 300行以下 |
| テストカバレッジ | 0% | 40%以上（主要フロー） |
| Enum定義数 | 2箇所で重複 | 1箇所（models.py） |
| プロンプトがコードに埋め込まれたファイル数 | 4ファイル | 0ファイル |
| `print()` 使用箇所 | 15箇所以上 | 0箇所 |
| 同期I/O（asyncメソッド内） | 15箇所以上 | 0箇所 |
| Linter警告数 | 未計測 | 0 |
| DBセッション開閉回数（1ジョブあたり） | 7回以上 | 2回以下 |
| パストラバーサル可能なエンドポイント | 2箇所 (input_folder, output_dir) | 0箇所 |

---

## 8. 将来的な検討事項（本計画のスコープ外）

以下は本リファクタリングの範囲外だが、将来的に検討すべき事項として記録する。

| 課題 | 概要 | 優先度 |
|------|------|--------|
| タスクキューシステム | Celery/ARQ等による長時間タスクのプロセス分離。デプロイ時のタスク消失防止。 | 高（運用規模拡大時） |
| GraphQL認証 | APIキーまたはJWTベースの認証。現状はlocalhostアクセス想定。 | 高（公開時） |
| GraphQL Depth/Rate Limiting | `QueryDepthLimiter` + Rate Limiting。ローカルツールでは過剰だが公開時に必須。 | 高（公開時） |
| ~~`select_directory` クライアント移行~~ | → **Task 4-4に昇格（Gemini 3指摘）** | ~~中~~ → **Phase 4で実施** |
| フロントエンド状態管理 | Apollo Client ローカルステート or Zustand/Jotai による一元管理 | 低 |
| AI生成HTMLのサニタイズ | 出力ファイルに対するCSPヘッダー付与 or サニタイズ処理 | 中（配布時） |
| 正式Repository + DI パターン | プロジェクト規模拡大時にdb_helpers.pyからRepository層+DI（FastAPI Depends）に移行 | 中（規模拡大時） |
| Pydantic V2 完全対応 | `model_validator`, `field_validator` への移行確認 | 低〜中 |

---

## 付録A: レビュー指摘事項の対応マッピング

| レビュー元 | 指摘 | 対応Task | 備考 |
|-----------|------|---------|------|
| Gemini | シークレット管理欠落 | 0-1 | APIキー管理改善 |
| Gemini | 長時間タスクの信頼性 | 2-3 + 将来課題 | TaskManager導入。Celeryは将来課題 |
| Gemini | DBマイグレーションツール | 0-4 | Alembic導入 |
| Gemini | キャラクターゼーションテスト | 0-2 | スナップショットテスト |
| Gemini | CI/CD | 0-3 | GitHub Actions |
| Gemini | select_directoryアーキテクチャ | 1-2 + 将来課題 | Query→Mutation移動。クライアント移行は将来 |
| Opus-Security | パストラバーサル (SEC-1,2) | 0-1 | 許可ディレクトリ制限 |
| Opus-Security | GraphQL認証 (SEC-4) | 将来課題 | localhostアクセス想定のため |
| Opus-Security | GraphQL保護 (SEC-5) | 0-1 | Depth Limiter + Rate Limiting |
| Opus-Security | 同期I/Oブロッキング (PERF-1) | 2-2 | aiofiles + asyncio.to_thread |
| Opus-Security | 同期APIクライアント (PERF-2) | 2-2 | AsyncAnthropic統一 |
| Opus-Security | 画像重複ロード (PERF-4) | 1-5 | ImageContext dataclass |
| Opus-Security | Fire-and-Forget (PERF-6) | 2-3 | TaskManager |
| Opus-Security | CORS (SEC-7) | 0-1 | allow_methods最小化 |
| Opus-Security | XSS (SEC-8) | 将来課題 | 配布時に検討 |
| Opus-Security | SSRF (SEC-9) | 0-1 | source_urlバリデーション |
| Opus-Security | Queue無制限 (PERF-3) | 3-1 | maxsize=100, put_nowait |
| Opus-Security | DB接続プール (PROP-4) | 2-8 | pool_size設定追加 |
| Opus-Security | MAX_CONCURRENT設定化 (PROP-8) | 2-8 | config.pyに移動 |
| Opus-Arch | Repository層不在 | 1-1 | Repository層新設 |
| Opus-Arch | DI欠如 | 1-1 | Repository経由で改善 |
| Opus-Arch | file_saver/status_manager粒度 | 1-4 | Repository層に統合 |
| Opus-Arch | Jinja2推奨 | 2-1 | .txt→.j2に変更 |
| Opus-Arch | analysis.py分離 | 1-4 | 実施 |
| Opus-Arch | FEエラーハンドリング | 4-3 | alert→toast |
| **Gemini 3** | select_directory Query→Mutationは破壊的変更 | 1-2 修正 | Queryに残す。Phase 4で廃止 |
| **Gemini 3** | テスト戦略にモック方針不在 | 0-2 追加 | Playwright/AI APIモック戦略を明記 |
| **Gemini 3** | select_directory webkitdirectory移行を前倒し | 4-4 新設 | 将来課題→Phase 4タスクに昇格 |
| **Gemini 3** | Rate Limiting/Depth Limiterはローカルツールに過剰 | 0-1 修正 | 将来課題に降格 |
| **Gemini 3** | Custom TaskManagerは車輪の再発明 | 2-3 修正 | クラス→モジュール関数に簡素化 |
| **Gemini 3** | Repository層は7,500行に過剰 | 1-1 修正 | DBヘルパー関数モジュールに簡素化 |
| **Gemini 3** | テストがリファクタ中に壊れる | 0-2 追加 | テスト保守方針を明記 |
| **Gemini 3** | Pydantic V2マイグレーション確認 | リスク表 | 確認事項として追記 |
