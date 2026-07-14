# 敵対的レビュー記録: agent-skill 実装計画

**日付**: 2026-07-14
**レビュアー**: Codex（gpt-5系）＋ Claude Opus 4.8（サブエージェント）
**対象**: `docs/plan/agent-skill/{implementation-plan.md, task-list.json, acceptance-checks.json}`（v1）
**目的**: 実装前に致命的欠陥を洗い出し、計画を v2 に修正する。

---

## Codex レビュー所見と対応

| # | 重大度 | 所見（要約） | 根拠 | 対応（v2） |
|---|---|---|---|---|
| 1 | **Critical** | **CFS がゲーミング可能**。target_screenshot / _bands / 広域crop を背景に貼れば高CFS。asset_coverage は画像参照0でも1.0（`evaluation.py:511`、オーケストレーターが現物確認済み） | evaluation.py:494-512, task-list:13, checks:39 | **採用**。禁止参照リスト（target・_bands・元スクショ全体）を manifest に明記し、`replicate_eval.py` が生成物中の禁止参照を検出したら **CFS を無効化(fail)**。許可アセットのみホワイトリスト |
| 2 | **Critical** | **「skill平均CFS ≥ API版×0.95」が不公正**。API版は gpt-image-2+マスク、skillは既定crop。CFSの意味が経路で違う | evaluation.py:195(mask), final_eval_results.json | **採用**。比較は**同一アセット方針・同一マスク方針**で再計測した値のみ使用。API版 baseline を「crop相当・マスクなし」で再評価した基準を作り、それと比較 |
| 3 | **Critical** | **「APIコストゼロ」検証が生成本体を検証していない**。check_002 は grep と prep/eval のみ。Claude Code 生成は別認証。gpt-image-2 は Higgsfield 課金 | checks:15, assets.py:4 | **採用**。目標を「**Anthropic API 従量課金ゼロ**」に正確化（サブスクは無料でなく上限あり）。チェックを3分割: (a)prep/eval が Anthropic 非呼出（grep+ネット遮断）、(b)生成は Claude Code サブスク（明記・非「ゼロ」）、(c)完全ゼロ外部費モードは `--assets crop\|none` 固定で Higgsfield 非呼出 |
| 4 | High | Claude Code の縦長スクショ視認精度が未実証。check_003 は被覆/px のみ | checks:23, plan:70 | **採用**。task に「視認ベンチ」を追加: case_05 のバンドから Claude Code に構造インベントリを出させ、PageSpec/手動GTと照合 |
| 5 | High | **ラチェットが作文**。task_003 は SKILL.md 存在確認のみ。best保存・非改善破棄・regression防止が無い | task-list:96,121 | **採用**。決定的 `replicate_eval.py --ratchet --best-dir` を新設し、各反復の採否(CFS margin+section floor+rollback)を**機械的**に実行。SKILL.md はこれを呼ぶ |
| 6 | High | **合否が fail-open**。task_005「66.5を満たす**or**原因明記で完了」= 未達でも完了 | task-list:179 | **採用**。未達は **fail**。原因記録は成果物であって合格条件でない |
| 7 | High | PageSpec の効き目過大評価。GTは8件中2件のみ。残6件は text_f1=None→CFS=0.9visual+0.1asset | manifest.json, evaluation.py:291 | **採用**。GTあり/なしを**別集計**。非GTは text 忠実度を別ゲート（OCR/URL取得は将来。当面は visual 主体と明記） |
| 8 | High | case_05 閾値が甘い。計画は「73〜86」だが final は 86.3。67で通す | plan:54, final_eval_results.json | **採用**。**per-case** の API baseline を JSON から固定参照し、各ケース `skill ≥ api_same_policy×0.95` を必須 |
| 9 | Medium | 空assetsでも通る。build_assets は AnalysisResult 無しで空配列。画像0→asset 1.0 | assets.py:305, evaluation.py:511 | **採用**。#1と統合。最小画像領域数・参照率を定義。画像ありページで assets 空は fail |
| 10 | Medium | 非決定性設計不足。8ケース各1回平均のみ | task-list:175 | **採用**。各ケース **3回**実行、median+worst 記録、per-case floor |
| 11 | Medium | バッチ順序破綻。task_005で8ケース直列だがwrapperはtask_006 optional後続 | task-list:175,191 | **採用**。最小バッチランナーを**必須**化し task_005 の前に置く |
| 12 | Low | placeholder検出が狭い（index.htmlのpicsum/unsplashのみ） | checks:42 | **採用**。生成dir全体のURL抽出＋許可リスト（ローカルパス＋許可ドメイン）以外 fail |

