"""Tests for the evaluation harness (evaluation.py).

合成フィクスチャで CFS 構成要素の正当性を検証する:
  - 視覚類似度: 同一画像 ≈ 100 / 色変化で低下（単調性）
  - テキスト F1: 同一→1.0 / 半分違い→中間 / 日本語で動作
  - asset_coverage: picsum→低 / ローカル参照→1.0
  - render_page: 小HTMLをレンダリングしてPNGを返す（chromium 未導入なら skip）
"""
import io
import os

import pytest
from PIL import Image

from app.services.replicator.evaluation import (
    EvaluationError,
    _apply_mask,
    _asset_coverage,
    _char_f1,
    _compare_sections,
    _extract_visible_text,
    _is_local_asset,
    evaluate,
    render_page,
)


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _chromium_available() -> bool:
    """chromium が起動できるかを判定（未導入環境では render 系を skip）。"""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:
        return False


CHROMIUM = _chromium_available()
requires_chromium = pytest.mark.skipif(
    not CHROMIUM, reason="chromium 未導入のため Playwright レンダリングをスキップ"
)


# ---------------------------------------------------------------------------
# 視覚類似度（セクション比較）
# ---------------------------------------------------------------------------

class TestVisualSimilarity:
    def test_identical_images_score_near_100(self):
        """同一画像同士は視覚類似度がほぼ 100 になる。"""
        img = Image.new("RGB", (200, 600), color=(120, 130, 140))
        # ノイズを与えて一様色によるショートカットを避ける
        for y in range(0, 600, 20):
            for x in range(0, 200, 20):
                img.putpixel((x, y), ((x + y) % 256, (x * 2) % 256, (y * 3) % 256))

        scores = _compare_sections(img.copy(), img.copy(), None, 6)
        assert len(scores) == 6
        assert all(s > 99.0 for s in scores), scores

    def test_color_change_lowers_score_monotonically(self):
        """色を変えると同一より低くなり、変化が大きいほど下がる（単調性）。"""
        base = Image.new("RGB", (200, 600), color=(50, 50, 50))

        same = _compare_sections(base.copy(), base.copy(), None, 6)
        mean_same = sum(same) / len(same)

        small = Image.new("RGB", (200, 600), color=(70, 70, 70))
        mean_small = sum(_compare_sections(base.copy(), small, None, 6)) / 6

        big = Image.new("RGB", (200, 600), color=(220, 220, 220))
        mean_big = sum(_compare_sections(base.copy(), big, None, 6)) / 6

        assert mean_same > mean_small > mean_big

    def test_section_boundaries_are_used(self):
        """境界指定時はそのセクション数（境界数+1）になる。"""
        img = Image.new("RGB", (100, 300), color=(10, 20, 30))
        scores = _compare_sections(img.copy(), img.copy(), [100, 200], 6)
        assert len(scores) == 3

    def test_missing_generated_band_scores_zero(self):
        """生成側の高さが足りない帯はスコア 0 になる。"""
        tgt = Image.new("RGB", (100, 600), color=(10, 20, 30))
        gen = Image.new("RGB", (100, 100), color=(10, 20, 30))  # 上端だけ存在
        scores = _compare_sections(gen, tgt, None, 6)
        assert len(scores) == 6
        # 最初の帯（0-100）は一致、それ以降は生成側が無く 0。
        assert scores[0] > 99.0
        assert scores[-1] == 0.0


# ---------------------------------------------------------------------------
# テキスト抽出 / F1
# ---------------------------------------------------------------------------

class TestTextF1:
    def test_identical_text_f1_is_1(self):
        assert _char_f1("hello world", "hello world") == pytest.approx(1.0)

    def test_half_different_text_is_intermediate(self):
        """半分違う文字列は 0 と 1 の中間値になる。"""
        f1 = _char_f1("abcdefgh", "abcdWXYZ")
        assert 0.0 < f1 < 1.0

    def test_completely_different_text_is_zero(self):
        assert _char_f1("aaaa", "bbbb") == 0.0

    def test_japanese_text_works(self):
        """日本語文字列で F1 が算出できる。"""
        assert _char_f1("こんにちは世界", "こんにちは世界") == pytest.approx(1.0)
        partial = _char_f1("こんにちは世界", "こんにちは日本")
        assert 0.0 < partial < 1.0

    def test_empty_both_is_1(self):
        assert _char_f1("", "") == 1.0

    def test_one_empty_is_0(self):
        assert _char_f1("abc", "") == 0.0

    def test_extract_visible_text_strips_tags_and_scripts(self):
        html = (
            "<html><head><style>.x{color:red}</style>"
            "<script>var a = 1;</script></head>"
            "<body><!-- comment --><h1>タイトル</h1><p>本文&amp;テキスト</p></body></html>"
        )
        text = _extract_visible_text(html)
        # スクリプト・スタイル・コメントは除去され、可視テキストのみ残る。
        assert "color" not in text
        assert "var" not in text
        assert "comment" not in text
        assert "タイトル" in text
        assert "本文&テキスト" in text  # エンティティが unescape され空白除去

    def test_extract_visible_text_unescapes_entities(self):
        assert _extract_visible_text("<p>&lt;tag&gt;</p>") == "<tag>"


