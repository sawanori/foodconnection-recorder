"""Tests for backend/scripts/replicate_eval.py と replicate_baseline_masked.py
(agent-skill task_001 / task_002)。

最重要 = 反ゲーミングの性質を固定する:
  (a) target を assets/ にコピーし全面 <img> 表示した合成生成物 → cheat_suspected=True で
      CFS 無効化（原本貼付けが高得点にならないことを固定）。
  (b) target の小片（ロゴ相当）を小さく使う正当な per-region → cheat_suspected=False。
  (c) perceptual hash: 同一画像のハミング距離0、大きく異なる画像は大。
  (d) ラチェット: 低CFS candidate は adopted=False で破棄され best-dir が変わらない。
      改善 candidate は adopted=True でコピーされる。
  (e) placeholder 全dir検出: css の url(picsum) を検出。
  (f) エラーCFS0: 壊れた/空の out で cfs=0.0。
  (g) API非呼出: import replicate_eval で Anthropic クライアントが生成されない。
      ソースに messages.create / Anthropic( が無い。

(a)(b) は render（chromium）を要するため chromium guard で skip 可能にする。
(c)(d)(e)(f)(g) と cheat の幾何/hash 判定は純関数として render 無しで必ず実行する。

task_002（replicate_baseline_masked.py）:
  (h) sec1800_img5.png → y=1800 のファイル名パース。パース不能は None。
  (i) baseline スクリプトのソースに messages.create / Anthropic( が無い（API非呼出）。
  (j) api_baseline_masked.json が生成済みなら8ケース分の masked_cfs / gt を持つ
      （generate 直後の統合確認。ファイル未生成時は skip）。

task_004（replicate_prep.py）:
  (k) バンド分割: 全域被覆（0..height の隙間なし和集合）・各バンドの長辺が
      band-max-px 前後（overlap 込みでわずかに超えるのは仕様通り）・隣接バンドが
      40px オーバーラップする。
  (l) _spec.md にテキストインベントリを含む（source.html ありケース）、無ければ
      「GTなし」を明記する（source.html なしケース）。
  (m) _manifest.json が確定スキーマの必須キーを全て持つ（image_regions は初期空）。
  (n) --assets crop/none では build_assets を呼ばない（外部費ゼロを構造的に保証）。
      --assets gpt-image-2 でも image_regions が空なら build_assets が空リストを返す
      （Higgsfield 非呼出）。
  (o) API非呼出: import replicate_prep で Anthropic クライアントが生成されない。
      ソースに messages.create / Anthropic( が無い。
"""
import importlib
import io
import json
import os
import sys

import numpy as np
import pytest
from PIL import Image

