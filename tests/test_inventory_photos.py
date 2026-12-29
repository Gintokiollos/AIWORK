"""Unit tests for Inventory Photo Audit Trail (permanent local archiving + CSV sync)."""

from __future__ import annotations

from pathlib import Path

from core.db import WorkbenchDB
from services.inventory_service import InventoryService


def test_inventory_photo_archive_on_dialogue_and_manual_attach(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "inv_photos.db")
    svc = InventoryService(db, llm=None, csv_path=tmp_path / "inventory" / "cleaning_inventory.csv")

    src1 = tmp_path / "receipt_1.jpg"
    src2 = tmp_path / "shelf_2.png"
    src1.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG1")
    src2.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG2")

    # 1. Attach photo directly during conversational intake
    updated, csv_p, msg = svc.process_dialogue("剛進貨 20 瓶漂白水放總倉", photo_paths=[src1])
    assert len(updated) == 1
    assert "留存 1 張照片" in msg

    item = svc.list_items()[0]
    photos = svc.get_item_photos(item)
    assert len(photos) == 1
    archived_1 = Path(photos[0])
    assert archived_1.exists()
    assert archived_1.parent == svc.photos_dir

    # Deleting original source file must NOT affect archived audit trail photo
    src1.unlink()
    assert archived_1.exists()

    # 2. Manually attach a second proof photo to the existing item
    saved2, csv_p = svc.attach_photos(int(item["item_id"]), [src2], note="月底盤點貨架拍照")
    photos2 = svc.get_item_photos(saved2)
    assert len(photos2) == 2
    assert all(Path(p).exists() for p in photos2)

    # 3. Verify CSV includes the 留痕照片 column with count & filenames
    csv_text = csv_p.read_text(encoding="utf-8-sig")
    assert "留痕照片" in csv_text
    assert "2 張" in csv_text

    # 4. Verify audit log recorded the photo attachments
    logs = svc.list_logs(10)
    assert any("照片留痕" in str(lg.get("action") or "") for lg in logs)