# ---------------------------------------------------------------------------
# アセット被覆率
# ---------------------------------------------------------------------------

class TestAssetCoverage:
    def test_picsum_lowers_coverage(self):
        """picsum など外部プレースホルダは無効扱いで被覆率が下がる。"""
        html = '<img src="https://picsum.photos/200/300"><img src="./assets/a.png">'
        cov = _asset_coverage(html, "")
        assert cov == pytest.approx(0.5)

    def test_all_local_references_score_1(self):
        """ローカル相対参照のみなら 1.0。"""
        html = '<img src="./assets/a.png"><img src="assets/b.jpg">'
        css = "body { background: url('assets/bg.png'); }"
        cov = _asset_coverage(html, css)
        assert cov == pytest.approx(1.0)

    def test_no_images_score_1(self):
        """画像参照が 0 個なら 1.0。"""
        assert _asset_coverage("<p>text only</p>", "") == pytest.approx(1.0)

    def test_data_uri_is_invalid(self):
        """data: URI は無効扱い。"""
        html = '<img src="data:image/png;base64,AAAA"><img src="./assets/a.png">'
        assert _asset_coverage(html, "") == pytest.approx(0.5)

    def test_external_http_is_invalid(self):
        html = '<img src="https://cdn.example.com/logo.png">'
        assert _asset_coverage(html, "") == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# render_page / evaluate（chromium 必須）
# ---------------------------------------------------------------------------

class TestRenderPage:
    @requires_chromium
    @pytest.mark.asyncio
    async def test_render_page_returns_png(self, tmp_path):
        """小さなHTMLをレンダリングしてPNGバイト列が返る。"""
        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        (html_dir / "index.html").write_text(
            "<!doctype html><html><body style='margin:0'>"
            "<div style='width:300px;height:400px;background:#3355ff'>Hello</div>"
            "</body></html>",
            encoding="utf-8",
        )

        png = await render_page(str(html_dir), viewport_width=400)
        assert isinstance(png, (bytes, bytearray))
        img = Image.open(io.BytesIO(png))
        assert img.width == 400
        assert img.height > 0

    @requires_chromium
    @pytest.mark.asyncio
    async def test_render_page_missing_index_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            await render_page(str(tmp_path), viewport_width=400)

    @requires_chromium
    @pytest.mark.asyncio
    async def test_render_page_relative_path_renders_correctly(self, tmp_path, monkeypatch):
        """相対パスで呼んでも file:// URL が正しく組み立てられ、
        空白ページではなく実際のコンテンツがレンダリングされる回帰テスト。

        修正前は `file://{html_dir}/index.html` を相対パスのまま組み立てていたため
        net::ERR_INVALID_URL になり、goto失敗が「撮影は続行」に握りつぶされて
        1366x900 の空白ページを採点していた（実測 cfs 46.48 → 0.83）。
        """
        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        (html_dir / "index.html").write_text(
            "<!doctype html><html><body style='margin:0'>"
            "<div style='width:300px;height:400px;background:#3355ff'>Hello</div>"
            "</body></html>",
            encoding="utf-8",
        )

        # CWD を tmp_path に変え、html_dir を「gen」という相対パスで渡す。
        monkeypatch.chdir(tmp_path)
        png = await render_page("gen", viewport_width=400)

        assert isinstance(png, (bytes, bytearray))
        img = Image.open(io.BytesIO(png))
        assert img.width == 400
        # 空白ページなら背景色（白）一色になりがちだが、コンテンツの
        # 青色ブロック（#3355ff）が含まれていることを確認する。
        assert img.height > 0
        rgb_img = img.convert("RGB")
        found_blue_block = False
        for x in (0, 100, 299):
            for y in (0, 200, 399):
                if x < rgb_img.width and y < rgb_img.height:
                    if rgb_img.getpixel((x, y)) == (0x33, 0x55, 0xFF):
                        found_blue_block = True
        assert found_blue_block, "コンテンツの青色ブロックが見つからない（空白ページの疑い）"

    @requires_chromium
    @pytest.mark.asyncio
    async def test_render_page_missing_index_raises_not_blank_screenshot(self, tmp_path):
        """index.html が存在しないディレクトリでは例外になり、
        空白ページのスクリーンショットにフォールバックしない。
        """
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        with pytest.raises(FileNotFoundError):
            await render_page(str(empty_dir), viewport_width=400)

    @requires_chromium
    @pytest.mark.asyncio
    async def test_render_page_goto_hard_fail_raises_evaluation_error(self, tmp_path, monkeypatch):
        """goto が全戦略で失敗しページが実質未ロード（about:blank）のままの場合、
        空白ページを撮影せず EvaluationError を送出する（ハードフェイル検出）。
        """
        from playwright.async_api import Page

        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        (html_dir / "index.html").write_text(
            "<!doctype html><html><body>Hello</body></html>", encoding="utf-8"
        )

        async def _always_fail_goto(self, *args, **kwargs):
            raise Exception("simulated goto failure")

        monkeypatch.setattr(Page, "goto", _always_fail_goto)

        with pytest.raises(EvaluationError):
            await render_page(str(html_dir), viewport_width=400)


