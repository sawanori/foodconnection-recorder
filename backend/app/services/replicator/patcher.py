"""
strict tool use によるローカルパッチ適用（task_010: 閉ループ検証）。

全文再生成に代わり、生成済みコードへ「search/replace のみ」の局所パッチを当てる。

構成要素:
  - APPLY_PATCHES_TOOL: strict tool use のツール定義（{file, search, replace, reason}[]）。
  - Patch: 1件のパッチを表す dataclass。
  - request_patches(): 目標タイル/現状レンダリングタイルの2画像＋対象セクション断片
    コードを渡して apply_patches ツールでパッチ列を提出させる（tool_choice で強制）。
  - apply_patches(): 各パッチを厳密適用する。
      * search が対象ファイル内に「ちょうど1回」出現する場合のみ置換（0回・複数回は棄却）。
      * CSS パッチは適用後に validate_and_scope_css で名前空間検査し、違反なら棄却。
      * 1周の総削除行数が settings.PATCH_MAX_DELETED_LINES を超えるパッチは棄却。
    適用結果（dict）と各パッチの採否レコード（reason 込み）を返す。

設計上の割り切り:
  - パッチは（棄却も含めて）提出順に逐次適用する。前段パッチが後段パッチの search
    文字列を変化させる可能性はあるが、search が対象ファイル内に一意である前提のため
    実害は小さい（一意でなくなれば後段パッチは「複数一致 or 不一致」で棄却される）。
  - 削除行数は「search の行数 - replace の行数」を正とし、負（純増）は 0 とみなして
    累積する（純増はコンテンツを減らさないため上限の趣旨から外れる）。
"""
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, List, Optional, Tuple

from app.config import settings

from .prompts.loader import render_prompt
from .section_pipeline import validate_and_scope_css

if TYPE_CHECKING:  # pragma: no cover - 型チェック専用
    from .claude_image_generator import ClaudeImageGenerator

logger = logging.getLogger(__name__)

# 生成済みコードへ局所修正パッチを提出させる strict tool use ツール定義。
APPLY_PATCHES_TOOL = {
    "name": "apply_patches",
    "description": "生成済みコードへの局所修正パッチを提出する",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "patches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string", "enum": ["html", "css", "js"]},
                        "search": {"type": "string"},
                        "replace": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["file", "search", "replace", "reason"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["patches"],
        "additionalProperties": False,
    },
}


@dataclass
class Patch:
    """1件の局所パッチ。

    Attributes:
        file: 対象ファイル種別（"html" / "css" / "js"）。
        search: 置換対象の文字列（対象ファイル内に一字一句・一意で存在する前提）。
        replace: 置換後の文字列。
        reason: このパッチを提出した理由（モデルの自己申告）。
    """

    file: str
    search: str
    replace: str
    reason: str = ""


def _coerce_patches(raw_patches) -> List[Patch]:
    """ツール応答の patches 配列を Patch のリストへ変換する。

    file が html/css/js 以外、または search/replace が欠落する要素は無視する
    （strict tool use 側で保証されるが、防御的に検査する）。
    """
    patches: List[Patch] = []
    if not isinstance(raw_patches, list):
        return patches
    for item in raw_patches:
        if not isinstance(item, dict):
            continue
        file = item.get("file")
        search = item.get("search")
        replace = item.get("replace")
        if file not in ("html", "css", "js"):
            continue
        if not isinstance(search, str) or not isinstance(replace, str):
            continue
        patches.append(
            Patch(
                file=file,
                search=search,
                replace=replace,
                reason=str(item.get("reason", "")),
            )
        )
    return patches


async def request_patches(
    generator: "ClaudeImageGenerator",
    *,
    target_tile_b64: str,
    rendered_tile_b64: str,
    section_code: dict,
    defect_summary: str,
    ns: str,
    target_media_type: str = "image/png",
    rendered_media_type: str = "image/png",
    max_tokens: Optional[int] = None,
) -> List[Patch]:
    """目標タイルと現状レンダリングタイルの2画像＋対象セクション断片コードを渡し、
    apply_patches ツールで最小修正パッチ列を提出させる。

    `_call_tool`（strict tool use + tool_choice 強制 + prompt caching 規約）を使う。
    コンテンツ順: [目標タイル画像, 現状レンダリングタイル画像, テキスト（欠陥説明＋
    対象セクションの html/css/js 断片＋制約）]。

    Args:
        generator: ClaudeImageGenerator（_call_tool / _image_block を持つ）。
        target_tile_b64: 目標側タイル画像（base64）。
        rendered_tile_b64: 現状レンダリングタイル画像（base64）。
        section_code: 対象セクションの断片コード {"html","css","js"}。
        defect_summary: 欠陥の説明（低スコアセクション・スコア値など）。
        ns: 名前空間クラス名（例 "sec-2"、先頭ドットなし）。
        target_media_type / rendered_media_type: 各画像のメディアタイプ。
        max_tokens: 最大出力トークン（未指定時は generator 側既定）。

    Returns:
        Patch のリスト（0件の場合あり）。

    Raises:
        ImageGenerationError: 拒否・API エラー・tool_use ブロック不在時（generator 側）。
    """
    prompt = render_prompt(
        "patch_prompt.j2",
        ns=ns,
        defect_summary=defect_summary,
        html_code=section_code.get("html", ""),
        css_code=section_code.get("css", ""),
        js_code=section_code.get("js", ""),
    )

    content_blocks: List[dict] = [
        generator._image_block(target_tile_b64, target_media_type),
        generator._image_block(rendered_tile_b64, rendered_media_type),
        {"type": "text", "text": prompt},
    ]

    tool_input = await generator._call_tool(
        system=None,
        content_blocks=content_blocks,
        tool=APPLY_PATCHES_TOOL,
        max_tokens=max_tokens,
    )
    return _coerce_patches(tool_input.get("patches"))


