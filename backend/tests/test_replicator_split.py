"""
Tests for the replicator module split.

Verifies that:
1. The split modules can be imported correctly
2. ReplicatorRunner's public API is preserved
3. extract_code_blocks works correctly
4. Module-level functions have correct signatures
"""
import inspect


class TestModuleImports:
    """Verify that all split modules import without errors."""

    def test_file_resolver_imports(self):
        """file_resolver module exports expected functions."""
        from app.services.replicator.file_resolver import (
            find_screenshot,
            find_video_file,
            read_html_file,
            read_url_file,
        )
        assert callable(find_screenshot)
        assert callable(read_html_file)
        assert callable(find_video_file)
        assert callable(read_url_file)

    def test_analysis_imports(self):
        """analysis module exports expected function."""
        from app.services.replicator.analysis import analyze_screenshot_structure
        assert callable(analyze_screenshot_structure)

    def test_refinement_imports(self):
        """refinement module exports expected functions.

        task_010: refine_generated_code (full-regeneration) was removed; brush-up
        and code-block extraction remain.
        """
        from app.services.replicator.refinement import (
            extract_code_blocks,
            post_generation_url_refinement,
        )
        assert callable(post_generation_url_refinement)
        assert callable(extract_code_blocks)

    def test_replicator_runner_import(self):
        """ReplicatorRunner can still be imported from original path."""
        from app.services.replicator_runner import ReplicatorRunner
        assert ReplicatorRunner is not None


class TestSectionPipelineReplacesMerge:
    """task_009: the string-concat merge and equal-split methods are gone; the
    deterministic section pipeline replaces them."""

    def test_merge_results_removed(self):
        """_merge_results must no longer exist on MultiSectionGenerator (the
        deterministic assembler in section_pipeline replaces it)."""
        from app.services.replicator.multi_section_generator import (
            MultiSectionGenerator,
        )
        assert not hasattr(MultiSectionGenerator, "_merge_results")

    def test_split_image_removed(self):
        """_split_image (equal-height split) is replaced by SectionPlan-based
        crop_section."""
        from app.services.replicator.multi_section_generator import (
            MultiSectionGenerator,
        )
        assert not hasattr(MultiSectionGenerator, "_split_image")

    def test_section_pipeline_exports(self):
        """section_pipeline exposes the planner, tokens, CSS scoper, JS wrapper,
        and deterministic assembler."""
        from app.services.replicator.section_pipeline import (
            assemble,
            build_tokens_css,
            plan_sections,
            validate_and_scope_css,
            wrap_js_iife,
        )
        assert callable(plan_sections)
        assert callable(build_tokens_css)
        assert callable(validate_and_scope_css)
        assert callable(wrap_js_iife)
        assert callable(assemble)

    def test_multi_section_generator_helpers(self):
        """The generator keeps _generate_section (retry) and exposes the new
        crop_section / scope_section_result helpers used by the runner."""
        from app.services.replicator.multi_section_generator import (
            MultiSectionGenerator,
            crop_section,
            scope_section_result,
        )
        assert hasattr(MultiSectionGenerator, "_generate_section")
        assert callable(crop_section)
        assert callable(scope_section_result)


class TestReplicatorRunnerPublicAPI:
    """Verify that ReplicatorRunner's public API is preserved."""

    def test_run_method_exists(self):
        """ReplicatorRunner has a run method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert hasattr(ReplicatorRunner, 'run')
        assert inspect.iscoroutinefunction(ReplicatorRunner.run)

    def test_post_generation_url_refinement_method_exists(self):
        """ReplicatorRunner has post_generation_url_refinement method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert hasattr(ReplicatorRunner, 'post_generation_url_refinement')
        assert inspect.iscoroutinefunction(ReplicatorRunner.post_generation_url_refinement)

    def test_execute_method_exists(self):
        """ReplicatorRunner has _execute method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert hasattr(ReplicatorRunner, '_execute')

    def test_save_files_method_exists(self):
        """ReplicatorRunner has _save_files method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert hasattr(ReplicatorRunner, '_save_files')

    def test_update_status_method_exists(self):
        """ReplicatorRunner has _update_status method."""
        from app.services.replicator_runner import ReplicatorRunner
        assert hasattr(ReplicatorRunner, '_update_status')


