"""
PageSpec: 実DOMをテキスト/構造の正典にする（task_007）。

source.html（実 DOM）から、生成モデルが VLM の OCR に頼らずに使える
「一字一句のground truth」を抽出する。

- text_inventory: DOM順の可視テキスト（ブロック要素単位で分割、空白正規化）
- headings: 見出し階層（h1〜h6）
- links: aタグのテキストとhref
- image_urls: imgタグのsrc / background-image のURL
- colors: HEX/rgb()/rgba()/hsl() を正規化し、近似色クラスタリングの上で
  背景色候補とアクセント色候補に分離
- fonts: font-family の第一候補を重複排除して順序保持

design_extractor.extract_from_html はこのモジュールの build_page_spec を
呼ぶ薄いラッパに縮退した（後方互換の {colors, fonts} 形式は維持）。
"""
import colorsys
import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# script/style/noscript の中身は可視テキストに含めない。
_SKIP_TEXT_TAGS = {"script", "style", "noscript", "template"}

# DOM順テキスト抽出でブロック境界とみなすタグ（この開始/終了で
# インベントリのエントリを区切る）。
_BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "nav", "main",
    "aside", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th", "tr",
    "table", "ul", "ol", "blockquote", "pre", "figcaption", "figure",
    "button", "label", "form", "br", "hr",
}

_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

_GENERIC_FONT_FALLBACKS = {"sans-serif", "serif", "monospace", "cursive", "fantasy", "inherit", "initial", "unset"}

# 色抽出用の正規表現
_HEX_PATTERN = re.compile(r"#(?:[0-9a-fA-F]{3}){1,2}(?![0-9a-fA-F])")
_RGB_PATTERN = re.compile(
    r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*[\d.]+\s*)?\)"
)
_HSL_PATTERN = re.compile(
    r"hsla?\(\s*(\d{1,3}(?:\.\d+)?)\s*,\s*(\d{1,3}(?:\.\d+)?)%\s*,\s*(\d{1,3}(?:\.\d+)?)%\s*(?:,\s*[\d.]+\s*)?\)"
)
_FONT_FAMILY_PATTERN = re.compile(r"font-family\s*:\s*([^;}]+)", re.IGNORECASE)
_URL_PATTERN = re.compile(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)")

# 近似色クラスタリングの丸め単位（各チャンネル16単位）。
_CLUSTER_STEP = 16
# 明度がこの値を超えると背景（白系/薄グレー）候補とみなす。
_BACKGROUND_LIGHTNESS_THRESHOLD = 0.95
# 明度がこの値未満だと黒近傍として背景候補に含める。
_BLACK_LIGHTNESS_THRESHOLD = 0.12
# 彩度がこの値を超えるとアクセント色候補とみなす。
_ACCENT_SATURATION_THRESHOLD = 0.35


@dataclass
class PageSpec:
    """source.html から抽出したテキスト/構造/デザインの ground truth。"""

    text_inventory: List[str] = field(default_factory=list)
    headings: List[Dict[str, object]] = field(default_factory=list)
    links: List[Dict[str, str]] = field(default_factory=list)
    image_urls: List[str] = field(default_factory=list)
    colors: Dict[str, List[str]] = field(default_factory=lambda: {"background": [], "accent": [], "all": []})
    fonts: List[str] = field(default_factory=list)

    def to_prompt_block(self, *, max_text_items: Optional[int] = None) -> str:
        """
        プロンプト注入用に整形したテキストブロックを返す。

        text_inventory は基本的に全件保持する（テキスト忠実度が最優先のため）。
        max_text_items を指定した場合のみ、超過分を省略メッセージに畳む。
        headings/links/colors/fonts は要約表示。
        """
        lines: List[str] = []

        items = self.text_inventory
        omitted = 0
        if max_text_items is not None and len(items) > max_text_items:
            omitted = len(items) - max_text_items
            items = items[:max_text_items]

        lines.append("### テキストインベントリ（DOM順・一字一句そのまま使用）")
        if items:
            for i, text in enumerate(items, start=1):
                lines.append(f"{i}. {text}")
            if omitted:
                lines.append(f"...(以下 {omitted} 件省略。ただし省略分も実際のページには存在するため無視しないこと)")
        else:
            lines.append("(テキストなし)")

        if self.headings:
            lines.append("")
            lines.append("### 見出し階層")
            for h in self.headings:
                lines.append(f"- h{h['level']}: {h['text']}")

        if self.links:
            lines.append("")
            lines.append("### リンク一覧")
            for link in self.links:
                lines.append(f"- \"{link['text']}\" -> {link['href']}")

        if self.image_urls:
            lines.append("")
            lines.append("### 実画像URL一覧")
            for url in self.image_urls:
                lines.append(f"- {url}")

        if any(self.colors.values()):
            lines.append("")
            lines.append("### 色")
            if self.colors.get("background"):
                lines.append(f"- 背景候補: {', '.join(self.colors['background'])}")
            if self.colors.get("accent"):
                lines.append(f"- アクセント候補: {', '.join(self.colors['accent'])}")

        if self.fonts:
            lines.append("")
            lines.append(f"### フォント: {', '.join(self.fonts)}")

        return "\n".join(lines)


