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