class TestEvaluate:
    @requires_chromium
    @pytest.mark.asyncio
    async def test_evaluate_identical_render_high_visual(self, tmp_path):
        """生成HTMLをレンダリングし、そのレンダリング結果を対象PNGにした場合、
        視覚類似度が高くなる（同一比較）。

        evaluate() は内部で config の EVAL_VIEWPORT_WIDTH でレンダリングするため、
        対象PNGも同じ幅でレンダリングしないと同一比較にならない。
        """
        from app.config import settings

        eval_w = settings.EVAL_VIEWPORT_WIDTH
        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        html = (
            "<!doctype html><html><body style='margin:0'>"
            "<div style='width:100%;height:800px;"
            "background:linear-gradient(#112233,#aabbcc)'>コンテンツ</div>"
            "</body></html>"
        )
        (html_dir / "index.html").write_text(html, encoding="utf-8")

        # 対象PNGは同じHTMLを evaluate と同じ幅でレンダリングした結果を使う。
        target_png = await render_page(str(html_dir), viewport_width=eval_w)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        result = await evaluate(
            generated_dir=str(html_dir),
            target_screenshot_path=str(target_path),
        )
        # GT(source_html) 無しなので text_f1 は None。
        assert result.text_f1 is None
        assert result.visual_overall > 95.0
        # 画像要素0 → asset_coverage 100。
        assert result.asset_coverage == pytest.approx(100.0)
        # CFS = 0.9*visual + 0.1*asset。
        assert result.cfs > 95.0

    @requires_chromium
    @pytest.mark.asyncio
    async def test_evaluate_with_source_html_computes_f1(self, tmp_path):
        """source.html があるとき text_f1 が算出される。"""
        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        from app.config import settings

        body = "<h1>会社概要</h1><p>私たちはWeb制作を行います</p>"
        html = f"<!doctype html><html><body style='margin:0'>{body}</body></html>"
        (html_dir / "index.html").write_text(html, encoding="utf-8")

        target_png = await render_page(str(html_dir), viewport_width=settings.EVAL_VIEWPORT_WIDTH)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        # source.html は生成物と同一テキスト → F1 高め。
        source_path = tmp_path / "source.html"
        source_path.write_text(html, encoding="utf-8")

        result = await evaluate(
            generated_dir=str(html_dir),
            target_screenshot_path=str(target_path),
            source_html_path=str(source_path),
        )
        assert result.text_f1 is not None
        assert result.text_f1 == pytest.approx(100.0)

    @requires_chromium
    @pytest.mark.asyncio
    async def test_evaluate_result_to_dict_roundtrip(self, tmp_path):
        """to_dict が全キーを含む。"""
        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        (html_dir / "index.html").write_text(
            "<!doctype html><html><body>x</body></html>", encoding="utf-8"
        )
        from app.config import settings

        target_png = await render_page(str(html_dir), viewport_width=settings.EVAL_VIEWPORT_WIDTH)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        result = await evaluate(
            generated_dir=str(html_dir),
            target_screenshot_path=str(target_path),
        )
        d = result.to_dict()
        for key in (
            "cfs",
            "visual_overall",
            "visual_sections",
            "text_f1",
            "asset_coverage",
            "height_ratio",
            "details",
        ):
            assert key in d


