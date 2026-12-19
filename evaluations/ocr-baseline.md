# Receipt OCR baseline v1

Seed 42, Windows, Tesseract 5.5.4, English tessdata_fast 4.1.0, single-block segmentation. Run the README commands to reproduce. Each entry shows exact matches / scored images. Compare the same parser on raw pixels and on processed pixels. Amounts are integer minor units.

| Field | Development raw | Development processed | Held-out raw | Held-out processed |
|---|---:|---:|---:|---:|
| Merchant | 113/128 | 128/128 | 28/32 | 32/32 |
| Date | 102/128 | 119/128 | 27/32 | 32/32 |
| Receipt number | 107/128 | 127/128 | 27/32 | 30/32 |
| Currency on total line | 95/120 | 119/120 | 24/30 | 30/30 |
| Visible total | 96/120 | 120/120 | 24/30 | 30/30 |
| Correct abstention on missing total | 8/8 | 8/8 | 2/2 | 2/2 |

80 source transactions each contribute a clean image and one transformed image. Eight extra exact copies exercise duplicate handling and are excluded from OCR scores. Split by source before transformation. Development has 64 transactions and held-out has 16. Source IDs, receipt numbers and file hashes must not cross splits. Both splits share fonts, merchants and templates.

Processing uses EXIF orientation, grayscale, 2x enlargement for narrow inputs, background division, contrast normalization and line-based skew correction. Sideways correction assumes a counterclockwise quarter turn. It cannot handle arbitrary orientations. OCR receives only pixels. The parser takes the first line as merchant and accepts one explicit total line. It does not extract individual items.

## Observed failures

- R021-low_res returned 857 instead of 857168-21. R022-blur missed 755674-22 entirely. Both are held-out cases. Do not infer uniqueness from a missing or partial identifier.
- R000-blur read USD as USO. R046-jpeg read 2026 as 2826. Validate codes and dates before using predictions.
- Inspect data/receipts-v1/results.json for each OCR transcript and field mismatch in expected, predicted order.

This is a controlled synthetic benchmark with four layout families, English text, illustrative taxes and simplified payment details. It does not establish performance on real phone photos, unseen layouts, handwriting or non-English receipts. Template-specific parsing and paired transformations make these results optimistic. Keep a separate real-world evaluation before making production claims.
