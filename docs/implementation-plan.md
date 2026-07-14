# Implementation Plan: Replicator 生成精度 抜本改善（accuracy-overhaul）

**作成日**: 2026-07-11
**対象**: サイト複製（Replicator）機能の生成精度を劇的に向上させる再設計
**関連文書**: `docs/plan/refactoring-plan.md`（構造リファクタ・実施済み）、`docs/plan/site-replicator-plan.md`（当初設計）

---

## 1. Overview

スクリーンショット→HTML/CSS/JS 生成パイプラインを、「一発生成して祈る」方式から「**実データ（ground truth）を最優先し、生成→レンダリング→比較→局所パッチ→合格判定** の閉ループで収束させる」方式へ再設計する。

本計画は敵対的監査（2026-07-11 実施、全指摘に file:line 根拠あり）に基づく。監査で特定した精度低下の構造要因は以下の5つであり、本計画はこれらを根本から潰す。

| # | 構造要因 | 根拠 |
|---|---------|------|
| D1 | **入力画像の破壊**: フルページをクロップ（幅×2まで切捨て）し、圧縮ループで最悪 scale 0.25 / JPEG q60 まで劣化させてから VLM に渡す。さらに現行モデル `claude-opus-4-5` は vision 入力を長辺 1568px に縮小するため、973×5000px のページは文字が判読不能になる | `base_image_generator.py:205-208, 276-370` |
| D2 | **モグラ叩きの正体**: リファインメントが「全文再生成」。差分修正をプロンプトで指示しても Claude は全体を再出力するため、修正対象外の箇所（セレクタ順序・クラス名・構造）が毎回変異する。保持率チェックは文字数比較のみ（80%未満で破棄）で、セマンティックな劣化を検出できない | `refinement.py:30-169`（保持率: 146-160）、`prompts/refinement_prompt.j2` |
| D3 | **検証ループが存在しない**: `VERIFYING_1/2/3` ステータスと `similarity_score` は定義だけで、遷移させるコードも算出するコードも無い。検証資産（`verifier.py`=Playwright比較、`image_comparator.py`=numpy類似度）は import されているが一度も呼ばれない死蔵コード | `models.py:35-37,100`、`replicator_runner.py:614-635`、`replicator/__init__.py:7-9` |
| D4 | **ground truth の不使用**: 入力フォルダに実 DOM（`*_source.html`）と実 URL（`*_url.txt`）があるのに、HTML は色/フォント抽出にしか使わず、テキスト・構造・実画像アセットを捨てて VLM に画像から「読ませて」いる。ブラッシュアップ（`refine_with_url`）は URL **文字列** をプロンプトに書くだけで実ページを取得しない。画像はすべて `picsum.photos` のダミーに置換される | `replicator_runner.py:118,126-130`、`refinement.py:172-292`、`prompts/generate_prompt.j2:52-54` |
| D5 | **出力の壊れ方が放置**: `max_tokens=20000` 固定で `stop_reason` チェックなし（尻切れが「修復」正規表現に流れ込む）。マルチセクションは CSS/JS を単純文字列連結するため、セクション間でセレクタ・変数が構造的に衝突する | `claude_image_generator.py:31,166-167`（stop_reason 参照は grep 0件）、`multi_section_generator.py:283-340` |

---

## 2. Goal

### ユーザーゴール
「1箇所直すと他が壊れる」を構造的に不可能にし、生成物が**手直しほぼ不要の初稿**として業務（NonTurn のWeb制作提案・モック作成）に使えること。

### ビジネスゴール（「10倍」の測定可能な定義）
Phase 0 で構築する評価ハーネスの **Composite Fidelity Score（CFS）** で管理する。

```
CFS = 0.6 × 視覚類似度（セクション別ピクセル類似度の加重平均）
    + 0.3 × テキスト忠実度（実DOMテキストとの token F1。GTが無い場合は視覚に0.9配分）
    + 0.1 × アセット被覆率（実画像/切出画像が使われている割合）
```

