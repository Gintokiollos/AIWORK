"""Module 1: Document Organizer service (company-based folder routing, smart renaming, Word/Excel/PDF/CSV/TXT)."""

from __future__ import annotations

import csv
import json
import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from openpyxl import Workbook

from core.db import WorkbenchDB
from core.file_parsers import parse_document
from core.llm_adapter import LLMAdapter
from core.paths import get_archives_dir, get_exports_dir
from core.sanitize import (
    clean_xml_text,
    sanitize_filename_with_ext,
    sanitize_path_component,
)


DEFAULT_CATEGORIES = ["報價單", "合約", "採購單", "發票財務", "會議紀錄", "技術文件", "公司簡介", "其他"]
DEFAULT_UNKNOWN_COMPANY = "未分類公司_待確認"

CATEGORY_KEYWORDS = {
    "報價單": ["報價", "quotation", "報價明細", "單價", "總價合計", "有效期限"],
    "合約": ["合約", "協議", "保密", "違約", "NDA", "contract", "agreement"],
    "採購單": ["採購", "請購", "供應商", "交期", "詢價", "PO-", "purchase", "procurement"],
    "發票財務": ["發票", "請款", "匯款", "收據", "對帳單", "invoice"],
    "會議紀錄": ["會議", "紀錄", "紀要", "與會", "決議", "討論事項", "meeting", "minutes"],
    "技術文件": ["型錄", "規格", "系統", "架構", "感測", "監測", "通訊", "安裝", "API", "IOT", "manual"],
    "公司簡介": ["簡介", "公司介紹", "願景", "成立", "團隊", "里程碑", "profile"],
}

# Patterns to extract company names cleanly in offline/heuristic mode (strictly colon-delimited, never CSV pipe headers)
_LABELED_COMPANY_PATTERNS = [
    re.compile(r"(?:客戶名稱|客戶|Client|Customer|買方|乙方|供應商|Supplier|廠商)\s*[:：]\s*([^\r\n|｜,，;；]{2,40})", re.IGNORECASE),
    re.compile(r"(?:甲方|公司名稱)\s*[:：]\s*([^\r\n|｜,，;；]{2,40})", re.IGNORECASE),
]
_BAD_COMPANY_WORDS = {
    "未填寫", "待填", "範例", "日期", "單號", "品項", "數量", "單價", "交期", "備註", "規格", "金額", "總價", "項目",
}
_SUFFIX_COMPANY_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9（）()]{2,26}(?:股份有限公司|科技有限公司|環保節能科技有限公司|有限公司|企業社|科技|工業|電子|實業|工程行|Ltd\.?|Limited|Inc\.?|Corp\.?))"
)
_DATE_YMD_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_DATE_DMY_RE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](20\d{2})\b")


@dataclass
class DocOrganizeItem:
    source_path: str
    original_name: str
    extension: str
    company_name: str
    category: str
    suggested_name: str
    doc_date: str = ""
    summary_points: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    action_items: List[str] = field(default_factory=list)
    status: str = "待人工確認"
    selected: bool = True
    warning: str = ""
    archived_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _sanitize_filename(name: str, fallback_stem: str, ext: str) -> str:
    return sanitize_filename_with_ext(name, fallback_stem, ext, max_len=120)


def _sanitize_folder_name(name: str, fallback: str = DEFAULT_UNKNOWN_COMPANY) -> str:
    raw = (name or "").strip()
    if not raw or raw.lower() in {"unknown", "none", "n/a", "未知", "無法辨識", "無"}:
        return fallback
    return sanitize_path_component(raw, fallback=fallback, max_len=60)


def _unique_target_path(target_dir: Path, filename: str) -> Path:
    """Guarantee non-destructive target path by appending _01, _02... on collision."""
    candidate = target_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        alt = target_dir / f"{stem}_{idx:02d}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


