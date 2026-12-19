"""Local OCR and conservative receipt parsing. No manifest or claim access."""

import re
from datetime import datetime
from pathlib import Path
from statistics import median

import cv2
import numpy as np
import tesserocr  # type: ignore[import-untyped]  # Native extension lacks PEP 561 metadata
from PIL import Image, ImageOps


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


def read(api: tesserocr.PyTessBaseAPI, image: Image.Image) -> str:
    api.SetImage(image.convert("RGB"))
    api.SetSourceResolution(300)
    return str(api.GetUTF8Text()).strip()


def parse(text: str) -> dict[str, str | int | None]:
    lines = text.strip().splitlines()
    result: dict[str, str | int | None] = {
        "merchant": lines[0].strip() if lines else None,
        "transaction_date": None,
        "receipt_number": None,
        "currency": None,
        "total_minor": None,
    }
    number = re.search(r"#\s*([0-9-]+)", text)
    if number:
        result["receipt_number"] = number[1]
    for line in lines:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d.%m.%Y"):
            try:
                result["transaction_date"] = (
                    datetime.strptime(line[-len(datetime(2025, 1, 1).strftime(fmt)) :], fmt)
                    .date()
                    .isoformat()
                )
                break
            except ValueError:
                continue
    totals = re.findall(
        r"^(?:grand +total|total(?: +paid)?|amount +due) +([A-Z]{3}) +(\d+)[.,](\d{2}) *$",
        text,
        re.I | re.M,
    )
    if len(totals) == 1:
        code, units, cents = totals[0]
        result.update(currency=code.upper(), total_minor=int(units) * 100 + int(cents))
    return result


def breakdown(text: str) -> dict[str, object]:
    """Read item rows between the dated identifier and the printed subtotal."""
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    start = next(
        (
            i
            for i, line in enumerate(rows)
            if re.match(r"^(receipt|order|invoice|ticket)\s*#", line, re.I)
        ),
        None,
    )
    if start is None:
        return {}
    fields: dict[str, object] = {}
    items = []
    for line in rows[start + 1 :]:
        if re.match(r"^(total|grand total|amount due)\b", line, re.I):
            break
        match = re.fullmatch(r"(.{1,500}?)\s+(\d{1,15})[.,](\d{2})", line)
        if not match:
            continue
        name = match[1].strip()
        amount = int(match[2] + match[3])
        if name.lower() in {"subtotal", "tax", "tip"}:
            key = name.lower() + "_minor"
            if key in fields:
                return {}
            fields[key] = amount
        elif "subtotal_minor" not in fields and name:
            items.append({"description": name, "amount_minor": amount})
    return {**fields, "items": items} if "subtotal_minor" in fields else {}


def engine(folder: Path) -> tesserocr.PyTessBaseAPI:
    return tesserocr.PyTessBaseAPI(path=str(folder), lang="eng", psm=tesserocr.PSM.SINGLE_BLOCK)
