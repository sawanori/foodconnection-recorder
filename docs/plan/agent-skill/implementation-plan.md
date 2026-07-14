# Implementation Plan: サイト複製の Claude Code スキル化（agent-skill）v2

**作成日**: 2026-07-14（v2: Codex + Opus 4.8 の敵対的レビュー反映）
**配置理由**: 完了済みの改修計画（`docs/implementation-plan.md`）を保全するため、既存 `docs/plan/` 慣習に従い本機能一式を `docs/plan/agent-skill/` に置く。
**レビュー記録**: `docs/plan/agent-skill/adversarial-review.md`（v1 の致命的欠陥12件＋深掘り、対応方針）。

---

## 1. Overview

サイト複製の**生成エンジンを、Anthropic 従量課金 API から Claude Code 自身（サブスクリプション課金）の vision→コード生成へ置き換える**。既存の非LLM資産（PageSpec・レンダリング・評価ハーネス）を再利用する。

**v2 の最重要方針（レビュー由来）**: 既存の評価ハーネス（CFS＝生ピクセル比較）は、スキル経路（元スクショの切出しを使える）では**「原本の貼り直し」が最高得点になるカンニングに無防備**。よって **SKILL.md を書く前に、まずハーネスをこの文脈で妥当化する**（マスク常時適用＋反ゲーミング＋決定的ラチェット＋同条件baseline）ことを開発の第一段に据える。これが「ハーネス思想に基づく開発」の具体化である。

## 2. Goal

### ユーザーゴール
NonTurn 社内の制作補助として、参照サイトのスクショから制作初稿を **Anthropic 従量課金ゼロ**（生成は Claude Code サブスク）で量産する。品質は API 版と**同条件（マスク付き）で比較して**同等以上。

### 「ハーネス思想」の定義（v2 で機械化）
1. **反ゲーミング**: 評価は画像領域を**常時マスク**し layout/text/構造で測る（原本貼付けを無力化）。さらに perceptual-hash backstop でアセットの原本コピーを検出し CFS を無効化。
2. **決定的ラチェット**: 採否（CFS margin＋section floor＋rollback）を **eval CLI がコードで判定**（API版 `_ratchet_ok` 相当）。LLM の自己申告に依存しない。
3. **fail-closed**: 数値ゲート未達は fail。原因記録は成果物であって合格条件でない。
4. **公平比較**: API 版出力を**同じマスク方針で再評価**した per-case baseline と masked-to-masked で比較。
5. **非捏造**: 生成→レンダリング→CFS 実測でのみ完成判定。エラーは CFS=0 で算入。

## 3. Current State

### 3.1 API版（改修完了）
`claude-opus-4-8` + structured outputs + タイル分割生成 + セクションアセンブラ + **決定的ラチェット `_ratchet_ok()`（replicator_runner.py:97-130、regression採用0%）** + gpt-image-2アセット。改修後 CFS 平均70.1（**unmasked** 再評価、`docs/eval/final_eval_results.json`）。

### 3.2 レビューで判明したハーネスの限界（v2 の起点）
- `visual` は `ImageComparator.compare` の**生ピクセルL1**（image_comparator.py:66-71）。意味・DOM・レイアウトは見ない。
- `mask_regions`（evaluation.py:226-230）は画像領域除外用だが、**scoring 経路（run_eval.py:52-56, final_eval.py:79-83）で未使用**。
- `_asset_coverage` は画像参照0で 1.0、ローカル実在のみ検証（evaluation.py:511, 551-554）＝中身が原本コピーでも有効判定。
- GTは 8ケース中 2件（case_01/02）のみ。残6件は text_f1 不適用で CFS=0.9visual+0.1asset。
- → **切出しを使えるスキルでは、target/バンド画像を貼れば visual≈100・asset=100・CFS≈90+ を複製せず達成できる**（Codex C-1 / Opus C-1）。

### 3.3 再利用する非LLM資産
`page_spec.build_page_spec`、`evaluation.evaluate/render_page`（**マスク引数を常時使う運用に変更**）、`image_comparator`（マスク＋perceptual-hash 追加利用）、`replicator_runner._ratchet_ok` の判定ロジック（eval CLI へ移植）、`base_image_generator` のタイル境界計算（バンド分割の px は視認プローブで決定）、ゴールデン8ケース。

