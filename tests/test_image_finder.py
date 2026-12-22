"""Unit tests for Module 5: Image Structure Finder against Pillow-generated ground truth."""

from __future__ import annotations

import csv
from pathlib import Path

from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.image_finder import ImageFinderService


def test_image_finder_batch_screening_and_csv_export(
    ensure_test_data: Path, mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    img_dir = ensure_test_data / "module5_images"
    gt_path = img_dir / "image_ground_truth.csv"
    with gt_path.open("r", encoding="utf-8-sig", newline="") as f:
        gt_rows = list(csv.DictReader(f))
    assert len(gt_rows) == 12

    image_paths = [img_dir / row["filename"] for row in gt_rows]
    ref_path = img_dir / "reference_target.png"
    assert ref_path.exists()

    svc = ImageFinderService(mock_llm, temp_db)
    results = svc.inspect_batch(
        image_paths,
        target_description="右上角紅色圓形接頭",
        reference_image_path=ref_path,
    )
    assert len(results) == 12

    by_name = {r.filename: r for r in results}
    for row in gt_rows:
        expected_hit = row["expected_matched"].lower() == "true"
        actual = by_name[row["filename"]]
        assert actual.matched is expected_hit, (
            f"Mismatch on {row['filename']}: expected {expected_hit}, got {actual}"
        )
        if expected_hit:
            assert actual.bucket == "命中"
        else:
            assert actual.bucket in ("未命中", "存疑")

    csv_out = svc.export_results_csv(results, output_dir=tmp_path)
    assert csv_out.exists()
    lines = csv_out.read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) == 13  # header + 12 images