# ---------------------------------------------------------------------------
# task_008: アセット被覆率の実在チェック
# ---------------------------------------------------------------------------


class TestAssetCoverageExistenceCheck:
    def test_base_dir_none_keeps_legacy_behavior(self):
        """base_dir 省略時は従来どおりパス形式のみで判定する（実在チェック無し、
        後方互換）。"""
        html = '<img src="./assets/does_not_exist.png">'
        assert _asset_coverage(html, "") == pytest.approx(1.0)

    def test_existing_local_file_counts_as_valid(self, tmp_path):
        assets_dir = tmp_path / "assets"
        assets_dir.mkdir()
        (assets_dir / "a.png").write_bytes(b"fake png bytes")

        html = '<img src="assets/a.png">'
        cov = _asset_coverage(html, "", base_dir=str(tmp_path))
        assert cov == pytest.approx(1.0)

    def test_nonexistent_local_reference_does_not_count(self, tmp_path):
        """ローカル形式のパスでも実ファイルが存在しなければ無効扱いになる
        （task_008 の中核要件）。"""
        html = '<img src="assets/missing.png">'
        cov = _asset_coverage(html, "", base_dir=str(tmp_path))
        assert cov == pytest.approx(0.0)

    def test_mixed_existing_and_missing_references(self, tmp_path):
        assets_dir = tmp_path / "assets"
        assets_dir.mkdir()
        (assets_dir / "exists.png").write_bytes(b"data")

        html = '<img src="assets/exists.png"><img src="assets/missing.png">'
        cov = _asset_coverage(html, "", base_dir=str(tmp_path))
        assert cov == pytest.approx(0.5)

    def test_external_placeholder_still_invalid_regardless_of_base_dir(self, tmp_path):
        """picsum 等は base_dir があっても無効のまま（既存挙動を変えない）。"""
        html = '<img src="https://picsum.photos/200/300">'
        cov = _asset_coverage(html, "", base_dir=str(tmp_path))
        assert cov == pytest.approx(0.0)

    def test_query_string_is_stripped_before_existence_check(self, tmp_path):
        """クエリ文字列付き参照でもファイル本体の存在で判定する。"""
        assets_dir = tmp_path / "assets"
        assets_dir.mkdir()
        (assets_dir / "a.png").write_bytes(b"data")

        html = '<img src="assets/a.png?v=2">'
        cov = _asset_coverage(html, "", base_dir=str(tmp_path))
        assert cov == pytest.approx(1.0)

    def test_is_local_asset_direct_with_base_dir(self, tmp_path):
        (tmp_path / "logo.png").write_bytes(b"data")
        assert _is_local_asset("logo.png", base_dir=str(tmp_path)) is True
        assert _is_local_asset("missing.png", base_dir=str(tmp_path)) is False


# ---------------------------------------------------------------------------
# task_008: 画像領域マスク
# ---------------------------------------------------------------------------


class TestMaskRegions:
    def test_apply_mask_paints_neutral_gray_rectangle(self):
        img = Image.new("RGB", (200, 200), color=(10, 20, 30))
        masked = _apply_mask(img, [{"x": 0, "y": 0, "width": 50, "height": 50}])
        assert masked.getpixel((25, 25)) == (128, 128, 128)
        # 領域外は変更されない。
        assert masked.getpixel((150, 150)) == (10, 20, 30)

    def test_apply_mask_does_not_mutate_original(self):
        img = Image.new("RGB", (100, 100), color=(5, 5, 5))
        _apply_mask(img, [{"x": 0, "y": 0, "width": 50, "height": 50}])
        assert img.getpixel((10, 10)) == (5, 5, 5)

    def test_apply_mask_clamps_out_of_bounds_region(self):
        img = Image.new("RGB", (100, 100), color=(1, 1, 1))
        # 範囲外に大きくはみ出す矩形でも例外にならない。
        masked = _apply_mask(img, [{"x": 80, "y": 80, "width": 500, "height": 500}])
        assert masked.getpixel((90, 90)) == (128, 128, 128)

    def test_apply_mask_ignores_malformed_region(self):
        img = Image.new("RGB", (100, 100), color=(7, 7, 7))
        masked = _apply_mask(img, [{"x": "bad"}])
        assert masked.getpixel((10, 10)) == (7, 7, 7)

    @requires_chromium
    @pytest.mark.asyncio
    async def test_evaluate_mask_ignores_known_diff_region(self, tmp_path):
        """既知の差分領域（生成側だけ異なる色のブロック）をマスクすると、
        マスク無しより視覚類似度が高くなる（差分領域が比較から実質除外される）。
        """
        from app.config import settings

        eval_w = settings.EVAL_VIEWPORT_WIDTH

        gen_dir = tmp_path / "gen"
        gen_dir.mkdir()
        # 生成側は 0-100px の帯だけ対象と異なる色にする。
        gen_html = (
            "<!doctype html><html><body style='margin:0'>"
            "<div style='width:100%;height:100px;background:#ff0000'></div>"
            "<div style='width:100%;height:700px;background:#112233'></div>"
            "</body></html>"
        )
        (gen_dir / "index.html").write_text(gen_html, encoding="utf-8")

        tgt_html = (
            "<!doctype html><html><body style='margin:0'>"
            "<div style='width:100%;height:100px;background:#00ff00'></div>"
            "<div style='width:100%;height:700px;background:#112233'></div>"
            "</body></html>"
        )
        tgt_dir = tmp_path / "tgt"
        tgt_dir.mkdir()
        (tgt_dir / "index.html").write_text(tgt_html, encoding="utf-8")
        target_png = await render_page(str(tgt_dir), viewport_width=eval_w)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        result_unmasked = await evaluate(
            generated_dir=str(gen_dir), target_screenshot_path=str(target_path)
        )
        result_masked = await evaluate(
            generated_dir=str(gen_dir),
            target_screenshot_path=str(target_path),
            mask_regions=[{"x": 0, "y": 0, "width": eval_w, "height": 100}],
        )

        assert result_masked.visual_overall >= result_unmasked.visual_overall
        assert result_masked.details["mask_regions_applied"] == 1


