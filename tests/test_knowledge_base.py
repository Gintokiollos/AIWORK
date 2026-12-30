"""Unit tests for Module 2: Company Knowledge Base (RBAC isolation, citations, low-score refusal)."""

from __future__ import annotations

import json
from pathlib import Path

from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.knowledge_base import KnowledgeBaseService


def _build_indexed_kb(test_data: Path, db: WorkbenchDB, llm: LLMAdapter) -> KnowledgeBaseService:
    kb = KnowledgeBaseService(db=db, llm=llm)
    kb_dir = test_data / "module2_kb"
    pairs = []
    for role in ("public", "hr", "finance"):
        for f in sorted((kb_dir / role).iterdir()):
            if f.is_file():
                pairs.append((f, role))
    res = kb.index_files(pairs)
    assert res["indexed_docs"] == 3
    assert res["total_chunks"] >= 3
    return kb


def test_knowledge_base_citations_and_role_isolation(
    ensure_test_data: Path, temp_db: WorkbenchDB, mock_llm: LLMAdapter
):
    kb = _build_indexed_kb(ensure_test_data, temp_db, mock_llm)
    cases = json.loads((ensure_test_data / "module2_kb" / "qa_cases.json").read_text(encoding="utf-8"))

    # 1. Public role can answer public handbook question with strict citation
    c_pub = cases["answerable_public"]
    ans_pub = kb.ask(c_pub["question"], user_role=c_pub["role"])
    assert ans_pub.has_sufficient_evidence is True
    assert c_pub["expected_keyword"] in ans_pub.answer
    assert f"[來源：{c_pub['expected_source']}" in ans_pub.answer
    assert any(c.filename == c_pub["expected_source"] for c in ans_pub.citations)

    # 2. HR role can answer HR policy question
    c_hr = cases["answerable_hr"]
    ans_hr = kb.ask(c_hr["question"], user_role=c_hr["role"])
    assert ans_hr.has_sufficient_evidence is True
    assert c_hr["expected_keyword"] in ans_hr.answer
    assert f"[來源：{c_hr['expected_source']}" in ans_hr.answer

    # 3. RBAC isolation: public user MUST NOT see finance_reimbursement.txt
    c_rbac = cases["rbac_blocked_finance_by_public"]
    ans_blocked = kb.ask(c_rbac["question"], user_role=c_rbac["role"])
    assert c_rbac["forbidden_source"] not in ans_blocked.answer
    assert all(c.filename != c_rbac["forbidden_source"] for c in ans_blocked.citations)
    assert all(c.access_role == "public" for c in ans_blocked.citations)

    # Same question asked by finance role MUST succeed
    ans_fin = kb.ask(c_rbac["question"], user_role="finance")
    assert ans_fin.has_sufficient_evidence is True
    assert "150,000" in ans_fin.answer

    # 4. Completely unmentioned topic MUST refuse without hallucinating
    c_refuse = cases["unmentioned_must_refuse"]
    ans_refuse = kb.ask(c_refuse["question"], user_role=c_refuse["role"])
    assert ans_refuse.has_sufficient_evidence is False
    assert "查無足夠資料" in ans_refuse.answer
    assert len(ans_refuse.citations) == 0


def test_kb_catalog_counting_and_clean_extractive_markdown(tmp_path: Path) -> None:
    from core.config import AppConfig
    from core.db import WorkbenchDB
    from core.llm_adapter import LLMAdapter
    from services.knowledge_base import KnowledgeBaseService

    db = WorkbenchDB(tmp_path / "kb_count.db")
    cfg = AppConfig(ai_mode="mock")
    kb = KnowledgeBaseService(db, LLMAdapter(cfg))

    f1 = tmp_path / "型錄-IOT控制系統.txt"
    f1.write_text("IOT 智能邏輯控制系統 DO16 規格與接線說明。", encoding="utf-8")
    f2 = tmp_path / "型錄-多合一空氣品質監測器.txt"
    f2.write_text("IAQS 室內空氣品質監測器，支援 CO2 與 PM2.5 偵測。", encoding="utf-8")
    f3 = tmp_path / "AIWORK_使用教學.md"
    f3.write_text("# 教學\n![預覽圖](images/07_kb.png) **① 點左邊** 支援 `.pdf` 與 | 表格 | 欄位 |", encoding="utf-8")

    kb.index_files([(f1, "public"), (f2, "public"), (f3, "public")])

    # Exact count of 型錄 files (both "一共有多少型錄" and "有甚麼裝置型錄")
    for q in ("知識庫中一共有多少型錄", "知識庫中有甚麼裝置型錄"):
        ans = kb.ask(q, user_role="public")
        assert ans.has_sufficient_evidence is True
        assert "2 份" in ans.answer
        assert "型錄-IOT控制系統.txt" in ans.answer
        assert "型錄-多合一空氣品質監測器.txt" in ans.answer
        assert "AIWORK_使用教學.md" not in ans.answer

    # Extractive fallback strips raw markdown image syntax
    ans2 = kb.ask("教學 支援 pdf", user_role="public")
    assert "![預覽圖]" not in ans2.answer
    assert "images/07_kb.png" not in ans2.answer