## Codex「最も致命的な誤前提 Top3」
1. crop/target画像を使う skill CFS と API版 CFS を同一指標として比較できるという前提。
2. grep と APIキー未設定で、Claude Code 生成を含む「API費ゼロ」を証明できるという前提。
3. SKILL.md の指示だけで視認・反復・rollback・非決定性制御が担保されるという前提。

→ いずれも v2 で構造的に修正（#1,#5 の機械化、#2 の同条件比較、#3 のチェック分割）。

## Opus 4.8 レビュー所見（再実行・有効。Read 25回で現物確認）

Codex を追認しつつ、以下の**追加・深掘り**を提示（すべて file:line 根拠あり）:

- **[C-1 深掘り] マスクが scoring 経路で発動しない**: 原本貼付けを打ち消すはずの `mask_regions`（evaluation.py:226-230）は、本番scoring（run_eval.py:52-56, final_eval.py:79-83）で**渡されていない**。visual は `ImageComparator.compare` の生ピクセルL1（image_comparator.py:66-71）のみ。→ 原本貼付けが最適解になる。**マスクを常時適用すれば貼付けは無力化される**のが鍵。
- **[C-2 深掘り] bbox 座標源の不在**: マスクにも crop にも image_regions が要るが、`build_assets` は analysis.image_regions 無しで即 `return []`（assets.py:305）。API版は LLM 構造分析でこれを出す。スキルで「マスク使用 かつ Anthropic非呼出 かつ app無改修」を同時成立させる座標源が未定義。→ **座標は Claude Code 自身の視認(サブスク課金・Anthropic従量API外)で供給**すれば三立できる。
- **[H-1 深掘り] 決定的ラチェットの放棄**: API版の「regression採用0%」（final-report.md §4）は散文でなく `_ratchet_ok()`（replicator_runner.py:97-130）の**コード判定**の成果。計画はこの唯一効いた資産を LLM 自己申告に退化させている。→ **eval CLI に採否判定を機械実装**。
- **[H-2 新規] ゲート選択が最弱**: case_05 は source_html=null（GTなし）で CFS=0.9visual+0.1asset＝ほぼ生ピクセル、かつ8ケース最高(86.3)。**カンニングが最も効き・テキストを問われない**ケースをゲートに据えている。→ ゲートは **GTあり(case_01/02)必須**。
- **[H-3 新規] 平均閾値は質を区別しない**: 原本貼付けの「悪い達成」と丁寧な「良い未達」を平均CFSは分離不能。→ サブメトリクス分解（GTは text_f1 独立条件、非GTはマスク付きvisual）。
- **[H-5 新規] 1600px の根拠不在**: コードベースの実測 vision 境界は **2576px**（base_image_generator.py:392, MAX_TILE_LONG_EDGE）。計画の 1600px は出所不明。→ 着手前に**視認プローブ**で 1600 vs 2576 をデータ決定。
- **[M-1 新規] PageSpec 手写経への退行**: API版はプロンプト機械注入（base_image_generator.py:26-47, page_spec.to_prompt_block）。計画は「_spec.md を Read して手で写経」に変え、写経漏れで text_f1 悪化リスク。→ eval が text_f1 と写経漏れ箇所を返すループで支援。
- **[M-2 新規] height_ratio 崩壊の再発**: case_07 は末尾欠落で height_ratio 0.55・CFS 38.6（final-report.md §3）。スキルも長尺末尾を落とすと同崩壊。→ 停止条件に `height_ratio < 0.9 は未完了`。
- **[L-1 新規] 平均がエラーを隠す**: run_eval.py:128-135 は `"cfs" in r` でエラーケースを分母から除外→見かけ上振れ。→ 失敗は CFS=0 で最悪平均も併記。
- **[L-2 新規] 40pxオーバーラップの二重配置**: 人手結合で重複帯の要素を二度置くリスク。→ スキルに明記。

