"""字幕与简谱共用的字体清单和字体选择。

字体文件优先随仓库分发（exports/fonts/）；Windows 上还可选系统字体。
选择结果同时用于 libass 样式（字族名）和 Pillow 简谱绘制（字体文件路径）。
"""
import os
from pathlib import Path

FONT_DIR = Path(__file__).with_name("fonts")
SCORE_FONT = FONT_DIR / "NotoSansCJKsc-Regular.otf"
WINDOWS_FONTS = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
SCORE_FONTS = {
    "arial": ("Arial 粗体（旧版）", "Arial", WINDOWS_FONTS / "arialbd.ttf"),
    "yahei": ("微软雅黑粗体", "Microsoft YaHei", WINDOWS_FONTS / "msyhbd.ttc"),
    "liberation": ("Liberation Sans Bold", "Liberation Sans", FONT_DIR / "LiberationSans-Bold.ttf"),
    "noto": ("Noto Sans CJK SC", "Noto Sans CJK SC", SCORE_FONT),
}
DEFAULT_SCORE_FONT = "arial" if os.name == "nt" and SCORE_FONTS["arial"][2].is_file() else "noto"


def available_score_fonts():
    """当前机器实际可用的字体：仓库自带字体总是可用，Windows 系统字体按文件存在判断。"""
    return {key: label for key, (label, _, path) in SCORE_FONTS.items()
            if (path.parent == FONT_DIR or os.name == "nt") and path.is_file()}


def score_typeface(key):
    """返回 libass 字体族和打印简谱用的字体文件；未知或不可用时回退到 Noto。"""
    _, family, path = SCORE_FONTS[key if key in available_score_fonts() else "noto"]
    return family, path