class _VisibleTextExtractor(HTMLParser):
    """
    可視テキストをDOM順に抽出するパーサ。

    - script/style/noscript/template の中身は無視する
    - コメントは無視する（HTMLParser はデフォルトでコメントをテキストとして
      流さないが、handle_comment を no-op にして明示的に保証する）
    - ブロック要素の開始/終了でテキストの蓄積を区切り、インベントリの
      1エントリとする（空白正規化・空エントリ除外）
    - 見出し(h1-h6)、リンク(a)、画像URL(img src)、フォント(style内)、
      色（style属性・<style>タグ）も同時に収集する
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0  # script/style 等のネスト深度
        self._skip_tag_stack: List[str] = []  # 現在スキップ中のタグ名スタック
        self._current_chunk: List[str] = []
        self.text_inventory: List[str] = []

        self.headings: List[Dict[str, object]] = []
        self._heading_stack: List[tuple] = []  # (level, chunk parts)

        self.links: List[Dict[str, str]] = []
        self._link_stack: List[tuple] = []  # (href, chunk parts)

        self.image_urls: List[str] = []
        self._seen_image_urls: set = set()

        self.raw_style_blocks: List[str] = []  # <style> タグの中身（background-image url() 抽出用）

    # -- タグ処理 -------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self._handle_start(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self._handle_start(tag, attrs, self_closing=True)

    def _handle_start(self, tag: str, attrs: list, *, self_closing: bool) -> None:
        attr_dict = {k: (v or "") for k, v in attrs}

        if tag in _SKIP_TEXT_TAGS:
            self._skip_depth += 1
            self._skip_tag_stack.append(tag)

        if self._skip_depth == 0 and tag in _BLOCK_TAGS:
            self._flush_chunk()

        if tag == "img":
            src = attr_dict.get("src")
            if src:
                self._add_image_url(src)

        style_attr = attr_dict.get("style")
        if style_attr:
            for url in _URL_PATTERN.findall(style_attr):
                self._add_image_url(url)

        if tag in _HEADING_TAGS and self._skip_depth == 0:
            level = int(tag[1])
            self._heading_stack.append((level, []))

        if tag == "a" and self._skip_depth == 0:
            href = attr_dict.get("href", "")
            self._link_stack.append((href, []))

        if self_closing and tag in _SKIP_TEXT_TAGS:
            self._skip_depth -= 1
            if self._skip_tag_stack:
                self._skip_tag_stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in _HEADING_TAGS and self._heading_stack:
            level, parts = self._heading_stack.pop()
            text = _normalize_whitespace("".join(parts))
            if text:
                self.headings.append({"level": level, "text": text})

        if tag == "a" and self._link_stack:
            href, parts = self._link_stack.pop()
            text = _normalize_whitespace("".join(parts))
            if text or href:
                self.links.append({"text": text, "href": href})

        if self._skip_depth == 0 and tag in _BLOCK_TAGS:
            self._flush_chunk()

        if tag in _SKIP_TEXT_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            if self._skip_tag_stack:
                self._skip_tag_stack.pop()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            # <style> の中身は色抽出のために保持する（可視テキストには含めない）。
            if self._skip_tag_stack and self._skip_tag_stack[-1] == "style":
                self.raw_style_blocks.append(data)
            return
        self._current_chunk.append(data)
        for i in range(len(self._heading_stack)):
            level, parts = self._heading_stack[i]
            parts.append(data)
        for i in range(len(self._link_stack)):
            href, parts = self._link_stack[i]
            parts.append(data)

    def handle_comment(self, data: str) -> None:
        # コメントは可視テキストに含めない（no-op）。
        return

    # -- ヘルパー -------------------------------------------------

    def _flush_chunk(self) -> None:
        if not self._current_chunk:
            return
        text = _normalize_whitespace("".join(self._current_chunk))
        self._current_chunk = []
        if text:
            self.text_inventory.append(text)

    def _add_image_url(self, url: str) -> None:
        url = url.strip()
        if not url or url.startswith("data:"):
            return
        if url not in self._seen_image_urls:
            self._seen_image_urls.add(url)
            self.image_urls.append(url)

    def close(self) -> None:
        super().close()
        self._flush_chunk()


def _normalize_whitespace(text: str) -> str:
    """連続空白（改行・タブ含む）を単一スペースに正規化し前後をトリムする。"""
    return re.sub(r"\s+", " ", text).strip()


def _hsl_to_hex(hue: float, saturation: float, lightness: float) -> str:
    """CSS の hsl(h, s%, l%) を #rrggbb に変換する。"""
    r, g, b = colorsys.hls_to_rgb((hue % 360) / 360.0, lightness / 100.0, saturation / 100.0)
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


def _hex_to_rgb(hex_color: str) -> tuple:
    """#fff / #ffffff -> (r, g, b) の0-255タプル。"""
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _cluster_key(rgb: tuple) -> tuple:
    """各チャンネルを _CLUSTER_STEP 単位で丸めた近似色クラスタキー。"""
    return tuple(round(c / _CLUSTER_STEP) * _CLUSTER_STEP for c in rgb)


