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
    assert "匯入 1 張照片" in msg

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

    # 3. Verify CSV includes the 照片 column with count & filenames
    csv_text = csv_p.read_text(encoding="utf-8-sig")
    assert "照片" in csv_text
    assert "2 張" in csv_text

    # 4. Verify audit log recorded the photo attachments
    logs = svc.list_logs(10)
    assert any("匯入照片" in str(lg.get("action") or "") for lg in logs)


def test_inventory_photos_reject_non_images_and_deduplicate_multi_item_batch(tmp_path: Path) -> None:
    import pytest

    db = WorkbenchDB(tmp_path / "inv_guard.db")
    svc = InventoryService(db, llm=None, csv_path=tmp_path / "inventory" / "cleaning_inventory.csv")

    # Reject non-image extension (.exe) and 0-byte image
    bad_exe = tmp_path / "evil.exe"
    bad_exe.write_bytes(b"MZ12345")
    empty_jpg = tmp_path / "empty.jpg"
    empty_jpg.write_bytes(b"")

    good_jpg = tmp_path / "delivery.jpg"
    good_jpg.write_bytes(b"\xff\xd8\xff\xe0REALJPEG")

    # Multi-item intake with 1 photo -> should create ONLY 1 archived file on disk (not 2)
    updated, _csv_p, msg = svc.process_dialogue(
        "剛進貨 20 瓶漂白水、10 支拖把放總倉",
        photo_paths=[good_jpg, bad_exe, empty_jpg],
    )
    assert len(updated) == 2
    assert "匯入 1 張照片" in msg
    archived_files = list(svc.photos_dir.iterdir())
    assert len(archived_files) == 1
    assert svc.get_item_photos(updated[0]) == svc.get_item_photos(updated[1])

    # Manual attach with only invalid files raises ValueError
    with pytest.raises(ValueError):
        svc.attach_photos(int(updated[0]["item_id"]), [bad_exe, empty_jpg])


def test_inventory_blocks_checkout_when_missing_or_insufficient_stock(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "inv_zero.db")
    svc = InventoryService(db, llm=None, csv_path=tmp_path / "inventory" / "cleaning_inventory.csv")

    # 1. Item does not exist -> blocked, MUST NOT create a 0-stock row
    updated, _p, msg = svc.process_dialogue("皇朝廣場領用 5 瓶漂白水")
    assert updated == []
    assert "庫存不足" in msg or "尚無" in msg
    assert svc.list_items() == []

    # 2. Item has 3 bottles, trying to take 5 -> blocked, stock remains 3
    svc.process_dialogue("進貨 3 瓶漂白水放總倉")
    updated2, _p2, msg2 = svc.process_dialogue("皇朝廣場領用 5 瓶漂白水")
    assert updated2 == []
    assert "不足以領用" in msg2
    assert svc.list_items()[0]["quantity"] == 3.0