| KPI | ベースライン実測（2026-07-11、8ケース、docs/eval/baseline.md） | 目標（校正済み） |
|---|---|---|
| CFS（全体） | **平均 53.92%（範囲 42.4〜66.2%）** | **平均 ≥ 85% かつ 全ケース ≥ 75%**（視覚類似度の画像領域マスク併用時。マスク無し運用では平均 ≥ 80%） |
| セクション別 視覚類似度 | 末尾セクション 0.0 が3ケース | 全セクション **≥ 75%**、平均 **≥ 85%** |
| height_ratio（生成ページ高さの一致） | **平均 0.85**（1500〜2000px の末尾欠落） | **≥ 0.97** |
| リファインメントによる劣化（regression）発生率 | 検出不能＝事実上常態 | **0%**（ラチェットで構造的に保証） |
| テキスト忠実度（source.html あり時） | 87.4〜93.0%（GT 2ケース。価格数値の誤読実例あり） | **F1 ≥ 95%** |
| アセット被覆率 | 実質 0%（img 134個中 picsum 111・Unsplash 12・不在ローカル参照 3） | ローカル実アセット参照 **≥ 90%**（外部プレースホルダ 0件） |
| 手直しなしで納品初稿に使える率（主観評価） | 体感ほぼ 0〜10% | **≥ 70%** |

数値目標の校正は 2026-07-11 のベースライン実測に基づき1度だけ実施済み（当初 CFS≥90% → 上表。「劇的向上」の意味は不変。約53%→85%は誤差半減以上に相当）。asset_coverage の「参照先ファイル実在チェック」は task_008 で評価ハーネスに追加する。

---

## 3. Current State

### 3.1 現行フロー（実測）
```
create_replication_job → start_replication → ReplicatorRunner._execute()
  1. file_resolver: PNG / *_source.html / 動画 / URL を解決
  2. design_extractor: 色5個・フォント3個を抽出（HEX正規表現のみ。rgb()/hsl()非対応、背景色が支配的）
  3. 生成:
     - 高さ>幅×2.5 → MultiSectionGenerator（最大8分割、オーバーラップ50px、結果を文字列連結）
     - それ以外 → 単発生成（高さ>幅×3ならクロップ）
     - 画像は 3.6MB(base64) に収まるまで品質/スケールを段階劣化
     - モデル: claude-opus-4-5-20251101、max_tokens=20000、出力はコードブロック正規表現でパース
  4. 保存（index.html / styles.css / script.js。img src は picsum.photos）
  5. リファインメント1回（全文再生成、文字数保持率<80%で破棄）→ 上書き保存
  6. COMPLETED（検証なし。VERIFYING_* へは遷移しない）
  7. [任意] ブラッシュアップボタン → URL文字列だけを載せた全文再生成（モデルは旧 claude-opus-4-20250514）
```

### 3.2 使える資産（死蔵）
- `verifier.py`: Playwright で「元URL vs 生成HTML」を撮影し比較レポートを返す（未使用・品質良好）
- `image_comparator.py`: numpy/scipy でピクセル類似度＋差分領域 bbox を算出（未使用・品質良好）
- `site_scraper.py`: Playwright で実 DOM・computed styles・stylesheets・スクショを収集（未使用）
- 録画ジョブの出力（`*_screenshot.png` + `*_source.html`? + `*_url.txt`）: ゴールデンセットの材料

### 3.3 Claude API 側の前提（2026-06 時点仕様）
- 推奨モデル **`claude-opus-4-8`**（$5/$25 per MTok）: vision 長辺 **2576px**（現行 opus-4-5 は 1568px）、1M コンテキスト、出力 128K（16K 超はストリーミング必須）
- `temperature` は **送ると 400**（`analysis.py` が temperature=0.2 を送っており移行時に削除必須）。thinking は `{type:"adaptive"}`
- **structured outputs**（`output_config.format` / `client.messages.parse()` + Pydantic）で JSON パースの脆弱性を根絶できる
- **strict tool use**（`strict: true`）でパッチ操作をスキーマ保証できる
- 画像ブロックにも **prompt caching** が効く（同一画像を反復送信するリファインメントで入力コスト ~1/10）

---

## 4. Scope