## 4. Scope

1. **ハーネス妥当化（第一段・最重要）**: 決定的 eval CLI `replicate_eval.py` に (a) 画像領域**常時マスク**（bbox はスキルが供給する regions を使用）、(b) 反ゲーミング backstop（perceptual-hash でアセットの原本一致を検出→`cheat_suspected`→CFS無効化、masked面積が上限超も無効化）、(c) **決定的ラチェット** `--ratchet --best-dir`（`_ratchet_ok` 相当・best/candidate 原子選択）、(d) エラーは CFS=0、(e) placeholder を生成dir全体で検出、(f) height_ratio 警告、を実装。加えて **API版出力を同マスクで再評価**した per-case baseline（`api_baseline_masked.json`）を生成。**Anthropic API 非呼出**。
2. **視認プローブ**: 既知テキスト/色パッチ入り合成長尺画像をバンド分割→Claude Code に Read→復元精度（テキスト読取率・色ΔE）を測り、band-max-px（1600 vs 2576）をデータ決定。
3. **決定的プレップCLI** `replicate_prep.py`: PageSpec→`_spec.md`、スクショを（プローブ決定px）バンド分割→`_bands/`、**manifest スキーマ確定**（bands・allowed_assets・**image_regions（スキルが後で埋める）**・target 情報）。**Anthropic API 非呼出**。
4. **Claude Code スキル** `.claude/skills/replicate-site/SKILL.md`: prep→バンド視認→**image_regions を自分の視認で manifest に供給**→出力dirに執筆（**切出しは per-region の小アセットのみ・target全面貼付け禁止**、テキストは PageSpec）→eval CLI（マスク＋ラチェット）→**CLI の採否に機械追従**で反復→停止条件（height_ratio≥0.9 未満は未完了・CFS plateau）。
5. **プロトタイプ検証（GT ゲート）**: **case_01（GTあり）**必須＋case_05 で、masked-to-masked で `api_baseline_masked` と per-case 比較。fail-closed。2-3回実行。Anthropic Usage 増ゼロを Console 実測。
6. **ゴールデン検証**: 8ケース、GT/非GT分離ゲート、per-case fail-closed、median/worst、比較レポート。最小バッチランナー同梱。

## 5. Non-Scope

- FastAPI / GraphQL / Next.js の改修（無改修）。
- API版パイプライン（claude_image_generator・patcher 等）の削除・改変。
- 顧客向け公開・スケール・認証（用途B。サブスクを本番バックエンドに使うのは規約・スケール上不適）。
- 動画入力・JSアニメーション完全再現。
- 非GTケースの OCR/URL 取得によるテキスト忠実度計測（将来。当面は非GTは masked visual 主体と明記）。

## 6. Assumptions

- 用途は NonTurn 社内（低頻度・対話 or 小規模バッチ）。サブスク上限内で回る。
- Claude Code セッションのモデルは Opus 4.8 級（vision→コードに十分）。スキルは実行セッションのモデルを使う。
- **「Anthropic 従量課金ゼロ」を目標とする**（サブスクは無料でなく上限あり。gpt-image-2 は既定オフ＝完全外部費ゼロモード）。
- スクショの視認可否は**視認プローブで実証してから**スキルを作る（推測で 1600px に固定しない）。
- image_regions（マスク座標）は **Claude Code の視認（サブスク課金・Anthropic 従量API外）**が供給する（決定的 bbox 検出は将来の選択肢）。
- 既存 API版出力（`output/final_case_*` 等）を同マスク再評価に使える。新規 pip 依存は追加しない（perceptual-hash は Pillow/numpy で実装）。

## 7. Architecture Impact

