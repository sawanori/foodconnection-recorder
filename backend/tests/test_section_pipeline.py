"""Tests for the section pipeline (task_009: namespace + deterministic assembler).

Covers:
  - plan_sections: analysis-based normalization (contiguous coverage, min-height
    merge, max-section cap) and equal-split fallback when analysis is absent.
  - validate_and_scope_css: already-namespaced pass-through, global body/html/*
    replacement, auto-prefixing of un-namespaced selectors, @media recursion,
    @keyframes/@font-face pass-through, :root pass-through.
  - wrap_js_iife.
  - assemble: byte-identical determinism and skeleton structure.
  - build_tokens_css: deterministic order (PageSpec preferred, palette fallback).
  - Integration: 3 mocked sections -> assemble -> zero top-level non-namespaced
    selectors in the final CSS.
"""
import re

import pytest

from app.services.replicator.multi_section_generator import scope_section_result
from app.services.replicator.schemas import AnalysisResult, SectionSpec
from app.services.replicator.section_pipeline import (
    MAX_SECTIONS,
    MIN_SECTION_HEIGHT,
    assemble,
    build_tokens_css,
    plan_sections,
    token_var_names,
    validate_and_scope_css,
    wrap_js_iife,
)


def _analysis(sections, image_regions=None, palette=None) -> AnalysisResult:
    return AnalysisResult(
        sections=[
            SectionSpec(name=n, y_start=s, y_end=e, description="")
            for (n, s, e) in sections
        ],
        image_regions=image_regions or [],
        palette=palette or [],
        notes="",
    )


# ---------------------------------------------------------------------------
# plan_sections
# ---------------------------------------------------------------------------


class TestPlanSections:
    def test_uses_analysis_section_ranges(self):
        analysis = _analysis(
            [("hero", 0, 1000), ("body", 1000, 2200), ("footer", 2200, 3000)]
        )
        plans = plan_sections(analysis, image_height=3000, image_width=1366)
        assert [p.index for p in plans] == [0, 1, 2]
        assert [p.name for p in plans] == ["hero", "body", "footer"]
        # First starts at 0, last ends at image_height.
        assert plans[0].y_start == 0
        assert plans[-1].y_end == 3000

    def test_contiguous_coverage_no_gaps_or_overlaps(self):
        # Deliberate gap (1000..1100) and overlap handled by midpoint normalization.
        analysis = _analysis([("a", 0, 1000), ("b", 1100, 2000), ("c", 1900, 3000)])
        plans = plan_sections(analysis, image_height=3000, image_width=1366)
        # Every section's y_end must equal the next section's y_start (contiguous).
        for i in range(len(plans) - 1):
            assert plans[i].y_end == plans[i + 1].y_start
        assert plans[0].y_start == 0
        assert plans[-1].y_end == 3000

    def test_small_section_merged_into_neighbor(self):
        # Middle section is only 50px tall (< MIN_SECTION_HEIGHT) -> merged away.
        assert MIN_SECTION_HEIGHT > 50
        analysis = _analysis(
            [("a", 0, 1000), ("tiny", 1000, 1050), ("b", 1050, 3000)]
        )
        plans = plan_sections(analysis, image_height=3000, image_width=1366)
        assert len(plans) == 2
        # Still contiguous and full coverage.
        assert plans[0].y_start == 0
        assert plans[-1].y_end == 3000
        for p in plans:
            assert p.y_end - p.y_start >= MIN_SECTION_HEIGHT

    def test_more_than_max_sections_are_merged_down(self):
        # 12 equal sections over 6000px -> each 500px, capped at MAX_SECTIONS.
        sections = [(f"s{i}", i * 500, (i + 1) * 500) for i in range(12)]
        analysis = _analysis(sections)
        plans = plan_sections(analysis, image_height=6000, image_width=1366)
        assert len(plans) <= MAX_SECTIONS
        assert plans[0].y_start == 0
        assert plans[-1].y_end == 6000
        # Indices are re-numbered 0..n-1 contiguously.
        assert [p.index for p in plans] == list(range(len(plans)))

    def test_fallback_equal_split_when_no_analysis(self):
        plans = plan_sections(None, image_height=9000, image_width=1366)
        assert 3 <= len(plans) <= MAX_SECTIONS
        assert plans[0].y_start == 0
        assert plans[-1].y_end == 9000
        # Contiguous.
        for i in range(len(plans) - 1):
            assert plans[i].y_end == plans[i + 1].y_start

    def test_fallback_when_analysis_has_no_sections(self):
        analysis = _analysis([])
        plans = plan_sections(analysis, image_height=6000, image_width=1366)
        assert len(plans) >= 3
        assert plans[0].y_start == 0
        assert plans[-1].y_end == 6000

    def test_text_hint_populated_from_page_spec(self):
        from app.services.replicator.page_spec import PageSpec

        ps = PageSpec(text_inventory=["Hello", "World"])
        analysis = _analysis([("a", 0, 1500), ("b", 1500, 3000)])
        plans = plan_sections(analysis, 3000, 1366, page_spec=ps)
        # All sections share the same full-page text hint (each prompt uses only
        # what is visible in its own image).
        assert all("Hello" in p.text_hint for p in plans)

    def test_assets_partitioned_by_y_center(self):
        from app.services.replicator.assets import AssetItem

        assets = [
            AssetItem("a.png", "/x/a.png", y_center=200, width=10, height=10, kind="photo", origin="crop"),
            AssetItem("b.png", "/x/b.png", y_center=2500, width=10, height=10, kind="photo", origin="crop"),
        ]
        analysis = _analysis([("top", 0, 1500), ("bottom", 1500, 3000)])
        plans = plan_sections(analysis, 3000, 1366, assets=assets)
        assert [a.filename for a in plans[0].assets] == ["a.png"]
        assert [a.filename for a in plans[1].assets] == ["b.png"]


