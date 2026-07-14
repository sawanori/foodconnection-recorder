"""
セクションパイプライン: 名前空間 + 決定的アセンブラ（task_009）。

セクション間の CSS/JS 衝突と文字列連結マージを構造的に廃止する。

構成要素:
  - SectionPlan / plan_sections: AnalysisResult.sections の y 範囲から
    「連続被覆・最小高さ・最大数」を正規化した分割計画を作る（analysis 不在時は
    従来同等の等分割にフォールバック）。
  - build_tokens_css: PageSpec（優先）または analysis.palette からデザイントークンを
    :root CSS 変数として決定的順序で生成する。
  - validate_and_scope_css: セクション CSS のトップレベルセレクタを `.sec-{ns}` 配下へ
    自動プレフィックスし、body/html/* 等のグローバルセレクタを `.sec-{ns}` へ置換する。
  - wrap_js_iife: セクション JS を IIFE で包み、グローバルスコープ汚染を防ぐ。
  - assemble: 固定スケルトン + tokens.css + セクション断片を決定的に結合する
    （同一入力 → バイト同一出力）。

設計上の割り切り:
  - CSS の解析は正規表現ベースの軽量実装。文字列リテラル内（content: "{...}" 等）や
    コメント内の `{`/`}` は考慮しない（HTML/CSS 断片生成では稀で、誤爆しても
    名前空間プレフィックスが1つ余計に付く程度で崩壊しない）。
  - トークン生成・アセンブルはいずれも辞書順ではなく「入力の出現順を保った決定的順序」で
    行うため、同一入力に対して常に同一のバイト列を返す。
"""
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pragma: no cover - 型チェック専用
    from .page_spec import PageSpec
    from .schemas import AnalysisResult

# 1セクションの最小高さ（px）。これ未満のセクションは隣接セクションへ併合する。
MIN_SECTION_HEIGHT = 200
# セクション数の上限。超過分は小さい順に隣へ併合する。
MAX_SECTIONS = 8
# analysis 不在時のフォールバック等分割で狙う1セクションあたりの高さ（px）。
FALLBACK_SECTION_TARGET_HEIGHT = 1800


@dataclass
class SectionPlan:
    """1セクションの分割計画。

    Attributes:
        index: 0 始まりのセクション番号（class="sec-{index}" に対応）。
        name: セクション名（analysis の SectionSpec.name、フォールバックは "section-N"）。
        y_start: 元スクリーンショット上の開始 y 座標（原寸）。
        y_end: 元スクリーンショット上の終了 y 座標（原寸、排他）。
        text_hint: PageSpec 全文の to_prompt_block() 出力（このセクション画像に写る
            範囲のみ使用する注記込み。PageSpec 不在なら空文字列）。
        assets: このセクションの y 範囲に y_center が入る AssetItem のリスト。
    """

    index: int
    name: str
    y_start: int
    y_end: int
    text_hint: str = ""
    assets: list = field(default_factory=list)


def _fallback_equal_sections(image_height: int) -> list[tuple[int, str]]:
    """analysis 不在時の等分割（従来同等）。

    ~FALLBACK_SECTION_TARGET_HEIGHT px ごと、最低3・最大 MAX_SECTIONS セクション。

    Returns:
        [(y_start, name), ...]（y_end は次要素の y_start か image_height）。
    """
    if image_height <= 0:
        return [(0, "section-1")]

    num = max(
        3,
        min(
            MAX_SECTIONS,
            (image_height + FALLBACK_SECTION_TARGET_HEIGHT - 1) // FALLBACK_SECTION_TARGET_HEIGHT,
        ),
    )
    section_h = image_height // num
    starts: list[tuple[int, str]] = []
    for i in range(num):
        y_start = i * section_h
        starts.append((y_start, f"section-{i + 1}"))
    return starts


