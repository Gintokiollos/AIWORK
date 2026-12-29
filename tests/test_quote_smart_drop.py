"""Unit tests for 1-Stop Smart Quote Material Classifier & Auto-Router."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.knowledge_base import KnowledgeBaseService
from services.quote_generator import QuoteGeneratorService


def test_smart_quote_drop_routes_all_four_material_types(tmp_path: Path, monkeypatch) -> None:
    db = WorkbenchDB(tmp_path / "q_smart.db")
    cfg = AppConfig(ai_mode="mock", company_name="三三德久測試公司")
    monkeypatch.setattr(AppConfig, "save_to_env", lambda self: None)
    llm = LLMAdapter(cfg)
    kb = KnowledgeBaseService(db, llm)
    svc = QuoteGeneratorService(db, llm, cfg)

    # 1. Price list CSV
    pl_csv = tmp_path / "2026價目表.csv"
    pl_csv.write_text(
        "sku,name,category,unit,unit_price,max_discount,tax_rate\n"
        "CLN-01,大理石地面拋光服務,清潔,次,3500,0.15,0.05\n"
        "CLN-02,深層消毒殺菌服務,清潔,次,1800,0.10,0.05\n",
        encoding="utf-8",
    )

    # 2. Company quote template DOCX
    tpl_docx = tmp_path / "公司正式報價單範本.docx"
    d = Document()
    d.add_paragraph("三三德久正式報價單 QUOTATION")
    d.add_paragraph("有效期限：15 天｜條款與細則｜客戶確認回簽：________")
    d.save(tpl_docx)

    # 3. Customer inquiry TXT
    inq_txt = tmp_path / "皇朝客戶詢價.txt"
    inq_txt.write_text("請問我們需要大理石地面拋光服務 2次，深層消毒殺菌服務 3次，請報價給我！", encoding="utf-8")

    # 4. Reference product manual TXT
    ref_txt = tmp_path / "環保藥劑安全手冊.txt"
    ref_txt.write_text("本環保消毒劑通過歐盟標準，無刺激氣味，適用於商廈大堂。", encoding="utf-8")

    res = svc.classify_and_ingest_files([pl_csv, tpl_docx, inq_txt, ref_txt], kb_service=kb)

    roles = {it["filename"]: it["role"] for it in res["items"]}
    assert roles["2026價目表.csv"] == "pricelist"
    assert roles["公司正式報價單範本.docx"] == "template"
    assert roles["皇朝客戶詢價.txt"] == "inquiry"
    assert roles["環保藥劑安全手冊.txt"] == "reference"

    assert res["imported_products"] == 2
    assert res["template_path"] == str(tpl_docx.resolve())
    assert "大理石地面拋光服務" in res["inquiry_text"]
    assert res["indexed_refs"] == 1
    assert len(db.list_kb_documents()) == 1

    # 5. Dropping NEW pricelist, NEW template, and SAME-NAME updated reference MUST overwrite old ones
    pl_new = tmp_path / "2027新價目表.csv"
    pl_new.write_text(
        "sku,name,category,unit,unit_price,max_discount,tax_rate\n"
        "NEW-99,全新冷氣清洗服務,清潔,台,900,0.10,0.05\n",
        encoding="utf-8",
    )
    tpl_new = tmp_path / "新版報價單範本.docx"
    d2 = Document()
    d2.add_paragraph("2027 新版正式報價單 QUOTATION 有效期限 30 天 簽名確認")
    d2.save(tpl_new)

    sub_dir = tmp_path / "v2"
    sub_dir.mkdir()
    ref_v2 = sub_dir / "環保藥劑安全手冊.txt"
    ref_v2.write_text("2027 最新第二版環保消毒劑安全手冊。", encoding="utf-8")

    res2 = svc.classify_and_ingest_files([pl_new, tpl_new, ref_v2], kb_service=kb)
    assert res2["imported_products"] == 1
    prods = db.list_products(include_inactive=True)
    assert [p["sku"] for p in prods] == ["NEW-99"]  # Old CLN-01/CLN-02 cleanly overwritten!
    assert cfg.quote_template_path == str(tpl_new.resolve())
    assert len(db.list_kb_documents()) == 1  # Same-name KB doc overwritten, not duplicated!
    assert db.list_kb_documents()[0]["source_path"] == str(ref_v2.resolve())
