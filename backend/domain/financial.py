"""Deterministic checks. A risk signal is a review reason, not proof of fraud."""

import hashlib
import io
import unicodedata
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher

import numpy as np
from PIL import Image, ImageOps

from backend.domain.contracts import Claim, Contract, Evidence


class Signal(Contract):
    code: str
    reason: str
    related: tuple[str, ...] = ()
    resolution: str | None = None


def normalize(value: str | None) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value or "").casefold() if c.isalnum())


@dataclass(frozen=True)
class Signature:
    dhash: str
    merchant: str
    number: str
    day: date | None
    total_minor: int | None
    currency: str | None


def fingerprint(data: bytes, expected_sha256: str, e: Evidence) -> Signature:
    if not data or len(data) > 10_000_000 or hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("Invalid receipt size or SHA-256 mismatch")
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as img:
        if img.width * img.height > 16_000_000 or img.width < 32 or img.height < 32:
            raise ValueError("Invalid receipt dimensions")
        gray = ImageOps.exif_transpose(img).convert("L")
        if np.ptp(np.asarray(gray)) < 10:
            raise ValueError("Blank receipt")
        pixels = np.asarray(gray.resize((17, 16), Image.Resampling.LANCZOS))
        dhash = np.packbits(pixels[:, 1:] > pixels[:, :-1]).tobytes().hex()
    return Signature(
        dhash,
        normalize(e.merchant),
        normalize(e.receipt_number),
        e.transaction_date,
        e.total_minor,
        e.currency,
    )


def reconcile(claim: Claim, e: Evidence) -> list[Signal]:
    flags = []
    if (
        not normalize(e.merchant)
        or not e.transaction_date
        or not e.currency
        or e.total_minor is None
        or e.quality_flags
        or e.unreadable_fields
    ):
        flags.append(
            Signal(code="RECEIPT_UNREADABLE", reason="Missing or uncertain receipt fields")
        )
    for name, actual, expected in (
        ("AMOUNT", e.total_minor, claim.amount_minor),
        ("CURRENCY", e.currency, claim.currency),
        ("DATE", e.transaction_date, claim.expense_date),
    ):
        if actual is not None and actual != expected:
            flags.append(
                Signal(code=name + "_MISMATCH", reason=f"Claim {expected}, receipt {actual}")
            )
    if any(i.amount_minor is None for i in e.items):
        flags.append(Signal(code="INCOMPLETE_ITEMS", reason="Line item amount missing"))
    if e.subtotal_minor is not None:
        if e.items and all(i.amount_minor is not None for i in e.items):
            if sum(i.amount_minor or 0 for i in e.items) != e.subtotal_minor:
                flags.append(Signal(code="ITEM_SUM_MISMATCH", reason="Items differ from subtotal"))
        if e.total_minor is not None:
            known = e.subtotal_minor + (e.tax_minor or 0) + (e.tip_minor or 0)
            complete = e.tax_minor is not None and e.tip_minor is not None
            if known > e.total_minor or (complete and known != e.total_minor):
                flags.append(Signal(code="TOTAL_MISMATCH", reason="Components differ from total"))
    return flags


def compare(a: Signature, b: Signature) -> str | None:
    same_vendor = bool(
        a.merchant
        and b.merchant
        and SequenceMatcher(None, a.merchant, b.merchant, autojunk=False).ratio() >= 0.86
    )
    if same_vendor and a.number and a.number == b.number:
        return "Merchant and receipt number match"
    distance = (int(a.dhash, 16) ^ int(b.dhash, 16)).bit_count()
    same_day = a.day is not None and a.day == b.day
    same_total = (
        a.total_minor is not None and a.total_minor == b.total_minor and a.currency == b.currency
    )
    if distance <= 8 and (same_day or same_total):
        return f"Similar image ({distance}/256 bits differ) with matching date or total"
    if same_vendor and same_day and same_total:
        return "Similar merchant, same transaction date, currency and total"
    return None


def median_twice(values: list[int]) -> int:
    ordered = sorted(values)
    n = len(values)
    return ordered[n // 2] + ordered[(n - 1) // 2]


def outlier(amount: int, personal: list[int], department: list[int]) -> Signal | None:
    """Use exact integer arithmetic even for half-unit medians and zero MAD."""
    if len(personal) >= 5:
        sample, label = personal, "employee"
    elif len(department) >= 15:
        sample, label = department, "department"
    else:
        return None
    center = median_twice(sample)
    mad4 = median_twice([abs(2 * x - center) for x in sample])
    if 4 * amount > max(6 * center, 2 * center + 6 * mad4):
        return Signal(
            code="ANOMALOUS_SPENDING",
            reason=(
                f"{label} baseline ({len(sample)} purchases), amount {amount} exceeds "
                f"threshold {max(6 * center, 2 * center + 6 * mad4) // 4} minor units"
            ),
        )
    return None
