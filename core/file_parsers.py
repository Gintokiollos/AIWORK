"""Unified safe file parsers for TXT, MD, CSV, DOCX, and PDF documents."""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from core.paths import hidden_subprocess_kwargs


SUPPORTED_DOC_EXTENSIONS = {".txt", ".md", ".csv", ".doc", ".docx", ".xlsx", ".pdf"}
SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
SUPPORTED_DRAWING_EXTENSIONS = SUPPORTED_IMAGE_EXTENSIONS | {".dxf", ".pdf"}
MAX_XLSX_ROWS_PER_SHEET = 2000


@dataclass
class ParsedDocument:
    path: Path
    filename: str
    extension: str
    text: str
    sections: List[Tuple[str, str]] = field(default_factory=list)  # (page_or_section, text)
    warning: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


def read_text_with_fallback(path: Path) -> str:
    raw = path.read_bytes()
    if not raw:
        return ""
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


_read_text_with_fallback = read_text_with_fallback


def _parse_legacy_doc(p: Path) -> ParsedDocument:
    """Parse legacy Word .doc via LibreOffice conversion or safe binary Unicode text extraction."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        try:
            with tempfile.TemporaryDirectory() as td:
                subprocess.run(
                    [soffice, "--headless", "--convert-to", "docx", "--outdir", td, str(p)],
                    capture_output=True,
                    timeout=30,
                    check=True,
                    **hidden_subprocess_kwargs(),
                )
                converted = Path(td) / f"{p.stem}.docx"
                if converted.exists():
                    parsed = parse_document(converted)
                    return ParsedDocument(
                        path=p,
                        filename=p.name,
                        extension=".doc",
                        text=parsed.text,
                        sections=parsed.sections,
                        warning=parsed.warning,
                    )
        except Exception:
            pass

    # Pure-Python safe fallback: extract readable CJK/ASCII text runs from Word 97-2003 UTF-16LE stream
    raw = p.read_bytes()
    chunks: List[str] = []
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00|[\x00-\xff][\x4e-\x9f]|[\x00-\xff]\x30|[\x00-\xff]\xff){4,}", raw):
        try:
            seg = m.group(0).decode("utf-16le", errors="ignore").strip()
        except Exception:
            continue
        seg = re.sub(r"[\x00-\x1f]+", " ", seg).strip()
        if len(seg) >= 3 and re.search(r"[\u4e00-\u9fff]|[A-Za-z0-9]{3,}", seg):
            if not re.match(
                r"^(?:Root Entry|WordDocument|1Table|0Table|SummaryInformation|DocumentSummaryInformation|CompObj|Microsoft|Times New Roman|Calibri|Cambria|SimSun|PMingLiU|Normal|Heading)",
                seg,
                re.IGNORECASE,
            ):
                chunks.append(seg)

    seen = set()
    lines: List[str] = []
    for c in chunks:
        if c not in seen:
            seen.add(c)
            lines.append(c)

    text = "\n".join(lines).strip()
    if text:
        sections = [(f"段落 {i}", ln) for i, ln in enumerate(lines[:200], start=1)]
        return ParsedDocument(
            p,
            p.name,
            ".doc",
            text,
            sections,
            warning="舊版 .doc 採用純文字擷取模式（建議另存為 .docx 以獲得完整表格與排版解析）",
        )
    return ParsedDocument(
        p,
        p.name,
        ".doc",
        "",
        [],
        warning="舊版 .doc 無法擷取文字，請用 Word 另存為 .docx 格式後重試",
    )


def parse_document(
    path: Path | str,
    vision_ocr_fn: Optional[Callable[[bytes, str, str], str]] = None,
) -> ParsedDocument:
    """Parse a supported document safely, returning sections and any non-fatal warning."""
    p = Path(path)
    ext = p.suffix.lower()
    if not p.exists():
        return ParsedDocument(p, p.name, ext, "", [], warning="檔案不存在")

    try:
        if ext in {".txt", ".md"}:
            text = read_text_with_fallback(p)
            paragraphs = [blk.strip() for blk in text.split("\n\n") if blk.strip()]
            sections = [(f"段落 {i}", blk) for i, blk in enumerate(paragraphs, start=1)]
            warn = "檔案內容為空" if not text.strip() else ""
            return ParsedDocument(p, p.name, ext, text.strip(), sections, warning=warn)

        if ext == ".csv":
            raw_text = read_text_with_fallback(p)
            if not raw_text.strip():
                return ParsedDocument(p, p.name, ext, "", [], warning="CSV 檔案為空")
            reader = csv.reader(io.StringIO(raw_text))
            rows = list(reader)
            lines = [" | ".join(cell.strip() for cell in row) for row in rows if any(c.strip() for c in row)]
            text = "\n".join(lines)
            sections = [(f"第 {i} 列", line) for i, line in enumerate(lines, start=1)]
            return ParsedDocument(p, p.name, ext, text, sections)

        if ext == ".xlsx":
            from openpyxl import load_workbook

            sections = []
            parts = []
            truncated_sheets: List[str] = []
            with open(p, "rb") as fh:
                wb = load_workbook(fh, data_only=True, read_only=True)
                try:
                    for sheet_name in wb.sheetnames:
                        ws = wb[sheet_name]
                        sheet_lines = []
                        for row in ws.iter_rows(values_only=True):
                            cells = [str(c).strip() for c in row if c is not None and str(c).strip() != ""]
                            if cells:
                                sheet_lines.append(" | ".join(cells))
                        if sheet_lines:
                            if len(sheet_lines) > MAX_XLSX_ROWS_PER_SHEET:
                                truncated_sheets.append(f"{sheet_name}({len(sheet_lines)}列)")
                            joined = "\n".join(sheet_lines[:MAX_XLSX_ROWS_PER_SHEET])
                            sections.append((f"工作表 {sheet_name}", joined))
                            parts.append(f"[{sheet_name}]\n{joined}")
                finally:
                    wb.close()
            full_text = "\n\n".join(parts).strip()
            if not full_text:
                warn = "Excel 檔案無文字或數據內容"
            elif truncated_sheets:
                warn = f"工作表超過 {MAX_XLSX_ROWS_PER_SHEET} 列已截斷：{', '.join(truncated_sheets)}"
            else:
                warn = ""
            return ParsedDocument(p, p.name, ext, full_text, sections, warning=warn)

        if ext == ".doc":
            return _parse_legacy_doc(p)

        if ext == ".docx":
            from docx import Document

            doc = Document(str(p))
            sections: List[Tuple[str, str]] = []
            parts: List[str] = []
            sec_idx = 0
            for para in doc.paragraphs:
                t = para.text.strip()
                if t:
                    sec_idx += 1
                    sections.append((f"段落 {sec_idx}", t))
                    parts.append(t)
            for t_idx, table in enumerate(doc.tables, start=1):
                table_lines = []
                for row in table.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        table_lines.append(" | ".join(cells))
                if table_lines:
                    joined = "\n".join(table_lines)
                    sections.append((f"表格 {t_idx}", joined))
                    parts.append(joined)
            full_text = "\n".join(parts).strip()
            warn = "DOCX 檔案無文字內容" if not full_text else ""
            return ParsedDocument(p, p.name, ext, full_text, sections, warning=warn)

        if ext == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(p))
            sections = []
            parts = []
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    sections.append((f"第 {idx} 頁", txt))
                    parts.append(txt)

            used_ocr = False
            if not parts and vision_ocr_fn is not None:
                for idx, page in enumerate(reader.pages[:4], start=1):
                    try:
                        imgs = list(getattr(page, "images", []))
                    except Exception:
                        imgs = []
                    for img_obj in imgs[:2]:
                        try:
                            data = bytes(img_obj.data)
                            name_l = str(getattr(img_obj, "name", "")).lower()
                            mime = "image/png" if name_l.endswith(".png") else "image/jpeg"
                            ocr_txt = (vision_ocr_fn(data, mime, f"{p.name} 第 {idx} 頁") or "").strip()
                            if ocr_txt:
                                sections.append((f"第 {idx} 頁 (視覺OCR)", ocr_txt))
                                parts.append(ocr_txt)
                                used_ocr = True
                        except Exception:
                            continue

            full_text = "\n\n".join(parts).strip()
            if not full_text:
                warn = "PDF 無可擷取文字（掃描圖檔或空白頁；連線視覺模型時可自動 OCR 辨識）"
            elif used_ocr:
                warn = "此 PDF 為掃描圖檔，已由視覺模型自動辨識文字（建議人工核對關鍵數字）"
            else:
                warn = ""
            return ParsedDocument(p, p.name, ext, full_text, sections, warning=warn)

        return ParsedDocument(p, p.name, ext, "", [], warning=f"不支援的檔案格式：{ext}")
    except Exception as exc:
        return ParsedDocument(p, p.name, ext, "", [], warning=f"檔案解析異常：{exc}")