1. **Phase 0 — 計測基盤**: 評価ハーネス（レンダリング→比較→CFS算出）、ゴールデンセット、ベースライン実測。死蔵の ImageComparator を中核に再利用
2. **Phase 1 — 止血（即効）**: モデル/API近代化（opus-4-8・streaming・structured outputs・stop_reason 継続・temperature除去）、画像非破壊化（クロップ禁止・品質下限・タイル化）、リファインメント・ラチェット（改善した時だけ採用）
3. **Phase 2 — Ground Truth First**: PageSpec（実DOMからテキスト/構造インベントリ）、実アセット抽出（スクショからの切出し or site_scraper 復活による実素材DL）、デザイントークン抽出の精度向上
4. **Phase 3 — セクションパイプライン再設計**: 構造分析による分割→ネイティブ解像度タイル→CSS名前空間強制→決定的アセンブラ（文字列連結マージの廃止）
5. **Phase 4 — 閉ループ検証**: VERIFYING_1..3 の実体化（render→セクション別diff→**strict tool use による search/replace パッチ**→ラチェット判定）、ブラッシュアップの実DOM化
6. **Phase 5（optional）— 運用**: prompt caching、コスト計測、フロントでのスコア表示強化

## 5. Non-Scope

- 録画（Recorder）機能の変更
- 認証・公開運用対応（refactoring-plan で将来課題と整理済み）
- フロントエンドの大規模改修（スコア表示の小改修のみ実施）
- Gemini ジェネレーターの品質改善（抽象は維持し「実験的」扱いに格下げ。削除はしない）
- JSアニメーションの完全再現（動画入力の高度活用は本計画の対象外。静的忠実度を先に解決する）
- 旧 `image_generator.py` 等すでに削除済みモジュールの再整理

## 6. Assumptions

- ローカル単一ユーザー運用のまま（同時実行は MAX_CONCURRENT_JOBS=3 以内）
- `ANTHROPIC_API_KEY` は有効。生成コストは **1ページあたり概算 $1.5〜3（opus-4-8、キャッシュ併用時はさらに低下。推測値であり Phase 0 で実測する）**、所要時間 5〜15分/ページを許容する
- ゴールデンセットは既存の録画ジョブ出力（f-webdesign.biz 実績ページ 8〜10件）から作る。`*_source.html` が無いケース（FireShotのみ）も2件以上含める
- 未コミットのリファクタリング（schema分割・tests・alembic）は本計画の前提として作業ツリーの状態を正とする
- 動画（webm）は当面「参考入力」のまま（JS 生成の高度化は将来）
- 目標数値は Phase 0 ベースライン後に1度だけ校正可

## 7. Architecture Impact

- **Backend**:
  - 新モジュール `app/services/replicator/evaluation.py`（レンダリング＋比較＋CFS）、`page_spec.py`（GT抽出）、`assets.py`（アセット切出/DL）、`section_pipeline.py`（分割生成＋アセンブラ）、`patcher.py`（strict tool use パッチ適用）
  - `replicator_runner.py` のフローが「生成→検証ループ（最大3周）→合格保存」に変わる。`VERIFYING_1..3` と `similarity_score` が実データを持つ
  - `verifier.py` / `image_comparator.py` / `site_scraper.py` を復活活用
- **Frontend**: `ReplicationProgress` に CFS・イテレーション別スコア表示を追加（既に VERIFYING_1..3 の表示枠はある）
- **Database**: `replication_jobs.metrics_json`（TEXT, nullable）を追加。`similarity_score` に CFS を格納
- **Auth / Storage / Infra**: 変更なし（出力に `assets/` サブディレクトリが増える）

## 8. UI Plan

- `ReplicationProgress.tsx`:
  - VERIFYING_N 表示時に「検証 N/3 — 類似度 xx%」を表示（`similarityScore` は既存フィールド）
  - 完了時に `metrics_json` 由来のセクション別スコア一覧（折りたたみ）を表示
  - ブラッシュアップボタンの説明文を「参照URLの実ページを取得して修正します」に更新
- レスポンシブ: 既存のカードレイアウト内に収める。新規ページなし
- 状態: 既存の 2秒ポーリングを流用（新規 subscription は作らない）