# ---------------------------------------------------------------------------
# validate_and_scope_css
# ---------------------------------------------------------------------------


class TestValidateAndScopeCss:
    def test_already_namespaced_passes_through(self):
        css = ".sec-0 .hero { color: red; }"
        scoped, warnings = validate_and_scope_css(css, "sec-0")
        assert ".sec-0 .hero" in scoped
        # No double-prefix.
        assert ".sec-0 .sec-0" not in scoped
        assert warnings == []

    def test_global_body_selector_is_replaced(self):
        css = "body { margin: 0; }"
        scoped, warnings = validate_and_scope_css(css, "sec-1")
        assert scoped.strip().startswith(".sec-1")
        assert "body" not in scoped.split("{")[0]
        assert any("global selector" in w for w in warnings)

    def test_global_star_selector_is_replaced(self):
        css = "* { box-sizing: border-box; }"
        scoped, _ = validate_and_scope_css(css, "sec-2")
        # "* {...}" becomes ".sec-2 {...}".
        assert scoped.strip().startswith(".sec-2 {")

    def test_html_descendant_selector_replaced(self):
        css = "body .card { padding: 1rem; }"
        scoped, _ = validate_and_scope_css(css, "sec-3")
        assert scoped.startswith(".sec-3 .card")

    def test_unnamespaced_selector_is_auto_prefixed(self):
        css = ".card { padding: 8px; }"
        scoped, _ = validate_and_scope_css(css, "sec-4")
        assert scoped.startswith(".sec-4 .card")

    def test_element_selector_is_auto_prefixed(self):
        css = "h1 { font-size: 2rem; }"
        scoped, warnings = validate_and_scope_css(css, "sec-5")
        assert scoped.startswith(".sec-5 h1")
        # h1 is not a global token, so it is prefixed (not replaced).
        assert warnings == []

    def test_selector_list_each_scoped(self):
        css = ".a, .b { color: blue; }"
        scoped, _ = validate_and_scope_css(css, "sec-0")
        prelude = scoped.split("{")[0]
        assert ".sec-0 .a" in prelude
        assert ".sec-0 .b" in prelude

    def test_media_query_inner_rules_scoped_recursively(self):
        css = "@media (max-width: 768px) { .card { display: block; } body { margin: 0; } }"
        scoped, warnings = validate_and_scope_css(css, "sec-1")
        assert "@media (max-width: 768px)" in scoped
        assert ".sec-1 .card" in scoped
        # body inside @media is also namespaced.
        assert ".sec-1 {" in scoped or ".sec-1 " in scoped
        assert any("global selector" in w for w in warnings)

    def test_keyframes_are_passed_through_without_prefix(self):
        css = "@keyframes fade { from { opacity: 0; } to { opacity: 1; } }"
        scoped, warnings = validate_and_scope_css(css, "sec-2")
        assert "@keyframes fade" in scoped
        # keyframe stops (from/to) must NOT be prefixed with .sec-2.
        assert ".sec-2 from" not in scoped
        assert ".sec-2 to" not in scoped

    def test_font_face_passed_through(self):
        css = "@font-face { font-family: 'X'; src: url('x.woff2'); }"
        scoped, _ = validate_and_scope_css(css, "sec-3")
        assert "@font-face" in scoped
        assert "font-family: 'X'" in scoped

    def test_root_is_passed_through(self):
        css = ":root { --x: 1px; }"
        scoped, warnings = validate_and_scope_css(css, "sec-0")
        assert ":root" in scoped
        assert ".sec-0 :root" not in scoped
        assert warnings == []

    def test_empty_css_returns_empty(self):
        scoped, warnings = validate_and_scope_css("", "sec-0")
        assert scoped == ""
        assert warnings == []

    def test_no_top_level_nonnamespaced_selectors_after_scoping(self):
        """The core guarantee: after scoping, every top-level rule selector is
        under .sec-N, :root, or an @-rule."""
        css = """
        .hero { color: red; }
        body { margin: 0; }
        h2, .subtitle { font-weight: bold; }
        @media (min-width: 900px) { .grid { display: grid; } }
        :root { --c: #fff; }
        @keyframes k { from { opacity: 0 } to { opacity: 1 } }
        """
        scoped, _ = validate_and_scope_css(css, "sec-7")
        _assert_all_top_level_namespaced(scoped, "sec-7")


