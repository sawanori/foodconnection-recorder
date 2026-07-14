"""
サイトスクレイパー

Playwrightを使用してWebサイトの素材を収集します。
"""
import base64
import json
import logging
import os
from typing import Any, Dict, List, cast
from urllib.parse import urljoin

from playwright.async_api import async_playwright

logger = logging.getLogger(__name__)

# 固定ビューポートサイズ
VIEWPORT_WIDTH = 1366
VIEWPORT_HEIGHT = 768

# データサイズ制限（Claude コンテキスト制限対策）
MAX_DATA_SIZE = 100000  # 100KB
MAX_ELEMENTS = 500
MAX_STYLESHEETS = 5

# task_008: ロゴ・アイコン等の実DL用ガード。
IMAGE_DOWNLOAD_TIMEOUT = 15  # 秒（1ファイルあたり）
IMAGE_DOWNLOAD_MAX_BYTES = 10 * 1024 * 1024  # 10MB


class ScrapingError(Exception):
    """スクレイピングエラー"""
    pass


class SiteScraper:
    """サイトスクレイパークラス"""

    async def scrape(self, url: str, timeout: int = 30000) -> Dict[str, Any]:
        """
        サイトの素材を収集

        Args:
            url: スクレイピング対象URL
            timeout: タイムアウト（ミリ秒）

        Returns:
            スクレイピングデータ辞書

        Raises:
            ScrapingError: スクレイピング失敗時
        """
        async with async_playwright() as p:
            browser = None
            try:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(
                    viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT}
                )
                page = await context.new_page()

                logger.info(f"Scraping: {url}")

                # ページ読み込み
                try:
                    await page.goto(url, wait_until="networkidle", timeout=timeout)
                except Exception as e:
                    raise ScrapingError(f"Failed to load page: {url} - {e}")

                # 追加待機（動的コンテンツ）
                await page.wait_for_timeout(2000)

                # データ収集
                data = {
                    "url": url,
                    "title": await page.title(),
                    "html": await page.content(),
                    "viewport": {
                        "width": VIEWPORT_WIDTH,
                        "height": VIEWPORT_HEIGHT
                    },
                }

                # 計算済みスタイル取得
                data["computed_styles"] = await self._extract_computed_styles(page)

                # 外部スタイルシート取得
                data["stylesheets"] = await self._extract_stylesheets(page)

                # スクリーンショット（Base64）
                screenshot_bytes = await page.screenshot(full_page=True)
                data["screenshot_base64"] = base64.b64encode(screenshot_bytes).decode()

                # データサイズチェック・簡略化
                data = self._optimize_data_size(data)

                logger.info(f"Scraping completed: {url}")
                return data

            except ScrapingError:
                raise
            except Exception as e:
                raise ScrapingError(f"Unexpected error during scraping: {e}")
            finally:
                if browser:
                    await browser.close()

    async def _extract_computed_styles(self, page) -> list:
        """計算済みスタイルを抽出"""
        try:
            return cast(List[Any], await page.evaluate(f"""
                () => {{
                    const elements = document.querySelectorAll('*');
                    const styles = [];
                    const maxElements = {MAX_ELEMENTS};

                    for (let i = 0; i < Math.min(elements.length, maxElements); i++) {{
                        const el = elements[i];
                        const cs = getComputedStyle(el);
                        const rect = el.getBoundingClientRect();

                        styles.push({{
                            tag: el.tagName.toLowerCase(),
                            id: el.id || null,
                            classes: el.className || null,
                            rect: {{
                                x: Math.round(rect.x),
                                y: Math.round(rect.y),
                                width: Math.round(rect.width),
                                height: Math.round(rect.height)
                            }},
                            styles: {{
                                color: cs.color,
                                backgroundColor: cs.backgroundColor,
                                fontSize: cs.fontSize,
                                fontFamily: cs.fontFamily,
                                fontWeight: cs.fontWeight,
                                lineHeight: cs.lineHeight,
                                textAlign: cs.textAlign,
                                margin: cs.margin,
                                padding: cs.padding,
                                border: cs.border,
                                borderRadius: cs.borderRadius,
                                display: cs.display,
                                position: cs.position,
                                top: cs.top,
                                left: cs.left,
                                width: cs.width,
                                height: cs.height,
                                flexDirection: cs.flexDirection,
                                justifyContent: cs.justifyContent,
                                alignItems: cs.alignItems,
                                gap: cs.gap,
                                backgroundImage: cs.backgroundImage,
                                boxShadow: cs.boxShadow,
                                opacity: cs.opacity,
                                transform: cs.transform,
                                zIndex: cs.zIndex
                            }}
                        }});
                    }}
                    return styles;
                }}
            """))
        except Exception as e:
            logger.warning(f"Failed to extract computed styles: {e}")
            return []

    async def _extract_stylesheets(self, page) -> list:
        """外部スタイルシートを抽出"""
        try:
            return cast(List[Any], await page.evaluate(f"""
                () => {{
                    const sheets = [];
                    const maxSheets = {MAX_STYLESHEETS};

                    for (let i = 0; i < Math.min(document.styleSheets.length, maxSheets); i++) {{
                        const sheet = document.styleSheets[i];
                        try {{
                            const rules = [];
                            for (const rule of sheet.cssRules) {{
                                rules.push(rule.cssText);
                            }}
                            if (rules.length > 0) {{
                                sheets.push(rules.join('\\n'));
                            }}
                        }} catch (e) {{
                            // CORSエラーは無視
                        }}
                    }}
                    return sheets;
                }}
            """))
        except Exception as e:
            logger.warning(f"Failed to extract stylesheets: {e}")
            return []

    def _optimize_data_size(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """データサイズを最適化"""
        # スクリーンショットを除いたサイズをチェック
        data_without_screenshot = {k: v for k, v in data.items() if k != "screenshot_base64"}
        data_str = json.dumps(data_without_screenshot, ensure_ascii=False)

        if len(data_str) > MAX_DATA_SIZE:
            logger.warning(f"Data size ({len(data_str)}) exceeds limit, optimizing...")

            # スタイルを削減
            if len(data.get("computed_styles", [])) > 100:
                data["computed_styles"] = data["computed_styles"][:100]

            # スタイルシートを削減
            if len(data.get("stylesheets", [])) > 3:
                data["stylesheets"] = data["stylesheets"][:3]

            # 再チェック
            data_str = json.dumps(data_without_screenshot, ensure_ascii=False)
            logger.info(f"Optimized data size: {len(data_str)}")

        return data

    async def capture_page(self, url: str, screenshot_path: str, timeout: int = 30000) -> Dict[str, Any]:
        """Fetch a live page and save its full-page screenshot to disk (task_011).

        Loads `url`, waits for network idle + a short settle, writes a full-page
        PNG to `screenshot_path`, and returns the live DOM/context needed as
        brush-up ground truth: {"html", "computed_styles", "screenshot_path",
        "viewport", "title"}. Unlike `scrape`, the screenshot is written to a
        file (not base64) so it can be used directly as an evaluation target.

        Raises:
            ScrapingError: if the page fails to load.
        """
        async with async_playwright() as p:
            browser = None
            try:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(
                    viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT}
                )
                page = await context.new_page()
                logger.info(f"Capturing live page for brush-up: {url}")
                try:
                    await page.goto(url, wait_until="networkidle", timeout=timeout)
                except Exception as e:
                    raise ScrapingError(f"Failed to load page: {url} - {e}")
                await page.wait_for_timeout(2000)

                os.makedirs(os.path.dirname(os.path.abspath(screenshot_path)), exist_ok=True)
                await page.screenshot(path=screenshot_path, full_page=True)

                data: Dict[str, Any] = {
                    "url": url,
                    "title": await page.title(),
                    "html": await page.content(),
                    "computed_styles": await self._extract_computed_styles(page),
                    "screenshot_path": screenshot_path,
                    "viewport": {"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT},
                }
                logger.info(f"Live page captured: {url} -> {screenshot_path}")
                return data
            except ScrapingError:
                raise
            except Exception as e:
                raise ScrapingError(f"Unexpected error during capture: {e}")
            finally:
                if browser:
                    await browser.close()

    async def collect_image_urls(self, url: str, timeout: int = 20000) -> List[str]:
        """
        実サイトの画像URL一覧を収集する（task_008: ロゴ等の実DL用）。

        <img src> と CSS background-image: url() の両方を収集し、相対URLは
        絶対URLへ解決する。data: URI は除外する。

        Args:
            url: 対象サイトURL
            timeout: ページ読み込みタイムアウト（ミリ秒）

        Returns:
            絶対URLのリスト（重複除去・出現順）。取得失敗時は空リスト
            （呼び出し側で切出しフォールバックへ委ねるため例外は送出しない）。
        """
        async with async_playwright() as p:
            browser = None
            try:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(
                    viewport={"width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT}
                )
                page = await context.new_page()
                await page.goto(url, wait_until="networkidle", timeout=timeout)

                raw_urls = await page.evaluate(
                    """
                    () => {
                        const urls = new Set();
                        document.querySelectorAll('img[src]').forEach(img => urls.add(img.src));
                        document.querySelectorAll('*').forEach(el => {
                            const bg = getComputedStyle(el).backgroundImage;
                            const match = bg && bg.match(/url\\((['"]?)(.*?)\\1\\)/);
                            if (match && match[2]) urls.add(match[2]);
                        });
                        return Array.from(urls);
                    }
                    """
                )
                await context.close()

                resolved: List[str] = []
                seen = set()
                for raw in raw_urls:
                    if not raw or raw.startswith("data:"):
                        continue
                    absolute = urljoin(url, raw)
                    if absolute not in seen:
                        seen.add(absolute)
                        resolved.append(absolute)
                return resolved
            except Exception as e:  # noqa: BLE001 - best-effort; caller falls back to crop
                logger.warning(f"Failed to collect image URLs from {url}: {e}")
                return []
            finally:
                if browser:
                    await browser.close()

    async def download_image(self, image_url: str, dest_path: str) -> bool:
        """
        1枚の画像を実DLして dest_path に保存する（task_008: ロゴ等の実DL用）。

        Args:
            image_url: 画像の絶対URL
            dest_path: 保存先パス

        Returns:
            成功時 True、タイムアウト・サイズ超過・HTTPエラー時は False
            （例外は送出しない。呼び出し側で切出しフォールバックへ委ねる）。
        """
        try:
            import httpx

            async with httpx.AsyncClient(
                timeout=IMAGE_DOWNLOAD_TIMEOUT, follow_redirects=True
            ) as client:
                async with client.stream("GET", image_url) as response:
                    response.raise_for_status()
                    total = 0
                    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
                    with open(dest_path, "wb") as f:
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > IMAGE_DOWNLOAD_MAX_BYTES:
                                logger.warning(
                                    f"Download exceeded max size for {image_url}"
                                )
                                return False
                            f.write(chunk)
            return os.path.exists(dest_path) and os.path.getsize(dest_path) > 0
        except Exception as e:  # noqa: BLE001 - best-effort; caller falls back to crop
            logger.warning(f"Failed to download image {image_url}: {e}")
            return False