_FILE_TO_KEY = {"html": "html", "css": "css", "js": "js"}


def _deleted_line_count(search: str, replace: str) -> int:
    """1パッチの「削除行数」を返す（純増は 0）。

    search の行数から replace の行数を引いた値。負（コンテンツ純増）は 0 とみなす。
    """
    removed = search.count("\n") + 1
    added = replace.count("\n") + 1
    return max(0, removed - added)


def apply_patches(
    code: dict, patches: List[Patch], ns: str
) -> Tuple[dict, List[dict]]:
    """各パッチを厳密適用し、(適用後コード, 採否レコード列) を返す。

    採用条件（すべて満たす場合のみ適用）:
      1. search が対象ファイル内に「ちょうど1回」出現する（0回・複数回は棄却）。
      2. CSS パッチは適用後の当該ファイル全体を validate_and_scope_css(ns) にかけ、
         名前空間違反（`global selector ... replaced` / `dropped rule` 警告）が
         新たに発生しないこと。違反なら棄却。
      3. このパッチ適用による削除行数を累積し、settings.PATCH_MAX_DELETED_LINES を
         超えないこと。超える場合は棄却（以降のパッチも同じ上限で判定を続ける）。

    パッチは提出順に逐次適用する。採用されたパッチの効果は後続パッチの判定に反映される。

    Args:
        code: 対象コード {"html","css","js"}（この dict は変更しない。コピーを返す）。
        patches: 適用するパッチ列。
        ns: 名前空間クラス名（例 "sec-2"、先頭ドットなし）。CSS 検査に使う。

    Returns:
        (new_code, records)
        - new_code: {"html","css","js"} の適用後コピー。
        - records: 各パッチについて
          {"file","reason","applied":bool,"rejected_reason":str|"", "deleted_lines":int}
    """
    new_code = {
        "html": code.get("html", ""),
        "css": code.get("css", ""),
        "js": code.get("js", ""),
    }
    records: List[dict] = []
    deleted_budget = settings.PATCH_MAX_DELETED_LINES
    deleted_so_far = 0

    for patch in patches:
        key = _FILE_TO_KEY.get(patch.file)
        record: dict = {
            "file": patch.file,
            "reason": patch.reason,
            "applied": False,
            "rejected_reason": "",
            "deleted_lines": 0,
        }

        if key is None:
            record["rejected_reason"] = f"unknown file target: {patch.file!r}"
            records.append(record)
            continue

        current = new_code[key]
        occurrences = current.count(patch.search)

        if patch.search == "":
            record["rejected_reason"] = "empty search string"
            records.append(record)
            continue
        if occurrences == 0:
            record["rejected_reason"] = "search string not found (0 matches)"
            records.append(record)
            continue
        if occurrences > 1:
            record["rejected_reason"] = f"search string is ambiguous ({occurrences} matches)"
            records.append(record)
            continue

        deleted = _deleted_line_count(patch.search, patch.replace)
        record["deleted_lines"] = deleted
        if deleted_so_far + deleted > deleted_budget:
            record["rejected_reason"] = (
                f"exceeds deleted-line budget "
                f"({deleted_so_far}+{deleted} > {deleted_budget})"
            )
            records.append(record)
            continue

        candidate = current.replace(patch.search, patch.replace, 1)

        # CSS パッチは適用後に名前空間検査。違反が出れば棄却（元の CSS を保持）。
        if key == "css":
            _scoped, warnings = validate_and_scope_css(candidate, ns)
            violations = [
                w
                for w in warnings
                if "global selector" in w or "dropped rule" in w
            ]
            if violations:
                record["rejected_reason"] = (
                    f"CSS namespace violation after patch: {'; '.join(violations)}"
                )
                records.append(record)
                continue

        # 採用。
        new_code[key] = candidate
        deleted_so_far += deleted
        record["applied"] = True
        records.append(record)

    return new_code, records