# ---------------------------------------------------------------------------
# wrap_js_iife
# ---------------------------------------------------------------------------


class TestWrapJsIife:
    def test_wraps_non_empty(self):
        wrapped = wrap_js_iife("console.log('x');", "sec-0")
        assert wrapped.startswith("(function()")
        assert wrapped.rstrip().endswith("})();")
        assert "console.log('x');" in wrapped

    def test_empty_returns_empty(self):
        assert wrap_js_iife("", "sec-0") == ""
        assert wrap_js_iife("   \n ", "sec-0") == ""


# ---------------------------------------------------------------------------
# build_tokens_css
# ---------------------------------------------------------------------------


class TestBuildTokensCss:
    def test_page_spec_preferred_deterministic_order(self):
        from app.services.replicator.page_spec import PageSpec

        ps = PageSpec(
            colors={"background": ["#ffffff", "#111111"], "accent": ["#ff5722"], "all": []},
            fonts=["Noto Sans JP", "Roboto"],
        )
        css = build_tokens_css(ps, palette=["#000000"])
        # Deterministic naming/order.
        assert "--color-bg-1: #ffffff;" in css
        assert "--color-bg-2: #111111;" in css
        assert "--color-accent-1: #ff5722;" in css
        assert "--font-primary: Noto Sans JP;" in css
        assert "--font-2: Roboto;" in css
        # Palette must be ignored when PageSpec provided tokens.
        assert "--color-1:" not in css

    def test_palette_fallback_when_no_page_spec(self):
        css = build_tokens_css(None, palette=["#123456", "#abcdef"])
        assert "--color-1: #123456;" in css
        assert "--color-2: #abcdef;" in css

    def test_empty_when_nothing_available(self):
        assert build_tokens_css(None, palette=None) == ""
        assert build_tokens_css(None, palette=[]) == ""

    def test_deterministic_same_input_same_output(self):
        from app.services.replicator.page_spec import PageSpec

        ps = PageSpec(
            colors={"background": ["#fff"], "accent": ["#f00"], "all": []},
            fonts=["Inter"],
        )
        assert build_tokens_css(ps, None) == build_tokens_css(ps, None)

    def test_token_var_names_extracts_in_order(self):
        css = ":root {\n  --a: 1;\n  --b: 2;\n  --c: 3;\n}"
        assert token_var_names(css) == ["--a", "--b", "--c"]


# ---------------------------------------------------------------------------
# assemble
# ---------------------------------------------------------------------------