def _extract_company_heuristic(filename: str, text: str, unknown_label: str) -> str:
    sample = f"{filename}\n{text[:3000]}"
    # 1. Explicit labeled fields (Client:, 客戶:, 供應商:, 乙方:, etc.)
    for pat in _LABELED_COMPANY_PATTERNS:
        m = pat.search(sample)
        if m:
            cand = m.group(1).strip(" ：:|｜")
            if len(cand) >= 2 and cand not in _BAD_COMPANY_WORDS and not any(bad in cand for bad in ("未填寫", "待填", "範例")):
                return _sanitize_folder_name(cand, unknown_label)
    # 2. Legal entity suffix match in text
    m2 = _SUFFIX_COMPANY_RE.search(sample)
    if m2:
        cand = m2.group(1).strip()
        if len(cand) >= 3 and cand not in _BAD_COMPANY_WORDS:
            return _sanitize_folder_name(cand, unknown_label)
    return unknown_label


def _extract_date_heuristic(text: str) -> str:
    head = text[:2000]
    m = _DATE_YMD_RE.search(head)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 2000 <= y <= 2035:
            try:
                datetime(y, mo, d)
                return f"{y}{mo:02d}{d:02d}"
            except ValueError:
                pass
    m2 = _DATE_DMY_RE.search(head)
    if m2:
        d, mo, y = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        if 2000 <= y <= 2035:
            try:
                datetime(y, mo, d)
                return f"{y}{mo:02d}{d:02d}"
            except ValueError:
                try:
                    datetime(y, d, mo)
                    return f"{y}{d:02d}{mo:02d}"
                except ValueError:
                    pass
    return ""


