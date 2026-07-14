"""
Tests for Jinja2 prompt template loader and template rendering.

Verifies that:
1. The loader can render all templates without errors
2. Variables are correctly substituted
3. Backward-compatible string constants still work with .format()
4. Template content matches the original prompt semantics
"""
import pytest

from app.services.replicator.prompts.loader import render_prompt


class TestLoaderBasics:
    """Basic loader functionality tests."""

    def test_render_prompt_returns_string(self):
        """render_prompt returns a non-empty string."""
        result = render_prompt("system_prompt.j2")
        assert isinstance(result, str)
        assert len(result) > 0

    def test_render_prompt_raises_on_missing_template(self):
        """render_prompt raises when template file does not exist."""
        from jinja2.exceptions import TemplateNotFound
        with pytest.raises(TemplateNotFound):
            render_prompt("nonexistent_template.j2")


class TestSystemPrompt:
    """Tests for system_prompt.j2."""

    def test_system_prompt_contains_key_phrases(self):
        result = render_prompt("system_prompt.j2")
        assert "JSON" in result
        assert "HTML/CSS/JS" in result

    def test_system_prompt_backward_compat(self):
        from app.services.replicator.base_image_generator import SYSTEM_PROMPT
        assert isinstance(SYSTEM_PROMPT, str)
        assert len(SYSTEM_PROMPT) > 100


class TestGeneratePrompt:
    """Tests for generate_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "generate_prompt.j2",
            viewport_width=1920,
            html_context="<div>Hello</div>",
            design_colors="#ff0000, #00ff00",
            design_fonts="Arial, sans-serif",
        )
        assert "1920" in result
        assert "<div>Hello</div>" in result
        assert "#ff0000, #00ff00" in result
        assert "Arial, sans-serif" in result

    def test_json_braces_are_literal(self):
        """JSON example block should have literal { } not Jinja2 expressions."""
        result = render_prompt(
            "generate_prompt.j2",
            viewport_width=1366,
            html_context="test",
            design_colors="test",
            design_fonts="test",
        )
        assert '"html":' in result
        assert '"css":' in result
        assert '"js":' in result

    def test_constant_exists_as_string(self):
        """GENERATE_PROMPT_TEMPLATE is exported as a string constant."""
        from app.services.replicator.base_image_generator import GENERATE_PROMPT_TEMPLATE
        assert isinstance(GENERATE_PROMPT_TEMPLATE, str)
        assert len(GENERATE_PROMPT_TEMPLATE) > 100
        # Contains placeholder markers for potential external callers
        assert "{viewport_width}" in GENERATE_PROMPT_TEMPLATE


class TestFixCodePrompt:
    """Tests for fix_code_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt("fix_code_prompt.j2", diff_report="Color mismatch in header")
        assert "Color mismatch in header" in result

    def test_constant_exists_as_string(self):
        """FIX_CODE_PROMPT_TEMPLATE is exported as a string constant."""
        from app.services.replicator.base_image_generator import FIX_CODE_PROMPT_TEMPLATE
        assert isinstance(FIX_CODE_PROMPT_TEMPLATE, str)
        assert len(FIX_CODE_PROMPT_TEMPLATE) > 50
        assert "{diff_report}" in FIX_CODE_PROMPT_TEMPLATE


class TestSemanticReconstructionPrompt:
    """Tests for semantic_reconstruction_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "semantic_reconstruction_prompt.j2",
            design_colors="#abc",
            design_fonts="Roboto",
            html_content="<p>Test</p>",
        )
        assert "#abc" in result
        assert "Roboto" in result
        assert "<p>Test</p>" in result


class TestHtmlCleanupPrompt:
    """Tests for html_cleanup_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt("html_cleanup_prompt.j2", html_content="<div class='x'>hi</div>")
        assert "<div class='x'>hi</div>" in result


class TestCssFromScreenshotPrompt:
    """Tests for css_from_screenshot_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "css_from_screenshot_prompt.j2",
            html_content="<main>content</main>",
            design_colors="#123456",
            design_fonts="Georgia",
        )
        assert "<main>content</main>" in result
        assert "#123456" in result
        assert "Georgia" in result


class TestJsFromVideoPrompt:
    """Tests for js_from_video_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "js_from_video_prompt.j2",
            html_content="<nav>menu</nav>",
            css_content=".nav { color: red; }",
        )
        assert "<nav>menu</nav>" in result
        assert ".nav { color: red; }" in result


class TestSectionPromptFirst:
    """Tests for section_prompt_first.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "section_prompt_first.j2",
            design_colors="#fff, #000",
            design_fonts="Arial",
            viewport_width=1366,
        )
        assert "#fff, #000" in result
        assert "1366" in result
        assert "Arial" in result

    def test_fragment_and_namespace_instructions(self):
        """task_009: first section is fragment-only and namespaced under .sec-{index}."""
        result = render_prompt(
            "section_prompt_first.j2",
            design_colors="test",
            design_fonts="test",
            viewport_width=1366,
            section_index=0,
        )
        # Fragment-only: the root must be class="sec-0" and the template must
        # instruct the model NOT to emit the document skeleton.
        assert "sec-0" in result
        assert "出力しないでください" in result
        # The old mandatory "height: 80vh;" CSS decree is gone (task_009); the
        # template now tells the model NOT to hardcode heights like 80vh.
        assert "height: 80vh;" not in result
        assert "決め打ち" in result

    def test_constant_exists_as_string(self):
        """SECTION_PROMPT_FIRST is exported as a string constant."""
        from app.services.replicator.multi_section_generator import SECTION_PROMPT_FIRST
        assert isinstance(SECTION_PROMPT_FIRST, str)
        assert len(SECTION_PROMPT_FIRST) > 100
        assert "{design_colors}" in SECTION_PROMPT_FIRST


class TestSectionPromptMiddle:
    """Tests for section_prompt_middle.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "section_prompt_middle.j2",
            section_num=3,
            design_colors="#ccc",
            design_fonts="Helvetica",
            image_start_num=21,
            section_index=2,
            # image_start_num is surfaced inside the assets block (task_009).
            assets_block="### 利用可能なアセット\n- assets/sec300_img21.png",
        )
        assert "3" in result
        assert "#ccc" in result
        assert "21" in result

    def test_constant_exists_as_string(self):
        """SECTION_PROMPT_MIDDLE is exported as a string constant."""
        from app.services.replicator.multi_section_generator import SECTION_PROMPT_MIDDLE
        assert isinstance(SECTION_PROMPT_MIDDLE, str)
        assert len(SECTION_PROMPT_MIDDLE) > 100
        assert "{section_num}" in SECTION_PROMPT_MIDDLE