class TestAssemble:
    def _sections(self):
        return [
            {"html": '<section class="sec-0"><h1>A</h1></section>', "css": ".sec-0 h1 { color: red; }", "js": "(function(){ /* sec-0 */ })();"},
            {"html": '<section class="sec-1"><p>B</p></section>', "css": ".sec-1 p { margin: 0; }", "js": ""},
            {"html": '<section class="sec-2"><footer>C</footer></section>', "css": ".sec-2 footer { padding: 1rem; }", "js": "(function(){ /* sec-2 */ })();"},
        ]

    def test_skeleton_structure(self):
        out = assemble(self._sections(), ":root { --c: #fff; }", "My Page")
        html = out["html"]
        assert html.startswith("<!DOCTYPE html>")
        assert html.rstrip().endswith("</html>")
        assert "<title>My Page</title>" in html
        assert '<link rel="stylesheet" href="styles.css">' in html
        assert '<script src="script.js"></script>' in html
        # Section fragments embedded in order.
        assert html.index("sec-0") < html.index("sec-1") < html.index("sec-2")

    def test_css_has_root_first_then_sections(self):
        out = assemble(self._sections(), ":root { --c: #fff; }", "T")
        css = out["css"]
        assert css.startswith(":root { --c: #fff; }")
        assert css.index(":root") < css.index(".sec-0")
        assert css.index(".sec-0") < css.index(".sec-1") < css.index(".sec-2")

    def test_js_concatenated(self):
        out = assemble(self._sections(), "", "T")
        assert out["js"].count("(function()") == 2

    def test_title_is_escaped(self):
        out = assemble([], "", "<script>alert(1)</script>")
        assert "<script>alert(1)</script>" not in out["html"]
        assert "&lt;script&gt;" in out["html"]

    def test_deterministic_byte_identical(self):
        sections = self._sections()
        tokens = ":root { --c: #fff; }"
        out1 = assemble(sections, tokens, "Same")
        out2 = assemble(sections, tokens, "Same")
        assert out1["html"] == out2["html"]
        assert out1["css"] == out2["css"]
        assert out1["js"] == out2["js"]
        # Encoded bytes identical too.
        assert out1["html"].encode("utf-8") == out2["html"].encode("utf-8")

    def test_no_tokens_css_still_valid(self):
        out = assemble(self._sections(), "", "T")
        assert out["css"].startswith(".sec-0")


# ---------------------------------------------------------------------------
# Integration: 3 mocked sections -> scope -> assemble -> zero non-namespaced
# top-level selectors.
# ---------------------------------------------------------------------------


class TestIntegrationAssembly:
    def test_three_sections_assembled_css_fully_namespaced(self):
        # Simulate what generators return (deliberately NOT namespaced, with a
        # global body selector) and run each through scope_section_result.
        raw_sections = [
            {"html": "<header>Nav</header>", "css": "body { margin: 0; } .nav { display: flex; }", "js": "doHero();"},
            {"html": '<section class="cards"><div class="card">X</div></section>', "css": ".card { padding: 1rem; } h2 { font-size: 2rem; }", "js": ""},
            {"html": "<footer>Bye</footer>", "css": "* { box-sizing: border-box; } .footer { color: #333; }", "js": "doFooter();"},
        ]

        scoped = []
        for i, raw in enumerate(raw_sections):
            result, _warnings = scope_section_result(raw, i)
            scoped.append(result)

        out = assemble(scoped, ":root { --c: #fff; }", "Integration")

        # 1) Every top-level CSS rule must be under .sec-N / :root / @-rule.
        _assert_no_top_level_nonnamespaced(out["css"])

        # 2) Each section HTML fragment is rooted with class="sec-{i}".
        for i in range(3):
            assert f'class="sec-{i}"' in out["html"]

        # 3) JS is IIFE-wrapped (no bare top-level calls leaking scope).
        assert out["js"].count("(function()") == 2  # section 1 has empty js


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TOP_LEVEL_RULE_RE = re.compile(r"([^{}]+)\{", re.DOTALL)


def _top_level_preludes(css: str) -> list[str]:
    """Return the prelude (text before each '{') for TOP-LEVEL blocks only,
    skipping the interiors of nested braces (@media/@keyframes bodies)."""
    preludes: list[str] = []
    depth = 0
    i = 0
    n = len(css)
    start = 0
    while i < n:
        c = css[i]
        if c == "{":
            if depth == 0:
                preludes.append(css[start:i].strip())
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                start = i + 1
        i += 1
    return [p for p in preludes if p]


def _assert_all_top_level_namespaced(css: str, ns: str) -> None:
    ns_class = f".{ns}"
    for prelude in _top_level_preludes(css):
        # The prelude may itself contain a nested prelude from an @-rule body;
        # take only the last logical selector line.
        selector_line = prelude.splitlines()[-1].strip()
        if selector_line.startswith("@") or selector_line.startswith(":root"):
            continue
        for selector in selector_line.split(","):
            sel = selector.strip()
            if not sel:
                continue
            assert sel.startswith(ns_class) or sel.startswith("@") or sel.startswith(":root"), (
                f"non-namespaced top-level selector: {sel!r}"
            )


def _assert_no_top_level_nonnamespaced(css: str) -> None:
    """Assert every top-level selector is .sec-<n>, :root, or an @-rule."""
    for prelude in _top_level_preludes(css):
        selector_line = prelude.splitlines()[-1].strip()
        if selector_line.startswith("@") or selector_line.startswith(":root"):
            continue
        for selector in selector_line.split(","):
            sel = selector.strip()
            if not sel:
                continue
            assert re.match(r"\.sec-\d+", sel), f"non-namespaced top-level selector: {sel!r}"


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-v"])