### Opus「最も致命的な誤前提 Top3」
1. 生ピクセル比較の下で CFS が品質を担保するという前提（マスク未適用のまま原本貼付けが最適解）。
2. prep/eval の API非呼出で「APIコストゼロ」を検証できるという前提（生成本体を検証していないトートロジー）。
3. ラチェットを SKILL.md の文章で担保できるという前提（唯一効いた決定的機構の放棄）。

---

## 統合結論（v2 設計の核心）

両レビューが同一の**構造的欠陥**を指す: **既存の評価ハーネス(CFS=生ピクセル比較)は「API版=gpt-image-2アセット+マスク+決定的ラチェット」を測るために作られており、そのままでは「スキル=切出し」経路の妥当なゲートにならない**（原本貼付けが最適解になる）。

したがって v2 は「SKILL.md を書く前に、まず**ハーネスをこの文脈で妥当化**する」ことを最優先タスクにする:

1. **マスク常時適用**: eval を「画像領域を必ずマスクして layout/text/構造を測る」方式に固定。原本貼付けは masked 領域では無力化される。bbox は **Claude Code 自身の視認（サブスク課金）が manifest に供給**（Anthropic 従量API を踏まない）。
2. **反ゲーミング backstop（決定的）**: 単一アセットがページの一定割合超を覆う／target と過度に画素一致する場合は `cheat_suspected` で CFS 無効化（perceptual-hash、LLM非依存）。
3. **公平な比較**: 既存 API版出力を**同じマスク方針で再評価**（生成不要・API費ゼロの決定的再計測）した per-case baseline と、masked-to-masked で比較。
4. **決定的ラチェット CLI**: `_ratchet_ok` 相当を eval CLI に実装し、best/candidate を原子的に選択。スキルは結果に機械追従。
5. **視認プローブ**を task 化（1600 vs 2576 をデータ決定）。
6. **fail-closed**・**GT/非GT分離ゲート**・**per-case 閾値**・**height_ratio 停止条件**・**エラーは CFS=0 算入**・**placeholder 全dir検出**。
7. **「APIコストゼロ」を「Anthropic 従量課金ゼロ」に正確化**し、サブスク使用・Higgsfield任意を別チェック。

---

## v2 への主要な設計変更（要約）
1. **ハーネスをコード化**: `replicate_eval.py` に (a)禁止参照ガード（CFS無効化）、(b)`--ratchet --best-dir` の機械的採否、を実装。ラチェットと反ゲーミングを SKILL.md の文章から**決定的スクリプトへ移す**。
2. **公平な比較基準**: API版出力を「crop相当・マスクなし」の同条件で再評価した per-case baseline を作り、それと比較。合否は per-case かつ fail-closed。
3. **コスト主張の正確化**: 「Anthropic 従量課金ゼロ」に限定。サブスク使用・Higgsfield 任意を別チェックに分離。
4. **視認の実証**: バンド→構造インベントリの視認ベンチを追加。
5. **非決定性**: 3回実行・median/worst・per-case floor。
6. **GT/非GT分離**、**placeholder全dir検出**、**バッチランナー必須化**。
