import hashlib
import json
import subprocess
import sys
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest
from PIL import Image

from evaluations.ocr import summary
from pipelines.generation.receipts import CATALOG, VARIANTS, generate, render, source, validate
from pipelines.ocr import WasmEngine, engine, parse, preprocess, read


def test_dataset(tmp_path: Path) -> None:
    rows = generate(tmp_path)
    assert len(rows) == 168
    assert len({r["source_id"] for r in rows}) == 80
    for split in ("development", "held_out"):
        group = [r for r in rows if r["split"] == split]
        assert set(CATALOG) == {r["category"] for r in group}
        assert set(VARIANTS) <= {r["variant"] for r in group}
        assert len({r["evidence"]["currency"] for r in group}) == 5
    for r in rows:
        assert hashlib.sha256((tmp_path / r["file"]).read_bytes()).hexdigest() == r["sha256"]
        if r["variant"] == "duplicate":
            assert (tmp_path / r["file"]).read_bytes() == (
                tmp_path / f"{r['source_id']}-clean.png"
            ).read_bytes()
    with pytest.raises(ValueError, match="leakage"):
        validate([rows[0], dict(rows[1], split="held_out")])
    rows[0]["evidence"]["total_minor"] += 1
    with pytest.raises(ValueError, match="arithmetic"):
        validate(rows)


def test_parser() -> None:
    fields = parse("Oak & Thyme\nTicket #123456-99  03/12/2025\nSubtotal 10,00\nTOTAL EUR 12,20")
    assert fields == dict(
        merchant="Oak & Thyme",
        receipt_number="123456-99",
        transaction_date="2025-12-03",
        currency="EUR",
        total_minor=1220,
    )
    assert parse("Subtotal USD 87.10")["total_minor"] is None
    assert parse("TOTAL USD 12.20\nTOTAL USD 15.12")["total_minor"] is None
    assert parse("")["merchant"] is None


def test_preprocess() -> None:
    img, _ = render(source(0, Random(42)))
    # The rotated width is 464, below the 480px upscaling threshold.
    raw = img.tobytes()
    result = preprocess(img.transpose(Image.Transpose.ROTATE_90))
    assert result.size == (img.width * 2, img.height * 2) and result.mode == "L"
    assert img.tobytes() == raw
    assert preprocess(Image.new("RGB", (200, 300), "white")).size == (400, 600)


def test_local_tesseract() -> None:
    folder = Path("data/tessdata")
    if not (folder / "eng.traineddata").exists():
        pytest.skip("Run python -m pipelines.setup_ocr for the live OCR test")
    row = source(1, Random(42))
    img, cut = render(row)
    with engine(folder) as api:
        assert parse(read(api, img))["total_minor"] == row["evidence"]["total_minor"]
        assert parse(read(api, img.crop((0, 0, img.width, cut))))["total_minor"] is None


def test_wasm_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = Path("data/tessdata")
    if (
        not (folder / "eng.traineddata").exists()
        or not Path("pipelines/tesseract/node_modules/tesseract.js").is_dir()
    ):
        pytest.skip("Install the local WebAssembly OCR runtime and weights")
    monkeypatch.setitem(sys.modules, "tesserocr", None)
    with engine(folder) as api, Image.open("data/fixtures/ocr/R019-clean.png") as image:
        assert isinstance(api, WasmEngine)
        assert parse(read(api, preprocess(image)))["total_minor"] == 33349


def test_wasm_timeout(tmp_path: Path) -> None:
    with (
        patch("pipelines.ocr.subprocess.run", side_effect=subprocess.TimeoutExpired("node", 30)),
        pytest.raises(RuntimeError, match="Tesseract.js"),
    ):
        read(WasmEngine("node", tmp_path), Image.new("RGB", (10, 10)))


def test_missing_weights(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="English weights"), engine(tmp_path):
        pytest.fail("OCR started without weights")


def test_fixture_scoring() -> None:
    folder = Path("data/fixtures/ocr")
    rows = json.loads((folder / "manifest.json").read_text())
    validate(rows)
    for row in rows:
        assert hashlib.sha256((folder / row["file"]).read_bytes()).hexdigest() == row["sha256"]
    results = [
        dict(mode="raw", split="development", variant=v, errors={})
        for v in ("duplicate", "clean", "crop")
    ]
    counts = summary(results)["development_raw"]
    assert counts["total_minor"] == [1, 1]
    assert counts["merchant"] == [2, 2]
    assert counts["crop_abstentions"] == [1, 1]
