import json
from pathlib import Path

import pytest

from evaluations.end_to_end import item_counts, verify
from pipelines.ocr import breakdown


def test_item_boundaries() -> None:
    txt = "Shop\nReceipt #12 2026-01-01\nTea 2,00\nTea 2,00\nSubtotal 4,00\nTax 0,40"
    item = dict(description="Tea", amount_minor=200)
    assert breakdown(txt + "\nTOTAL EUR 4,40\nTip 9.00") == dict(
        items=[item, item], subtotal_minor=400, tax_minor=40
    )
    assert breakdown("Tea 2.00\nSubtotal 2.00") == {}
    assert breakdown(txt + "\nSubtotal 8.00") == {}
    assert breakdown("Ticket #9\nTea 210\nSubtotal 2.10")["items"] == []
    assert item_counts([item, item], [item]) == (1, 1, 0)
    assert item_counts([item], [item, item]) == (1, 0, 1)


def test_published_gate() -> None:
    report = json.loads(Path("evaluations/reports/end-to-end.json").read_text(encoding="utf8"))
    verify(report)
    assert report["extraction"]["items"]["f1"] > 0.9
    assert report["trusted"]["summary"]["approved_valid"] == 6


@pytest.mark.parametrize("fault", ["approval", "recovery", "hold", "citation", "missing", "reason"])
def test_regression_detection(fault: str) -> None:
    report = json.loads(Path("evaluations/reports/end-to-end.json").read_text(encoding="utf8"))
    batch = report["trusted"]
    if fault == "approval":
        batch["records"][1]["status"] = "approved"
    elif fault == "recovery":
        batch["restored"] -= 1
    elif fault == "hold":
        batch["active_holds"] = 1
    elif fault == "citation":
        report["citations"]["matched_source"] -= 1
    elif fault == "missing":
        batch["records"].pop()
    else:
        batch["records"][1]["codes"] = []
    with pytest.raises(ValueError):
        verify(report)
