"""
デザイン抽出サービス

HTML/CSSまたは画像からデザイン要素（色、フォントなど）を抽出します。

task_007: extract_from_html は page_spec.build_page_spec の新ロジック
（rgb()/hsl() 対応・近似色クラスタリング・背景/アクセント分離）を呼ぶ
薄いラッパに縮退した。戻り値の形式 {colors, fonts} は既存呼び出し元
（replicator_runner.py）との互換のため維持している。
"""
import logging
from typing import Dict, List

from PIL import Image

from .page_spec import build_page_spec

logger = logging.getLogger(__name__)

class DesignExtractor:
    """デザイン抽出クラス"""

    def extract_from_html(self, html_content: str) -> Dict[str, List[str]]:
        """
        HTMLコンテンツからデザイン要素を抽出

        page_spec.build_page_spec による強化された色抽出（HEX/rgb()/hsl()対応・
        近似色クラスタリング・背景/アクセント分離）とフォント抽出を利用する。

        Args:
            html_content: HTMLソースコード

        Returns:
            {
                "colors": ["#ffffff", "#000000", ...],
                "fonts": ["Roboto", "Noto Sans JP", ...]
            }
        """
        spec = build_page_spec(html_content)

        # 背景・アクセントを優先しつつ、全色から上位5つを補う（後方互換の件数維持）。
        ordered_colors: List[str] = []
        for c in spec.colors.get("background", []) + spec.colors.get("accent", []) + spec.colors.get("all", []):
            if c not in ordered_colors:
                ordered_colors.append(c)

        return {
            "colors": ordered_colors[:5],
            "fonts": spec.fonts[:3],
        }

    def extract_from_image(self, image_path: str) -> Dict[str, List[str]]:
        """
        画像から主要な色を抽出

        Args:
            image_path: 画像パス

        Returns:
            {
                "colors": ["#ffffff", "#000000", ...],
                "fonts": [] # 画像からのフォント抽出は困難なため空
            }
        """
        try:
            img = Image.open(image_path)
            if img.mode != 'RGB':
                img = img.convert('RGB')

            # 画像を小さくリサイズして処理を高速化
            img.thumbnail((150, 150))

            # 色の頻度を計算
            colors = img.getcolors(img.width * img.height)

            # 頻度順にソート (count, (r, g, b))
            sorted_colors = sorted(colors, key=lambda x: x[0], reverse=True)

            hex_colors = []
            for _, color in sorted_colors:
                hex_c = '#{:02x}{:02x}{:02x}'.format(*color)
                hex_colors.append(hex_c)
                if len(hex_colors) >= 5:
                    break

            return {
                "colors": hex_colors,
                "fonts": []
            }
        except Exception as e:
            logger.error(f"Failed to extract colors from image: {e}")
            return {"colors": [], "fonts": []}
