"""Tests for legacy Word (.doc) support across file_parsers and QuoteGeneratorService."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import convert_legacy_doc_to_docx, parse_document
from core.llm_adapter import LLMAdapter
from services.quote_generator import QuoteGeneratorService


def test_parse_legacy_doc_rtf_html_and_binary(tmp_path: Path):
    # 1. RTF file saved with .doc extension (with Chinese Unicode escapes: 報價單)
    rtf_p = tmp_path / "legacy_rtf.doc"
    rtf_p.write_text(
        r"{\rtf1\ansi {\fonttbl{\f0 SimSun;}} \u22577?\u20729?\u21934? MOP 12500\par AC Controller}",
        encoding="latin-1",
    )
    res_rtf = parse_document(rtf_p)
    assert "報價單" in res_rtf.text
    assert "MOP 12500" in res_rtf.text
    assert "AC Controller" in res_rtf.text

    # 2. HTML/MHTML file saved with .doc extension
    html_p = tmp_path / "legacy_html.doc"
    html_p.write_text(
        "<html><body><h1>澳門機電工程報價單</h1><table><tr><td>空調控制器</td><td>MOP 3,500</td></tr></table></body></html>",
        encoding="utf-8",
    )
    res_html = parse_document(html_p)
    assert "澳門機電工程報價單" in res_html.text
    assert "空調控制器" in res_html.text

    # 3. Raw Word 97-2003 UTF-16LE binary stream (pure-Python fallback without Office)
    bin_p = tmp_path / "legacy_bin.doc"
    payload = b"\xd0\xcf\x11\xe0" + b"\x00" * 64 + "澳門市政署工程招標報價單 MOP 88000".encode("utf-16le") + b"\x00" * 32
    bin_p.write_bytes(payload)
    res_bin = parse_document(bin_p)
    assert "澳門市政署工程招標報價單" in res_bin.text


def test_quote_generator_accepts_doc_pricelist_and_template(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    # Create a valid OOXML file saved with .doc extension (tests convert_legacy_doc_to_docx fast-path + quote integration)
    src_docx = tmp_path / "temp_src.docx"
    d = Document()
    d.add_paragraph("報價單編號：{{quote_no}}")
    d.add_paragraph("客戶名稱：{{customer_name}}")
    tbl = d.add_table(rows=2, cols=4)
    for c, h in enumerate(["品名", "單位", "單價 (HKD)", "數量"]):
        tbl.cell(0, c).text = h
    tbl.cell(1, 0).text = "空調節能控制器"
    tbl.cell(1, 1).text = "台"
    tbl.cell(1, 2).text = "2500"
    tbl.cell(1, 3).text = "1"
    d.save(str(src_docx))

    legacy_doc = tmp_path / "company_quote.doc"
    legacy_doc.write_bytes(src_docx.read_bytes())

    conv = convert_legacy_doc_to_docx(legacy_doc, tmp_path / "conv")
    assert conv is not None and conv.exists()

    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    cnt = svc.import_products_docx(legacy_doc)
    assert cnt >= 1

    draft = svc.calculate_quote("澳門測試工程公司", [{"query": "空調節能控制器", "qty": 2}])
    out_p = svc.export_quote_from_template(draft, legacy_doc, output_dir=tmp_path / "out")
    assert out_p.exists() and out_p.suffix == ".docx"
