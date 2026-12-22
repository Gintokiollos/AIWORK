"""Unit tests for Module 4: Company Quote Generator deterministic pricing engine."""

from __future__ import annotations

import json
from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.quote_generator import QuoteGeneratorService


def test_quote_deterministic_calculation_and_export(
    ensure_test_data: Path, temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    qdir = ensure_test_data / "module4_quotes"
    imported = svc.import_products_csv(qdir / "products.csv")
    assert imported == 5

    cases = json.loads((qdir / "quote_cases.json").read_text(encoding="utf-8"))
    normal = cases["normal_case"]
    draft = svc.calculate_quote(normal["customer_name"], normal["items"])

    exp = normal["expected"]
    assert draft.status == "報價草稿－待審核"
    assert draft.subtotal == exp["subtotal"]
    assert draft.discount_total == exp["discount_total"]
    assert draft.net_total == exp["net_total"]
    assert draft.tax_total == exp["tax_total"]
    assert draft.grand_total == exp["grand_total"]
    assert len(draft.warnings) == 0

    html_p, xlsx_p = svc.export_quote(draft, output_dir=tmp_path)
    assert html_p.exists() and xlsx_p.exists()
    html_text = html_p.read_text(encoding="utf-8")
    assert draft.quote_no in html_text
    assert "報價草稿－待審核" in html_text
    assert len(temp_db.list_quotes()) == 1


def test_quote_edge_cases_unknown_discount_discontinued_negative_qty(
    ensure_test_data: Path, temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    qdir = ensure_test_data / "module4_quotes"
    svc.import_products_csv(qdir / "products.csv")

    cases = json.loads((qdir / "quote_cases.json").read_text(encoding="utf-8"))
    edge = cases["edge_cases"]
    draft = svc.calculate_quote(edge["customer_name"], edge["items"])

    # Item 0: unknown product -> 查無品項, unit_price == 0.0 (never fabricated)
    assert draft.items[0].match_status == "查無品項"
    assert draft.items[0].unit_price == 0.0
    assert draft.items[0].line_total == 0.0

    # Item 1: DO16-200 discount 25% > max 10% -> must trigger warning
    assert draft.items[1].sku == "DO16-200"
    assert "超過上限" in draft.items[1].warning

    # Item 2: SKYNET-OLD discontinued -> 已停售, billed amount 0
    assert draft.items[2].match_status == "已停售"
    assert draft.items[2].line_total == 0.0

    # Item 3: negative qty -> warning and billed amount 0
    assert "數量異常" in draft.items[3].warning
    assert draft.items[3].line_total == 0.0
    assert len(draft.warnings) >= 4