## 9. API Plan

- GraphQL スキーマ変更は最小:
  - `ReplicationJob` 型に `metricsJson: String`（nullable）を追加（`schema/types.py` / `converters.py`）
  - 既存 `similarityScore` を実値で返す（実装のみ）
  - 破壊的変更なし。エラーハンドリングは既存 `errors.py` の `AIServiceError` / `ReplicationError` を使用
- Anthropic API 呼び出し規約（全呼び出し共通）:
  - モデルは `config.py` の設定値（デフォルト `claude-opus-4-8`）。日付サフィックス付きIDのハードコード禁止
  - `client.messages.stream(...)` + `get_final_message()`（16K超出力のため）。`max_tokens=64000` を既定
  - `stop_reason == "max_tokens"` 時は継続リクエストで結合（それでも不完全ならそのセクションを失敗扱い）
  - 生成/分析の応答は structured outputs（`output_config.format` の json_schema か `messages.parse()` + Pydantic）。**コードブロック正規表現・切れたJSON修復（`_repair_truncated_json`）は削除**
  - `temperature` / `top_p` / `top_k` は送らない（opus-4-8 では 400）
  - パッチ適用は strict tool use（`strict: true` + `additionalProperties: false`）
  - 同一画像を再送する呼び出しには `cache_control: {"type": "ephemeral"}` を付与（Phase 5）

## 10. Database Plan

- Alembic マイグレーション1本:
  - `replication_jobs.metrics_json` TEXT NULL 追加（CFS・セクション別スコア・イテレーション履歴・トークン/コスト集計を JSON 文字列で保持）
- インデックス・制約変更なし。既存データはそのまま（NULL 許容）
- ロールバック: カラム drop のみで安全

## 11. File-by-File Plan