- **新規**: `.claude/skills/replicate-site/` + `backend/scripts/replicate_prep.py` / `replicate_eval.py` / `replicate_baseline_masked.py`（同マスク baseline 生成）。既存 `app/services/replicator/` の純関数を import する薄いラッパ。
- **Backend アプリ本体**: 無改修（FastAPI/GraphQL/models/DB）。ただし eval CLI は `evaluation.evaluate` の `mask_regions` を**必ず**渡す（既存関数の引数を使うだけ・app 改変なし）。
- **Database / Auth / Storage / Infra**: 変更なし。出力 `output/<name>/`。生成課金は Claude Code サブスク（Anthropic 従量API不使用）。gpt-image-2 使用時のみ Higgsfield。
- **依存の向き**: scripts → app.services.replicator.（page_spec/evaluation/image_comparator）。逆依存なし。

## 8. UI Plan

UI 変更なし（Claude Code 内スキル）。「画面」は対話ログ（各反復の CFS・ラチェット採否・height_ratio を CLI が提示）。

## 9. API Plan

**Anthropic `client.messages.create` をスキル経路から排除**。生成は Claude Code セッションの推論（サブスク）。決定的CLI は Anthropic を呼ばない（ネットワークは gpt-image-2 使用時のみ、既定オフ）。
- 検証は「**スキル実走中に Anthropic Console の Usage が増えない**」の実測を主証拠とし、prep/eval の grep は必要条件の一部に格下げ（Codex C-3 / Opus C-3）。
- エラー処理: prep は入力欠如を明示エラー。eval はレンダリング失敗を CFS=0＋理由で返す（`EvaluationError` を握り CFS0 に）。スキルは各段の失敗を報告して停止。

## 10. Database Plan

スキーマ変更なし。

## 11. File-by-File Plan

| ファイル | 種別 | 目的 / 変更 | リスク |
|---|---|---|---|
| `backend/scripts/replicate_eval.py` | create | **ハーネスの心臓**。`--out <生成dir> --target <PNG> --regions <manifest or json> --source-html <opt> [--ratchet --best-dir <dir>] --json`。(1)image_regions を**常時マスク**して evaluate、(2)perceptual-hash backstop（各アセット vs target 対応領域が高一致→cheat_suspected→CFS無効）、(3)masked面積上限（>50%→無効）、(4)ratchet 判定（`_ratchet_ok` 相当・best原子更新）、(5)placeholder 全dir検出、(6)height_ratio 警告、(7)エラーCFS0。**Anthropic 非呼出**。 | high |
| `backend/scripts/replicate_baseline_masked.py` | create | 既存 API版出力（`output/final_case_*`）を、各ケースの image_regions で**同マスク再評価**し `docs/plan/agent-skill/api_baseline_masked.json`（per-case CFS/visual/text_f1/GT有無）を出力。**生成しない・Anthropic 非呼出・API費ゼロ**。 | medium |
| `backend/scripts/replicate_prep.py` | create | `--folder --out --band-max-px（プローブ決定） --assets crop\|gpt-image-2\|none(既定crop)`。PageSpec→`_spec.md`、バンド分割→`_bands/`、`_manifest.json`（**スキーマ確定**: version・target絶対パス・bands[]・image_regions（初期空・スキルが埋める）・allowed_assets・source_html有無・PageSpec要約）。**Anthropic 非呼出**。 | medium |
| `.claude/skills/replicate-site/SKILL.md` | create | ワークフロー: prep→`_bands/*`視認＋`_spec.md`読了→**image_regions を manifest に記入（自分の視認）**→`output/<name>/` 執筆（per-region切出しのみ・**target/バンド全面貼付け禁止**・テキスト一字一句・placeholder禁止・レスポンシブ最小）→`replicate_eval --ratchet`→**採否に機械追従**→停止（height_ratio≥0.9 かつ CFS 2連続非改善 or 目標）→最終報告。ハーネス思想を明記。 | high |
| `backend/scripts/replicate_batch.sh` | create | 複数フォルダを `claude -p "/replicate-site <folder>"` で順次処理（task_006 検証で必須）。 | low |
| `backend/tests/test_replicate_scripts.py` | create | prep/eval/baseline の決定的部分の単体テスト: バンド全域被覆・上限px、マスク適用でカンニング（原本貼付け）が高得点にならない、perceptual-hash が原本コピーを検出、ratchet 判定、placeholder全dir検出、エラーCFS0、API非呼出。Playwright は chromium guard。 | medium |
| `docs/plan/agent-skill/viewing-probe.md` | create | 視認プローブ結果（band-max-px 決定の根拠データ）。 | low |
| `docs/plan/agent-skill/replicate-comparison.md` | create | ゴールデン masked 比較（スキル vs api_baseline_masked vs baseline、GT分離、median/worst）。 | low |

