"""Unit tests for Standalone AI Universal Search (local files + workbench DB + AI synthesis)."""

from __future__ import annotations

from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.ai_search_service import AISearchService


def test_ai_search_local_files_and_workbench_db(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "search.db")
    cfg = AppConfig(ai_mode="mock", company_name="澳門天誠物業清潔工程有限公司")
    llm = LLMAdapter(cfg)
    svc = AISearchService(db, llm, cfg)

    # Seed local documents (including a temp ~$ lock file that must be ignored)
    docs_dir = tmp_path / "company_docs"
    docs_dir.mkdir()
    f_quote = docs_dir / "皇朝大廈_2026清潔報價單.txt"
    f_quote.write_text("皇朝大廈 A 座大堂年度深層清潔報價方案，總額 HKD 48,000，含漂白水與拋光耗材。", encoding="utf-8")
    (docs_dir / "~$皇朝大廈_暫存.txt").write_text("皇朝大廈 temp", encoding="utf-8")

    # Seed internal SQLite records
    db.adjust_inventory_item(name="漂白水 (5L)", set_qty=18, unit="桶", location="總倉", note="皇朝大廈備料")
    db.add_field_dispatch({
        "task_date": "2026-12-29",
        "time_slot": "09:00-12:00",
        "site_name": "皇朝大廈 A 座",
        "service_item": "深層清潔",
        "assignee_name": "陳秀英",
        "status": "待驗收",
    })

    res = svc.search(
        "幫我找皇朝大廈清潔報價和漂白水庫存",
        search_local=True,
        search_db=True,
        search_web=False,
        local_folders=[docs_dir],
    )
    assert res.counts["local_file"] == 1
    assert res.counts["workbench_db"] >= 2
    assert any(h.open_target == str(f_quote.resolve()) for h in res.hits)
    assert not any("~$皇朝大廈" in h.title for h in res.hits)
    assert "皇朝大廈" in res.ai_answer


def test_ai_search_web_calls_adapter_search(tmp_path: Path) -> None:
    from core.web_search_adapter import WebSearchAdapter, WebSearchItem

    db = WorkbenchDB(tmp_path / "search_web.db")
    cfg = AppConfig(ai_mode="mock")
    llm = LLMAdapter(cfg)
    adapter = WebSearchAdapter(
        custom_fetcher=lambda _q, _ch, _lim: [
            WebSearchItem(
                title="澳門環保節能基金補助計劃",
                source="澳門環保局",
                published_date="2026-12-30",
                snippet="中小企節能設備最高補助 50%",
                url="https://www.dspa.gov.mo/subsidy",
                channel="新聞動態",
            )
        ]
    )
    svc = AISearchService(db, llm, cfg)
    svc.web_adapter = adapter
    res = svc.search("澳門 環保節能 補助 招標", search_local=False, search_db=False, search_web=True)
    assert res.counts["web"] == 1
    assert res.hits[0].open_target == "https://www.dspa.gov.mo/subsidy"


def test_ai_search_autonomous_followup_discovers_linked_doc(tmp_path: Path, monkeypatch) -> None:
    db = WorkbenchDB(tmp_path / "search_hop2.db")
    cfg = AppConfig(ai_mode="auto", llm_api_key="sk-test", llm_base_url="https://router.gpufree.cn/v1")
    llm = LLMAdapter(cfg)
    svc = AISearchService(db, llm, cfg)

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "價目表.txt").write_text("產品報價：DO16 控制器 MOP 4,500", encoding="utf-8")
    (docs_dir / "DO16_規格書.txt").write_text("DO16 支援 16 路繼電器控制，工作電壓 24V DC。", encoding="utf-8")

    # Round 1 hits 價目表.txt -> AI sees DO16 and autonomously suggests follow-up "DO16"
    monkeypatch.setattr(llm, "complete_json", lambda _s, _u, **_kw: {"followup_query": "DO16"})
    monkeypatch.setattr(
        llm,
        "chat",
        lambda _s, u, **_kw: "已整合價目表與 DO16 規格書（24V DC / MOP 4,500）" if "24V DC" in u else "缺少規格",
    )

    res = svc.search("價目表", search_local=True, search_db=False, search_web=False, local_folders=[docs_dir])
    assert res.counts["local_file"] == 2
    assert "24V DC" in res.ai_answer
