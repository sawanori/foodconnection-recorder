"""
Tests for task_007: PageSpec — DOM as the canonical source of text/structure.

Covers:
  (a) text_inventory is in DOM order with no missing blocks
  (b) script/style contents never leak into visible text
  (c) rgb()/hsl() colors normalize to hex
  (d) background/accent separation (white does not end up in accent)
  (e) font-family extraction
  (f) to_prompt_block() includes the price string verbatim
  (g) injection: a mocked ClaudeImageGenerator call includes the text
      inventory in the rendered prompt when page_spec is supplied
  (h) design_extractor.extract_from_html keeps its {colors, fonts} shape
"""
import json

import pytest

from app.config import settings
from app.services.replicator.design_extractor import DesignExtractor
from app.services.replicator.page_spec import PageSpec, build_page_spec

# ---------------------------------------------------------------------------
# Fixture HTML: Japanese content mixed with script/style noise, nesting,
# rgb()/hsl() colors, and a price figure that must survive verbatim.
# ---------------------------------------------------------------------------
FIXTURE_HTML = """
<!DOCTYPE html>
<html>
<head>
<style>
body { background: #ffffff; color: rgb(51, 51, 51); font-family: "Noto Sans JP", sans-serif; }
.hero { background-color: hsl(210, 80%, 45%); }
.btn-primary { background: #ff6600; }
</style>
<script>
var shouldNotAppear = "SECRET_SCRIPT_TEXT";
console.log("also should not appear");
</script>
</head>
<body>
<header>
  <h1>本日のランチ特別セット</h1>
  <nav><a href="/menu">メニュー一覧</a></nav>
</header>
<main>
  <section>
    <p>本日のランチ特別価格は 38,500円 です。</p>
    <div>
      <p>ネストされた<b>強調</b>テキストの確認です。</p>
    </div>
  </section>
  <noscript>NOSCRIPT_TEXT_SHOULD_NOT_APPEAR</noscript>
  <!-- this is a comment and must not appear in text_inventory -->
  <img src="/img/dish1.jpg" alt="dish">
</main>
<footer>
  <p>お問い合わせ: 03-1234-5678</p>
</footer>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# (a) text_inventory is DOM-ordered with no missing content
# ---------------------------------------------------------------------------
class TestTextInventoryOrder:
    def test_dom_order_preserved(self):
        spec = build_page_spec(FIXTURE_HTML)
        joined = " | ".join(spec.text_inventory)

        # Header text must come before main text, which must come before footer text.
        header_idx = joined.find("本日のランチ特別セット")
        nav_idx = joined.find("メニュー一覧")
        price_idx = joined.find("38,500円")
        nested_idx = joined.find("ネストされた")
        footer_idx = joined.find("お問い合わせ")

        assert -1 not in (header_idx, nav_idx, price_idx, nested_idx, footer_idx)
        assert header_idx < nav_idx < price_idx < nested_idx < footer_idx

    def test_no_content_dropped(self):
        spec = build_page_spec(FIXTURE_HTML)
        joined = " ".join(spec.text_inventory)
        assert "本日のランチ特別セット" in joined
        assert "メニュー一覧" in joined
        assert "38,500円" in joined
        assert "強調" in joined
        assert "お問い合わせ" in joined
        assert "03-1234-5678" in joined

    def test_nested_elements_do_not_duplicate_text(self):
        """Nested <b> inside <p> should not cause the surrounding text to
        appear twice in the inventory."""
        spec = build_page_spec(FIXTURE_HTML)
        occurrences = sum(1 for t in spec.text_inventory if "強調" in t)
        assert occurrences == 1


# ---------------------------------------------------------------------------
# (b) script/style/noscript/comment content never leaks into visible text
# ---------------------------------------------------------------------------
class TestNoiseExclusion:
    def test_script_content_excluded(self):
        spec = build_page_spec(FIXTURE_HTML)
        joined = " ".join(spec.text_inventory)
        assert "SECRET_SCRIPT_TEXT" not in joined
        assert "console.log" not in joined

    def test_noscript_content_excluded(self):
        spec = build_page_spec(FIXTURE_HTML)
        joined = " ".join(spec.text_inventory)
        assert "NOSCRIPT_TEXT_SHOULD_NOT_APPEAR" not in joined

    def test_comment_excluded(self):
        spec = build_page_spec(FIXTURE_HTML)
        joined = " ".join(spec.text_inventory)
        assert "this is a comment" not in joined

    def test_style_tag_text_excluded_from_inventory(self):
        """<style> block content (CSS rules) must not appear as visible text,
        even though it is used for color extraction."""
        spec = build_page_spec(FIXTURE_HTML)
        joined = " ".join(spec.text_inventory)
        assert "background-color" not in joined
        assert ".btn-primary" not in joined


# ---------------------------------------------------------------------------
# (c) rgb()/hsl() color normalization to hex
# ---------------------------------------------------------------------------
class TestColorNormalization:
    def test_rgb_normalizes_to_hex(self):
        spec = build_page_spec("<style>body{color: rgb(255, 0, 0);}</style><p>x</p>")
        assert "#ff0000" in spec.colors["all"]

    def test_rgb_with_alpha_normalizes_to_hex(self):
        spec = build_page_spec("<style>body{color: rgba(0, 255, 0, 0.5);}</style><p>x</p>")
        assert "#00ff00" in spec.colors["all"]

    def test_hsl_normalizes_to_hex(self):
        # hsl(0, 100%, 50%) is pure red.
        spec = build_page_spec("<style>body{color: hsl(0, 100%, 50%);}</style><p>x</p>")
        assert "#ff0000" in spec.colors["all"]

    def test_short_hex_expands(self):
        spec = build_page_spec("<style>body{color: #f00;}</style><p>x</p>")
        assert "#ff0000" in spec.colors["all"]

    def test_fixture_rgb_and_hsl_present(self):
        spec = build_page_spec(FIXTURE_HTML)
        # rgb(51, 51, 51) -> #333333
        assert "#333333" in spec.colors["all"]
        # hsl(210, 80%, 45%) -> a blue hex (computed independently below).
        import colorsys
        r, g, b = colorsys.hls_to_rgb(210 / 360.0, 0.45, 0.80)
        expected = "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))
        assert expected in spec.colors["all"]


# ---------------------------------------------------------------------------
# (d) background/accent separation
# ---------------------------------------------------------------------------
class TestColorClassification:
    def test_white_is_background_not_accent(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert "#ffffff" in spec.colors["background"]
        assert "#ffffff" not in spec.colors["accent"]

    def test_high_saturation_color_is_accent(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert "#ff6600" in spec.colors["accent"]
        assert "#ff6600" not in spec.colors["background"]

    def test_near_black_is_background(self):
        spec = build_page_spec("<style>body{color:#000000;}</style><p>x</p>")
        assert "#000000" in spec.colors["background"]

    def test_approximate_colors_cluster_together(self):
        """Colors within one cluster step (16 per channel, rounded) collapse
        to a single representative instead of appearing as separate entries.
        #ff6600/#ff6601/#ff6604 all round their blue channel to the same
        cluster bucket (0), unlike e.g. #ff660f which rounds to the next
        bucket (16) and is intentionally treated as a distinct cluster."""
        html = "<style>.a{color:#ff6600;} .b{color:#ff6601;} .c{color:#ff6604;}</style><p>x</p>"
        spec = build_page_spec(html)
        # All three near-identical oranges should collapse into a single cluster.
        orange_like = [c for c in spec.colors["all"] if c.startswith("#ff66")]
        assert len(orange_like) == 1


# ---------------------------------------------------------------------------
# (e) font extraction
# ---------------------------------------------------------------------------
class TestFontExtraction:
    def test_quoted_font_family_extracted(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert "Noto Sans JP" in spec.fonts

    def test_generic_fallback_excluded(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert "sans-serif" not in spec.fonts

    def test_multiple_font_declarations_deduped_in_order(self):
        html = (
            "<style>"
            "body{font-family:'Roboto', Arial, sans-serif;}"
            "h1{font-family:'Roboto', sans-serif;}"
            "footer{font-family:'Lato', serif;}"
            "</style><p>x</p>"
        )
        spec = build_page_spec(html)
        assert spec.fonts == ["Roboto", "Lato"]


# ---------------------------------------------------------------------------
# (f) to_prompt_block includes the price string
# ---------------------------------------------------------------------------
class TestPromptBlock:
    def test_price_string_present_in_prompt_block(self):
        spec = build_page_spec(FIXTURE_HTML)
        block = spec.to_prompt_block()
        assert "38,500円" in block

    def test_prompt_block_lists_all_text_items_by_default(self):
        spec = build_page_spec(FIXTURE_HTML)
        block = spec.to_prompt_block()
        for text in spec.text_inventory:
            assert text in block

    def test_prompt_block_headings_links_colors_fonts_present(self):
        spec = build_page_spec(FIXTURE_HTML)
        block = spec.to_prompt_block()
        assert "本日のランチ特別セット" in block  # heading
        assert "/menu" in block  # link href
        assert "#ffffff" in block or "#ff6600" in block  # colors section
        assert "Noto Sans JP" in block  # fonts section

    def test_prompt_block_truncates_when_max_items_given(self):
        spec = PageSpec(text_inventory=[f"item {i}" for i in range(10)])
        block = spec.to_prompt_block(max_text_items=3)
        assert "item 0" in block
        assert "item 2" in block
        assert "item 9" not in block
        assert "省略" in block

    def test_empty_page_spec_prompt_block_does_not_crash(self):
        spec = PageSpec()
        block = spec.to_prompt_block()
        assert isinstance(block, str)
        assert "テキストなし" in block


# ---------------------------------------------------------------------------
# headings / links / image_urls
# ---------------------------------------------------------------------------
class TestStructuralExtraction:
    def test_headings_captured_with_level(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert {"level": 1, "text": "本日のランチ特別セット"} in spec.headings

    def test_links_captured_with_href(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert {"text": "メニュー一覧", "href": "/menu"} in spec.links

    def test_image_urls_captured(self):
        spec = build_page_spec(FIXTURE_HTML)
        assert "/img/dish1.jpg" in spec.image_urls

    def test_background_image_in_style_attr_captured(self):
        html = '<div style="background-image:url(\'/img/bg.jpg\')">x</div>'
        spec = build_page_spec(html)
        assert "/img/bg.jpg" in spec.image_urls

    def test_background_image_in_style_block_captured(self):
        html = "<style>.hero{background-image:url('/img/hero.jpg');}</style><div class='hero'>x</div>"
        spec = build_page_spec(html)
        assert "/img/hero.jpg" in spec.image_urls

    def test_data_uri_images_excluded(self):
        html = '<img src="data:image/png;base64,AAAA">'
        spec = build_page_spec(html)
        assert spec.image_urls == []


# ---------------------------------------------------------------------------
# (h) design_extractor compatibility
# ---------------------------------------------------------------------------
class TestDesignExtractorCompatibility:
    def test_extract_from_html_shape_preserved(self):
        de = DesignExtractor()
        result = de.extract_from_html(FIXTURE_HTML)
        assert set(result.keys()) == {"colors", "fonts"}
        assert isinstance(result["colors"], list)
        assert isinstance(result["fonts"], list)

    def test_extract_from_html_uses_enhanced_color_extraction(self):
        """rgb()/hsl() colors (only supported via page_spec) show up through
        the design_extractor wrapper too."""
        de = DesignExtractor()
        html = "<style>body{color: rgb(255, 102, 0);}</style><p>x</p>"
        result = de.extract_from_html(html)
        assert "#ff6600" in result["colors"]

    def test_extract_from_html_caps_at_five_colors_three_fonts(self):
        de = DesignExtractor()
        html = (
            "<style>"
            "a{color:#111111;} b{color:#222222;} c{color:#333333;} "
            "d{color:#444444;} e{color:#555555;} f{color:#666666;}"
            "body{font-family:'F1';} h1{font-family:'F2';} "
            "h2{font-family:'F3';} h3{font-family:'F4';}"
            "</style><p>x</p>"
        )
        result = de.extract_from_html(html)
        assert len(result["colors"]) <= 5
        assert len(result["fonts"]) <= 3

    def test_extract_from_image_unchanged(self, tmp_path):
        """extract_from_image is explicitly out of scope for task_007 and
        must keep working on a real image file."""
        from PIL import Image

        img_path = tmp_path / "sample.png"
        Image.new("RGB", (10, 10), color=(255, 0, 0)).save(img_path)

        de = DesignExtractor()
        result = de.extract_from_image(str(img_path))
        assert result["colors"] == ["#ff0000"]
        assert result["fonts"] == []


# ---------------------------------------------------------------------------
# (g) injection: prompt rendered for a page_spec-carrying generation call
# includes the text inventory (uses the same mock pattern as
# test_generator_api.py).
# ---------------------------------------------------------------------------
class _FakeBlock:
    def __init__(self, text: str):
        self.type = "text"
        self.text = text


class _FakeUsage:
    def __init__(self):
        self.input_tokens = 100
        self.output_tokens = 200


class _FakeMessage:
    def __init__(self, *, stop_reason: str, text: str = ""):
        self.stop_reason = stop_reason
        self.content = [_FakeBlock(text)] if text else []
        self.usage = _FakeUsage()
        self.stop_details = None


class _FakeStream:
    def __init__(self, message):
        self._message = message

    async def get_final_message(self):
        return self._message


class _FakeStreamManager:
    def __init__(self, message):
        self._stream = _FakeStream(message)

    async def __aenter__(self):
        return self._stream

    async def __aexit__(self, *exc):
        return False


class _FakeMessages:
    def __init__(self, messages):
        self._queue = list(messages)
        self.calls = []

    def stream(self, **kwargs):
        self.calls.append(kwargs)
        message = self._queue.pop(0)
        return _FakeStreamManager(message)


class _FakeAsyncClient:
    def __init__(self, messages):
        self.messages = _FakeMessages(messages)


def _make_generator(fake_messages):
    from app.services.replicator.claude_image_generator import ClaudeImageGenerator

    gen = ClaudeImageGenerator.__new__(ClaudeImageGenerator)
    gen.model = settings.GENERATOR_MODEL_ID
    gen.timeout = 900
    gen.client = None
    gen.async_client = _FakeAsyncClient(fake_messages)
    return gen


_VALID_JSON = json.dumps({"html": "<h1>ok</h1>", "css": "body{}", "js": "//x"})


class TestPageSpecInjectionIntoGeneration:
    @pytest.mark.asyncio
    async def test_generate_from_image_includes_text_inventory_in_prompt(self, tmp_path):
        from PIL import Image

        gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])

        img_path = tmp_path / "shot.png"
        Image.new("RGB", (400, 300), color="white").save(img_path)

        spec = build_page_spec(FIXTURE_HTML)
        await gen.generate_from_image(str(img_path), page_spec=spec)

        content = gen.async_client.messages.calls[0]["messages"][0]["content"]
        text_blocks = [b for b in content if b.get("type") == "text"]
        assert len(text_blocks) == 1
        prompt_text = text_blocks[0]["text"]

        assert "38,500円" in prompt_text
        assert "一字一句" in prompt_text
        assert "本日のランチ特別セット" in prompt_text

    @pytest.mark.asyncio
    async def test_generate_from_image_without_page_spec_uses_fallback_instruction(self, tmp_path):
        """When page_spec is None (no source.html / FireShot-only input), the
        prompt falls back to the 'transcribe faithfully' instruction instead
        of the inventory block."""
        from PIL import Image

        gen = _make_generator([_FakeMessage(stop_reason="end_turn", text=_VALID_JSON)])

        img_path = tmp_path / "shot.png"
        Image.new("RGB", (400, 300), color="white").save(img_path)

        await gen.generate_from_image(str(img_path))

        content = gen.async_client.messages.calls[0]["messages"][0]["content"]
        text_blocks = [b for b in content if b.get("type") == "text"]
        prompt_text = text_blocks[0]["text"]

        assert "判読不能" in prompt_text
        assert "一字一句そのまま" not in prompt_text
