"""Tests for AI source-content understanding & concise report synthesis on Tender/News Radar export."""

from __future__ import annotations

import gzip
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.llm_adapter import LLMAdapter
from services.keyword_report import KeywordReportResult, KeywordReportService, _fetch_source_excerpt
from ui.views.keyword_report_view import _ConciseReportDialog


def _sample_web_report() -> KeywordReportResult:
    return KeywordReportResult(
        generated_at="2026-12-29 16:00:00",
        keywords=["機電保養", "清潔外判"],
        start_date="",
        end_date="",
        source_filter="全部",
        deduplicate=True,
        total_raw_rows=3,
        duplicate_rows=0,
        matched_rows=2,
        amount_sum=0.0,
        amount_avg=0.0,
        by_region=[{"group": "dsop.gov.mo", "count": 1, "amount_sum": 0.0}, {"group": "iam.gov.mo", "count": 1, "amount_sum": 0.0}],
        by_product_line=[{"group": "公開標書", "count": 2, "amount_sum": 0.0}],
        matched_records=[
            {
                "date": "2026-12-28",
                "source": "dsop.gov.mo",
                "channel": "公開標書",
                "item_type": "公開標書",
                "relevance_score": 92,
                "deadline": "2027-01-20",
                "recommended_action": "高相關・建議跟進",
                "title": "公共大樓機電系統年度保養招標",
                "snippet": "公開招標承辦公共大樓空調與消防機電年度維護。",
                "url": "https://dsop.gov.mo/tender/2026-001",
            },
            {
                "date": "2026-12-27",
                "source": "iam.gov.mo",
                "channel": "公開標書",
                "item_type": "公開標書",
                "relevance_score": 85,
                "deadline": "2027-01-15",
                "recommended_action": "高相關・建議跟進",
                "title": "市政設施深層清潔外判服務",
                "snippet": "涵蓋 3 處市政大堂及洗手間日常與深層清潔。",
                "url": "https://iam.gov.mo/tender/2026-002",
            },
        ],
        narrative_summary="舊版簡短摘要",
        search_mode="web",
        online_enabled=True,
    )


def test_synthesize_concise_report_reads_source_content_and_embeds_in_exports(tmp_path: Path) -> None:
    captured_prompts: list[str] = []

    def fake_llm_caller(system_prompt: str, user_prompt: str) -> str:
        captured_prompts.append(f"{system_prompt}\n{user_prompt}")
        return (
            "## 一、核心結論\n"
            "兩筆澳門官方標案均具高投標價值，總預算明確且截標期均在 1 月中下旬。\n\n"
            "## 二、重點項目精選\n"
            "1. 公共大樓機電系統年度保養（預算 MOP 1,850,000，截標 2027-01-20）。\n"
            "2. 市政設施深層清潔外判（需 ISO 認證，截標 2027-01-15）。\n\n"
            "## 三、機會與建議行動\n"
            "- 優先準備市政清潔標書，距截標僅餘兩週。"
        )

    def fake_fetcher(url: str) -> str:
        if "2026-001" in url:
            return "招標詳情：本項目估算預算為 MOP 1,850,000，投標商需具備機電乙級以上資格。"
        if "2026-002" in url:
            return "招標詳情：投標商須持有有效 ISO 9001 品質認證，合約期為 24 個月。"
        return ""

    llm = LLMAdapter(AppConfig(ai_mode="mock"), raw_caller=fake_llm_caller)
    svc = KeywordReportService(llm=llm)
    rep = _sample_web_report()

    concise = svc.synthesize_concise_report(rep, fetch_source_pages=True, page_fetcher=fake_fetcher)
    assert "MOP 1,850,000" in concise
    assert rep.ai_executive_report == concise
    assert captured_prompts and "MOP 1,850,000" in captured_prompts[0]
    assert "ISO 9001" in captured_prompts[0]

    # Export HTML + Excel should contain the AI-synthesized concise report
    xlsx_p, html_p = svc.export_report(rep, output_dir=tmp_path / "exp")
    html_text = html_p.read_text(encoding="utf-8")
    assert "AI 精簡理解報告" in html_text
    assert "MOP 1,850,000" in html_text

    wb = load_workbook(xlsx_p)
    ws = wb["報表總覽"]
    rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
    assert any(r[0] == "AI 精簡報告" and "MOP 1,850,000" in str(r[1]) for r in rows)

    # Push digest should also embed the AI concise report
    push_res = svc.push_report_digest(rep, output_dir=tmp_path / "dig")
    md_text = Path(push_res.digest_md_path).read_text(encoding="utf-8")
    assert "MOP 1,850,000" in md_text


