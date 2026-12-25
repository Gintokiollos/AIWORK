"""Unified safe file parsers for TXT, MD, CSV, DOCX, and PDF documents."""

from __future__ import annotations

import csv
import html
import io
import re
import shutil
import subprocess
import sys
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


def _find_soffice() -> Optional[str]:
    """Locate LibreOffice soffice executable across PATH and common Windows install paths."""
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    if sys.platform == "win32":
        for cand in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if Path(cand).exists():
                return cand
    return None


def convert_legacy_doc_to_docx(doc_path: Path | str, out_dir: Path | str) -> Optional[Path]:
    """Convert legacy Word .doc to .docx using Word/WPS COM on Windows or LibreOffice.

    Returns the converted .docx Path on success, or None if no Office/LibreOffice converter is available.
    """
    src = Path(doc_path).resolve()
    dst_dir = Path(out_dir).resolve()
    dst_dir.mkdir(parents=True, exist_ok=True)
    if not src.exists() or not src.is_file():
        return None

    target = dst_dir / f"{src.stem}.docx"

    # 1. If a valid .docx (ZIP/OOXML containing word/document.xml) was simply renamed to .doc, copy directly
    try:
        import zipfile

        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src, "r") as zf:
                if "word/document.xml" in zf.namelist():
                    shutil.copy2(src, target)
                    return target
    except Exception:
        pass

    # 2. Windows: try Microsoft Word COM or WPS Office COM silently (no popup, read-only)
    if sys.platform == "win32":
        src_ps = str(src).replace("'", "''")
        dst_ps = str(target).replace("'", "''")
        ps_script = (
            "$ErrorActionPreference='Stop';"
            "$app=$null;$doc=$null;"
            "foreach($prog in @('Word.Application','Kwps.Application','KWPS.Application')){"
            "  try{$app=New-Object -ComObject $prog;break}catch{}"
            "}"
            "if(-not $app){exit 2}"
            "try{"
            "  $app.Visible=$false;"
            "  try{$app.DisplayAlerts=0}catch{}"
            f"  $doc=$app.Documents.Open('{src_ps}',$false,$true);"
            f"  $doc.SaveAs2('{dst_ps}',12);"
            "}finally{"
            "  if($doc){try{$doc.Close($false)}catch{}}"
            "  if($app){try{$app.Quit()}catch{}}"
            "}"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                capture_output=True,
                timeout=25,
                **hidden_subprocess_kwargs(),
            )
            if res.returncode == 0 and target.exists() and target.stat().st_size > 0:
                return target
        except Exception:
            pass

    # 3. Cross-platform fallback: LibreOffice headless conversion
    soffice = _find_soffice()
    if soffice:
        try:
            subprocess.run(
                [soffice, "--headless", "--convert-to", "docx", "--outdir", str(dst_dir), str(src)],
                capture_output=True,
                timeout=30,
                check=True,
                **hidden_subprocess_kwargs(),
            )
            if target.exists() and target.stat().st_size > 0:
                return target
        except Exception:
            pass

    return None