class TestExtractCodeBlocks:
    """Test the extract_code_blocks utility function."""

    def test_extracts_labeled_code_blocks(self):
        """Should extract code from labeled code blocks (html:index.html format)."""
        from app.services.replicator.refinement import extract_code_blocks

        text = """Here is the refined code:

```html:index.html
<!DOCTYPE html>
<html><body>Hello</body></html>
```

```css:styles.css
body { color: red; }
```

```javascript:script.js
console.log('hello');
```
"""
        result = extract_code_blocks(text)
        assert result['html'] == '<!DOCTYPE html>\n<html><body>Hello</body></html>'
        assert result['css'] == 'body { color: red; }'
        assert result['js'] == "console.log('hello');"

    def test_extracts_unlabeled_code_blocks(self):
        """Should extract code from unlabeled code blocks (fallback)."""
        from app.services.replicator.refinement import extract_code_blocks

        text = """
```html
<div>test</div>
```

```css
.test { margin: 0; }
```

```javascript
alert('test');
```
"""
        result = extract_code_blocks(text)
        assert result['html'] == '<div>test</div>'
        assert result['css'] == '.test { margin: 0; }'
        assert result['js'] == "alert('test');"

    def test_extracts_js_shorthand(self):
        """Should extract code from ```js blocks."""
        from app.services.replicator.refinement import extract_code_blocks

        text = """
```js
var x = 1;
```
"""
        result = extract_code_blocks(text)
        assert result['js'] == 'var x = 1;'

    def test_returns_empty_strings_when_no_blocks(self):
        """Should return empty strings when no code blocks found."""
        from app.services.replicator.refinement import extract_code_blocks

        result = extract_code_blocks("No code here, just text.")
        assert result['html'] == ''
        assert result['css'] == ''
        assert result['js'] == ''

    def test_handles_multiline_code(self):
        """Should correctly extract multiline code blocks."""
        from app.services.replicator.refinement import extract_code_blocks

        text = """
```html
<!DOCTYPE html>
<html>
<head>
    <title>Test</title>
</head>
<body>
    <h1>Hello World</h1>
</body>
</html>
```
"""
        result = extract_code_blocks(text)
        assert '<!DOCTYPE html>' in result['html']
        assert '<h1>Hello World</h1>' in result['html']
        assert '</html>' in result['html']


class TestFunctionSignatures:
    """Verify that extracted functions have the expected signatures."""

    def test_find_screenshot_signature(self):
        """find_screenshot accepts job_id and returns str."""
        from app.services.replicator.file_resolver import find_screenshot
        sig = inspect.signature(find_screenshot)
        params = list(sig.parameters.keys())
        assert params == ['job_id']

    def test_read_html_file_signature(self):
        """read_html_file accepts job_id."""
        from app.services.replicator.file_resolver import read_html_file
        sig = inspect.signature(read_html_file)
        params = list(sig.parameters.keys())
        assert params == ['job_id']

    def test_find_video_file_signature(self):
        """find_video_file accepts job_id."""
        from app.services.replicator.file_resolver import find_video_file
        sig = inspect.signature(find_video_file)
        params = list(sig.parameters.keys())
        assert params == ['job_id']

    def test_read_url_file_signature(self):
        """read_url_file accepts job_id and screenshot_path."""
        from app.services.replicator.file_resolver import read_url_file
        sig = inspect.signature(read_url_file)
        params = list(sig.parameters.keys())
        assert params == ['job_id', 'screenshot_path']

    def test_analyze_screenshot_structure_signature(self):
        """analyze_screenshot_structure accepts image_generator, image_path, image_data, image_type."""
        from app.services.replicator.analysis import analyze_screenshot_structure
        sig = inspect.signature(analyze_screenshot_structure)
        params = list(sig.parameters.keys())
        assert params == ['image_generator', 'image_path', 'image_data', 'image_type']

    def test_post_generation_url_refinement_signature(self):
        """post_generation_url_refinement has expected parameters (brush-up path
        that survives task_010's removal of refine_generated_code)."""
        from app.services.replicator.refinement import post_generation_url_refinement
        sig = inspect.signature(post_generation_url_refinement)
        params = list(sig.parameters.keys())
        assert 'image_generator' in params
        assert 'job_id' in params
        assert 'find_screenshot_fn' in params
        assert 'read_url_file_fn' in params