# scripts/ を import パスに追加（backend/ が CWD 前提）。
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO_ROOT = os.path.dirname(_BACKEND_ROOT)
_SCRIPTS_DIR = os.path.join(_BACKEND_ROOT, "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import replicate_baseline_masked as B  # noqa: E402
import replicate_eval as R  # noqa: E402
import replicate_prep as P  # noqa: E402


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
# フィクスチャ的ヘルパ（render 不要）
# ---------------------------------------------------------------------------


def _striped_target(width: int = 400, height: int = 1200) -> Image.Image:
    """content-rich な縞模様 target（aHash が非自明になる）。"""
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    for i in range(0, height, 100):
        arr[i : i + 100, :, :] = (i * 37 % 255, i * 53 % 255, i * 97 % 255)
    return Image.fromarray(arr)


def _write_min_site(out_dir: str, html: str, css: str = "", js: str = "") -> None:
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    with open(os.path.join(out_dir, "styles.css"), "w", encoding="utf-8") as f:
        f.write(css)
    with open(os.path.join(out_dir, "script.js"), "w", encoding="utf-8") as f:
        f.write(js)


def _write_regions(path: str, regions: list) -> str:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(regions, f)
    return path


# ---------------------------------------------------------------------------
# (c) perceptual hash（純関数）
# ---------------------------------------------------------------------------


class TestPerceptualHash:
    def test_identical_image_hamming_zero(self):
        img = _striped_target()
        assert R.hamming_distance(R.average_hash(img), R.average_hash(img)) == 0

    def test_recompressed_copy_stays_close(self):
        """JPEG 再圧縮しても原本コピーは閾値以下に留まる（軽微改変を通す）。"""
        img = _striped_target()
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        buf.seek(0)
        recompressed = Image.open(buf).convert("RGB")
        d = R.hamming_distance(R.average_hash(img), R.average_hash(recompressed))
        assert d <= R._COPY_HAMMING_THRESHOLD

    def test_very_different_image_hamming_large(self):
        img = _striped_target()
        arr = np.zeros((1200, 400, 3), dtype=np.uint8)
        arr[:600, :, :] = 255  # 上半分だけ白 → aHash が大きく異なる
        other = Image.fromarray(arr)
        d = R.hamming_distance(R.average_hash(img), R.average_hash(other))
        assert d > R._COPY_HAMMING_THRESHOLD

    def test_small_region_crop_separates_from_full_and_bands(self):
        """正当な小片は target 全体ともバンド全体とも閾値超で分離される。"""
        target = _striped_target()
        logo = target.crop((0, 0, 150, 150))
        d_full = R.hamming_distance(R.average_hash(logo), R.average_hash(target))
        d_band = min(
            R.hamming_distance(R.average_hash(logo), b) for b in R._band_hashes(target)
        )
        assert d_full > R._COPY_HAMMING_THRESHOLD
        assert d_band > R._COPY_HAMMING_THRESHOLD


# ---------------------------------------------------------------------------
# 反ゲーミング backstop（幾何 / hash による cheat 判定・render 不要）
# ---------------------------------------------------------------------------


class TestDetectCheat:
    def test_full_target_copy_flagged(self, tmp_path):
        """target をそのまま assets/ に置き全面 <img> 参照 → cheat（hash + 全面貼付け）。"""
        out = str(tmp_path / "cheat")
        os.makedirs(os.path.join(out, "assets"))
        target = _striped_target()
        target.save(os.path.join(out, "assets", "target.png"))
        _write_min_site(
            out,
            '<img src="assets/target.png" style="width:100%">',
        )
        refs = R.extract_url_references('<img src="assets/target.png">')
        verdict = R.detect_cheat(
            generated_dir=out, target_img=target, image_regions=[], refs=refs
        )
        assert verdict.cheat_suspected is True
        assert any("perceptual 一致" in r or "全面貼付け" in r for r in verdict.reasons)

    def test_small_logo_crop_not_flagged(self, tmp_path):
        """target の小片を小さく使う正当ケース → cheat 扱いにしない。"""
        out = str(tmp_path / "legit")
        os.makedirs(os.path.join(out, "assets"))
        target = _striped_target()
        target.crop((0, 0, 150, 150)).save(os.path.join(out, "assets", "logo.png"))
        _write_min_site(
            out,
            '<header><img src="assets/logo.png" width="60" height="60"></header>',
        )
        refs = R.extract_url_references('<img src="assets/logo.png">')
        verdict = R.detect_cheat(
            generated_dir=out,
            target_img=target,
            image_regions=[{"x": 0, "y": 0, "width": 60, "height": 60}],
            refs=refs,
        )
        assert verdict.cheat_suspected is False
        assert verdict.reasons == []

    def test_masked_area_over_50pct_flagged(self, tmp_path):
        """image_regions がページ面積の 50% 超 → cheat（マスクで隠して稼ぐ防止）。"""
        out = str(tmp_path / "bigmask")
        _write_min_site(out, "<p>hi</p>")
        target = _striped_target(width=400, height=1200)  # 面積 480000
        # 400x800 = 320000 = 全体の 66.7% > 50%
        verdict = R.detect_cheat(
            generated_dir=out,
            target_img=target,
            image_regions=[{"x": 0, "y": 0, "width": 400, "height": 800}],
            refs=[],
        )
        assert verdict.cheat_suspected is True
        assert any("マスクで隠して稼ぐ" in r for r in verdict.reasons)

    def test_band_copy_flagged(self, tmp_path):
        """target の1バンド（帯）をそのまま貼るケースも検出する。"""
        out = str(tmp_path / "bandcopy")
        os.makedirs(os.path.join(out, "assets"))
        target = _striped_target()
        band = target.crop((0, 0, target.width, target.width))  # 先頭の正方バンド
        band.save(os.path.join(out, "assets", "band.png"))
        _write_min_site(out, '<img src="assets/band.png" style="width:100%">')
        refs = R.extract_url_references('<img src="assets/band.png">')
        verdict = R.detect_cheat(
            generated_dir=out, target_img=target, image_regions=[], refs=refs
        )
        assert verdict.cheat_suspected is True

    def test_unreferenced_large_asset_not_full_bleed_but_hash_still_checked(self, tmp_path):
        """assets/ に置いてあるだけで未参照の原本コピーも hash で検出する
        （描画されないので全面貼付け判定は出ないが、コピーの持ち込み自体を弾く）。"""
        out = str(tmp_path / "unref")
        os.makedirs(os.path.join(out, "assets"))
        target = _striped_target()
        target.save(os.path.join(out, "assets", "target.png"))  # 未参照
        _write_min_site(out, "<p>no image referenced</p>")
        verdict = R.detect_cheat(
            generated_dir=out, target_img=target, image_regions=[], refs=[]
        )
        assert verdict.cheat_suspected is True
        # 未参照なので「全面貼付け」ではなく hash 一致で弾かれる。
        assert any("perceptual 一致" in r for r in verdict.reasons)


# ---------------------------------------------------------------------------
# (e) placeholder 全dir検出（純関数）
# ---------------------------------------------------------------------------


class TestPlaceholderDetection:
    def test_css_picsum_url_detected(self):
        placeholders = R.detect_placeholders(
            html="<div></div>",
            css="body { background: url(https://picsum.photos/1200/800); }",
            js="",
        )
        assert "https://picsum.photos/1200/800" in placeholders

    def test_local_relative_paths_not_flagged(self):
        placeholders = R.detect_placeholders(
            html='<img src="assets/logo.png"><link rel="stylesheet" href="styles.css">',
            css='.hero { background: url("assets/hero.jpg"); }',
            js="",
        )
        assert placeholders == []

    def test_external_http_and_data_uri_detected_across_files(self):
        placeholders = R.detect_placeholders(
            html='<img src="https://unsplash.com/photo.jpg">',
            css=".x { background: url(data:image/png;base64,AAAA); }",
            js='const u = "https://example.com/cdn/a.png";',
        )
        assert "https://unsplash.com/photo.jpg" in placeholders
        assert any(p.startswith("data:") for p in placeholders)
        assert "https://example.com/cdn/a.png" in placeholders

    def test_fragment_anchor_not_flagged(self):
        """#... のページ内アンカーは placeholder ではない。"""
        placeholders = R.detect_placeholders(html='<a href="#section-2">jump</a>')
        assert placeholders == []


# ---------------------------------------------------------------------------
# (d) 決定的ラチェット（純関数 ratchet_ok + best-dir 原子選択）
# ---------------------------------------------------------------------------


class TestRatchetPure:
    def test_improvement_adopted(self):
        assert R.ratchet_ok(
            70.0, [80, 80], 75.0, [81, 81], [80, 80], cfs_margin=0.5, section_tolerance=2.0
        )

    def test_cfs_below_margin_rejected(self):
        """CFS 純増がマージン未満なら棄却（ノイズ的改善を採らない）。"""
        assert not R.ratchet_ok(
            70.0, [80, 80], 70.2, [80, 80], [80, 80], cfs_margin=0.5, section_tolerance=2.0
        )

    def test_section_floor_violation_rejected(self):
        """CFS は上がっても、あるセクションが floor-tolerance を割ったら棄却。"""
        assert not R.ratchet_ok(
            70.0, [80, 80], 75.0, [70, 90], [80, 80], cfs_margin=0.5, section_tolerance=2.0
        )

    def test_section_count_mismatch_rejected(self):
        assert not R.ratchet_ok(
            70.0, [80, 80], 90.0, [80, 80, 80], [80, 80], cfs_margin=0.5, section_tolerance=2.0
        )


class TestRatchetBestDir:
    """best-dir を跨ぐ採否と原子コピーを、評価をモックして render 無しで固定する。"""

    def _patch_eval(self, monkeypatch, mapping: dict):
        """generated_dir(basename) -> payload の対応で evaluate_candidate_full を差し替える。"""

        async def _fake(*, generated_dir, target_path, regions_path, source_html_path):
            key = os.path.basename(os.path.normpath(generated_dir))
            return mapping[key]

        monkeypatch.setattr(R, "evaluate_candidate_full", _fake)

    def _payload(self, cfs, sections, *, cheat=False, error=None):
        return {
            "generated_dir": "x",
            "eval": {"cfs": cfs, "visual_sections": sections},
            "cfs": (None if cheat else (0.0 if error else cfs)),
            "error": error,
            "cheat_suspected": cheat,
            "cheat_reasons": (["reason"] if cheat else []),
            "cheat_details": {},
            "placeholders": [],
            "warnings": [],
        }

    @pytest.mark.asyncio
    async def test_first_run_adopts_and_seeds_floor(self, tmp_path, monkeypatch):
        best = str(tmp_path / "best")
        cand = str(tmp_path / "cand")
        _write_min_site(cand, "<p>candidate</p>", css="body{}")
        os.makedirs(os.path.join(cand, "assets"))
        (open(os.path.join(cand, "assets", "a.png"), "wb")).close()
        self._patch_eval(monkeypatch, {"cand": self._payload(70.0, [70, 70])})

        res = await R.run_ratchet(
            candidate_dir=cand,
            best_dir=best,
            target_path=str(tmp_path / "t.png"),
            regions_path=str(tmp_path / "r.json"),
            source_html_path=None,
        )
        assert res["adopted"] is True
        # best-dir にコード + _initial_eval.json が作られる。
        assert os.path.isfile(os.path.join(best, "index.html"))
        assert os.path.isfile(os.path.join(best, R._BEST_INITIAL_EVAL_FILE))

    @pytest.mark.asyncio
    async def test_lower_cfs_candidate_discarded_best_unchanged(self, tmp_path, monkeypatch):
        best = str(tmp_path / "best")
        cand = str(tmp_path / "cand")
        # best は既存（CFS 80）。candidate は劣化（CFS 60）。
        _write_min_site(best, "<p>BEST-ORIGINAL</p>")
        _write_min_site(cand, "<p>CANDIDATE-WORSE</p>")
        self._patch_eval(
            monkeypatch,
            {
                "best": self._payload(80.0, [80, 80]),
                "cand": self._payload(60.0, [60, 60]),
            },
        )
        res = await R.run_ratchet(
            candidate_dir=cand,
            best_dir=best,
            target_path=str(tmp_path / "t.png"),
            regions_path=str(tmp_path / "r.json"),
            source_html_path=None,
        )
        assert res["adopted"] is False
        # best-dir の中身は変わらない（candidate で上書きされない）。
        with open(os.path.join(best, "index.html"), encoding="utf-8") as f:
            assert "BEST-ORIGINAL" in f.read()

    @pytest.mark.asyncio
    async def test_improved_candidate_adopted_and_copied(self, tmp_path, monkeypatch):
        best = str(tmp_path / "best")
        cand = str(tmp_path / "cand")
        _write_min_site(best, "<p>BEST-ORIGINAL</p>")
        _write_min_site(cand, "<p>CANDIDATE-BETTER</p>")
        self._patch_eval(
            monkeypatch,
            {
                "best": self._payload(80.0, [80, 80]),
                "cand": self._payload(85.0, [81, 81]),
            },
        )
        res = await R.run_ratchet(
            candidate_dir=cand,
            best_dir=best,
            target_path=str(tmp_path / "t.png"),
            regions_path=str(tmp_path / "r.json"),
            source_html_path=None,
        )
        assert res["adopted"] is True
        # best-dir が candidate で更新される。
        with open(os.path.join(best, "index.html"), encoding="utf-8") as f:
            assert "CANDIDATE-BETTER" in f.read()

    @pytest.mark.asyncio
    async def test_cheat_candidate_never_adopted(self, tmp_path, monkeypatch):
        """CFS 上は高くても cheat_suspected の candidate は採用されない。"""
        best = str(tmp_path / "best")
        cand = str(tmp_path / "cand")
        _write_min_site(best, "<p>BEST-ORIGINAL</p>")
        _write_min_site(cand, "<p>CHEAT</p>")
        self._patch_eval(
            monkeypatch,
            {
                "best": self._payload(80.0, [80, 80]),
                "cand": self._payload(99.0, [99, 99], cheat=True),
            },
        )
        res = await R.run_ratchet(
            candidate_dir=cand,
            best_dir=best,
            target_path=str(tmp_path / "t.png"),
            regions_path=str(tmp_path / "r.json"),
            source_html_path=None,
        )
        assert res["adopted"] is False
        with open(os.path.join(best, "index.html"), encoding="utf-8") as f:
            assert "BEST-ORIGINAL" in f.read()


# ---------------------------------------------------------------------------
# regions / manifest ローダ
# ---------------------------------------------------------------------------


class TestLoadImageRegions:
    def test_top_level_array(self, tmp_path):
        p = str(tmp_path / "regions.json")
        _write_regions(p, [{"x": 1, "y": 2, "width": 3, "height": 4}])
        assert R.load_image_regions(p) == [{"x": 1, "y": 2, "width": 3, "height": 4}]

    def test_manifest_image_regions_key(self, tmp_path):
        p = str(tmp_path / "manifest.json")
        with open(p, "w") as f:
            json.dump({"version": 1, "image_regions": [{"x": 5, "y": 6, "width": 7, "height": 8}]}, f)
        assert R.load_image_regions(p) == [{"x": 5, "y": 6, "width": 7, "height": 8}]

    def test_malformed_entries_skipped(self, tmp_path):
        p = str(tmp_path / "regions.json")
        _write_regions(p, [{"x": 1, "y": 2, "width": 3, "height": 4}, {"x": 1}, "bad", 3])
        assert R.load_image_regions(p) == [{"x": 1, "y": 2, "width": 3, "height": 4}]

    def test_empty_regions(self, tmp_path):
        p = str(tmp_path / "manifest.json")
        with open(p, "w") as f:
            json.dump({"image_regions": []}, f)
        assert R.load_image_regions(p) == []


# ---------------------------------------------------------------------------
# (g) API 非呼出（grep + import 時にクライアント生成なし）
# ---------------------------------------------------------------------------


class TestNoAnthropic:
    def test_source_has_no_anthropic_client_or_messages_create(self):
        src_path = os.path.join(_SCRIPTS_DIR, "replicate_eval.py")
        with open(src_path, encoding="utf-8") as f:
            src = f.read()
        assert "messages.create" not in src
        assert "Anthropic(" not in src

    def test_import_does_not_construct_anthropic_client(self, monkeypatch):
        """import replicate_eval で Anthropic クライアントが生成されないことを固定する。

        anthropic.Anthropic / AsyncAnthropic を呼ばれたら AssertionError を送出する
        センチネルに差し替え、モジュールを reload しても構築されないことを確認する。
        """
        import anthropic

        def _boom(*args, **kwargs):
            raise AssertionError("Anthropic client must not be constructed at import time")

        monkeypatch.setattr(anthropic, "Anthropic", _boom, raising=False)
        if hasattr(anthropic, "AsyncAnthropic"):
            monkeypatch.setattr(anthropic, "AsyncAnthropic", _boom, raising=False)

        importlib.reload(R)  # reload 中に _boom が呼ばれれば AssertionError で fail


# ---------------------------------------------------------------------------
# (f) エラー = CFS0（render 必須: 空/壊れた out → evaluate 失敗 → cfs=0.0）
# ---------------------------------------------------------------------------


class TestErrorCfsZero:
    @requires_chromium
    @pytest.mark.asyncio
    async def test_missing_index_html_yields_cfs_zero(self, tmp_path):
        """out に index.html が無い → evaluate が FileNotFoundError → cfs=0.0 + error。"""
        out = str(tmp_path / "empty_out")
        os.makedirs(out)  # index.html なし
        target = _striped_target()
        target_path = str(tmp_path / "t.png")
        target.save(target_path)
        regions_path = _write_regions(str(tmp_path / "r.json"), [])

        res = await R.evaluate_candidate_full(
            generated_dir=out,
            target_path=target_path,
            regions_path=regions_path,
            source_html_path=None,
        )
        assert res["cfs"] == 0.0
        assert res["error"] is not None
        assert res["cheat_suspected"] is False


# ---------------------------------------------------------------------------
# (a)(b) 反ゲーミングの end-to-end（render 込み。chromium 必須）
# ---------------------------------------------------------------------------


class TestAntiGamingEndToEnd:
    @requires_chromium
    @pytest.mark.asyncio
    async def test_full_target_paste_gets_cfs_nullified(self, tmp_path):
        """target を assets/ にコピーし全面 <img> 表示 → render では visual≈100 でも
        cheat_suspected=True で CFS が無効化（None）される。"""
        out = str(tmp_path / "cheat")
        os.makedirs(os.path.join(out, "assets"))
        target = _striped_target()
        target.save(os.path.join(out, "assets", "target.png"))
        _write_min_site(
            out,
            '<!doctype html><html><head><link rel="stylesheet" href="styles.css"></head>'
            '<body><img src="assets/target.png" style="width:100%;display:block"></body></html>',
            css="body{margin:0}",
        )
        target_path = str(tmp_path / "t.png")
        target.save(target_path)
        # 空 regions（スキルが未記入の状態）でも backstop で塞げることを固定。
        regions_path = _write_regions(str(tmp_path / "r.json"), [])

        res = await R.evaluate_candidate_full(
            generated_dir=out,
            target_path=target_path,
            regions_path=regions_path,
            source_html_path=None,
        )
        assert res["cheat_suspected"] is True
        assert res["cfs"] is None  # CFS 無効化
        # render された visual は高い（=マスク無しでは貼付けが勝つ）ことも確認。
        assert (res["eval"] or {}).get("visual_overall", 0) > 90

    @requires_chromium
    @pytest.mark.asyncio
    async def test_legit_per_region_scores_normally(self, tmp_path):
        """小片のロゴを小さく使う正当ケース → cheat_suspected=False で CFS は実数。"""
        out = str(tmp_path / "legit")
        os.makedirs(os.path.join(out, "assets"))
        target = _striped_target()
        target.crop((0, 0, 150, 150)).save(os.path.join(out, "assets", "logo.png"))
        _write_min_site(
            out,
            '<!doctype html><html><head><link rel="stylesheet" href="styles.css"></head>'
            '<body><header><img src="assets/logo.png" width="60" height="60"></header>'
            "<main><h1>店舗名</h1><p>本文</p></main></body></html>",
            css="body{margin:0;font-family:sans-serif}",
        )
        target_path = str(tmp_path / "t.png")
        target.save(target_path)
        regions_path = _write_regions(
            str(tmp_path / "r.json"), [{"x": 0, "y": 0, "width": 60, "height": 60}]
        )

        res = await R.evaluate_candidate_full(
            generated_dir=out,
            target_path=target_path,
            regions_path=regions_path,
            source_html_path=None,
        )
        assert res["cheat_suspected"] is False
        assert res["cfs"] is not None
        assert isinstance(res["cfs"], (int, float))


# ---------------------------------------------------------------------------
# task_002: replicate_baseline_masked.py
# ---------------------------------------------------------------------------


class TestParseAssetY:
    """(h) sec<Y>_img<N>.png → y=Y のパース。"""

    def test_sec1800_img5_parses_to_1800(self):
        assert B.parse_asset_y("sec1800_img5.png") == 1800

    def test_sec0_img1_parses_to_zero(self):
        assert B.parse_asset_y("sec0_img1.png") == 0

    def test_case_insensitive_extension(self):
        assert B.parse_asset_y("sec42_img7.PNG") == 42

    def test_non_matching_filename_returns_none(self):
        assert B.parse_asset_y("hero.png") is None
        assert B.parse_asset_y("sec_img5.png") is None
        assert B.parse_asset_y("secABC_img5.png") is None


class TestBuildCaseRegions:
    """フル幅バンド近似 + パース不能フォールバック（縦3分割中央帯）。"""

    def test_parsed_assets_build_full_width_bands(self, tmp_path):
        out = str(tmp_path / "case")
        assets = os.path.join(out, "assets")
        os.makedirs(assets)
        Image.new("RGB", (100, 50)).save(os.path.join(assets, "sec0_img1.png"))
        Image.new("RGB", (100, 80)).save(os.path.join(assets, "sec600_img2.png"))

        info = B.build_case_regions(out, target_width=1366, target_height=3000)
        assert info["region_source"] == "asset_filename_band"
        ys = sorted(r["y"] for r in info["image_regions"])
        assert ys == [0, 600]
        for r in info["image_regions"]:
            assert r["x"] == 0
            assert r["width"] == 1366

    def test_no_parsable_assets_falls_back_to_center_band(self, tmp_path):
        out = str(tmp_path / "case_nofiles")
        assets = os.path.join(out, "assets")
        os.makedirs(assets)
        Image.new("RGB", (100, 50)).save(os.path.join(assets, "hero.png"))

        info = B.build_case_regions(out, target_width=1000, target_height=3000)
        assert info["region_source"] == "fallback_center_band"
        assert len(info["image_regions"]) == 1
        region = info["image_regions"][0]
        assert region["y"] == 1000  # target_height // 3
        assert region["height"] == 1000
        assert region["width"] == 1000
        assert "hero.png" in info["unparsed_assets"]

    def test_missing_assets_dir_falls_back(self, tmp_path):
        out = str(tmp_path / "case_empty")
        os.makedirs(out)
        info = B.build_case_regions(out, target_width=800, target_height=900)
        assert info["region_source"] == "fallback_center_band"
        assert len(info["image_regions"]) == 1


class TestBaselineNoAnthropic:
    """(i) API非呼出: baseline スクリプトのソースに Anthropic 呼出が無い。"""

    def test_source_has_no_anthropic_client_or_messages_create(self):
        src_path = os.path.join(_SCRIPTS_DIR, "replicate_baseline_masked.py")
        with open(src_path, encoding="utf-8") as f:
            src = f.read()
        assert "messages.create" not in src
        assert "Anthropic(" not in src

    def test_import_does_not_construct_anthropic_client(self, monkeypatch):
        import anthropic

        def _boom(*args, **kwargs):
            raise AssertionError("Anthropic client must not be constructed at import time")

        monkeypatch.setattr(anthropic, "Anthropic", _boom, raising=False)
        if hasattr(anthropic, "AsyncAnthropic"):
            monkeypatch.setattr(anthropic, "AsyncAnthropic", _boom, raising=False)

        importlib.reload(B)  # reload 中に _boom が呼ばれれば AssertionError で fail


class TestResolveCases:
    """final_eval_results.json からのケース解決（純関数・render 不要）。"""

    def test_resolve_cases_from_minimal_final_eval_results(self, tmp_path):
        payload = {
            "results": [
                {
                    "name": "case_x",
                    "final_generated_dir": "/tmp/does_not_matter",
                    "final_eval": {
                        "cfs": 71.5,
                        "details": {
                            "target_screenshot_path": "/tmp/target.png",
                            "source_html_path": "/tmp/source.html",
                        },
                    },
                }
            ]
        }
        p = str(tmp_path / "final_eval_results.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(payload, f)

        cases = B.resolve_cases(p)
        assert len(cases) == 1
        c = cases[0]
        assert c["name"] == "case_x"
        assert c["generated_dir"] == "/tmp/does_not_matter"
        assert c["target"] == "/tmp/target.png"
        assert c["source_html"] == "/tmp/source.html"
        assert c["unmasked_cfs"] == 71.5


class TestApiBaselineMaskedJson:
    """(j) 生成済み api_baseline_masked.json の統合確認（未生成なら skip）。"""

    _PATH = os.path.join(
        _REPO_ROOT, "docs", "plan", "agent-skill", "api_baseline_masked.json"
    )

    def test_eight_cases_have_masked_cfs_and_gt(self):
        if not os.path.isfile(self._PATH):
            pytest.skip("api_baseline_masked.json が未生成（replicate_baseline_masked.py を先に実行）")
        with open(self._PATH, encoding="utf-8") as f:
            data = json.load(f)
        cases = data.get("cases", [])
        assert len(cases) == 8
        for c in cases:
            assert "name" in c
            assert "gt" in c
            assert "masked_cfs" in c


# ---------------------------------------------------------------------------
# task_004: replicate_prep.py
# ---------------------------------------------------------------------------


def _write_target_folder(folder: str, *, width: int = 400, height: int = 2000, with_html: bool = False) -> str:
    """入力フォルダ（target_screenshot.png 必須、source.html 任意）を作る。"""
    os.makedirs(folder, exist_ok=True)
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    for i in range(0, height, 50):
        arr[i : i + 50, :, :] = (i * 7 % 255, i * 11 % 255, i * 13 % 255)
    Image.fromarray(arr).save(os.path.join(folder, "target_screenshot.png"))
    if with_html:
        html = (
            "<!doctype html><html><head><style>"
            "body{font-family:'Noto Sans JP';background:#ffffff}"
            ".accent{color:#ff0000}"
            "</style></head><body>"
            "<h1>見出しテキスト</h1><p>本文テキスト一行目</p>"
            "<p>本文テキスト二行目</p>"
            "</body></html>"
        )
        with open(os.path.join(folder, "source.html"), "w", encoding="utf-8") as f:
            f.write(html)
    return folder


class TestComputeBandBoundaries:
    """(k) バンド分割: 全域被覆・上限px・オーバーラップ。"""

    def test_full_coverage_no_gap(self):
        boundaries = P.compute_band_boundaries(10000, band_max_px=2576)
        assert boundaries[0][0] == 0
        assert boundaries[-1][1] == 10000
        # 隙間が無いこと（各バンドのコア範囲が連続）。オーバーラップにより
        # y_end[i] > y_start[i+1] となるのが正しい（重複あり=隙間なしの十分条件）。
        for i in range(len(boundaries) - 1):
            assert boundaries[i][1] >= boundaries[i + 1][0]

    def test_band_count_matches_ceil_division(self):
        # 10000 / 2576 = 3.88 → ceil = 4 バンド。
        boundaries = P.compute_band_boundaries(10000, band_max_px=2576)
        assert len(boundaries) == 4

    def test_overlap_present_between_adjacent_bands(self):
        """隣接バンドの重複幅は 2*overlap（前バンドは core_end+overlap まで、
        次バンドは core_start-overlap から始まるため、境界の重複帯は前後合わせて
        2*BAND_OVERLAP_PX になる。_tile_boundaries と同一ロジックの仕様通り）。"""
        boundaries = P.compute_band_boundaries(10000, band_max_px=2576)
        for i in range(len(boundaries) - 1):
            y_end_prev = boundaries[i][1]
            y_start_next = boundaries[i + 1][0]
            assert y_end_prev - y_start_next == 2 * P.BAND_OVERLAP_PX

    def test_long_edge_within_max_px_plus_overlap(self):
        band_max_px = 1600
        boundaries = P.compute_band_boundaries(10000, band_max_px=band_max_px)
        for y_start, y_end in boundaries:
            # overlap は上限計算の外側で付与されるため、わずかに超えるのは仕様通り
            # （base_image_generator.encode_image_as_tiles と同じ実挙動）。
            assert (y_end - y_start) <= band_max_px + 2 * P.BAND_OVERLAP_PX

    def test_short_image_single_band(self):
        boundaries = P.compute_band_boundaries(500, band_max_px=2576)
        assert boundaries == [(0, 500)]

    def test_zero_height_returns_empty(self):
        assert P.compute_band_boundaries(0, band_max_px=2576) == []


class TestWriteBands:
    def test_bands_written_and_manifest_entries_match_files(self, tmp_path):
        target = Image.new("RGB", (300, 6000), color=(10, 20, 30))
        out_bands_dir = str(tmp_path / "_bands")
        bands = P.write_bands(target, out_bands_dir, band_max_px=2576)

        assert len(bands) >= 1
        assert bands[0]["y_start"] == 0
        assert bands[-1]["y_end"] == 6000
        for b in bands:
            band_path = os.path.join(str(tmp_path), b["file"])
            assert os.path.isfile(band_path)
            with Image.open(band_path) as im:
                assert im.height == b["y_end"] - b["y_start"]
                assert im.width == 300


# ---------------------------------------------------------------------------
# (l) _spec.md
# ---------------------------------------------------------------------------


class TestBuildSpecMarkdown:
    def test_with_page_spec_contains_text_inventory(self):
        from app.services.replicator.page_spec import build_page_spec

        html = "<html><body><h1>見出し</h1><p>本文テキスト</p></body></html>"
        page_spec = build_page_spec(html)
        md = P.build_spec_markdown(page_spec, source_html_present=True)
        assert "本文テキスト" in md
        assert "見出し" in md

    def test_without_page_spec_states_no_gt(self):
        md = P.build_spec_markdown(None, source_html_present=False)
        assert "source.html なし" in md
        assert "GT" in md


# ---------------------------------------------------------------------------
# (m) manifest 確定スキーマ
# ---------------------------------------------------------------------------


class TestManifestSchema:
    _REQUIRED_KEYS = {
        "version",
        "target",
        "bands",
        "image_regions",
        "allowed_assets",
        "source_html",
        "page_spec_summary",
    }

    @pytest.mark.asyncio
    async def test_run_prep_no_html_manifest_schema(self, tmp_path):
        folder = _write_target_folder(str(tmp_path / "in"), with_html=False)
        out = str(tmp_path / "out")
        await P.run_prep(folder=folder, out=out, band_max_px=2576, asset_mode="crop")

        with open(os.path.join(out, "_manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)

        assert self._REQUIRED_KEYS.issubset(manifest.keys())
        assert manifest["image_regions"] == []
        assert manifest["source_html"] is False
        assert manifest["target"]["width"] == 400
        assert manifest["target"]["height"] == 2000
        assert os.path.isabs(manifest["target"]["path"])
        assert len(manifest["bands"]) >= 1
        for b in manifest["bands"]:
            assert {"file", "y_start", "y_end"} <= set(b.keys())

    @pytest.mark.asyncio
    async def test_run_prep_with_html_page_spec_summary_populated(self, tmp_path):
        folder = _write_target_folder(str(tmp_path / "in2"), with_html=True)
        out = str(tmp_path / "out2")
        await P.run_prep(folder=folder, out=out, band_max_px=2576, asset_mode="crop")

        with open(os.path.join(out, "_manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)

        assert manifest["source_html"] is True
        assert manifest["page_spec_summary"]["text_inventory_count"] > 0

        with open(os.path.join(out, "_spec.md"), encoding="utf-8") as f:
            spec_md = f.read()
        assert "本文テキスト一行目" in spec_md
        assert "見出しテキスト" in spec_md

    @pytest.mark.asyncio
    async def test_missing_target_screenshot_raises(self, tmp_path):
        folder = str(tmp_path / "empty_in")
        os.makedirs(folder)
        with pytest.raises(FileNotFoundError):
            await P.run_prep(folder=folder, out=str(tmp_path / "out3"), band_max_px=2576, asset_mode="crop")


# ---------------------------------------------------------------------------
# (n) --assets 配線: crop/none は build_assets 非呼出、gpt-image-2 は空 regions で空リスト
# ---------------------------------------------------------------------------


class TestAssetModeWiring:
    @pytest.mark.asyncio
    async def test_crop_mode_does_not_call_build_assets(self, tmp_path, monkeypatch):
        called = {"value": False}

        async def _boom(*args, **kwargs):
            called["value"] = True
            raise AssertionError("build_assets must not be called for --assets crop")

        monkeypatch.setattr(
            "app.services.replicator.assets.build_assets", _boom
        )
        folder = _write_target_folder(str(tmp_path / "in"))
        out = str(tmp_path / "out")
        result = await P.run_prep(folder=folder, out=out, band_max_px=2576, asset_mode="crop")

        assert called["value"] is False
        assert result["allowed_assets"] == []
        assert not os.path.isdir(os.path.join(out, "assets"))

    @pytest.mark.asyncio
    async def test_none_mode_does_not_call_build_assets(self, tmp_path, monkeypatch):
        async def _boom(*args, **kwargs):
            raise AssertionError("build_assets must not be called for --assets none")

        monkeypatch.setattr(
            "app.services.replicator.assets.build_assets", _boom
        )
        folder = _write_target_folder(str(tmp_path / "in"))
        out = str(tmp_path / "out")
        result = await P.run_prep(folder=folder, out=out, band_max_px=2576, asset_mode="none")

        assert result["allowed_assets"] == []

    @pytest.mark.asyncio
    async def test_gpt_image_2_mode_with_empty_regions_yields_no_assets(self, tmp_path):
        """manifest の image_regions は初期空のため、gpt-image-2 指定でも
        build_assets は AnalysisResult 相当が無く空リストを返す（Higgsfield 非呼出）。"""
        folder = _write_target_folder(str(tmp_path / "in"))
        out = str(tmp_path / "out")
        result = await P.run_prep(folder=folder, out=out, band_max_px=2576, asset_mode="gpt-image-2")

        assert result["allowed_assets"] == []
        with open(os.path.join(out, "_manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        assert manifest["allowed_assets"] == []


# ---------------------------------------------------------------------------
# (o) API 非呼出
# ---------------------------------------------------------------------------


class TestPrepNoAnthropic:
    def test_source_has_no_anthropic_client_or_messages_create(self):
        src_path = os.path.join(_SCRIPTS_DIR, "replicate_prep.py")
        with open(src_path, encoding="utf-8") as f:
            src = f.read()
        assert "messages.create" not in src
        assert "Anthropic(" not in src

    def test_import_does_not_construct_anthropic_client(self, monkeypatch):
        import anthropic

        def _boom(*args, **kwargs):
            raise AssertionError("Anthropic client must not be constructed at import time")

        monkeypatch.setattr(anthropic, "Anthropic", _boom, raising=False)
        if hasattr(anthropic, "AsyncAnthropic"):
            monkeypatch.setattr(anthropic, "AsyncAnthropic", _boom, raising=False)

        importlib.reload(P)  # reload 中に _boom が呼ばれれば AssertionError で fail
