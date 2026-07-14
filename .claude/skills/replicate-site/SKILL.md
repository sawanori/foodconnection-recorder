---
name: replicate-site
description: 参照サイトのスクリーンショットから静的な複製初稿（index.html/styles.css/script.js）を、Anthropic 従量課金ゼロ（生成は Claude Code 自身の vision→コード）で制作する。決定的CLI（replicate_prep.py / replicate_eval.py）をハーネスとして使い、毎反復で masked CFS を実測し、採否は eval CLI のラチェット判定に機械追従する。トリガー: "/replicate-site <folder>"、「サイトを複製」「スクショから複製」「参照サイトの初稿を作って」「replicate site」。入力フォルダには target_screenshot.png（必須）と source.html（任意）が入っている前提。NOT for: 動画入力、JSアニメーション完全再現、顧客向け本番公開。
---

# replicate-site

## 目的

参照サイトの縦長スクリーンショットから、静的な複製初稿を制作する。生成（vision→コード）は
**このセッションの推論そのもの**が担う（Anthropic 従量課金 API を一切呼ばない）。決定的な前処理・
評価は `backend/scripts/` の CLI に委譲し、あなたは「視認 → image_regions 供給 → 執筆 → eval 機械追従」を回す。

このスキルは**ハーネス**である。あなたの仕事は「良さそう」と自己申告することではなく、
**毎反復で eval CLI に実測させ、その判定に機械的に従う**ことだ。

## ハーネス思想（絶対規律）

1. **毎反復で CFS を実測する。** 推測・印象で「完成した」「良くなった」と判断しない。必ず
   `replicate_eval.py` を実行し、返ってきた JSON の数値だけを根拠にする。
2. **採否は eval CLI のラチェット判定に機械追従する。** `adopted` フラグを**あなたが上書きしない**。
   `adopted: true` なら候補が best に採用済み、`adopted: false` なら候補は破棄され前版（best）が正典のまま。
   自分が「良い」と思っても `adopted: false` なら採用しない。best-dir の内容が常に最新の正典。
3. **cheat_suspected は即修正。** `cheat_suspected: true` が返ったら、それはカンニング（原本の貼付け・
   広域アセットでのマスク稼ぎ）を CLI が検出したということ。CFS は無効化（`null`）されている。
   原因（`cheat_reasons`）を読み、該当アセットを per-region の小切出しに置き換えてから再評価する。
4. **原本貼付けは絶対禁止（最重要）。** `target_screenshot.png` や `_bands/*.png`、ページ広域の crop を
   背景・img に貼ってはならない。これはカンニングであり、CLI が検出して fail 化する。使ってよいのは
   **image_regions で指定した写真/ロゴの領域だけを切り出した小アセット**のみ。
5. **推測で完成としない。** 停止は「数値ゲート充足」または「明示された plateau 条件」でのみ。
   `height_ratio < 0.9`（末尾セクション欠落）は**未完了**であり、完成報告してはならない。
6. **非捏造。** eval が error を返したら CFS=0 として扱う（成功に見せかけない）。テスト/評価の失敗は
   出力ごと報告する。

## 前提と入出力

- 入力フォルダ: `target_screenshot.png`（必須）、`source.html`（任意・あれば text_f1 が算出される GT ケース）。
- 決定的CLI は `backend/` から `venv/bin/python` で実行する（プロジェクト規約）。
- 出力: `output/<name>/`（`index.html` / `styles.css` / `script.js` と `assets/`）。
- band-max-px の既定は **2576**（視認プローブで実測決定済み・`docs/plan/agent-skill/viewing-probe.md`）。
  通常は既定のまま使う。

## ワークフロー

### (1) prep を実行する

入力フォルダから PageSpec・バンド分割・manifest を生成する。**Anthropic 非呼出**。

```bash
cd backend && venv/bin/python scripts/replicate_prep.py \
  --folder docs/eval/golden/inputs/case_05_ebisu_sushi \
  --out /tmp/prep_case05
```

- `--folder` 入力フォルダ、`--out` 出力先dir。
- `--band-max-px 2576`（既定・省略可）。
- `--assets crop|gpt-image-2|none`（既定 `crop`＝外部費ゼロ。`gpt-image-2` のときだけ Higgsfield を呼ぶ）。
  外部費を完全ゼロにするなら既定 `crop` のまま。