| ファイル | 種別 | 目的 / 想定変更 | リスク |
|---|---|---|---|
| `backend/app/services/replicator/evaluation.py` | create | Playwright で生成HTMLをレンダリング（幅1366・フルページ）→ 対象スクショと ImageComparator で全体/セクション別類似度 → テキストF1 → CFS。結果 dataclass を返す | medium |
| `backend/scripts/run_eval.py` | create | ゴールデンセット一括評価 CLI。結果を `docs/eval/` に JSON/Markdown 出力 | low |
| `docs/eval/golden/`（+ `baseline.md`） | create | ゴールデンセット定義（入力フォルダへの参照リスト）とベースライン結果 | low |
| `backend/app/config.py` | modify | `GENERATOR_MODEL_ID="claude-opus-4-8"`、`EVAL_VIEWPORT_WIDTH=1366`、`MAX_VERIFY_ITERATIONS=3`、`MIN_JPEG_QUALITY=80` 等を追加。旧 `IMAGE_GENERATOR_MODEL` の値を移行 | low |
| `backend/app/services/replicator/claude_image_generator.py` | modify | モデルIDを config 化、streaming+継続処理、structured outputs 化、temperature 系削除、`_parse_response`/`_repair_truncated_json` 廃止 | **high** |
| `backend/app/services/replicator/analysis.py` | modify | temperature=0.2 削除。構造分析を structured outputs 化（セクション境界 y範囲・画像領域 bbox・主要色を JSON で返す） | medium |
| `backend/app/services/replicator/base_image_generator.py` | modify | クロップ廃止（`_prepare_image` の h>w*3 分岐削除）、圧縮下限（quality≥80 / scale≥0.9、超過時は縮小でなく**タイル分割にフォールバック**）、2576px 基準の寸法設計 | **high** |
| `backend/app/services/replicator/page_spec.py` | create | `*_source.html` から可視テキストインベントリ（順序保持）・見出し階層・リンク・実画像URLを抽出し PageSpec dataclass を構築。design_extractor の色抽出を rgb()/hsl() 対応＋背景色除外クラスタリングに強化（design_extractor から移管） | medium |
| `backend/app/services/replicator/assets.py` | create | (a) URL到達可能時: site_scraper 復活で実アセットDL→`assets/` 保存、(b) スクショのみ: 構造分析の bbox で元PNGから切出し保存。生成プロンプトに `assets/...` 相対パス一覧を供給 | medium |
| `backend/app/services/replicator/section_pipeline.py` | create | 構造分析の境界→ネイティブ解像度タイル（長辺≤2576px、超過はサブタイル）→セクション毎生成（`.sec-N` 名前空間必須、tokens.css の CSS変数参照必須）→CSS検証（名前空間外セレクタは自動プレフィックス、不能なら再生成）→決定的アセンブラ | **high** |
| `backend/app/services/replicator/multi_section_generator.py` | modify | section_pipeline へ委譲する薄いラッパに縮退（`_merge_results` の文字列連結・正規表現タグ修復を削除） | medium |
| `backend/app/services/replicator/patcher.py` | create | strict tool use `apply_patches` ツール定義（`{file: html\|css\|js, search, replace, reason}[]`）と厳密適用器（search 完全一致・不一致パッチは棄却・削除行数上限） | medium |
| `backend/app/services/replicator/refinement.py` | modify | 全文再生成を廃止。検証 diff（劣化領域の画像ペア＋該当コード断片）→ patcher 経由の局所パッチに置換。`post_generation_url_refinement` は site_scraper の実DOM/computed styles を入力に、対象領域パッチ＋ラチェットで実行。旧モデルID `claude-opus-4-20250514` を config 値に置換 | **high** |
| `backend/app/services/replicator/verifier.py` | modify | evaluation.py から利用できるよう「ローカルHTML vs ローカルPNG」比較モードを追加（現状は URL 前提） | low |
| `backend/app/services/replicator_runner.py` | modify | フロー変更: 生成→保存→`VERIFYING_1..3` ループ（evaluation→合格なら終了／不合格ならセクション別パッチ→再評価。**全イテレーションでラチェット: どのセクションもスコアを下げた変更は破棄**）→ `similarity_score`/`metrics_json` 保存 | **high** |
| `backend/app/db_helpers.py` / `backend/app/models.py` | modify | `metrics_json` の読み書き | low |
| `backend/migrations/versions/xxxx_add_metrics_json.py` | create | 上記カラム追加 | low |
| `backend/app/schema/types.py` / `converters.py` | modify | `metricsJson` 公開 | low |
| `backend/app/services/replicator/prompts/*.j2` | modify/create | 全面改稿: PageSpec（テキスト一字一句使用の強制）、assets/ 実パス使用（picsum 禁止）、`.sec-N` 名前空間規約、tokens.css 変数規約、パッチ用プロンプト新設。矛盾する旧指示（高さ80vh固定等）を統一 | medium |
| `backend/tests/test_evaluation.py` ほか各新規モジュールのテスト | create | 合成フィクスチャ（既知の差分を持つHTMLペア）でスコア計算・ラチェット・パッチ適用・名前空間検証を検証 | medium |
| `frontend/components/ReplicationProgress.tsx` / `types` / codegen | modify | スコア表示 | low |

## 12. Implementation Order

1. **task_001** 評価ハーネス（evaluation.py + run_eval.py + verifier/comparator 復活）
2. **task_002** ゴールデンセット整備とベースライン実測（→ 目標値の校正）
3. **task_003** モデル/API 近代化（opus-4-8・streaming・structured outputs・stop_reason・temperature除去）
4. **task_004** 画像非破壊化（クロップ廃止・品質下限・タイル化）
5. **task_005** DBマイグレーション（metrics_json）
6. **task_006** リファインメント・ラチェット導入（暫定: 既存全文再生成のまま、採用判定だけ evaluation で行う）← **この時点でモグラ叩きは止まる**
7. **task_007** PageSpec（実DOMテキスト/構造・色抽出強化）
8. **task_008** アセット抽出（bbox 切出し / site_scraper 復活DL、picsum 禁止）
9. **task_009** セクションパイプライン再設計（名前空間・アセンブラ）
10. **task_010** 閉ループ検証（VERIFYING_1..3 実体化＋パッチ方式リファインメント）
11. **task_011** ブラッシュアップ実DOM化
12. **task_012** フロントエンド表示
13. **task_013**（optional）prompt caching・コスト計測
14. **task_014** 最終評価とレポート（ベースライン比較・目標判定）