def _extract_rtf_text(raw: bytes) -> str:
    """Decode RTF (.doc saved as RTF) text including Unicode \\uNNNN? and \\'XX hex escapes."""
    text = raw.decode("latin-1", errors="ignore")
    # Strip header groups like fonttbl, colortbl, stylesheet, info, pict
    for grp in ("fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer"):
        text = re.sub(r"\{\\(?:\*\\)?" + grp + r"\b[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", "", text)

    # Decode \uN? Unicode escapes
    def _u_repl(m: re.Match) -> str:
        code = int(m.group(1))
        if code < 0:
            code += 65536
        try:
            return chr(code)
        except ValueError:
            return ""

    text = re.sub(r"\\u(-?\d+)\??", _u_repl, text)

    # Decode consecutive \'xx hex sequences using Big5/GBK/CP1252
    def _hex_repl(m: re.Match) -> str:
        bs = bytes(int(h, 16) for h in re.findall(r"\\'([0-9a-fA-F]{2})", m.group(0)))
        for enc in ("cp950", "gb18030", "cp1252"):
            try:
                return bs.decode(enc)
            except UnicodeDecodeError:
                continue
        return bs.decode("utf-8", errors="ignore")

    text = re.sub(r"(?:\\'[0-9a-fA-F]{2})+", _hex_repl, text)
    text = re.sub(r"\\(?:par|line|row)\b\s*", "\n", text)
    text = re.sub(r"\\(?:tab|cell)\b\s*", " | ", text)
    text = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", text)
    text = text.replace("{", "").replace("}", "")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_html_or_xml_text(raw: bytes) -> str:
    """Extract readable text from HTML/MHTML or Word 2003 XML files saved with .doc extension."""
    decoded = ""
    for enc in ("utf-8-sig", "utf-8", "cp950", "gb18030", "latin-1"):
        try:
            decoded = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    decoded = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", decoded, flags=re.IGNORECASE | re.DOTALL)
    decoded = re.sub(r"</(?:p|div|tr|li|h[1-6]|br|w:p)>", "\n", decoded, flags=re.IGNORECASE)
    decoded = re.sub(r"</(?:td|th|w:tc)>", " | ", decoded, flags=re.IGNORECASE)
    decoded = re.sub(r"<[^>]+>", "", decoded)
    decoded = html.unescape(decoded)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in decoded.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _parse_legacy_doc(p: Path) -> ParsedDocument:
    """Parse legacy Word .doc via RTF/HTML/XML detection, Word/WPS/LibreOffice conversion, or pure-Python binary fallback."""
    raw = p.read_bytes()
    head = raw[:512].lstrip()

    # 1. RTF saved as .doc
    if head.startswith(b"{\\rtf"):
        text = _extract_rtf_text(raw).strip()
        if text:
            lines = [ln for ln in text.splitlines() if ln.strip()]
            sections = [(f"段落 {i}", ln) for i, ln in enumerate(lines[:300], start=1)]
            return ParsedDocument(p, p.name, ".doc", text, sections)

    # 2. HTML / MHTML / Word 2003 XML saved as .doc
    head_low = head.lower()
    if any(tok in head_low for tok in (b"<html", b"<!doctype html", b"<?xml", b"<w:worddocument", b"mime-version:")):
        text = _extract_html_or_xml_text(raw).strip()
        if text:
            lines = [ln for ln in text.splitlines() if ln.strip()]
            sections = [(f"段落 {i}", ln) for i, ln in enumerate(lines[:300], start=1)]
            return ParsedDocument(p, p.name, ".doc", text, sections)

    # 3. Full fidelity conversion via Word / WPS COM or LibreOffice -> .docx
    with tempfile.TemporaryDirectory() as td:
        converted = convert_legacy_doc_to_docx(p, Path(td))
        if converted and converted.exists():
            parsed = parse_document(converted)
            return ParsedDocument(
                path=p,
                filename=p.name,
                extension=".doc",
                text=parsed.text,
                sections=parsed.sections,
                warning=parsed.warning,
            )

    # 4. Pure-Python safe fallback for OLE2 Word 97-2003 binary: extract UTF-16LE + 8-bit ASCII/CJK runs
    noise_re = re.compile(
        r"^(?:Root Entry|WordDocument|1Table|0Table|SummaryInformation|DocumentSummaryInformation|"
        r"CompObj|Microsoft|Times New Roman|Calibri|Cambria|SimSun|PMingLiU|MingLiU|Arial|Normal|"
        r"Heading|Default Paragraph Font|Table Normal|No List|HYPERLINK|PAGEREF|TOC)",
        re.IGNORECASE,
    )
    chunks: List[str] = []
    # UTF-16LE runs (covers CJK, fullwidth punctuation, ASCII in Unicode Word streams)
    for m in re.finditer(rb"(?:[\x09\x0a\x0d\x20-\x7e]\x00|[\x00-\xff][\x30-\x9f]|[\x00-\xff]\xff){3,}", raw):
        try:
            seg = m.group(0).decode("utf-16le", errors="ignore")
        except Exception:
            continue
        for sub in re.split(r"[\r\n\x07\x0b\x0c]+", seg):
            sub = re.sub(r"[\x00-\x1f]+", " ", sub).strip()
            if len(sub) >= 2 and re.search(r"[\u4e00-\u9fff]|[A-Za-z0-9]{2,}", sub) and not noise_re.match(sub):
                chunks.append(sub)

    # Also scan 8-bit printable ASCII runs (for English/numeric-only Word 97-2003 compressed streams)
    if len(chunks) < 3:
        for m in re.finditer(rb"[\x20-\x7e]{6,}", raw):
            seg = m.group(0).decode("latin-1", errors="ignore").strip()
            if re.search(r"[A-Za-z]{3,}", seg) and not noise_re.match(seg):
                chunks.append(seg)

    seen = set()
    lines: List[str] = []
    for c in chunks:
        if c not in seen:
            seen.add(c)
            lines.append(c)

    text = "\n".join(lines).strip()
    if text:
        sections = [(f"段落 {i}", ln) for i, ln in enumerate(lines[:300], start=1)]
        return ParsedDocument(
            p,
            p.name,
            ".doc",
            text,
            sections,
            warning="舊版 .doc 採用純文字擷取模式（若本機已安裝 Microsoft Word / WPS / LibreOffice 將自動啟用完整表格解析）",
        )
    return ParsedDocument(
        p,
        p.name,
        ".doc",
        "",
        [],
        warning="舊版 .doc 無法擷取文字，請確認本機已安裝 Word / WPS / LibreOffice，或另存為 .docx 格式後重試",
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
            raw_text = read_text_with_fallback(p).replace("\x00", "")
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
