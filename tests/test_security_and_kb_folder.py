"""Tests for Windows DPAPI .env secret encryption and Knowledge Base folder recursive ingestion."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from core.config import AppConfig, SECRET_ENV_KEYS
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.secret_store import DPAPI_PREFIX, decrypt_secret, encrypt_secret, is_encrypted_secret
from services.knowledge_base import KnowledgeBaseService


def test_secret_store_dpapi_roundtrip_and_fail_closed() -> None:
    raw = "sk-super-secret-api-key-987654321"
    enc = encrypt_secret(raw)
    if sys.platform == "win32":
        assert enc.startswith(DPAPI_PREFIX)
        assert raw not in enc
        assert is_encrypted_secret(enc) is True
        # Idempotent if already encrypted
        assert encrypt_secret(enc) == enc
    assert decrypt_secret(enc) == raw

    # Legacy plaintext passes through transparently
    assert decrypt_secret("sk-legacy-plain") == "sk-legacy-plain"
    assert decrypt_secret("") == ""
    assert encrypt_secret("") == ""

    # Corrupted / foreign-machine DPAPI blob fails closed to empty string
    assert decrypt_secret(f"{DPAPI_PREFIX}NOT_VALID_CIPHERTEXT!!!") == ""


def test_app_config_encrypts_secrets_in_dotenv_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_p = tmp_path / ".env"
    for k in SECRET_ENV_KEYS:
        monkeypatch.delenv(k, raising=False)

    cfg = AppConfig(
        ai_mode="live",
        llm_base_url="https://router.example.com/v1",
        llm_api_key="sk-live-llm-secret",
        embedding_api_key="sk-live-emb-secret",
        video_api_key="sk-live-vid-secret",
        update_github_token="github_pat_readonly_secret",
    )
    cfg.save_to_env(env_p)

    disk_text = env_p.read_text(encoding="utf-8")
    if sys.platform == "win32":
        # Plaintext secrets must NEVER appear on disk in .env
        assert "sk-live-llm-secret" not in disk_text
        assert "sk-live-emb-secret" not in disk_text
        assert "sk-live-vid-secret" not in disk_text
        assert "github_pat_readonly_secret" not in disk_text
        assert disk_text.count(DPAPI_PREFIX) == 4

    # Clear process env so load() genuinely reads & decrypts from .env file on disk
    for k in SECRET_ENV_KEYS:
        monkeypatch.delenv(k, raising=False)

    reloaded = AppConfig.load(env_path=env_p)
    assert reloaded.llm_api_key == "sk-live-llm-secret"
    assert reloaded.embedding_api_key == "sk-live-emb-secret"
    assert reloaded.video_api_key == "sk-live-vid-secret"
    assert reloaded.update_github_token == "github_pat_readonly_secret"


def test_kb_folder_recursive_auto_import_and_no_demo_ui(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton

    from ui.views.knowledge_base_view import KnowledgeBaseView

    folder = tmp_path / "company_docs"
    (folder / "hr" / "2026").mkdir(parents=True)
    (folder / ".hidden_dir").mkdir(parents=True)

    (folder / "handbook.txt").write_text("本公司產品標準保固期為三年，提供 24 小時支援。", encoding="utf-8")
    (folder / "hr" / "2026" / "leave.md").write_text("# 請假規定\n年假滿一年享有十天特休。", encoding="utf-8")
    (folder / "hr" / "~$temp_lock.docx").write_bytes(b"office lock file")
    (folder / ".hidden_dir" / "secret.txt").write_text("不應掃描隱藏資料夾", encoding="utf-8")
    (folder / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    supported, skipped = KnowledgeBaseService.collect_supported_files(folder)
    assert sorted(p.name for p in supported) == ["handbook.txt", "leave.md"]
    assert skipped == 3

    app = QApplication.instance() or QApplication([])
    db = WorkbenchDB(db_path=tmp_path / "kb_folder.db")
    cfg = AppConfig(ai_mode="mock")
    svc = KnowledgeBaseService(db=db, llm=LLMAdapter(cfg))
    view = KnowledgeBaseView(svc)
    try:
        # Confirm all demo / trial wording has been removed from KB UI
        all_texts = [w.text() for w in (view.findChildren(QLabel) + view.findChildren(QPushButton))]
        joined = " ".join(all_texts)
        assert "試用" not in joined
        assert "演示" not in joined
        assert "示範" not in joined
        assert not hasattr(view, "btn_remove_demo")

        # Trigger folder auto-import directly through the UI view
        view.import_folder_into_kb(folder)
        assert view._active_worker is not None
        assert view._active_worker.wait(10000)
        app.processEvents()

        indexed = sorted(d["filename"] for d in db.list_kb_documents())
        assert indexed == ["handbook.txt", "leave.md"]
        assert view.doc_table.rowCount() == 2

        # Query indexed folder content cleanly
        ans = svc.ask("請問年假有幾天特休？", user_role="public")
        assert ans.has_sufficient_evidence is True
        assert any(c.filename == "leave.md" for c in ans.citations)
    finally:
        view.stop_active_worker(2000)
        view.close()
        app.processEvents()


def test_kb_export_and_import_portable_zip_package(tmp_path: Path) -> None:
    import zipfile

    cfg = AppConfig(ai_mode="mock")
    src_db = WorkbenchDB(db_path=tmp_path / "src.db")
    src_svc = KnowledgeBaseService(db=src_db, llm=LLMAdapter(cfg))

    f1 = tmp_path / "onboarding_guide.txt"
    f1.write_text("新人入職指南：報到第一週需完成資訊安全課程與打卡設定。", encoding="utf-8")
    f2 = tmp_path / "product_warranty.md"
    f2.write_text("# 售後保固\n所有控制器享兩年免費到府保固。", encoding="utf-8")
    src_svc.index_files([(f1, "public"), (f2, "public")])

    # 1. Export portable .zip package (manifest + originals)
    pkg_zip = tmp_path / "exports" / "company_kb_share.zip"
    exp = src_svc.export_kb_package(pkg_zip)
    assert Path(exp["zip_path"]).exists()
    assert exp["doc_count"] == 2
    assert exp["originals_added"] == 2
    with zipfile.ZipFile(pkg_zip, "r") as zf:
        names = zf.namelist()
        assert "kb_manifest.json" in names
        assert any(n.startswith("originals/") for n in names)

    # 2. Import into a brand-new colleague's empty KB (even after deleting original files!)
    f1.unlink()
    f2.unlink()
    dst_db = WorkbenchDB(db_path=tmp_path / "new_hire.db")
    dst_svc = KnowledgeBaseService(db=dst_db, llm=LLMAdapter(cfg))
    imp = dst_svc.import_kb_package(pkg_zip, replace_existing=False)
    assert imp["indexed_docs"] == 2
    assert imp["mode"] == "manifest"

    ans = dst_svc.ask("新人報到第一週要完成什麼？", user_role="admin")
    assert ans.has_sufficient_evidence is True
    assert any(c.filename == "onboarding_guide.txt" for c in ans.citations)

    # 3. Replace mode clears old docs cleanly
    extra = tmp_path / "old_local.txt"
    extra.write_text("舊資料內容", encoding="utf-8")
    dst_svc.index_files([(extra, "public")])
    assert len(dst_db.list_kb_documents()) == 3
    dst_svc.import_kb_package(pkg_zip, replace_existing=True)
    assert sorted(d["filename"] for d in dst_db.list_kb_documents()) == ["onboarding_guide.txt", "product_warranty.md"]

    # 4. Raw .zip of documents (without kb_manifest.json) also imports cleanly
    raw_zip = tmp_path / "raw_docs.zip"
    with zipfile.ZipFile(raw_zip, "w") as zf:
        zf.writestr("sop/refund.txt", "退貨規範：商品收到七日內可申請全額退款。")
    raw_db = WorkbenchDB(db_path=tmp_path / "raw.db")
    raw_svc = KnowledgeBaseService(db=raw_db, llm=LLMAdapter(cfg))
    raw_imp = raw_svc.import_kb_package(raw_zip)
    assert raw_imp["indexed_docs"] == 1
    assert raw_imp["mode"] == "raw_zip"

    # 5. Zip Slip defense
    evil_zip = tmp_path / "evil_kb.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../pwned.txt", "bad")
    with pytest.raises(ValueError, match="不安全路徑"):
        raw_svc.import_kb_package(evil_zip)

