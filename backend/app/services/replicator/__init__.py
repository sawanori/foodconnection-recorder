"""
サイト複製サービス

Webサイトをスクレイピングし、Claude CLIを使用してHTML/CSS/JSを生成します。
画像ベースの生成もサポートしています（Claude / Gemini）。
"""
from .base_image_generator import (
    BaseImageGenerator,
    ImageGenerationError,
    TileRequiredError,
    create_image_generator,
)
from .claude_image_generator import ClaudeImageGenerator
from .gemini_image_generator import GeminiImageGenerator
from .image_comparator import ImageComparator
from .multi_section_generator import MultiSectionGenerator
from .site_scraper import SiteScraper
from .verifier import Verifier

__all__ = [
    "SiteScraper",
    "Verifier",
    "ImageComparator",
    # 画像ジェネレーター
    "BaseImageGenerator",
    "ImageGenerationError",
    "TileRequiredError",
    "create_image_generator",
    "ClaudeImageGenerator",
    "GeminiImageGenerator",
    "MultiSectionGenerator",
]