生成物: `<out>/_spec.md`、`<out>/_bands/band_NN.png`、`<out>/_manifest.json`。

### (2) バンドを順に視認し、_spec.md を読了する

- `<out>/_bands/band_00.png` から順に **Read で1枚ずつ視認**する。バンドは 40px オーバーラップで
  全域を被覆している。**オーバーラップ帯にまたがる要素を二度置かないよう注意**する。
- Read は 2576 バンドを約 1.27–1.29x 縮小して表示することがある。小さくて読めないテキストは
  無理に読み取らず、次の正典に従う。
- `<out>/_spec.md`（`PageSpec` の全 `text_inventory`・`design_colors`・フォント・見出し）を**読了**する。
- **視認はレイアウト・色・要素配置の把握が主目的。テキスト内容は `_spec.md` を正典とする**
  （バンド縮小での写経漏れを防ぐ）。微妙な色も `_spec.md` の色定義を優先する。

### (3) image_regions を自分の視認で manifest に記入する

写真・ロゴなど「切り出して再利用すべき画像領域」の bbox を、**あなたの視認**で決めて
`<out>/_manifest.json` の `image_regions` 配列に書き込む（prep 時点では空配列）。

各要素は `target_screenshot.png` のピクセル座標で `{"x": <int>, "y": <int>, "width": <int>, "height": <int>}`。
（eval CLI の region ローダはこの4キーを要求する。欠損キーの要素は無視される。）

- image_regions は eval が**常時マスク**する領域（原本貼付けを無力化する）であり、かつ per-region 切出しの
  範囲でもある。**総面積がページの 50% を超えると `cheat_suspected` になる**ので、写真/ロゴの実領域だけを
  過不足なく囲む。背景全体や広域を1つの region にしない。
- 画像のあるページで image_regions を空のままにしない（asset が空/貼付けの温床になる）。
- **暗い写真主体のセクション（フッター背景写真・料理/店内の暗い写真）を残さず image_regions にする（重要）。**
  マスクされた写真領域は採点から除外され、per-region 切出しで実写真を再現できる。逆にこれを region 化せず
  CSS の色/グラデで再現しようとすると、生ピクセル差が大きく残りそのセクションの visual が沈む（実測: 未指定だと
  フッター section が 47、指定して切出し配置すると 95 まで上がった同一ケースがある）。50% 上限内で写真の実輪郭に
  沿って足す（広域1枚マスクは cheat）。

### (4) output/<name>/ に執筆する

`output/<name>/index.html`・`styles.css`・`script.js` を書く。

厳守事項:
- **per-region 切出しのみ。** `assets/` に置くのは image_regions で囲んだ領域を
  `target_screenshot.png` から切り出した小画像だけ。切出しは自分で行い相対パスで参照する。
- **target/バンド画像の全面貼付けは絶対禁止（カンニング）。** `target_screenshot.png`・`_bands/*.png`・
  ページ広域 crop を背景や img に使わない。CLI が検出して fail 化する。
- **テキストは `_spec.md` の PageSpec を一字一句転記する。** 言い換え・要約・省略をしない
  （text_f1 と写経漏れに直結する）。
- **外部 placeholder 禁止。** picsum / unsplash / placeholder.com / 外部 http(s) 画像 / data: URI を使わない。
  画像はローカル相対パス（`assets/...`）のみ。eval が生成dir全体から URL を抽出して検出する。
- **レスポンシブは最小限**でよい（初稿）。まず縦の構造・セクション順・色・テキストを合わせる。
- **末尾セクションまで作る。** 長尺ページの末尾を落とすと `height_ratio` が下がり未完了になる。
- **描画幅は eval のビューポート幅（1366px）に合わせる（height_ratio の罠）。** eval は生成HTMLを**幅1366px**で
  レンダしてフルページ撮影し、その後 target 幅へ**等比縮小**して比較する。ページ本体を 1200px 等の狭い固定幅で
  組むと、1366 との差の分だけ縮小時に**高さも縮んで** `height_ratio` が不当に落ちる（末尾を作っていても下がる）。
  コンテンツを 1366px 幅いっぱいに描く（狭い固定幅にしない／必要なら全体を 1366 基準にスケール）。
  `height_ratio` が末尾を作り込んでも 0.9 未満なら、まずこの描画幅を疑う。

