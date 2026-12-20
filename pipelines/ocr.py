"""Local OCR and conservative receipt parsing. No manifest or claim access."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

import cv2
import numpy as np
from PIL import Image, ImageOps

if TYPE_CHECKING:
    import tesserocr  # type: ignore[import-untyped]


def preprocess(image: Image.Image) -> Image.Image:
    gray = np.array(ImageOps.exif_transpose(image).convert("L"))
    if gray.shape[1] < 480:
        gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, np.ones((35, 35), np.uint8))
    gray = cv2.divide(gray, background, scale=255)
    gray = cv2.normalize(gray, None, 0, 255, cv2.NORM_MINMAX)
    lines = cv2.HoughLinesP(
        cv2.Canny(gray, 60, 140),
        1,
        np.pi / 360,
        80,
        minLineLength=min(gray.shape) // 2,
        maxLineGap=10,
    )
    if lines is not None and lines.size:
        angles = [
            float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))
            for x1, y1, x2, y2 in lines.reshape(-1, 4)
        ]
        angle = median(angles)
        if abs(angle) > 80:
            gray = cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE)
        elif 0.5 < abs(angle) < 15:
            h, w = gray.shape
            gray = cv2.warpAffine(
                gray, cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1), (w, h), borderValue=255
            )
    return Image.fromarray(gray)


@dataclass(frozen=True)
class WasmEngine:
    node: str
    folder: Path

    def recognize(self, image: Image.Image) -> str:
        buffer = BytesIO()
        image.convert("RGB").save(buffer, format="PNG")
        try:
            result = subprocess.run(
                [self.node, Path(__file__).with_name("tesseract") / "read.cjs", self.folder],
                input=buffer.getvalue(),
                capture_output=True,
                timeout=30,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Local Tesseract.js failed. Check the OCR installation.") from exc
        return result.stdout.decode("utf-8").strip()


def read(api: tesserocr.PyTessBaseAPI | WasmEngine, image: Image.Image) -> str:
    if isinstance(api, WasmEngine):
        return api.recognize(image)
    api.SetImage(image.convert("RGB"))
    api.SetSourceResolution(300)
    return str(api.GetUTF8Text()).strip()


FINAL = re.compile(
    r"^(?:grand total|invoice total|total(?: paid| due| amount)?|"
    r"amount (?:due|paid)|balance due|net payable)\b",
    re.I,
)
NUMBER = r"(?:[0-9]{1,15}|[0-9]{1,3}(?:,[0-9]{3}){1,4}|[0-9]{1,3}(?:\.[0-9]{3}){1,4})[.,][0-9]{2}"
CURRENCY = r"(?:US\$|[A-Z]{3}|€|£)"
IDENTIFIER = re.compile(
    r"^(?:receipt|order|ticket|invoice|booking|reference)\s*(?:(?:no\.?|id|number)\s*[:#]?|[:#])\s*"
    r"([A-Z0-9]+(?:-[A-Z0-9]+)*)(?=\s|$)",
    re.I,
)
DATE = re.compile(
    r"(?<![\w-])(?:\d{4}-\d\d-\d\d|\d\d[./]\d\d[./]\d{4}|\d{1,2} [A-Za-z]{3} \d{4}|"
    r"[A-Za-z]{3} \d{1,2}, \d{4})$"
)
BANNERS = {
    "tax invoice",
    "travel receipt",
    "payment receipt",
    "sales receipt",
    "receipt",
    "invoice",
}


def minor(value: str) -> int | None:
    whole = value[:-3]
    if value[-3] in whole:
        return None
    return int(whole.replace(",", "").replace(".", "") + value[-2:])


def printed_date(line: str) -> str | None:
    match = DATE.search(line)
    if match:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d.%m.%Y", "%b %d, %Y"):
            try:
                return datetime.strptime(match[0], fmt).date().isoformat()
            except ValueError:
                pass
    return None


def parse(text: str) -> dict[str, str | int | None]:
    rows = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    merchant = next((r for r in rows if r.casefold() not in BANNERS), None)
    if merchant and (
        FINAL.match(merchant)
        or IDENTIFIER.match(merchant)
        or printed_date(merchant)
        or re.match(r"^(?:subtotal|tax|vat|tip)\b", merchant, re.I)
    ):
        merchant = None
    numbers = {m[1] for r in rows if (m := IDENTIFIER.match(r)) and any(c.isdigit() for c in m[1])}
    days = {day for r in rows if (day := printed_date(r))}
    result: dict[str, str | int | None] = dict(
        merchant=merchant,
        receipt_number=next(iter(numbers)) if len(numbers) == 1 else None,
        transaction_date=next(iter(days)) if len(days) == 1 else None,
        currency=None,
        total_minor=None,
    )
    totals = [r[m.end() :].strip().removeprefix(":").strip() for r in rows if (m := FINAL.match(r))]
    if len(totals) == 1:
        m = re.fullmatch(rf"({CURRENCY})\s*({NUMBER})|({NUMBER})\s*({CURRENCY})", totals[0], re.I)
        if m and (amount := minor(m[2] or m[3])) is not None:
            code = (m[1] or m[4]).upper()
            result.update(
                currency={"US$": "USD", "€": "EUR", "£": "GBP"}.get(code, code), total_minor=amount
            )
    return result


def breakdown(text: str) -> dict[str, object]:
    rows = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    fields: dict[str, object] = {}
    items = []
    started = False
    labels = {
        "subtotal": "subtotal",
        "net amount": "subtotal",
        "sales tax": "tax",
        "tax": "tax",
        "vat": "tax",
        "tip": "tip",
        "gratuity": "tip",
    }
    for line in rows:
        if FINAL.match(line):
            break
        if printed_date(line) or IDENTIFIER.match(line):
            started = True
            continue
        if not started:
            continue
        match = re.fullmatch(rf"(.{{1,500}}?)\s+({NUMBER})", line)
        if not match or (amount := minor(match[2])) is None:
            continue
        name = match[1].rstrip(":")
        if name.casefold() in labels:
            key = labels[name.casefold()] + "_minor"
            if key in fields:
                return {}
            fields[key] = amount
        elif "subtotal_minor" not in fields:
            items.append({"description": name, "amount_minor": amount})
    return {**fields, "items": items} if "subtotal_minor" in fields else {}


@contextmanager
def engine(folder: Path) -> Iterator[tesserocr.PyTessBaseAPI | WasmEngine]:
    if not (folder / "eng.traineddata").is_file():
        raise RuntimeError("Missing English weights. Run python -m pipelines.setup_ocr")
    try:
        import tesserocr
    except ImportError as exc:
        node = shutil.which("node")
        if not node:
            raise RuntimeError("Native Tesseract unavailable and Node.js missing") from exc
        yield WasmEngine(node, folder.resolve())
        return
    with tesserocr.PyTessBaseAPI(
        path=str(folder), lang="eng", psm=tesserocr.PSM.SINGLE_BLOCK
    ) as api:
        yield api