## 13. Verification Commands

リポジトリに存在するコマンドのみ:

- `make lint`（ESLint + ruff + mypy）
- `make type-check`
- `make test`
- `cd backend && pytest tests/ -v`
- `cd frontend && npm run lint`
- `cd frontend && npm run build`
- `cd frontend && npm run codegen`（スキーマ変更時）

task_001 完了後に追加される評価コマンド: `cd backend && python scripts/run_eval.py --golden`

## 14. Acceptance Criteria

`docs/acceptance-checks.json` に機械可読で定義。要点:

1. ベースラインが `docs/eval/baseline.md` に数値で記録されている
2. どの入力経路でも画像がクロップされない・quality<80 / scale<0.9 に劣化しない（劣化する代わりにタイル分割される）
3. `stop_reason=="max_tokens"` で継続生成が行われ、正規表現によるJSON修復コードが残存しない
4. マージ後 CSS に名前空間（`.sec-N` / `:root`）外のセレクタが存在しない
5. 生成 HTML に `picsum.photos` が含まれない（assets/ 実ファイル参照）
6. リファインメント/パッチの適用は「全セクションのスコアが非減少」の場合のみ（ラチェット）。劣化採用 0 件
7. ジョブが VERIFYING_1..3 を実際に遷移し、`similarity_score` と `metrics_json` が保存される
8. source.html があるゴールデンケースでテキスト F1 ≥ 95%
9. ブラッシュアップが実 DOM（site_scraper 取得物）を入力にしている
10. ゴールデンセットで CFS ≥ 90%（または校正後目標）を達成し、最終レポートでベースラインとの比較が示される
11. `make check-all` が成功する

## 15. Repair Loop

1. `make check-all`（または対象タスクの verify_commands）を実行
2. エラー出力を全文取得
3. エラーを `docs/task-list.json` の task_id にマッピング（例: evaluation の import エラー → task_001）
4. 該当タスクの `files_to_modify` に列挙されたファイルのみをパッチ
5. verify_commands を再実行
6. 実装が計画から乖離した場合は本ファイルと task-list.json を先に更新してから続行
7. 評価スコアの回帰（前イテレーションより CFS 低下）を検出した場合は、直前の変更を revert し、原因タスクを再オープンする

---

## 16. 実行体制とモデルポリシー（2026-07-11 ユーザー指示による追記）

1. **オーケストレーション体制**: Fable 5 はオーケストレーター（タスク分解・サブエージェント起動・成果物レビュー・検証・受け入れ判定）に徹し、コード実装は Opus / Sonnet サブエージェントが行う（Fable の使用制限のため）。目安: `risk_level: high` のタスク → Opus、`low` / `medium` → Sonnet。
2. **アプリが呼ぶ vision→コード生成モデル**: 引き続き Claude（`GENERATOR_MODEL_ID`、デフォルト `claude-opus-4-8`）。gpt-image-2 は画像生成モデルでありコード生成はできないため、この役割には適用しない。
3. **画像アセットの生成は gpt-image-2（Higgsfield 経由）**: task_008 のアセット供給は「検出した画像領域の切出し画像を参照入力とした gpt-image-2 の image-to-image 生成」を第一手段とする。元サイト画像を直接流用しないため納品物の著作権リスクを回避できる。gpt-image-2 が利用不可・失敗時は切出し画像をそのまま使用するフォールバック。ロゴ・アイコン等の識別要素は切出し（または実DL）を優先。統合方式（CLI/API・認証）は task_008 着手時に higgsfield-generate スキルを参照して確定する。
4. **評価への影響**: 生成アセットは原本と画素一致しないため、視覚類似度の算出に「画像領域内部をマスク（低ウェイト化）する」オプションを task_008 で導入し、レイアウト・テキスト・スタイルの忠実度評価が汚染されないようにする。`asset_coverage` は「ローカル実ファイル参照（gpt-image-2 生成物・切出し画像とも有効）」を数え、外部プレースホルダは無効と数える。
