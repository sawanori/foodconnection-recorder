"""Tests for the strict-tool-use patch applier and requester (task_010).

Covers:
  - apply_patches strict application:
      * exactly-one match  -> applied
      * zero / multiple matches -> rejected
      * CSS namespace violation after patch -> rejected
      * per-round deleted-line budget -> rejected
      * adoption records (reason preserved)
  - request_patches tool-call structure (mocked): tool_choice forces
    apply_patches, the tool is strict with additionalProperties:false, and
    cache_control is attached (system/last-image regime via _call_tool).
"""
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import settings
from app.services.replicator.patcher import (
    APPLY_PATCHES_TOOL,
    Patch,
    apply_patches,
    request_patches,
)

# ---------------------------------------------------------------------------
# Tool definition shape
# ---------------------------------------------------------------------------


class TestToolDefinition:
    def test_tool_is_strict_with_additional_properties_false(self):
        assert APPLY_PATCHES_TOOL["name"] == "apply_patches"
        assert APPLY_PATCHES_TOOL["strict"] is True
        schema = APPLY_PATCHES_TOOL["input_schema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert schema["required"] == ["patches"]
        item = schema["properties"]["patches"]["items"]
        assert item["additionalProperties"] is False
        assert set(item["required"]) == {"file", "search", "replace", "reason"}
        assert item["properties"]["file"]["enum"] == ["html", "css", "js"]


# ---------------------------------------------------------------------------
# apply_patches strict application
# ---------------------------------------------------------------------------


class TestApplyPatchesStrict:
    def test_single_match_is_applied(self):
        code = {"html": "<p>hello world</p>", "css": "", "js": ""}
        patches = [Patch(file="html", search="hello", replace="goodbye", reason="fix")]
        new_code, records = apply_patches(code, patches, ns="sec-0")

        assert new_code["html"] == "<p>goodbye world</p>"
        assert len(records) == 1
        assert records[0]["applied"] is True
        assert records[0]["reason"] == "fix"
        # Original dict untouched.
        assert code["html"] == "<p>hello world</p>"

    def test_zero_match_is_rejected(self):
        code = {"html": "<p>hello</p>", "css": "", "js": ""}
        patches = [Patch(file="html", search="not-present", replace="x", reason="r")]
        new_code, records = apply_patches(code, patches, ns="sec-0")

        assert new_code["html"] == "<p>hello</p>"
        assert records[0]["applied"] is False
        assert "not found" in records[0]["rejected_reason"]

    def test_multiple_matches_is_rejected(self):
        code = {"html": "<p>a</p><p>a</p>", "css": "", "js": ""}
        patches = [Patch(file="html", search="<p>a</p>", replace="<p>b</p>", reason="r")]
        new_code, records = apply_patches(code, patches, ns="sec-0")

        assert new_code["html"] == "<p>a</p><p>a</p>"
        assert records[0]["applied"] is False
        assert "ambiguous" in records[0]["rejected_reason"]

    def test_empty_search_is_rejected(self):
        code = {"html": "<p>a</p>", "css": "", "js": ""}
        patches = [Patch(file="html", search="", replace="x", reason="r")]
        _new_code, records = apply_patches(code, patches, ns="sec-0")
        assert records[0]["applied"] is False
        assert "empty search" in records[0]["rejected_reason"]

    def test_css_namespace_violation_is_rejected(self):
        # The patch introduces a bare `body {}` global selector into the CSS.
        code = {"html": "", "css": ".sec-0 .hero { color: red; }", "js": ""}
        patches = [
            Patch(
                file="css",
                search=".sec-0 .hero { color: red; }",
                replace="body { margin: 0; } .sec-0 .hero { color: red; }",
                reason="add reset",
            )
        ]
        new_code, records = apply_patches(code, patches, ns="sec-0")

        # Rejected -> CSS unchanged.
        assert new_code["css"] == ".sec-0 .hero { color: red; }"
        assert records[0]["applied"] is False
        assert "namespace violation" in records[0]["rejected_reason"]

    def test_css_scoped_patch_is_applied(self):
        code = {"html": "", "css": ".sec-0 .hero { color: red; }", "js": ""}
        patches = [
            Patch(
                file="css",
                search="color: red;",
                replace="color: blue;",
                reason="match target",
            )
        ]
        new_code, records = apply_patches(code, patches, ns="sec-0")
        assert new_code["css"] == ".sec-0 .hero { color: blue; }"
        assert records[0]["applied"] is True

    def test_deleted_line_budget_rejects_large_deletion(self):
        # search spans (budget + 2) lines; replace is a single line -> deletes
        # more than PATCH_MAX_DELETED_LINES.
        n_lines = settings.PATCH_MAX_DELETED_LINES + 2
        big_block = "\n".join(f"line{i}" for i in range(n_lines))
        code = {"html": f"<div>\n{big_block}\n</div>", "css": "", "js": ""}
        patches = [Patch(file="html", search=big_block, replace="oneline", reason="collapse")]
        new_code, records = apply_patches(code, patches, ns="sec-0")

        assert records[0]["applied"] is False
        assert "budget" in records[0]["rejected_reason"]
        assert new_code["html"] == f"<div>\n{big_block}\n</div>"

    def test_small_deletion_within_budget_is_applied(self):
        code = {"html": "<div>\nkeep\nremove\n</div>", "css": "", "js": ""}
        patches = [Patch(file="html", search="keep\nremove", replace="keep", reason="trim")]
        new_code, records = apply_patches(code, patches, ns="sec-0")
        assert records[0]["applied"] is True
        assert records[0]["deleted_lines"] == 1
        assert new_code["html"] == "<div>\nkeep\n</div>"

    def test_budget_is_cumulative_across_patches(self):
        # Two patches each deleting many lines; the first fits, the second pushes
        # cumulative deletions over the budget and is rejected.
        half = settings.PATCH_MAX_DELETED_LINES  # each deletes `half` lines
        block_a = "\n".join(f"a{i}" for i in range(half + 1))  # deletes `half`
        block_b = "\n".join(f"b{i}" for i in range(half + 1))  # deletes `half`
        code = {"html": f"{block_a}\nMID\n{block_b}", "css": "", "js": ""}
        patches = [
            Patch(file="html", search=block_a, replace="A", reason="1"),
            Patch(file="html", search=block_b, replace="B", reason="2"),
        ]
        _new_code, records = apply_patches(code, patches, ns="sec-0")
        assert records[0]["applied"] is True
        assert records[1]["applied"] is False
        assert "budget" in records[1]["rejected_reason"]

    def test_unknown_file_target_rejected(self):
        code = {"html": "x", "css": "", "js": ""}
        patches = [Patch(file="txt", search="x", replace="y", reason="r")]
        _new_code, records = apply_patches(code, patches, ns="sec-0")
        assert records[0]["applied"] is False
        assert "unknown file" in records[0]["rejected_reason"]


# ---------------------------------------------------------------------------
# request_patches tool-call structure
# ---------------------------------------------------------------------------


class TestRequestPatchesStructure:
    @pytest.mark.asyncio
    async def test_request_patches_uses_call_tool_and_returns_patches(self):
        """request_patches must call _call_tool with the strict apply_patches
        tool and return the parsed Patch list."""
        gen = MagicMock()
        # _image_block is a real staticmethod behavior we can stub simply.
        gen._image_block = MagicMock(
            side_effect=lambda data, mt: {"type": "image", "source": {"data": data, "media_type": mt}}
        )
        gen._call_tool = AsyncMock(
            return_value={
                "patches": [
                    {"file": "css", "search": "a", "replace": "b", "reason": "r1"},
                    {"file": "html", "search": "c", "replace": "d", "reason": "r2"},
                    # Invalid entry (bad file) must be dropped by _coerce_patches.
                    {"file": "xml", "search": "e", "replace": "f", "reason": "r3"},
                ]
            }
        )

        patches = await request_patches(
            gen,
            target_tile_b64="TARGET",
            rendered_tile_b64="RENDERED",
            section_code={"html": "<section class='sec-1'>x</section>", "css": ".sec-1{}", "js": ""},
            defect_summary="section 1 weak",
            ns="sec-1",
        )

        assert len(patches) == 2
        assert patches[0].file == "css" and patches[0].reason == "r1"
        assert patches[1].file == "html"

        # _call_tool was invoked with the strict tool and no system prompt.
        gen._call_tool.assert_awaited_once()
        kwargs = gen._call_tool.await_args.kwargs
        assert kwargs["tool"] is APPLY_PATCHES_TOOL
        assert kwargs["tool"]["strict"] is True
        assert kwargs["system"] is None
        # Content: target image, rendered image, then the text prompt.
        blocks = kwargs["content_blocks"]
        assert blocks[0]["source"]["data"] == "TARGET"
        assert blocks[1]["source"]["data"] == "RENDERED"
        assert blocks[2]["type"] == "text"
        assert "section 1 weak" in blocks[2]["text"]

    @pytest.mark.asyncio
    async def test_call_tool_forces_tool_choice_and_cache_control(self):
        """The real ClaudeImageGenerator._call_tool must send tool_choice forcing
        apply_patches and attach cache_control to system + last image block."""
        from app.services.replicator.claude_image_generator import ClaudeImageGenerator

        gen = ClaudeImageGenerator.__new__(ClaudeImageGenerator)
        gen.model = "claude-opus-4-8"

        # Capture the stream kwargs.
        captured = {}

        class _FakeStream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get_final_message(self):
                msg = MagicMock()
                msg.stop_reason = "tool_use"
                usage = MagicMock()
                usage.input_tokens = 10
                usage.output_tokens = 5
                usage.cache_creation_input_tokens = 0
                usage.cache_read_input_tokens = 0
                msg.usage = usage
                tool_block = MagicMock()
                tool_block.type = "tool_use"
                tool_block.input = {"patches": []}
                msg.content = [tool_block]
                return msg

        def _fake_stream(**kwargs):
            captured.update(kwargs)
            return _FakeStream()

        gen.async_client = MagicMock()
        gen.async_client.messages = MagicMock()
        gen.async_client.messages.stream = _fake_stream

        content_blocks = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "IMG1"}},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "IMG2"}},
            {"type": "text", "text": "prompt"},
        ]
        result = await gen._call_tool(
            system="SYS",
            content_blocks=content_blocks,
            tool=APPLY_PATCHES_TOOL,
        )

        assert result == {"patches": []}
        # tool_choice forces the tool.
        assert captured["tool_choice"] == {"type": "tool", "name": "apply_patches"}
        assert captured["tools"] == [APPLY_PATCHES_TOOL]
        # system is a cache-controlled block.
        assert captured["system"][0]["cache_control"] == {"type": "ephemeral"}
        # The last image block carries cache_control (prefix caching).
        images = [
            b for b in captured["messages"][0]["content"] if b.get("type") == "image"
        ]
        assert images[-1]["cache_control"] == {"type": "ephemeral"}
