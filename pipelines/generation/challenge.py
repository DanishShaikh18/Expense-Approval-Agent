"""Hand-authored challenge documents. No imports from receipt or enterprise generators."""

from dataclasses import dataclass
from datetime import date

from PIL import Image, ImageDraw

from pipelines.generation.fonts import receipt_font


@dataclass(frozen=True)
class Document:
    layout: str
    name: str
    identifier: str | None
    day: date
    total: int | None
    currency: str | None
    lines: tuple[str, ...]


def cases() -> list[Document]:
    day = date(2026, 10, 17)
    rows = []
    for layout, name, identifier, header, lines, final, currency, total in (
        (
            "rail",
            "Granite Rail",
            "GR-481",
            "Booking ID: GR-481|17 Oct 2026",
            ("Central to North  42.00", "Net amount  42.00", "VAT  8.40"),
            "Balance due: 50.40 GBP",
            "GBP",
            5040,
        ),
        (
            "retail",
            "Copper Goods",
            "CG287",
            "Invoice No. CG287|Date: 2026-10-17",
            ("Monitor  1,200.00", "Subtotal  1,200.00", "Sales tax  96.00"),
            "Invoice total: USD 1,296.00",
            "USD",
            129600,
        ),
        (
            "cafe",
            "Canal Bistro",
            "5729",
            "Order #5729|17.10.2026",
            ("Plate  16,00", "Coffee  4,00", "Subtotal  20,00", "VAT  2,00"),
            "Amount paid  22,00 EUR",
            "EUR",
            2200,
        ),
        (
            "parking",
            "Elm Parking",
            "EP-204",
            "Reference: EP-204|Oct 17, 2026",
            ("Day parking  12.00", "Subtotal  12.00", "Tax  1.20"),
            "TOTAL: US$13.20",
            "USD",
            1320,
        ),
    ):
        for variant in ("complete", "missing_id", "truncated", "conflict"):
            parts = header.split("|")
            if variant == "missing_id":
                parts = parts[1:]
            parts.extend(lines)
            if variant != "truncated":
                parts.append(final)
            if variant == "conflict":
                parts.append("TOTAL USD 99.99")
            valid = variant in {"complete", "missing_id"}
            rows.append(
                Document(
                    layout + "-" + variant,
                    name,
                    None if variant == "missing_id" else identifier,
                    day,
                    total if valid else None,
                    currency if valid else None,
                    tuple(parts),
                )
            )
    return rows


def draw(doc: Document) -> Image.Image:
    family = doc.layout.split("-")[0]
    width, font, heading, center = {
        "rail": (800, "arial", "TRAVEL RECEIPT", False),
        "retail": (860, "segoeui", "TAX INVOICE", False),
        "cafe": (460, "consola", "", True),
        "parking": (590, "cour", "PAYMENT RECEIPT", True),
    }[family]
    face = receipt_font(font, 26)
    img = Image.new("RGB", (width, 600), "white")
    pen = ImageDraw.Draw(img)
    x = width // 2 if center else 24
    y = 22
    for text in ([heading] if heading else []) + [doc.name, *doc.lines]:
        if "  " in text and not center:
            label, amount = text.rsplit("  ", 1)
            pen.text((width - 24, y), amount, font=face, fill="black", anchor="rt")
            text = label
        pen.text((x, y), text, font=face, fill="#142235", anchor="mt" if center else "lt")
        y += 44 if family != "cafe" else 36
        if text == doc.name and not center:
            pen.line((22, y - 9, width - 22, y - 9), fill="#444444", width=2)
    return img.crop((0, 0, width, y + 16))


def holdout() -> list[Document]:
    """Additional layouts authored after freezing the parser. Keep scores separate."""
    rows = []
    for family, merchant, reference, day, headers, amount, code, value in (
        (
            "kiosk",
            "Harbor Print",
            "98154",
            date(2026, 8, 11),
            ("Ticket #98154", "11/08/2026", "Poster A3  19.00", "Subtotal  19.00", "Tax  1.52"),
            "Total due  USD 20.52",
            "USD",
            2052,
        ),
        (
            "service",
            "West Studio",
            "WS-885",
            date(2026, 9, 14),
            (
                "Invoice number: WS-885",
                "Date: 14 Sep 2026",
                "Editing fee  460.00",
                "Subtotal  460.00",
                "VAT  92.00",
            ),
            "Net payable: 552.00 GBP",
            "GBP",
            55200,
        ),
    ):
        for variant in ("original", "small", "cropped", "duplicate_total"):
            parts = list(headers)
            if variant != "cropped":
                parts.append(amount)
            if variant == "duplicate_total":
                parts.append("Amount paid USD 33.00")
            readable = variant in {"original", "small"}
            rows.append(
                Document(
                    family + "-" + variant,
                    merchant,
                    reference,
                    day,
                    value if readable else None,
                    code if readable else None,
                    tuple(parts),
                )
            )
    return rows


def draw_holdout(doc: Document) -> Image.Image:
    kiosk = doc.layout.startswith("kiosk")
    width = 410 if kiosk else 980
    img = Image.new("RGB", (width, 600), "#faf7ed" if kiosk else "white")
    painter = ImageDraw.Draw(img)
    font = receipt_font("consola" if kiosk else "times", 22 if kiosk else 31)
    y = 20
    for row in [doc.name, *doc.lines]:
        if not kiosk and "  " in row:
            row, price = row.split("  ")
            painter.text((width - 50, y), price, font=font, anchor="rt", fill="black")
        painter.text((15 if kiosk else 50, y), row, font=font, anchor="lt", fill="#171717")
        y += 32 if kiosk else 55
    img = img.crop((0, 0, width, y + 24))
    if doc.layout.endswith("-small"):
        img = img.resize((width // 2, img.height // 2), Image.Resampling.LANCZOS)
    return img