## 12. Implementation Order

1. **task_001** ハーネス妥当化（`replicate_eval.py` マスク常時＋反ゲーミング＋決定的ラチェット＋CFS0＋placeholder＋height警告）＋ 単体テスト（**カンニングが高得点にならない**ことをテストで固定）。
2. **task_002** 同マスク baseline 生成（`replicate_baseline_masked.py` → `api_baseline_masked.json`）。**API費ゼロの決定的再計測**。
3. **task_003** 視認プローブ（band-max-px を 1600/2576 からデータ決定、`viewing-probe.md`）。
4. **task_004** プレップCLI（`replicate_prep.py`・manifest スキーマ確定）。
5. **task_005** SKILL.md（prep→視認→regions供給→執筆→eval機械追従→停止）。
6. **task_006** プロトタイプ検証（**GTあり case_01** 必須＋case_05、masked、per-case fail-closed、Anthropic Usage 増ゼロ実測）。
7. **task_007** ゴールデン8ケース検証（GT分離・per-case fail-closed・median/worst・比較レポート・batch）。

## 13. Verification Commands

リポジトリに存在するもののみ:
- `make check-all`（ruff + mypy(venv) + pytest + eslint。現状 green）
- `cd backend && venv/bin/python -m pytest tests/ -v`
- 新規CLI: `cd backend && venv/bin/python scripts/replicate_eval.py --out <dir> --target <PNG> --regions <manifest> --json` / `replicate_baseline_masked.py` / `replicate_prep.py --folder <入力> --out <出力>`
- スキル: Claude Code 内 `/replicate-site <folder>` または `claude -p "/replicate-site <folder>"`

## 14. Acceptance Criteria（fail-closed）

`acceptance-checks.json` に機械可読で定義。要点:
1. **反ゲーミング（最重要）**: 単体テストで「target/バンド画像を貼った生成物」が**マスク＋backstop により高CFSにならない**（cheat_suspected で無効化）ことを固定。
2. prep/eval/baseline が **Anthropic API 非呼出**（grep＋ネット遮断でも決定的処理が完走）。スキル実走中の **Anthropic Console Usage 増ゼロ**を実測（主証拠）。
3. 視認プローブでテキスト読取率・色ΔE が閾値を満たす band-max-px を採用（推測でなくデータ）。
4. 生成物に placeholder（生成dir全体で検出）が無く、`assets/` は per-region 実ファイル、単一アセットがページの一定割合超を覆わない。
5. **決定的ラチェット**: eval CLI が採否をコード判定し、CFS 低下候補・section floor 割れを**機械的に破棄**（テストで固定）。
6. **GT ゲート（case_01/02）**: masked visual と text_f1 の両方が per-case で `api_baseline_masked × 0.95` 以上（**fail-closed**）。
7. **非GT ゲート**: masked visual が per-case で `api_baseline_masked × 0.95` 以上（fail-closed）。
8. height_ratio ≥ 0.9（末尾欠落なし）。
9. ゴールデン8ケースを各**3回**実行し、median が per-case 閾値を満たす（worst も併記、エラーは CFS=0 算入）。**未達は fail**（原因記録は付帯物）。
10. `make check-all` green（新規テスト含む）。既存 app/ 無改変。

## 15. Repair Loop

1. 対象タスクの verify_commands（CLI 単体テスト → baseline → プローブ → スキル実走 → masked CFS）。
2. エラー / CFS低下 / cheat_suspected を捕捉。
3. task_id マッピング（eval不具合→task_001、baseline→task_002、視認→task_003、prep→task_004、生成品質→task_005 のスキル指示、比較未達→task_006/007）。
4. 該当 files_to_modify のみパッチ。
5. **ハーネス回帰ガード**: ゴールデン median が低下 or カンニング検出テストが破れたら直前変更を差し戻す。
6. 未達は fail として明示（fail-open にしない）。乖離時は本計画と task-list を先に更新。