def _normalize_ranges(
    raw: list[tuple[int, int, str]], image_height: int
) -> list[tuple[int, int, str]]:
    """(y_start, y_end, name) の並びを連続被覆・最小高さ・最大数へ正規化する。

    手順:
      1. y_start 昇順にソートし、0..image_height にクランプ。
      2. 隣接境界を中点調整して連続被覆（隙間・重複ゼロ）にする。先頭は 0、
         末尾は image_height に固定。
      3. 高さ MIN_SECTION_HEIGHT 未満のセクションを隣（短い方へ寄せる）へ併合。
      4. セクション数が MAX_SECTIONS を超える場合、最も小さいセクションを隣へ併合。
    """
    if not raw:
        return [(0, image_height, "section-1")]

    # 1) ソート + クランプ。
    items = sorted(
        (
            (max(0, min(s, image_height)), max(0, min(e, image_height)), name)
            for s, e, name in raw
        ),
        key=lambda t: (t[0], t[1]),
    )

    # 2) 連続被覆へ。境界は「前セクション y_end と次セクション y_start の中点」。
    bounds: list[int] = [0]
    for i in range(len(items) - 1):
        cur_end = items[i][1]
        nxt_start = items[i + 1][0]
        mid = (cur_end + nxt_start) // 2
        bounds.append(mid)
    bounds.append(image_height)

    covered: list[tuple[int, int, str]] = []
    for i, (_s, _e, name) in enumerate(items):
        y0 = bounds[i]
        y1 = bounds[i + 1]
        covered.append((y0, y1, name))

    # 単調増加を保証（中点調整で稀に逆転する場合の保険）。
    covered = _enforce_monotonic(covered, image_height)

    # 3) 最小高さ未満を併合。
    covered = _merge_small(covered)

    # 4) 最大数を超える場合、小さい順に併合。
    covered = _cap_max_sections(covered)

    return covered


def _enforce_monotonic(
    ranges: list[tuple[int, int, str]], image_height: int
) -> list[tuple[int, int, str]]:
    """境界が単調非減少になるよう y_end をクランプし、退化（y_end<=y_start）を除去する。"""
    fixed: list[tuple[int, int, str]] = []
    prev_end = 0
    for s, e, name in ranges:
        s = max(s, prev_end)
        e = max(e, s)
        fixed.append((s, e, name))
        prev_end = e
    if fixed:
        # 末尾を image_height に固定。
        s, _e, name = fixed[-1]
        fixed[-1] = (s, image_height, name)
    # 退化セクション（高さ0）は隣へ吸収されるよう除外する。
    return [(s, e, n) for s, e, n in fixed if e > s] or [(0, image_height, ranges[0][2])]


