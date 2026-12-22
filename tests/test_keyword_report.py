"""Unit tests for Module 3: Keyword Data Search & Report Generator."""

from __future__ import annotations

import json
from pathlib import Path

from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.keyword_report import KeywordReportService


def test_keyword_report_exact_stats_against_ground_truth(
    ensure_test_data: Path, mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    rdir = ensure_test_data / "module3_reports"
    csv_path = rdir / "business_records.csv"
    expected = json.loads((rdir / "expected_stats.json").read_text(encoding="utf-8"))

    svc = KeywordReportService(mock_llm, temp_db)

    # Scenario 1: IAQS across all dates
    rep1 = svc.search_and_aggregate(csv_path, keywords=["IAQS"], deduplicate=True)
    e1 = expected["scenario_iaqs_all"]
    assert rep1.total_raw_rows == e1["total_raw_rows"]
    assert rep1.duplicate_rows == e1["duplicate_rows"]
    assert rep1.matched_rows == e1["matched_rows"]
    assert rep1.amount_sum == e1["amount_sum"]

    # Scenario 2: Chinese + English multi-keyword with Q1 date range
    rep2 = svc.search_and_aggregate(
        csv_path,
        keywords=["IAQS", "節能"],
        start_date="2026-01-01",
        end_date="2026-03-31",
        deduplicate=True,
    )
    e2 = expected["scenario_zh_en_q1"]
    assert rep2.matched_rows == e2["matched_rows"]
    assert rep2.amount_sum == e2["amount_sum"]

    # Scenario 3: Source filter = sales + Cloud Box
    rep3 = svc.search_and_aggregate(
        csv_path, keywords=["Cloud Box"], source_filter="sales", deduplicate=True
    )
    e3 = expected["scenario_sales_only"]
    assert rep3.matched_rows == e3["matched_rows"]
    assert rep3.amount_sum == e3["amount_sum"]

    # Verify Excel & HTML export
    xlsx_p, html_p = svc.export_report(rep2, output_dir=tmp_path)
    assert xlsx_p.exists() and html_p.exists()
    html_text = html_p.read_text(encoding="utf-8")
    assert "偵測重複" in html_text or "重複列" in html_text
    assert str(rep2.matched_rows) in html_text


def test_keyword_report_web_search_online_toggle_and_dedup(
    mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    from core.web_search_adapter import WebSearchAdapter, WebSearchItem

    called = {"count": 0}

    def fake_fetcher(_query: str, _channel: str, _limit: int):
        called["count"] += 1
        return [
            WebSearchItem(
                title="智慧建築導入 IAQS 空氣品質監測大幅節能",
                source="工商時報",
                published_date="2026-05-12",
                snippet="透過 IAQS 與空調聯動節能 18%。",
                url="https://example.com/news/1",
                channel="新聞動態",
                matched_keyword="IAQS",
            ),
            # Exact duplicate title to test deduplication
            WebSearchItem(
                title="智慧建築導入 IAQS 空氣品質監測大幅節能",
                source="工商時報",
                published_date="2026-05-12",
                snippet="重複新聞條目",
                url="https://example.com/news/1",
                channel="新聞動態",
                matched_keyword="IAQS",
            ),
            WebSearchItem(
                title="室內空氣品質",
                source="維基百科",
                published_date="2026-04-01",
                snippet="室內空氣品質指建築物內外的空氣品質狀況。",
                url="https://zh.wikipedia.org/wiki/室內空氣品質",
                channel="百科知識",
                matched_keyword="室內空氣品質",
            ),
        ]

    adapter = WebSearchAdapter(custom_fetcher=fake_fetcher)
    svc = KeywordReportService(mock_llm, temp_db, web_search=adapter)

    # 1. Offline mode MUST NOT call fetcher
    rep_off = svc.search_web_and_aggregate(["IAQS"], online_enabled=False)
    assert called["count"] == 0
    assert rep_off.online_enabled is False
    assert rep_off.matched_rows == 0
    assert "關閉" in rep_off.narrative_summary

    # 2. Online mode deduplicates, counts sources & exports clickable HTML + Excel
    rep_on = svc.search_web_and_aggregate(["IAQS", "室內空氣品質"], online_enabled=True)
    assert called["count"] == 1
    assert rep_on.search_mode == "web"
    assert rep_on.total_raw_rows == 3
    assert rep_on.duplicate_rows == 1
    assert rep_on.matched_rows == 2
    assert len(rep_on.by_region) == 2

    xlsx_p, html_p = svc.export_report(rep_on, output_dir=tmp_path)
    assert xlsx_p.exists() and html_p.exists()
    html_text = html_p.read_text(encoding="utf-8")
    assert "https://example.com/news/1" in html_text
    assert "外網搜尋整理清單" in html_text
