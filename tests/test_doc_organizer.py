"""Unit tests for Module 1: Document Organizer + LLM JSON retry."""

from __future__ import annotations

import json
from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.doc_organizer import DocOrganizerService


def test_doc_organizer_multiformat_and_non_destructive_archive(
    ensure_test_data: Path, mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    doc_dir = ensure_test_data / "module1_docs"
    all_files = sorted(p for p in doc_dir.rglob("*") if p.is_file())
    assert len(all_files) == 12

    svc = DocOrganizerService(mock_llm, temp_db)
    items = svc.analyze_batch(all_files)
    assert len(items) == 12

    # Verify Excel (.xlsx) file was parsed and routed to 碳中和有限公司
    xlsx_items = [it for it in items if it.original_name == "excel_quote_carbon.xlsx"]
    assert len(xlsx_items) == 1
    assert xlsx_items[0].company_name == "碳中和有限公司"
    assert xlsx_items[0].category == "報價單"

    # Verify unidentifiable-company file goes to unified fallback folder
    no_comp = [it for it in items if it.original_name == "random_memo_no_company.txt"]
    assert len(no_comp) == 1
    assert no_comp[0].company_name == "未分類公司_待確認"

    # Verify empty / abnormal file is flagged cleanly without crashing
    empty_items = [it for it in items if it.original_name == "empty_abnormal_file.txt"]
    assert len(empty_items) == 1
    assert empty_items[0].warning != ""
    assert "異常" in empty_items[0].status

    # Verify non-destructive copy by company folder & collision-safe renaming
    archive_root = tmp_path / "archives"
    export_dir = tmp_path / "exports"
    result = svc.archive_items(
        items, archive_root=archive_root, export_dir=export_dir, folder_mode="by_company"
    )
    assert result["archived_count"] == 12
    assert result["unknown_company_count"] >= 2
    assert Path(result["csv_path"]).exists()
    assert Path(result["xlsx_path"]).exists()
    assert (archive_root / "碳中和有限公司").is_dir()
    assert (archive_root / "未分類公司_待確認").is_dir()

    # Original files must still exist untouched
    for f in all_files:
        assert f.exists()

    # Two duplicate-named 採購申請單.txt files must BOTH exist in archive without overwriting
    dup_archived = [
        Path(it.archived_path) for it in items if it.original_name == "採購申請單.txt"
    ]
    assert len(dup_archived) == 2
    assert dup_archived[0] != dup_archived[1]
    assert dup_archived[0].exists() and dup_archived[1].exists()
    assert dup_archived[0].read_text(encoding="utf-8") != dup_archived[1].read_text(encoding="utf-8")


def test_same_company_multiple_docs_collision_safe_rename(
    mock_llm: LLMAdapter, tmp_path: Path
):
    f1 = tmp_path / "quote1.txt"
    f2 = tmp_path / "quote2.txt"
    f1.write_text("報價單\n客戶：碳中和有限公司\n品項：空調控制器 A", encoding="utf-8")
    f2.write_text("報價單\n客戶：碳中和有限公司\n品項：空調控制器 B", encoding="utf-8")

    svc = DocOrganizerService(mock_llm)
    items = svc.analyze_batch([f1, f2])
    # Force identical suggested_name to verify collision-safe _01 suffix inside same company folder
    items[0].suggested_name = "碳中和有限公司_報價單.txt"
    items[1].suggested_name = "碳中和有限公司_報價單.txt"

    archive_root = tmp_path / "out_arch"
    svc.archive_items(items, archive_root=archive_root, export_dir=tmp_path / "out_exp", folder_mode="by_company")
    p1, p2 = Path(items[0].archived_path), Path(items[1].archived_path)
    assert p1.parent.name == "碳中和有限公司"
    assert p2.parent.name == "碳中和有限公司"
    assert p1.name == "碳中和有限公司_報價單.txt"
    assert p2.name == "碳中和有限公司_報價單_01.txt"
    assert p1.exists() and p2.exists()


def test_llm_json_retry_recovers_from_malformed_output(mock_config: AppConfig, ensure_test_data: Path):
    calls = {"count": 0}

    def flaky_model(_sys: str, _usr: str) -> str:
        calls["count"] += 1
        if calls["count"] == 1:
            return "這不是合法JSON，漏了大括號..."
        return json.dumps(
            {
                "category": "合約",
                "suggested_name": "合約_NDA_2026.txt",
                "summary_points": ["摘要一", "摘要二", "摘要三"],
                "tags": ["保密", "合約"],
                "action_items": ["法務用印"],
            },
            ensure_ascii=False,
        )

    llm = LLMAdapter(mock_config, raw_caller=flaky_model)
    svc = DocOrganizerService(llm)
    target = ensure_test_data / "module1_docs" / "nda_contract_2026.txt"
    item = svc.analyze_file(target)

    assert calls["count"] == 2
    assert item.category == "合約"
    assert item.suggested_name == "合約_NDA_2026.txt"
    assert len(item.summary_points) == 3


def test_nl_organize_honors_explicit_windows_path_and_no_bogus_drive_folder(
    mock_llm: LLMAdapter, tmp_path: Path
):
    src_dir = tmp_path / "inbox"
    src_dir.mkdir()
    f1 = src_dir / "a.txt"
    f1.write_text("測試文件", encoding="utf-8")

    custom_dir = tmp_path / "custom_target"
    custom_dir.mkdir()
    default_arch = tmp_path / "default_archives"

    svc = DocOrganizerService(mock_llm)
    # 1. Explicit Windows path in command must land inside custom_dir (NOT default_archives/C/...)
    res = svc.execute_nl_organize_command(
        f"在{custom_dir}新建一個文件夾並把待分配文檔放到當中",
        [f1],
        default_arch,
    )
    assert res["ok"] is True
    assert not (default_arch / "C").exists() and not (default_arch / "D").exists()
    assert any(p.name == "a.txt" for p in custom_dir.rglob("a.txt"))

    # 2. _safe_target_subdir never turns "C:\...\sub" into "root/C/.../sub"
    sub = svc._safe_target_subdir(custom_dir, str(custom_dir / "新建資料夾"))
    assert sub == (custom_dir / "新建資料夾").resolve()