### (5) eval を実行する（ラチェット付き）

生成物を決定的に評価する。**Anthropic 非呼出**。マスク常時適用＋反ゲーミング backstop＋ラチェット。

```bash
cd backend && venv/bin/python scripts/replicate_eval.py \
  --out output/case_05 \
  --target docs/eval/golden/inputs/case_05_ebisu_sushi/target_screenshot.png \
  --regions output/case_05/_manifest.json \
  --ratchet --best-dir output/case_05_best \
  --json
```

- `--regions` には**あなたが image_regions を記入した manifest**（例では prep の manifest を output 側にコピー
  したもの、または prep の `<out>/_manifest.json` そのもの）を渡す。
- `--source-html <path>` は任意。GT ケース（`source.html` あり、例: case_01）では渡すと text_f1 が算出される。
  非GT（source.html なし、例: case_05）では省略する。
- `--ratchet --best-dir <dir>`: best（前版）と candidate（`--out`）を比較し、CLI が採否を判定して
  採用時のみ best を原子更新する。
- `--json`: 機械可読 JSON を stdout に出力。人間可読サマリは常に stderr。

### (6) eval CLI の判定に機械追従する

`--json` の payload から次のキーを読み、**機械的に**次の行動を決める（自己判断で覆さない）:

- `cheat_suspected: true` → **即修正**。`cfs` は `null`（無効）。`cheat_reasons` を読み、該当アセットを
  per-region の小切出しに差し替える／広すぎる image_regions を実領域まで縮める。修正後に再評価。
- ratchet モードの `adopted`:
  - `adopted: true` → 候補が best に採用された。best-dir が新しい正典。次の改善反復へ。
  - `adopted: false` → **候補を捨てて前版（best-dir）に戻す**。`reason` を読んで、次の候補で
    何を直すか決める（CFS 低下・section floor 割れ・cheat・error のいずれか）。あなたが採用してはいけない。
- `error != null` → レンダリング/評価が失敗（CFS=0 扱い）。原因を報告して修正（成功に見せかけない）。
- `warnings` に `height_ratio` や「末尾セクション 0.0」の警告があれば末尾を作り込む。
- `placeholders` が非空なら placeholder を除去する。

サマリ（stderr）にも `CFS / visual / text_f1 / asset / height_ratio / cheat / placeholders` が出る。
毎反復これを記録する。

### (7) 停止条件

次のいずれかで停止する（推測で早期完成しない）:

- **目標到達**: per-case の目標 CFS に達し `cheat_suspected: false` かつ `height_ratio ≥ 0.9`。
- **plateau**: `height_ratio ≥ 0.9` を満たし、かつ **CFS が2連続で非改善**（ratchet が2回連続 `adopted: false`、
  すなわち best が2反復更新されない）。

`height_ratio < 0.9` の間は**未完了**。plateau でも目標未達でも停止せず末尾セクションを作る。

### (8) 報告する

最終的に best-dir（採用済みの正典）について報告する:

- 最終 masked CFS と内訳（visual / text_f1(GTのみ) / asset / height_ratio）。
- 反復履歴（各反復の CFS と ratchet の adopted/reason、cheat の有無）。
- `cheat_suspected: false` であること、placeholder が無いこと、`height_ratio ≥ 0.9` であること。
- 各主張は eval の実出力（数値）で裏付ける。未検証・未達は**そのまま**明示する（fail をゼロと算入・fail-open にしない）。

## やってはいけないこと（要約）

- `target_screenshot.png` / `_bands/*.png` / ページ広域 crop の貼付け（= カンニング。CLI が fail 化）。
- eval を実行せずに「完成」「改善した」と報告する（推測での完成宣言）。
- `adopted: false` の候補を自己判断で採用する（ラチェットの上書き）。
- `cheat_suspected: true` を無視して次に進む。
- 外部 placeholder（picsum/unsplash 等）や data: 画像の使用。
- テキストの言い換え・要約（PageSpec を一字一句転記する）。
- `height_ratio < 0.9` のまま完成報告する。
- Anthropic 従量課金 API の呼び出し（生成はこのセッションの推論のみ・決定的処理は CLI）。