def test_kb_ai_first_retrieval_picks_product_brochures_for_company_products(
    tmp_path: Path, monkeypatch
) -> None:
    from core.config import AppConfig
    from core.db import WorkbenchDB
    from core.llm_adapter import LLMAdapter
    from services.knowledge_base import KnowledgeBaseService

    db = WorkbenchDB(tmp_path / "kb_ai_route.db")
    cfg = AppConfig(ai_mode="auto", llm_api_key="sk-test", llm_base_url="https://router.gpufree.cn/v1")
    llm = LLMAdapter(cfg)
    kb = KnowledgeBaseService(db, llm)

    f_hb = tmp_path / "company_handbook.md"
    f_hb.write_text("公司員工手冊：上班時間 09:00-18:00，請遵守公司規定。", encoding="utf-8")
    f_pl = tmp_path / "產品報價明細.txt"
    f_pl.write_text("商品清單：DO16 控制器 MOP 4,500；IAQS 空氣品質監測器 MOP 3,200。", encoding="utf-8")
    f_p1 = tmp_path / "型錄-IOT控制系統(DO16).txt"
    f_p1.write_text("DO16 智能邏輯控制系統，支援 16 路繼電器控制與遠端節能排程。", encoding="utf-8")
    f_p2 = tmp_path / "型錄-多合一空氣品質監測器(IAQS).txt"
    f_p2.write_text("IAQS 室內空氣品質監測器，即時監測 CO2、PM2.5、溫濕度。", encoding="utf-8")
    kb.index_files([(f_hb, "public"), (f_pl, "public"), (f_p1, "public"), (f_p2, "public")])

    docs = {d["filename"]: int(d["doc_id"]) for d in db.list_kb_documents()}
    pl_id = docs["產品報價明細.txt"]
    brochure_ids = [docs["型錄-IOT控制系統(DO16).txt"], docs["型錄-多合一空氣品質監測器(IAQS).txt"]]

    # Hop 1 picks pricelist; Hop 2 sees DO16/IAQS in pricelist and autonomously pulls both brochures!
    hop_calls = {"n": 0}

    def fake_json(_s, u, **_kw):
        hop_calls["n"] += 1
        if "第 1 輪已讀摘要" in u:
            assert "MOP 4,500" in u  # AI actually read Hop 1 pricelist content before deciding Hop 2
            return {"more_doc_ids": brochure_ids}
        return {"doc_ids": [pl_id]}

    monkeypatch.setattr(llm, "complete_json", fake_json)
    monkeypatch.setattr(
        llm,
        "complete_text",
        lambda _s, u, **_kw: (
            "1. **DO16 智能邏輯控制系統**：MOP 4,500，16 路繼電器控制 [來源：產品報價明細.txt #段落 1]\n"
            "2. **IAQS 監測器**：MOP 3,200，支援 CO2/PM2.5 [來源：型錄-多合一空氣品質監測器(IAQS).txt #段落 1]"
            if "MOP 4,500" in u and "16 路繼電器" in u and "CO2" in u
            else "目前記憶庫查無足夠資料"
        ),
    )

    for q in ("公司產品", "公司有甚麼產品他們的價格"):
        ans = kb.ask(q, user_role="public")
        assert ans.has_sufficient_evidence is True
        assert ans.retrieval_mode == "AI 多輪深度追查（2 輪）"
        assert "MOP 4,500" in ans.answer and "CO2" in ans.answer