class DocOrganizerService:
    """Batch document company identification, classification, smart renaming, and non-destructive archiving."""

    def __init__(self, llm: LLMAdapter, db: Optional[WorkbenchDB] = None) -> None:
        self.llm = llm
        self.db = db

    def _heuristic_classify(
        self,
        filename: str,
        text: str,
        categories: List[str],
        ext: str,
        warning: str,
        unknown_company_folder: str,
    ) -> Dict[str, Any]:
        stem = Path(filename).stem
        if not text.strip():
            return {
                "company_name": unknown_company_folder,
                "category": "其他" if "其他" in categories else categories[-1],
                "doc_date": "",
                "suggested_name": _sanitize_filename(f"待確認_{stem}", stem, ext),
                "summary_points": [
                    "檔案內容為空或無法擷取文字，將歸入統一待確認資料夾。",
                    f"原始檔名：{filename}",
                    f"異常提醒：{warning or '無文字內容'}",
                ],
                "tags": ["待人工檢視", "內容異常"],
                "action_items": ["請人工開啟原檔確認公司與內容"],
            }

        company = _extract_company_heuristic(filename, text, unknown_company_folder)
        doc_date = _extract_date_heuristic(text)

        combined = f"{filename}\n{text[:3000]}"
        fname_lower = filename.lower()
        text_lower = text[:3000].lower()
        best_cat = "其他" if "其他" in categories else categories[0]
        best_score = 0
        matched_tags: List[str] = []
        for cat in categories:
            kws = CATEGORY_KEYWORDS.get(cat, [cat])
            fname_hits = [kw for kw in kws if kw.lower() in fname_lower]
            body_hits = [kw for kw in kws if kw.lower() in text_lower]
            # Filename keywords carry strong signal (e.g. '報價明細' in filename overrides technical specs in body)
            score = len(fname_hits) * 4 + len(body_hits)
            if score > best_score:
                best_score = score
                best_cat = cat
                matched_tags = list(dict.fromkeys(fname_hits + body_hits))[:4]

        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        summary = [ln[:80] + ("…" if len(ln) > 80 else "") for ln in lines[:3]]
        while len(summary) < 3:
            summary.append(f"歸屬公司：{company} ｜ 類型：{best_cat}")

        actions = []
        for ln in lines:
            if any(k in ln for k in ("待辦", "TODO", "請於", "截止", "確認", "回覆", "安排")):
                actions.append(ln[:80])
                if len(actions) >= 2:
                    break
        if not actions:
            actions.append("核對歸屬公司資料夾與新檔名後執行歸檔")

        # Build smart filename: Company_Category_Stem[_Date].ext without repeating company name
        name_parts = []
        if company != unknown_company_folder and company not in stem:
            name_parts.append(company[:20])
        if best_cat not in stem:
            name_parts.append(best_cat)
        if stem not in company:
            name_parts.append(stem[:36])
        if doc_date and doc_date not in stem:
            name_parts.append(doc_date)
        suggested = _sanitize_filename("_".join(name_parts), stem, ext)

        return {
            "company_name": company,
            "category": best_cat,
            "doc_date": doc_date,
            "suggested_name": suggested,
            "summary_points": summary[:3],
            "tags": matched_tags or [best_cat],
            "action_items": actions,
        }

    def analyze_file(
        self,
        path: Path | str,
        categories: Optional[List[str]] = None,
        unknown_company_folder: str = DEFAULT_UNKNOWN_COMPANY,
    ) -> DocOrganizeItem:
        cats = [c.strip() for c in (categories or DEFAULT_CATEGORIES) if c.strip()]
        if not cats:
            cats = list(DEFAULT_CATEGORIES)
        unknown_lbl = _sanitize_folder_name(unknown_company_folder, DEFAULT_UNKNOWN_COMPANY)

        vision_ocr = self.llm.ocr_image_bytes if self.llm.is_live else None
        parsed = parse_document(path, vision_ocr_fn=vision_ocr)
        fallback = lambda: self._heuristic_classify(
            parsed.filename, parsed.text, cats, parsed.extension, parsed.warning, unknown_lbl
        )

        if parsed.is_empty:
            data = fallback()
            return DocOrganizeItem(
                source_path=str(parsed.path.resolve()),
                original_name=parsed.filename,
                extension=parsed.extension,
                company_name=data["company_name"],
                category=data["category"],
                suggested_name=data["suggested_name"],
                doc_date="",
                summary_points=data["summary_points"],
                tags=data["tags"],
                action_items=data["action_items"],
                status="內容異常－待人工確認",
                selected=True,
                warning=parsed.warning or "檔案內容為空",
            )

        if self.llm.is_live or self.llm._raw_caller is not None:
            sys_prompt = (
                "你是企業檔案整理專員。請拆解閱讀文件內容（可能是報價單、Word、Excel、PDF、合約或採購單），"
                "精準辨識這份文件屬於哪一家「相關公司」（優先辨識客戶、往來對象或供應商名稱；若屬於某公司自身簡介或型錄則填該公司名；"
                f"若文件完全無法分辨屬於哪家公司，請務必填寫 \"{unknown_lbl}\"，嚴禁猜測編造）。\n"
                "同時產生清楚不混淆的新檔名（建議格式：公司名_文件類型_核心主題_日期），方便同公司資料夾放多張單子時一眼分辨。\n"
                "請嚴格回傳 JSON 物件，欄位為：company_name, category, doc_date (YYYYMMDD或空字串), "
                "suggested_name, summary_points (3項字串陣列), tags (字串陣列), action_items (字串陣列)。不可輸出多餘文字。"
            )
            usr_prompt = (
                f"允許的文件類型：{', '.join(cats)}\n"
                f"無法分辨公司時請填：{unknown_lbl}\n"
                f"原始檔名：{parsed.filename}\n"
                f"文件內容節錄：\n{parsed.text[:3500]}"
            )
            data = self.llm.complete_json(sys_prompt, usr_prompt, fallback_factory=fallback)
        else:
            data = fallback()

        company = _sanitize_folder_name(str(data.get("company_name") or ""), unknown_lbl)
        cat = str(data.get("category") or "").strip()
        if cat not in cats:
            cat = fallback()["category"]

        summary_pts = data.get("summary_points")
        if not isinstance(summary_pts, list) or not summary_pts:
            summary_pts = fallback()["summary_points"]
        summary_pts = [str(s).strip() for s in summary_pts[:3] if str(s).strip()]

        tags = data.get("tags")
        if not isinstance(tags, list):
            tags = [cat]
        tags = [str(t).strip() for t in tags[:6] if str(t).strip()]

        actions = data.get("action_items")
        if not isinstance(actions, list):
            actions = []
        actions = [str(a).strip() for a in actions[:5] if str(a).strip()]

        suggested = _sanitize_filename(
            str(data.get("suggested_name") or ""),
            Path(parsed.filename).stem,
            parsed.extension,
        )

        return DocOrganizeItem(
            source_path=str(parsed.path.resolve()),
            original_name=parsed.filename,
            extension=parsed.extension,
            company_name=company,
            category=cat,
            suggested_name=suggested,
            doc_date=str(data.get("doc_date") or "").strip(),
            summary_points=summary_pts,
            tags=tags,
            action_items=actions,
            status="無法辨識公司－待確認" if company == unknown_lbl else "待人工確認",
            selected=True,
            warning=parsed.warning,
        )

    def analyze_batch(
        self,
        paths: List[Path | str],
        categories: Optional[List[str]] = None,
        unknown_company_folder: str = DEFAULT_UNKNOWN_COMPANY,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[DocOrganizeItem]:
        items: List[DocOrganizeItem] = []
        total = len(paths)
        for idx, p in enumerate(paths, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消文檔分析")
            if progress_cb:
                progress_cb(idx, total, f"正在拆解閱讀 ({idx}/{total})：{Path(p).name}")
            items.append(
                self.analyze_file(
                    p,
                    categories=categories,
                    unknown_company_folder=unknown_company_folder,
                )
            )
        return items

    def archive_items(
        self,
        items: List[DocOrganizeItem],
        archive_root: Optional[Path] = None,
        export_dir: Optional[Path] = None,
        folder_mode: str = "by_company",  # "by_company" | "by_company_and_category" | "by_category"
        unknown_company_folder: str = DEFAULT_UNKNOWN_COMPANY,
    ) -> Dict[str, Any]:
        """Non-destructively copy selected items into company/category folders with collision-safe renaming."""
        root = Path(archive_root) if archive_root else get_archives_dir()
        root.mkdir(parents=True, exist_ok=True)
        out_dir = Path(export_dir) if export_dir else get_exports_dir("doc_organizer")
        out_dir.mkdir(parents=True, exist_ok=True)
        unknown_lbl = _sanitize_folder_name(unknown_company_folder, DEFAULT_UNKNOWN_COMPANY)

        archived_count = 0
        skipped_count = 0
        unknown_count = 0
        for item in items:
            if not item.selected:
                skipped_count += 1
                continue
            src = Path(item.source_path)
            if not src.exists():
                item.warning = "原始檔案已不存在，略過歸檔"
                skipped_count += 1
                continue

            comp_folder = _sanitize_folder_name(item.company_name, unknown_lbl)
            cat_folder = _sanitize_folder_name(item.category, "其他")
            if comp_folder == unknown_lbl:
                unknown_count += 1

            if folder_mode == "by_category":
                target_dir = root / cat_folder
            elif folder_mode == "by_company_and_category":
                target_dir = root / comp_folder / cat_folder
            else:
                # Default: by_company -> known companies get their own folder; unknown -> unified folder
                target_dir = root / comp_folder

            target_dir.mkdir(parents=True, exist_ok=True)
            safe_name = _sanitize_filename(item.suggested_name, src.stem, src.suffix)
            dest = _unique_target_path(target_dir, safe_name)
            shutil.copy2(src, dest)
            item.archived_path = str(dest.resolve())
            item.status = "已歸檔"
            archived_count += 1

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = _unique_target_path(out_dir, f"doc_archive_manifest_{stamp}.csv")
        xlsx_path = _unique_target_path(out_dir, f"doc_archive_manifest_{stamp}.xlsx")

        headers = [
            "原始檔名",
            "歸屬公司（目標資料夾）",
            "文件類型",
            "建議新檔名",
            "狀態",
            "3點摘要",
            "關鍵標籤",
            "待辦事項",
            "異常提醒",
            "實際歸檔位置",
        ]
        rows = [
            [
                it.original_name,
                it.company_name,
                it.category,
                it.suggested_name,
                it.status,
                " | ".join(it.summary_points),
                ", ".join(it.tags),
                " ; ".join(it.action_items),
                it.warning,
                it.archived_path,
            ]
            for it in items
        ]

        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(rows)

        wb = Workbook()
        ws = wb.active
        ws.title = "文檔歸檔清單"
        ws.append([clean_xml_text(h) for h in headers])
        for r in rows:
            ws.append([clean_xml_text(v) for v in r])
        wb.save(xlsx_path)

        if self.db:
            self.db.log_task(
                module="文檔整理",
                title=f"依公司歸檔 {archived_count} 份文件",
                status="完成",
                summary=f"成功歸檔 {archived_count} 份（未分辨公司 {unknown_count} 份）",
                output_path=str(xlsx_path),
            )

        return {
            "archived_count": archived_count,
            "skipped_count": skipped_count,
            "unknown_company_count": unknown_count,
            "archive_root": str(root.resolve()),
            "csv_path": str(csv_path.resolve()),
            "xlsx_path": str(xlsx_path.resolve()),
        }

    # ------------------------------------------------------------------
    # Conversational AI File-Organizer using Preset Sandboxed Tools
    # ------------------------------------------------------------------
    @staticmethod
    def _safe_target_subdir(target_root: Path, subfolder: str) -> Path:
        root = target_root.resolve()
        raw_sub = str(subfolder or "").strip().strip("\"'「」『』")
        # If LLM returned an absolute path under root (e.g. "D:\\work\\AI\\新資料夾"), strip root prefix cleanly
        if re.match(r"^[A-Za-z]:[/\\]", raw_sub):
            try:
                cand = Path(raw_sub).resolve()
                if cand == root:
                    raw_sub = ""
                elif root in cand.parents:
                    raw_sub = str(cand.relative_to(root))
                else:
                    # Drop drive letter prefix rather than creating a bogus "D" folder
                    raw_sub = Path(raw_sub).name
            except Exception:
                raw_sub = Path(raw_sub).name
        parts = [_sanitize_folder_name(p, "") for p in re.split(r"[/\\]+", raw_sub) if p.strip() and p.strip() not in (".", "..")]
        parts = [p for p in parts if p]
        dest = root.joinpath(*parts) if parts else root
        dest_res = dest.resolve()
        if dest_res != root and root not in dest_res.parents:
            raise ValueError("目標資料夾超出允許範圍")
        dest_res.mkdir(parents=True, exist_ok=True)
        return dest_res

    @staticmethod
    def _unique_dest_file(dest_dir: Path, filename: str) -> Path:
        candidate = dest_dir / filename
        if not candidate.exists():
            return candidate
        stem = candidate.stem
        ext = candidate.suffix
        idx = 2
        while (dest_dir / f"{stem}_{idx}{ext}").exists():
            idx += 1
        return dest_dir / f"{stem}_{idx}{ext}"

    def _plan_nl_file_tools(
        self,
        command: str,
        file_paths: List[Path],
        items_by_path: Dict[str, DocOrganizeItem],
    ) -> List[Dict[str, Any]]:
        cmd = str(command or "").strip()
        if not cmd:
            return []

        if self.llm.is_live:
            files_brief = [
                {
                    "name": p.name,
                    "ext": p.suffix.lower(),
                    "company": items_by_path[str(p.resolve())].company_name if str(p.resolve()) in items_by_path else "",
                    "category": items_by_path[str(p.resolve())].category if str(p.resolve()) in items_by_path else "",
                }
                for p in file_paths[:50]
            ]
            sys_prompt = (
                "你是檔案歸檔工具調度器。你只能從以下預設工具中挑選並回傳 JSON 陣列：\n"
                "1. move_files: args={\"keyword\": \"\", \"extension\": \"\", \"target_subfolder\": \"目標資料夾\"}\n"
                "2. copy_files: args={\"keyword\": \"\", \"extension\": \"\", \"target_subfolder\": \"目標資料夾\"}\n"
                "3. group_by_company: args={}\n"
                "4. group_by_category: args={}\n"
                "5. create_folder: args={\"target_subfolder\": \"資料夾名\"}\n"
                "注意：extension 填如 '.pdf' 或空字串；keyword 填檔名／公司／類型關鍵字或空字串。"
                "target_subfolder 只能填相對子資料夾名稱（如 '新建資料夾' 或 '2026報價'），絕不可包含磁碟機代號（如 D:\\）。"
                "若使用者要求「在某路徑新建一個資料夾並把檔案放進去」，target_subfolder 請填具體子資料夾名（未命名時填 '新建資料夾'）。"
                "只回傳純 JSON 陣列 [{\"tool\": ..., \"args\": {...}}]，不可輸出多餘文字。"
            )
            usr_prompt = f"目前待處理檔案：{json.dumps(files_brief, ensure_ascii=False)}\n使用者需求：{cmd}"
            try:
                raw = self.llm.chat(sys_prompt, usr_prompt, temperature=0.1)
                m = re.search(r"\[[\s\S]*\]", raw)
                if m:
                    arr = json.loads(m.group(0))
                    if isinstance(arr, list) and arr:
                        return [x for x in arr if isinstance(x, dict) and x.get("tool")]
            except Exception:
                pass

        # Deterministic Chinese NL fallback
        if any(k in cmd for k in ("按公司", "依公司", "分給各公司", "公司歸類")):
            return [{"tool": "group_by_company", "args": {}}]
        if any(k in cmd for k in ("按類型", "依類型", "依分類", "按分類")):
            return [{"tool": "group_by_category", "args": {}}]

        tool_name = "copy_files" if any(k in cmd for k in ("複製", "備份", "拷貝")) else "move_files"
        ext = ""
        for e in (".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv", ".txt", ".pptx"):
            if e in cmd.lower() or e.lstrip(".") in cmd.lower():
                ext = e
                break

        target = "新建資料夾" if any(k in cmd for k in ("新建", "建立", "新增")) else "AI歸檔結果"
        m_new = re.search(
            r"(?:新建|建立|新增)(?:一個|個)?[「『\"']?([^\s，,。；;「」『』\"'並把將放移]+?)(?:並把|並將|把|將|放|移|$)",
            cmd,
        )
        if m_new:
            cand_new = m_new.group(1).strip()
            if cand_new and cand_new not in ("資料夾", "文件夾", "目錄"):
                target = cand_new
        m_dest = re.search(r"(?:移到|調到|搬到|放到|複製到|存到|歸檔到|轉移到)\s*[「『\"']?([^\s，,。；;「」『』\"']+)[」』\"']?", cmd)
        if m_dest:
            cand_target = m_dest.group(1).strip()
            if cand_target not in ("當中", "里面", "裡面", "裡", "中", "這裡", "這裏", "該資料夾", "該文件夾", "進去", "裡面去", "裏面"):
                target = cand_target

        keyword = ""
        m_kw = re.search(r"(?:把|將)(?:所有|全部)?(?:含有?|包含|跟|關於)?\s*([^\s，,。；;]+?)\s*(?:有關)?(?:的)?(?:檔案|文件|單|資料|pdf|word|excel|docx|doc|xlsx)?(?:移到|調到|搬到|放到|複製到|存到|歸檔到|轉移到)", cmd, re.I)
        if m_kw:
            cand_kw = m_kw.group(1).strip()
            for noise in (
                "所有", "全部", "PDF", "pdf", "Word", "word", "Excel", "excel", "DOC", "doc", "DOCX", "docx",
                "這些", "檔案", "文件", "文檔", "資料", "待整理檔案", "待整理文件", "待整理文檔",
                "待分配檔案", "待分配文件", "待分配文檔", "待處理檔案", "待處理文件", "待處理文檔",
            ):
                if cand_kw == noise:
                    cand_kw = ""
                    break
            keyword = cand_kw

        if any(k in cmd for k in ("建立資料夾", "新增資料夾", "建資料夾")) and not file_paths:
            return [{"tool": "create_folder", "args": {"target_subfolder": target}}]
        return [{"tool": tool_name, "args": {"keyword": keyword, "extension": ext, "target_subfolder": target}}]

    def execute_nl_organize_command(
        self,
        command: str,
        file_paths: List[Path | str],
        target_root: Path | str,
        analyzed_items: Optional[List[DocOrganizeItem]] = None,
    ) -> Dict[str, Any]:
        """Interpret natural-language file request and invoke preset sandboxed file tools."""
        paths = [Path(p) for p in file_paths if Path(p).exists() and Path(p).is_file()]
        cmd_str = str(command or "")
        # Honor explicit Windows path in user's command (stops before Chinese action verbs, preserves names like 協和工程)
        m_win_dir = re.search(
            r"([A-Za-z]:\\[^\s，,。；;「」『』\"']+?)(?=(?:新建|建立|新增|並把|並將|把|將|移到|放到|裡|裏|中|\s|$))",
            cmd_str,
        )
        explicit_root: Optional[Path] = None
        if m_win_dir:
            cand_root = Path(m_win_dir.group(1).rstrip("\\/")).resolve()
            low_r = str(cand_root).lower()
            blocked_prefixes = ("c:\\windows", "c:\\program files", "c:\\programdata")
            if not any(low_r.startswith(b) for b in blocked_prefixes) and cand_root.anchor and Path(cand_root.anchor).exists():
                explicit_root = cand_root

        if explicit_root is not None:
            root = explicit_root
        elif paths and any(k in cmd_str for k in ("原地", "原資料夾", "原文件夾", "同目錄")):
            root = paths[0].parent
        else:
            root = Path(target_root)
        root.mkdir(parents=True, exist_ok=True)
        items_by_path: Dict[str, DocOrganizeItem] = {
            str(Path(it.source_path).resolve()): it for it in (analyzed_items or [])
        }

        plan = self._plan_nl_file_tools(command, paths, items_by_path)
        if not plan:
            return {"ok": False, "message": "請輸入您想怎麼整理這些文件，例如：「把所有報價單移到 2026報價」。", "actions": []}

        actions: List[Dict[str, str]] = []
        used_tools: List[str] = []

        for step in plan:
            tool = str(step.get("tool") or "").strip()
            args = step.get("args") if isinstance(step.get("args"), dict) else {}
            used_tools.append(tool)

            if tool == "create_folder":
                sub = str(args.get("target_subfolder") or "新建資料夾")
                dest_dir = self._safe_target_subdir(root, sub)
                actions.append({"tool": tool, "source": "", "dest": str(dest_dir), "note": f"建立資料夾 {dest_dir.name}"})
                continue

            if tool in ("group_by_company", "group_by_category"):
                cur_items = analyzed_items if analyzed_items else self.analyze_batch(paths)
                mode = "by_company" if tool == "group_by_company" else "by_category"
                res = self.archive_items(cur_items, root, folder_mode=mode)
                actions.append({
                    "tool": tool,
                    "source": f"{len(cur_items)} 份檔案",
                    "dest": res["archive_root"],
                    "note": f"自動歸類完成 {res['archived_count']} 份",
                })
                continue

            if tool in ("move_files", "copy_files"):
                kw = str(args.get("keyword") or "").strip().lower()
                ext = str(args.get("extension") or "").strip().lower()
                if ext and not ext.startswith("."):
                    ext = "." + ext
                sub = str(args.get("target_subfolder") or "AI歸檔結果").strip()
                dest_dir = self._safe_target_subdir(root, sub)

                matched: List[Path] = []
                for p in list(paths):
                    if not p.exists():
                        continue
                    it = items_by_path.get(str(p.resolve()))
                    hay = " ".join([
                        p.name,
                        it.company_name if it else "",
                        it.category if it else "",
                        " ".join(it.tags) if it else "",
                    ]).lower()
                    if ext and p.suffix.lower() != ext:
                        continue
                    if kw and kw not in hay:
                        continue
                    matched.append(p)

                for src in matched:
                    dst = self._unique_dest_file(dest_dir, src.name)
                    if tool == "move_files":
                        shutil.move(str(src), str(dst))
                        paths.remove(src)
                    else:
                        shutil.copy2(str(src), str(dst))
                    actions.append({
                        "tool": tool,
                        "source": str(src),
                        "dest": str(dst),
                        "note": f"{'移至' if tool == 'move_files' else '複製至'} {sub}/{dst.name}",
                    })

        if self.db and actions:
            self.db.log_task(
                module="文檔整理",
                title=f"AI 對話歸檔：{command[:30]}",
                status="完成",
                summary=f"呼叫工具 {', '.join(used_tools)}，處理 {len(actions)} 項",
                output_path=str(root.resolve()),
            )
            try:
                dest_names = sorted({Path(a["dest"]).parent.name for a in actions if a.get("dest")})[:3]
                if dest_names:
                    self.db.record_user_habit(
                        domain="doc",
                        habit_key=f"doc_route:{'_'.join(dest_names)}",
                        instruction=f"文件歸檔習慣：指令「{command[:28]}」對應目標資料夾「{'、'.join(dest_names)}」",
                        source="auto",
                    )
            except Exception:
                pass
        msg = (
            f"已透過預設工具（{', '.join(used_tools)}）完成 {len(actions)} 項檔案整理。"
            if actions
            else "沒有符合條件的檔案被移動，請確認已拖入檔案或放寬關鍵字。"
        )
        return {
            "ok": bool(actions),
            "message": msg,
            "tools": used_tools,
            "actions": actions,
            "archive_root": str(root.resolve()),
        }
