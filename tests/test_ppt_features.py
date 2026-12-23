"""Tests verifying all features presented in the Macau Engineering AI Automation PPT."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.notifier import build_digest_files, compute_deadline_countdown
from core.web_search_adapter import PRESET_MONITOR_SITES, WebSearchItem, enrich_search_item
from services.image_finder import ImageFinderService
from services.keyword_report import KeywordReportService
from services.quote_generator import QuoteGeneratorService


def test_macau_5_official_sources_and_executive_daily_briefing(tmp_path: Path) -> None:
    first_preset = next(iter(PRESET_MONITOR_SITES.values()))
    assert first_preset == ["dsop.gov.mo", "iam.gov.mo", "dsscu.gov.mo", "bo.io.gov.mo", "gcs.gov.mo"]

    it_iam = enrich_search_item(
        WebSearchItem(
            title="公共設施污水與空氣品質即時監測系統維護招標",
            source="web",
            published_date="2026-12-23",
            snippet="截標日期：2027-01-15，涵蓋水質與室內空氣品質監測設備。",
            url="https://www.iam.gov.mo/tender/2026-01",
            channel="公開標書",
        ),
        ["水質", "空氣品質"],
    )
    assert it_iam.source == "市政署 (IAM)"
    assert it_iam.item_type == "公開標書"
    assert it_iam.deadline == "2027-01-15"
    assert it_iam.relevance_score >= 70

    it_gcs = enrich_search_item(
        WebSearchItem(
            title="特區政府發布 2027 公共部門綠色節能採購指引",
            source="web",
            published_date="2026-12-23",
            snippet="推動政府大樓導入物聯網能耗監測設備。",
            url="https://www.gcs.gov.mo/detail/zh-hant/N261223",
            channel="新聞動態",
        ),
        ["節能"],
    )
    assert it_gcs.source == "澳門新聞局 (GCS)"
    assert it_gcs.item_type == "新聞文章"

    assert compute_deadline_countdown("2027-01-15", today=date(2026, 12, 23)) == "剩餘 23 天"
    assert compute_deadline_countdown("2026-12-23", today=date(2026, 12, 23)) == "今日截標"

    md_p, html_p, md_txt = build_digest_files(
        title="《澳門政府工程與環保招標每日簡報》",
        keywords=["機電", "環保節能"],
        summary="今日精選 1 則高相關招標與 1 則官方政策新聞。",
        records=[
            {
                "title": it_iam.title,
                "source": it_iam.source,
                "date": it_iam.published_date,
                "channel": it_iam.channel,
                "item_type": it_iam.item_type,
                "deadline": it_iam.deadline,
                "relevance_score": it_iam.relevance_score,
                "recommended_action": it_iam.recommended_action,
                "snippet": it_iam.snippet,
                "url": it_iam.url,
            },
            {
                "title": it_gcs.title,
                "source": it_gcs.source,
                "date": it_gcs.published_date,
                "channel": it_gcs.channel,
                "item_type": it_gcs.item_type,
                "deadline": "",
                "relevance_score": it_gcs.relevance_score,
                "snippet": it_gcs.snippet,
                "url": it_gcs.url,
            },
        ],
        output_dir=tmp_path / "digests",
    )
    assert md_p.exists() and html_p.exists()
    html_txt = html_p.read_text(encoding="utf-8")
    assert "主管審核批示" in html_txt
    assert "安排團隊跟進購標" in html_txt
    assert "高相關・建議跟進" in html_txt
    assert "澳門新聞局 (GCS)" in html_txt
    assert "安排團隊跟進購標" in md_txt


def test_quote_below_cost_floor_warning(tmp_path: Path) -> None:
    db = WorkbenchDB(db_path=tmp_path / "quote_cost.db")
    cfg = AppConfig(ai_mode="mock")
    svc = QuoteGeneratorService(db, LLMAdapter(cfg), cfg)
    db.upsert_products(
        [
            {
                "sku": "AC-CTRL-01",
                "name": "空調節能控制器",
                "category": "機電",
                "unit": "台",
                "unit_price": 1000.0,
                "cost_price": 850.0,
                "currency": "MOP",
                "max_discount": 0.30,
                "tax_rate": 0.0,
                "status": "active",
            }
        ]
    )
    # 20% discount -> net unit price = 800 < cost_price 850 (even though 20% <= max_discount 30%)!
    draft = svc.calculate_quote(
        "澳門測試工程有限公司",
        [{"sku_or_name": "AC-CTRL-01", "qty": 2, "discount_rate": 0.20}],
    )
    assert any("防報蝕警示" in w and "850.00" in w for w in draft.warnings)


def test_drawing_a_vs_b_diff_detects_block_and_annotation_deviations(tmp_path: Path) -> None:
    dxf_v1 = tmp_path / "floor_v1.dxf"
    dxf_v2 = tmp_path / "floor_v2.dxf"
    dxf_v1.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nLINE\n8\nHVAC\n10\n0\n20\n0\n11\n100\n21\n0\n"
        "0\nINSERT\n8\nSENSORS\n2\nIAQS_SENSOR\n10\n20\n20\n20\n"
        "0\nINSERT\n8\nSENSORS\n2\nIAQS_SENSOR\n10\n60\n20\n20\n"
        "0\nTEXT\n8\nNOTE\n10\n10\n20\n10\n1\n風管尺寸 400mm\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    dxf_v2.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nLINE\n8\nHVAC\n10\n0\n20\n0\n11\n100\n21\n50\n"
        "0\nINSERT\n8\nSENSORS\n2\nIAQS_SENSOR\n10\n20\n20\n20\n"
        "0\nTEXT\n8\nNOTE\n10\n10\n20\n10\n1\n風管尺寸 500mm\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    db = WorkbenchDB(db_path=tmp_path / "diff.db")
    cfg = AppConfig(ai_mode="mock")
    svc = ImageFinderService(LLMAdapter(cfg), db)
    res = svc.compare_drawings(dxf_v1, dxf_v2, output_dir=tmp_path / "diff_out")

    assert any(b["name"] == "IAQS_SENSOR" and b["old"] == 2 and b["new"] == 1 and b["delta"] == -1 for b in res["block_diffs"])
    assert any("500mm" in a for a in res["annotation_added"])
    assert any("400mm" in r for r in res["annotation_removed"])
    assert Path(res["diff_image_path"]).exists()
    assert Path(res["report_html_path"]).exists()
    assert Path(res["report_md_path"]).exists()


def test_radar_daily_scheduler_triggers_once_at_matching_time(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTime
    from PySide6.QtWidgets import QApplication

    from ui.views.keyword_report_view import KeywordReportView

    app = QApplication.instance() or QApplication([])
    db = WorkbenchDB(db_path=tmp_path / "sched.db")
    cfg = AppConfig(ai_mode="mock")
    svc = KeywordReportService(LLMAdapter(cfg), db)
    view = KeywordReportView(svc, default_online=True)
    triggered: list[bool] = []
    monkeypatch.setattr(view, "on_run_action", lambda: triggered.append(True))
    try:
        view.daily_schedule_check.setChecked(True)
        view.daily_time_edit.setTime(QTime(9, 0))
        # Wrong minute -> does not fire
        assert view._check_daily_schedule_tick(now_time=QTime(8, 59), today_str="2026-12-23") is False
        # Exact scheduled minute -> fires once
        assert view._check_daily_schedule_tick(now_time=QTime(9, 0), today_str="2026-12-23") is True
        assert len(triggered) == 1
        assert view._pending_auto_digest is True
        # Same day second tick -> does not fire twice
        assert view._check_daily_schedule_tick(now_time=QTime(9, 0), today_str="2026-12-23") is False
        assert len(triggered) == 1
    finally:
        view.daily_schedule_check.setChecked(False)
        view.close()
        app.processEvents()