def _extract_all_colors(content: str) -> List[str]:
    """
    HEX / rgb() / rgba() / hsl() / hsla() を全て hex に正規化し、
    出現頻度順（同頻度は初出順）で返す。
    """
    counts: Dict[str, int] = {}
    order: List[str] = []

    def _record(hex_color: str) -> None:
        hex_color = hex_color.lower()
        if hex_color not in counts:
            counts[hex_color] = 0
            order.append(hex_color)
        counts[hex_color] += 1

    for match in _HEX_PATTERN.findall(content):
        h = match.lower()
        if len(h) == 4:  # "#abc" -> "#aabbcc"
            h = "#" + "".join(ch * 2 for ch in h[1:])
        _record(h)

    for m in _RGB_PATTERN.finditer(content):
        r, g, b = (max(0, min(255, int(v))) for v in m.groups())
        _record("#{:02x}{:02x}{:02x}".format(r, g, b))

    for m in _HSL_PATTERN.finditer(content):
        hue, sat, lig = (float(v) for v in m.groups())
        _record(_hsl_to_hex(hue, sat, lig))

    order.sort(key=lambda c: -counts[c])
    return order


def _cluster_and_classify(hex_colors: List[str]) -> Dict[str, List[str]]:
    """
    近似色をクラスタ統合し、背景候補（白/薄グレー/黒近傍）と
    アクセント候補（高彩度）に分離する。

    クラスタ代表色は、そのクラスタで最初に出現した hex を採用する
    （_extract_all_colors は頻度降順で返すため、先頭ほど支配的）。
    """
    cluster_representative: Dict[tuple, str] = {}
    cluster_order: List[tuple] = []

    for hex_color in hex_colors:
        rgb = _hex_to_rgb(hex_color)
        key = _cluster_key(rgb)
        if key not in cluster_representative:
            cluster_representative[key] = hex_color
            cluster_order.append(key)

    background: List[str] = []
    accent: List[str] = []
    all_clustered: List[str] = []

    for key in cluster_order:
        hex_color = cluster_representative[key]
        r, g, b = _hex_to_rgb(hex_color)
        _hue, lightness, saturation = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)

        all_clustered.append(hex_color)

        if lightness > _BACKGROUND_LIGHTNESS_THRESHOLD or lightness < _BLACK_LIGHTNESS_THRESHOLD:
            background.append(hex_color)
        elif saturation > _ACCENT_SATURATION_THRESHOLD:
            accent.append(hex_color)
        # 中間彩度・中間明度（グレー寄りの中間色等）はどちらにも分類しない。

    return {"background": background, "accent": accent, "all": all_clustered}


def _extract_fonts(content: str) -> List[str]:
    """font-family の第一候補を出現順に重複排除して抽出する。"""
    fonts: List[str] = []
    seen: set = set()

    for match in _FONT_FAMILY_PATTERN.findall(content):
        families = [f.strip().strip("\"'") for f in match.split(",")]
        if not families:
            continue
        first = families[0]
        if not first or first.lower() in _GENERIC_FONT_FALLBACKS:
            continue
        if first not in seen:
            seen.add(first)
            fonts.append(first)

    return fonts


def build_page_spec(html_content: str) -> PageSpec:
    """
    source.html から PageSpec を構築する。

    Args:
        html_content: HTML ソース文字列

    Returns:
        PageSpec（テキストインベントリ・見出し・リンク・画像URL・色・フォント）
    """
    import html as html_module

    parser = _VisibleTextExtractor()
    try:
        parser.feed(html_content)
        parser.close()
    except Exception as e:
        logger.warning(f"Failed to parse HTML for PageSpec, returning partial result: {e}")

    # HTMLParser(convert_charrefs=True) は文字参照を自動デコードするが、
    # 属性値（href等）や取りこぼしに備えて明示的にも unescape する。
    text_inventory = [html_module.unescape(t) for t in parser.text_inventory]
    headings = [
        {"level": h["level"], "text": html_module.unescape(str(h["text"]))}
        for h in parser.headings
    ]
    links = [
        {"text": html_module.unescape(link["text"]), "href": html_module.unescape(link["href"])}
        for link in parser.links
    ]

    # html_content 自体に <style> タグの中身・style 属性値も含まれるため、
    # 色抽出は元のソース全体に対して行えば十分。
    all_colors = _extract_all_colors(html_content)
    colors = _cluster_and_classify(all_colors)

    fonts = _extract_fonts(html_content)

    # <style> ブロック内の background-image: url(...) も実画像URLとして拾う
    # （style 属性側の url() は _handle_start で既に収集済み）。
    image_urls = list(parser.image_urls)
    seen_image_urls = set(image_urls)
    for style_block in parser.raw_style_blocks:
        for url in _URL_PATTERN.findall(style_block):
            url = url.strip()
            if url and not url.startswith("data:") and url not in seen_image_urls:
                seen_image_urls.add(url)
                image_urls.append(url)

    return PageSpec(
        text_inventory=text_inventory,
        headings=headings,
        links=links,
        image_urls=image_urls,
        colors=colors,
        fonts=fonts,
    )