def test_offline_fallback_concise_report_and_preview_dialog(tmp_path: Path) -> None:
    llm = LLMAdapter(AppConfig(ai_mode="mock"))
    svc = KeywordReportService(llm=llm)
    rep = _sample_web_report()
    rep.online_enabled = False

    xlsx_p, html_p = svc.export_report(rep, output_dir=tmp_path)
    assert "## 一、核心結論" in rep.ai_executive_report
    assert "## 二、重點項目精選" in rep.ai_executive_report
    assert "## 三、建議行動" in rep.ai_executive_report

    app = QApplication.instance() or QApplication([])
    dlg = _ConciseReportDialog(
        title="AI 精簡情報報告",
        report_markdown=rep.ai_executive_report,
        subtitle="測試預覽",
        html_path=html_p,
        secondary_path=xlsx_p,
    )
    assert "核心結論" in dlg.viewer.toPlainText()
    dlg.close()
    app.processEvents()


def test_fetch_source_excerpt_handles_chinese_url_gzip_script_stripping_and_binary() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if "pdf" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(b"%PDF-1.7 binary")
                return
            html_body = (
                "<html><head><script>alert('bad')</script><style>body{color:red}</style></head>"
                "<body><h1>澳門公共工程標書</h1><p>預算金額 MOP 2,300,000，截標日期 2027-02-01。</p></body></html>"
            ).encode("utf-8")
            if "gzip" in self.path:
                gz = gzip.compress(html_body)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Encoding", "gzip")
                self.end_headers()
                self.wfile.write(gz)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html_body)

        def log_message(self, *_args):
            return

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. Non-ASCII Chinese path + script/style stripping
        txt_zh = _fetch_source_excerpt(f"http://127.0.0.1:{port}/招標公告/2026機電")
        assert "澳門公共工程標書" in txt_zh
        assert "MOP 2,300,000" in txt_zh
        assert "alert" not in txt_zh
        assert "color:red" not in txt_zh

        # 2. Gzip-compressed HTML response
        txt_gz = _fetch_source_excerpt(f"http://127.0.0.1:{port}/gzip-page")
        assert "MOP 2,300,000" in txt_gz

        # 3. Binary PDF skipped cleanly
        assert _fetch_source_excerpt(f"http://127.0.0.1:{port}/file.pdf") == ""
    finally:
        srv.shutdown()
        srv.server_close()


def test_synthesize_concise_report_respects_cancel_check_before_llm() -> None:
    llm_called = {"count": 0}
    cancelled = {"flag": False}

    def fake_fetcher(_url: str) -> str:
        cancelled["flag"] = True  # User clicks cancel while sources are being fetched
        return "部分來源內文"

    def fake_llm(_sys: str, _usr: str) -> str:
        llm_called["count"] += 1
        return "should not run"

    llm = LLMAdapter(AppConfig(ai_mode="mock"), raw_caller=fake_llm)
    svc = KeywordReportService(llm=llm)
    rep = _sample_web_report()

    with pytest.raises(InterruptedError):
        svc.synthesize_concise_report(
            rep,
            fetch_source_pages=True,
            page_fetcher=fake_fetcher,
            cancel_check=lambda: cancelled["flag"],
        )
    assert llm_called["count"] == 0