# ---------------------------------------------------------------------------
# task_008: text_f1_inventory
# ---------------------------------------------------------------------------


class TestTextF1Inventory:
    @requires_chromium
    @pytest.mark.asyncio
    async def test_text_f1_inventory_is_computed_alongside_text_f1(self, tmp_path):
        """source_html があるとき、既存 text_f1 に加えて text_f1_inventory も
        算出される（既存 text_f1 の値は変更しない）。"""
        from app.config import settings

        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        body = "<h1>本日のランチ</h1><p>価格は1000円です</p>"
        html = f"<!doctype html><html><body style='margin:0'>{body}</body></html>"
        (html_dir / "index.html").write_text(html, encoding="utf-8")

        target_png = await render_page(str(html_dir), viewport_width=settings.EVAL_VIEWPORT_WIDTH)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        source_path = tmp_path / "source.html"
        source_path.write_text(html, encoding="utf-8")

        result = await evaluate(
            generated_dir=str(html_dir),
            target_screenshot_path=str(target_path),
            source_html_path=str(source_path),
        )

        assert result.text_f1 is not None
        assert result.text_f1_inventory is not None
        # 生成HTMLとsource.htmlが同一テキストのため、両方とも高スコア。
        assert result.text_f1_inventory == pytest.approx(100.0)

    @requires_chromium
    @pytest.mark.asyncio
    async def test_text_f1_inventory_is_none_without_source_html(self, tmp_path):
        from app.config import settings

        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        (html_dir / "index.html").write_text(
            "<!doctype html><html><body>x</body></html>", encoding="utf-8"
        )
        target_png = await render_page(str(html_dir), viewport_width=settings.EVAL_VIEWPORT_WIDTH)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        result = await evaluate(
            generated_dir=str(html_dir), target_screenshot_path=str(target_path)
        )
        assert result.text_f1_inventory is None

    @requires_chromium
    @pytest.mark.asyncio
    async def test_to_dict_includes_text_f1_inventory_key(self, tmp_path):
        from app.config import settings

        html_dir = tmp_path / "gen"
        html_dir.mkdir()
        (html_dir / "index.html").write_text(
            "<!doctype html><html><body>x</body></html>", encoding="utf-8"
        )
        target_png = await render_page(str(html_dir), viewport_width=settings.EVAL_VIEWPORT_WIDTH)
        target_path = tmp_path / "target.png"
        target_path.write_bytes(target_png)

        result = await evaluate(
            generated_dir=str(html_dir), target_screenshot_path=str(target_path)
        )
        assert "text_f1_inventory" in result.to_dict()


def test_chromium_status_reported():
    """chromium の有無を可視化（skip 判断の透明化。常にPASS）。"""
    # このテストは skip 対象の状況を明示するためのもの。
    assert isinstance(CHROMIUM, bool)
    if not CHROMIUM:
        print("chromium 未導入: render_page / evaluate テストは skip されます")
    else:
        print(f"chromium 利用可能: render 系テスト実行 (cwd={os.getcwd()})")