class TestSectionPromptLast:
    """Tests for section_prompt_last.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "section_prompt_last.j2",
            design_colors="#999",
            image_start_num=31,
            section_index=4,
            # image_start_num is surfaced inside the assets block (task_009).
            assets_block="### 利用可能なアセット\n- assets/sec900_img31.png",
        )
        assert "#999" in result
        assert "31" in result

    def test_constant_exists_as_string(self):
        """SECTION_PROMPT_LAST is exported as a string constant."""
        from app.services.replicator.multi_section_generator import SECTION_PROMPT_LAST
        assert isinstance(SECTION_PROMPT_LAST, str)
        assert len(SECTION_PROMPT_LAST) > 100
        assert "{design_colors}" in SECTION_PROMPT_LAST


class TestAnalysisPrompt:
    """Tests for analysis_prompt.j2."""

    def test_no_variables_needed(self):
        result = render_prompt("analysis_prompt.j2")
        assert len(result) > 100

    def test_contains_key_sections(self):
        result = render_prompt("analysis_prompt.j2")
        assert "ページ構造" in result
        assert "レイアウト分析" in result
        assert "テキスト内容" in result


class TestPatchPrompt:
    """Tests for patch_prompt.j2 (task_010, replaces refinement_prompt.j2)."""

    def test_variables_substituted(self):
        result = render_prompt(
            "patch_prompt.j2",
            ns="sec-2",
            defect_summary="セクション2の視覚類似度が28.8%と最も低い",
            html_code='<section class="sec-2">hero</section>',
            css_code=".sec-2 .hero { color: blue; }",
            js_code="(function(){ /* sec-2 */ })();",
        )
        assert "セクション2の視覚類似度が28.8%と最も低い" in result
        assert '<section class="sec-2">hero</section>' in result
        assert ".sec-2 .hero { color: blue; }" in result
        assert "(function(){ /* sec-2 */ })();" in result

    def test_namespace_and_apply_patches_referenced(self):
        result = render_prompt(
            "patch_prompt.j2",
            ns="sec-0",
            defect_summary="test",
            html_code="x",
            css_code="y",
            js_code="z",
        )
        # Mentions the apply_patches tool and the namespace constraint.
        assert "apply_patches" in result
        assert ".sec-0" in result
        # The search-must-be-unique constraint is stated.
        assert "一意" in result
        # External placeholders are forbidden.
        assert "picsum" in result


class TestPostRefinementPrompt:
    """Tests for post_refinement_prompt.j2."""

    def test_variables_substituted(self):
        result = render_prompt(
            "post_refinement_prompt.j2",
            source_url="https://example.com",
            html_content="<h1>Hello</h1>",
            css_content="h1 { color: red; }",
            js_content="alert('hi');",
        )
        assert "https://example.com" in result
        assert "<h1>Hello</h1>" in result
        assert "h1 { color: red; }" in result
        assert "alert('hi');" in result

    def test_url_appears_twice(self):
        """source_url should appear in both the header and the goal section."""
        result = render_prompt(
            "post_refinement_prompt.j2",
            source_url="https://test.example.org",
            html_content="x",
            css_content="y",
            js_content="z",
        )
        assert result.count("https://test.example.org") >= 2


class TestRenderFunctions:
    """Tests for the render_* convenience functions in base_image_generator."""

    def test_render_generate_prompt(self):
        from app.services.replicator.base_image_generator import render_generate_prompt
        result = render_generate_prompt(
            viewport_width=1920,
            html_context="<p>hi</p>",
            design_colors="red",
            design_fonts="Arial",
        )
        assert "1920" in result
        assert "<p>hi</p>" in result

    def test_render_fix_code_prompt(self):
        from app.services.replicator.base_image_generator import render_fix_code_prompt
        result = render_fix_code_prompt(diff_report="Fix colors")
        assert "Fix colors" in result

    def test_render_section_prompt_first(self):
        from app.services.replicator.multi_section_generator import render_section_prompt_first
        result = render_section_prompt_first(
            design_colors="#aaa",
            design_fonts="sans-serif",
            viewport_width=1366,
        )
        assert "#aaa" in result
        assert "1366" in result

    def test_render_section_prompt_middle(self):
        from app.services.replicator.multi_section_generator import render_section_prompt_middle
        result = render_section_prompt_middle(
            section_num=2,
            design_colors="#bbb",
            design_fonts="serif",
            image_start_num=11,
            assets_block="- assets/sec100_img11.png",
        )
        assert "2" in result
        assert "11" in result

    def test_render_section_prompt_last(self):
        from app.services.replicator.multi_section_generator import render_section_prompt_last
        result = render_section_prompt_last(
            design_colors="#ccc",
            image_start_num=21,
            assets_block="- assets/sec900_img21.png",
        )
        assert "#ccc" in result
        assert "21" in result
