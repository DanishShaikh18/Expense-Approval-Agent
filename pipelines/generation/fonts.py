"""Fonts used by both synthetic receipt renderers."""

from functools import lru_cache

from PIL import ImageFont


@lru_cache(maxsize=24)
def receipt_font(face: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    suffix = ("bd" if face in {"arial", "cour"} else "b") if bold else ""
    return ImageFont.truetype(f"{face}{suffix}.ttf", size)
