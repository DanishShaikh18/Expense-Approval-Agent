"""Keep original faces when installed. Linux builders can use DejaVu."""

import os
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont


@lru_cache(maxsize=24)
def receipt_font(face: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    suffix = ("bd" if face in {"arial", "cour"} else "b") if bold else ""
    original = f"{face}{suffix}.ttf"
    family = "SansMono" if face in {"cour", "consola"} else "Serif" if face == "times" else "Sans"
    fallback = f"DejaVu{family}{'-Bold' if bold else ''}.ttf"
    candidates = [original, fallback]
    if "WINDIR" in os.environ:
        candidates.insert(0, str(Path(os.environ["WINDIR"]) / "Fonts" / original))
    for filename in candidates:
        try:
            return ImageFont.truetype(filename, size)
        except OSError:
            continue
    raise OSError("Install DejaVu fonts (Ubuntu: fonts-dejavu-core) to render synthetic receipts")