def _merge_small(ranges: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """MIN_SECTION_HEIGHT 未満のセクションを隣接セクションへ併合する。

    併合は「小さい方の隣（前が無ければ後）」へ寄せ、名前は高さの大きい側を残す。
    1セクションしか無い場合はそのまま返す。
    """
    if len(ranges) <= 1:
        return ranges

    changed = True
    work = list(ranges)
    while changed and len(work) > 1:
        changed = False
        for i, (s, e, name) in enumerate(work):
            if e - s >= MIN_SECTION_HEIGHT:
                continue
            # 併合先を決める（前優先。前が無ければ後）。
            if i > 0:
                ps, pe, pname = work[i - 1]
                merged_name = pname if (pe - ps) >= (e - s) else name
                work[i - 1] = (ps, e, merged_name)
                del work[i]
            else:
                ns, ne, nname = work[i + 1]
                merged_name = nname if (ne - ns) >= (e - s) else name
                work[i + 1] = (s, ne, merged_name)
                del work[i]
            changed = True
            break
    return work


def _cap_max_sections(ranges: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """セクション数が MAX_SECTIONS 以下になるまで、最小のセクションを隣へ併合する。"""
    work = list(ranges)
    while len(work) > MAX_SECTIONS:
        # 最小高さのセクションを探す。
        smallest_i = min(range(len(work)), key=lambda i: work[i][1] - work[i][0])
        s, e, name = work[smallest_i]
        if smallest_i > 0:
            ps, pe, pname = work[smallest_i - 1]
            merged_name = pname if (pe - ps) >= (e - s) else name
            work[smallest_i - 1] = (ps, e, merged_name)
            del work[smallest_i]
        else:
            ns, ne, nname = work[smallest_i + 1]
            merged_name = nname if (ne - ns) >= (e - s) else name
            work[smallest_i + 1] = (s, ne, merged_name)
            del work[smallest_i]
    return work


def plan_sections(
    analysis: Optional["AnalysisResult"],
    image_height: int,
    image_width: int,
    *,
    page_spec: Optional["PageSpec"] = None,
    assets: Optional[list] = None,
) -> list[SectionPlan]:
    """分割計画を作る。

    Args:
        analysis: 構造分析結果（sections の y 範囲を使用）。None なら等分割へフォールバック。
        image_height: 元スクリーンショットの高さ（原寸 px）。
        image_width: 元スクリーンショットの幅（原寸 px、ログ/将来拡張用）。
        page_spec: task_007 の PageSpec（各セクションの text_hint に注入）。
        assets: task_008 の AssetItem リスト（y_center で各セクションへ振り分け）。

    Returns:
        SectionPlan のリスト（index 昇順・連続被覆）。
    """
    from .assets import filter_assets_for_section  # 局所 import で循環参照を避ける。

    assets = assets or []
    text_hint = page_spec.to_prompt_block() if page_spec else ""

    if analysis is not None and analysis.sections:
        raw = [
            (int(sec.y_start), int(sec.y_end), sec.name or f"section-{i + 1}")
            for i, sec in enumerate(analysis.sections)
        ]
        normalized = _normalize_ranges(raw, image_height)
    else:
        starts = _fallback_equal_sections(image_height)
        raw = []
        for i, (y_start, name) in enumerate(starts):
            y_end = starts[i + 1][0] if i + 1 < len(starts) else image_height
            raw.append((y_start, y_end, name))
        # フォールバックは既に連続被覆だが、最小高さ・最大数の保証だけ通す。
        normalized = _enforce_monotonic(sorted(raw, key=lambda t: t[0]), image_height)
        normalized = _merge_small(normalized)
        normalized = _cap_max_sections(normalized)

    plans: list[SectionPlan] = []
    for index, (y_start, y_end, name) in enumerate(normalized):
        section_assets = filter_assets_for_section(assets, y_start, y_end)
        plans.append(
            SectionPlan(
                index=index,
                name=name,
                y_start=y_start,
                y_end=y_end,
                text_hint=text_hint,
                assets=section_assets,
            )
        )
    return plans


# ---------------------------------------------------------------------------
# トークン CSS 生成
# ---------------------------------------------------------------------------


def _sanitize_css_value(value: str) -> str:
    """CSS 値に混入し得る `;`/`}`/改行を除去し、宣言を壊さないようにする。"""
    return re.sub(r"[;{}\n\r]", "", value).strip()


def build_tokens_css(
    page_spec: Optional["PageSpec"],
    palette: Optional[list[str]] = None,
) -> str:
    """デザイントークンを :root CSS 変数として決定的順序で生成する。

    優先順位:
      1. PageSpec.colors（background / accent / all）・PageSpec.fonts
      2. どちらも無ければ analysis.palette（--color-N）
      3. どちらも無ければ空文字列

    変数命名（決定的・出現順）:
      - --color-bg-{i}: PageSpec.colors["background"]（i は1始まり）
      - --color-accent-{i}: PageSpec.colors["accent"]
      - --color-{i}: PageSpec 不在時の palette
      - --font-primary / --font-{i}: PageSpec.fonts（第1候補を primary）

    Returns:
        `:root { ... }` を含む CSS 文字列（トークンが1つも無ければ空文字列）。
    """
    lines: list[str] = []

    if page_spec is not None:
        bg = [c for c in page_spec.colors.get("background", []) if c]
        accent = [c for c in page_spec.colors.get("accent", []) if c]
        fonts = [f for f in page_spec.fonts if f]

        for i, color in enumerate(bg, start=1):
            lines.append(f"  --color-bg-{i}: {_sanitize_css_value(color)};")
        for i, color in enumerate(accent, start=1):
            lines.append(f"  --color-accent-{i}: {_sanitize_css_value(color)};")

        if fonts:
            lines.append(f"  --font-primary: {_sanitize_css_value(fonts[0])};")
            for i, font in enumerate(fonts[1:], start=2):
                lines.append(f"  --font-{i}: {_sanitize_css_value(font)};")

    # PageSpec から何も取れなかった場合のみ palette を使う。
    if not lines and palette:
        for i, color in enumerate((c for c in palette if c), start=1):
            lines.append(f"  --color-{i}: {_sanitize_css_value(color)};")

    if not lines:
        return ""

    return ":root {\n" + "\n".join(lines) + "\n}"


def token_var_names(tokens_css: str) -> list[str]:
    """tokens_css から定義済み CSS 変数名（--...）を出現順に抽出する。

    プロンプトへ「参照可能な変数一覧」を提示するために使う。
    """
    names: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"(--[A-Za-z0-9_-]+)\s*:", tokens_css):
        name = match.group(1)
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names


# ---------------------------------------------------------------------------
# CSS 名前空間検証 / 自動スコープ
# ---------------------------------------------------------------------------

# グローバルセレクタ（`.sec-{ns}` へ置換する対象）。単純セレクタとして現れた場合のみ。
_GLOBAL_SELECTOR_TOKENS = {"html", "body", "*", ":root"}

# @-rule のうち、内部を再帰検査するもの / 中身をそのまま許容するもの。
_NESTED_AT_RULES = ("media", "supports", "container", "layer")
_PASSTHROUGH_AT_RULES = ("keyframes", "font-face", "import", "charset", "namespace", "page")


def _split_top_level_blocks(css: str) -> list[tuple[str, str, str]]:
    """CSS をトップレベルの「(プレリュード, 本体, 種別)」列へ分割する。

    種別:
      - "rule": 通常のルール（プレリュード=セレクタ, 本体={...} の中身）
      - "at-nested": @media 等（本体を再帰検査する）
      - "at-passthrough": @keyframes/@font-face 等（本体はそのまま）
      - "at-statement": セミコロン終端の @-rule（@import 等。本体="")

    波括弧の対応で本体を切り出す（文字列リテラル内の波括弧は考慮しない割り切り）。
    """
    blocks: list[tuple[str, str, str]] = []
    i = 0
    n = len(css)
    prelude_start = 0
    while i < n:
        ch = css[i]
        if ch == "{":
            prelude = css[prelude_start:i]
            body, end = _read_balanced_body(css, i)
            kind = _classify_prelude(prelude)
            blocks.append((prelude.strip(), body, kind))
            i = end
            prelude_start = i
        elif ch == ";":
            prelude = css[prelude_start:i].strip()
            if prelude.startswith("@"):
                blocks.append((prelude, "", "at-statement"))
            # トップレベルの裸のセミコロンは無視（不正入力の保険）。
            i += 1
            prelude_start = i
        else:
            i += 1

    trailing = css[prelude_start:].strip()
    if trailing.startswith("@"):
        blocks.append((trailing, "", "at-statement"))
    return blocks


def _read_balanced_body(css: str, open_index: int) -> tuple[str, int]:
    """open_index の `{` に対応する `}` までの本体（中身）と、閉じ括弧の次の位置を返す。"""
    depth = 0
    i = open_index
    n = len(css)
    body_start = open_index + 1
    while i < n:
        c = css[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return css[body_start:i], i + 1
        i += 1
    # 閉じ括弧が無い（不正入力）: 残り全部を本体とみなす。
    return css[body_start:], n


def _classify_prelude(prelude: str) -> str:
    """プレリュード文字列からブロック種別を判定する。"""
    stripped = prelude.strip()
    if stripped.startswith("@"):
        name = re.match(r"@([A-Za-z-]+)", stripped)
        rule = name.group(1).lower() if name else ""
        if rule in _NESTED_AT_RULES:
            return "at-nested"
        return "at-passthrough"
    return "rule"


def _scope_selector_list(prelude: str, ns_class: str) -> tuple[str, list[str]]:
    """セレクタリスト（カンマ区切り）を名前空間スコープへ変換する。

    Returns:
        (変換後セレクタリスト, 警告リスト)
    """
    warnings: list[str] = []
    out_selectors: list[str] = []
    for selector in prelude.split(","):
        sel = selector.strip()
        if not sel:
            continue
        scoped, warn = _scope_single_selector(sel, ns_class)
        out_selectors.append(scoped)
        warnings.extend(warn)
    return ", ".join(out_selectors), warnings


def _scope_single_selector(selector: str, ns_class: str) -> tuple[str, list[str]]:
    """単一セレクタを `.{ns}` 配下へスコープする。

    ルール:
      - 既に `.{ns}` で始まる / `.{ns}` そのもの → そのまま（素通し）。
      - 先頭の単純セレクタが html/body/* → `.{ns}` に置換（残りの結合子・セレクタは維持）。
      - :root → 呼び出し側で別扱い（ここには来ない想定だが来たら素通し）。
      - それ以外 → 先頭に `.{ns} ` を付与（子孫結合）。
    """
    warnings: list[str] = []
    sel = selector.strip()

    if sel == ns_class or sel.startswith(ns_class + " ") or sel.startswith(ns_class + ".") \
            or sel.startswith(ns_class + ":") or sel.startswith(ns_class + ">") \
            or sel.startswith(ns_class + "~") or sel.startswith(ns_class + "+"):
        return sel, warnings

    if sel == ":root":
        return sel, warnings

    # 先頭の単純セレクタトークンを取り出す（結合子/属性/擬似の手前まで）。
    head_match = re.match(r"^([a-zA-Z][\w-]*|\*)", sel)
    if head_match:
        head = head_match.group(1)
        if head.lower() in _GLOBAL_SELECTOR_TOKENS or head == "*":
            rest = sel[head_match.end():]
            # body / html / * を .{ns} に置換（例: "body .x" -> ".sec-0 .x"、"*" -> ".sec-0"）。
            scoped = ns_class + rest
            warnings.append(f"global selector '{sel}' replaced with '{scoped.strip()}'")
            return scoped.strip(), warnings

    # 通常セレクタ: 先頭に子孫結合で名前空間を付与。
    return f"{ns_class} {sel}", warnings


def validate_and_scope_css(css: str, ns: str) -> tuple[str, list[str]]:
    """セクション CSS を名前空間 `.{ns}` へスコープし、(変換後CSS, 警告リスト) を返す。

    - トップレベルの通常ルール: セレクタが `.{ns}` プレフィックス・`:root` 以外なら
      自動で `.{ns}` を付与（body/html/* はグローバルとして `.{ns}` に置換）。
    - `:root` ルール: 素通し（トークン参照のため許容）。
    - `@media`/`@supports`/`@container`/`@layer`: 内部ルールを再帰検査。
    - `@keyframes`/`@font-face`/`@import` 等: 中身をそのまま許容（名前に ns を要求しない）。

    Args:
        css: セクションが生成した生 CSS。
        ns: 名前空間クラス名（例: "sec-0"、先頭のドットは付けない）。

    Returns:
        (名前空間スコープ済み CSS, 警告メッセージのリスト)

    Notes:
        正規表現/波括弧対応ベースの軽量実装。文字列リテラル内・コメント内の
        `{`/`}` は考慮しない割り切り（生成 CSS 断片では稀）。
    """
    if not css or not css.strip():
        return "", []

    ns_class = f".{ns}"
    warnings: list[str] = []
    out_parts: list[str] = []

    for prelude, body, kind in _split_top_level_blocks(css):
        if kind == "at-statement":
            out_parts.append(f"{prelude};")
            continue
        if kind == "at-passthrough":
            out_parts.append(f"{prelude} {{{body}}}")
            continue
        if kind == "at-nested":
            inner_scoped, inner_warnings = validate_and_scope_css(body, ns)
            warnings.extend(inner_warnings)
            out_parts.append(f"{prelude} {{\n{inner_scoped}\n}}")
            continue

        # 通常ルール。
        if prelude == ":root":
            out_parts.append(f":root {{{body}}}")
            continue
        scoped_prelude, sel_warnings = _scope_selector_list(prelude, ns_class)
        warnings.extend(sel_warnings)
        if not scoped_prelude:
            # セレクタが空（不正入力）: 破棄。
            warnings.append(f"dropped rule with empty selector (body preview: {body[:40]!r})")
            continue
        out_parts.append(f"{scoped_prelude} {{{body}}}")

    return "\n".join(out_parts), warnings


# ---------------------------------------------------------------------------
# JS スコープ
# ---------------------------------------------------------------------------


def wrap_js_iife(js: str, ns: str) -> str:
    """セクション JS を IIFE で包む（空なら空文字列を返す）。"""
    if not js or not js.strip():
        return ""
    return f"(function() {{ /* {ns} */\n{js}\n}})();"


# ---------------------------------------------------------------------------
# 決定的アセンブラ
# ---------------------------------------------------------------------------


def _escape_html_title(title: str) -> str:
    """<title> に入れるテキストの最小エスケープ（<, >, &）。"""
    return title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def assemble(sections: list[dict], tokens_css: str, page_title: str) -> dict:
    """セクション断片を固定スケルトンへ決定的に結合する。

    各セクション dict は {"html", "css", "js"} を持つ（すでに名前空間スコープ済みの
    前提。html はルートが <section class="sec-{i}"> の断片）。

    - HTML: 固定スケルトン（DOCTYPE/html/head[meta viewport, title, link styles.css]/body）に
      各セクション html を順に埋める。
    - CSS: :root トークン + 各セクション CSS の連結（名前空間済みなので衝突なし）。
    - JS: 各セクション JS（IIFE 済み前提）を連結。

    Returns:
        {"html", "css", "js"}。同一入力 → バイト同一出力。
    """
    title = _escape_html_title(page_title or "Replicated Page")

    html_body_parts: list[str] = []
    css_parts: list[str] = []
    js_parts: list[str] = []

    for section in sections:
        html_fragment = (section.get("html") or "").strip()
        if html_fragment:
            html_body_parts.append(html_fragment)
        css_fragment = (section.get("css") or "").strip()
        if css_fragment:
            css_parts.append(css_fragment)
        js_fragment = (section.get("js") or "").strip()
        if js_fragment:
            js_parts.append(js_fragment)

    body_html = "\n".join(html_body_parts)
    html = (
        "<!DOCTYPE html>\n"
        '<html lang="ja">\n'
        "<head>\n"
        '  <meta charset="UTF-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"  <title>{title}</title>\n"
        '  <link rel="stylesheet" href="styles.css">\n'
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        '  <script src="script.js"></script>\n'
        "</body>\n"
        "</html>\n"
    )

    css_sections = "\n\n".join(css_parts)
    if tokens_css.strip():
        css = tokens_css.strip() + ("\n\n" + css_sections if css_sections else "\n")
    else:
        css = css_sections + ("\n" if css_sections else "")

    js = "\n\n".join(js_parts)
    if js:
        js += "\n"

    return {"html": html, "css": css, "js": js}
