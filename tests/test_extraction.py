from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from backend.ai.extraction import Extractor, Header, message, reconcile
from backend.core.config import Settings
from evaluations.compare import summarize
from evaluations.replay import replay


def header() -> Header:
    return Header.model_validate(
        dict(
            merchant="Cafe",
            transaction_date="2026-01-02",
            receipt_number="012-1",
            currency="USD",
            total="100.01",
        )
    )


def test_schema() -> None:
    assert header().fields()["total_minor"] == 10001
    assert header().fields()["receipt_number"] == "012-1"
    invalid: list[dict[str, object]] = [
        {"total": "-2.00"},
        {"total": "0.009"},
        {"total": 1.2},
        {"currency": "US"},
        {"transaction_date": "2025-02-29"},
        {"approve": True},
    ]
    for change in invalid:
        with pytest.raises(ValidationError):
            Header.model_validate(header().model_dump() | change)


def test_inputs() -> None:
    for text in [" ", "a" * 6001]:
        with pytest.raises(ValueError):
            message(text)
    assert "data:image/png;base64," in str(message(Image.new("L", (8, 8))).content)
    with pytest.raises(ValueError, match="explicitly"):
        Extractor(Settings(mode="replay"), "text")


def test_retry() -> None:
    with patch("backend.ai.extraction.ChatOllama") as chat:
        chain = chat.return_value.with_structured_output.return_value
        extractor = Extractor(Settings(mode="live"), "text")
        chain.invoke.side_effect = [httpx.ReadTimeout("test"), header()]
        assert extractor.extract("receipt") == (header(), 2, None)
        chain.invoke.side_effect = ValueError("invalid response")
        assert extractor.extract("receipt") == (None, 2, "ValueError")
        chain.invoke.side_effect = ConnectionError("offline")
        assert extractor.extract("receipt") == (None, 1, "ConnectionError")
        with pytest.raises(TypeError):
            extractor.extract(Image.new("RGB", (4, 4)))


def test_failures_never_count_as_abstention() -> None:
    rows = [
        dict(ms=10, variant="crop", error="timeout", attempts=2, errors={}),
        dict(ms=11, variant="crop", error=None, attempts=1, errors={"total_minor": [None, 1200]}),
        dict(ms=12, variant="crop", error=None, attempts=1, errors={}),
    ]
    scores = summarize(rows)
    assert scores["abstain"] == [1, 3]
    assert scores["wrong_total"] == scores["failures"] == scores["retries"] == 1


def test_unprinted_total_cannot_support_approval() -> None:
    result = reconcile(header(), "Cafe\nSubtotal USD 90.00\nTax 10.01")
    assert result.total_minor is None
    assert "UNVERIFIED_TOTAL_MINOR" in result.quality_flags
    assert reconcile(None, "").quality_flags == ("EXTRACTION_FAILED",)
    clean = reconcile(header(), "Cafe\nReceipt #012-1 2026-01-02\nTOTAL USD 100.01")
    assert clean.total_minor == 10001 and not clean.quality_flags


def test_no_cloud_or_empty_call() -> None:
    with pytest.raises(ValueError, match="local"):
        Extractor(Settings(mode="live", model="remote:cloud"), "text")
    with patch("backend.ai.extraction.ChatOllama") as chat:
        extractor = Extractor(Settings(mode="live"), "text")
        assert extractor.extract("  ") == (None, 0, "InvalidInput")
        chat.return_value.with_structured_output.return_value.invoke.assert_not_called()


def test_recorded_benchmarks_are_paired() -> None:
    scores = replay(Path("evaluations/reports/phase4"))
    assert set(scores) == {"ocr", "text", "vision"}
    for result in scores.values():
        assert result["n"] == 32
        assert result["total_minor"][1] == 30
        assert result["abstain"][1] == 2
