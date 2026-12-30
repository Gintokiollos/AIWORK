"""Standalone AI Universal Search Service (Local Files + Workbench DB + Optional Web Search).

Lets any user type a plain-Chinese query and find matching information across:
1. Local folders & documents (.doc / .docx / .xlsx / .pdf / .csv / .txt / .md)
2. Internal workbench SQLite records (inventory, dispatches, HR, quotes, products, KB, logs)
3. Public web search (optional toggle via WebSearchAdapter)
Then synthesizes a concise, grounded AI answer with direct clickable sources.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import SUPPORTED_DOC_EXTENSIONS, parse_document
from core.llm_adapter import LLMAdapter
from core.paths import get_archives_dir, get_exports_dir
from core.web_search_adapter import WebSearchAdapter


@dataclass
class SearchHit:
    source_type: str  # "local_file" | "workbench_db" | "web"
    source_label: str
    title: str
    snippet: str
    location: str
    score: float
    open_target: str = ""  # file path or http(s) url


@dataclass
class AISearchResult:
    query: str
    ai_answer: str
    hits: List[SearchHit] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    searched_at: str = ""


def _extract_query_terms(query: str) -> List[str]:
    raw = str(query or "").strip()
    if not raw:
        return []
    # Keep alphanumeric words and CJK chunks, plus 2-char CJK bigrams for fuzzy Chinese recall
    tokens = re.findall(r"[A-Za-z0-9._-]+|[\u4e00-\u9fff]+", raw)
    terms: List[str] = []
    stop = {"找", "查", "搜", "搜尋", "搜索", "一下", "幫我", "請問", "有關", "關於", "的", "了", "嗎", "呢", "文件", "資料", "檔案"}
    for t in tokens:
        tl = t.lower()
        if tl in stop:
            continue
        if len(tl) >= 2:
            terms.append(tl)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", t):
            for i in range(len(t) - 1):
                bg = t[i : i + 2]
                if bg not in stop and bg not in terms:
                    terms.append(bg)
    if not terms:
        terms = [raw.lower()]
    return list(dict.fromkeys(terms))[:16]


def _score_text(text: str, terms: List[str], full_query: str) -> tuple[float, str]:
    if not text:
        return 0.0, ""
    low = text.lower()
    score = 0.0
    first_pos = -1
    if full_query.lower() in low:
        score += 5.0
        first_pos = low.find(full_query.lower())
    matched = 0
    for t in terms:
        pos = low.find(t)
        if pos >= 0:
            matched += 1
            score += 1.5 if len(t) >= 3 else 1.0
            if first_pos < 0 or pos < first_pos:
                first_pos = pos
    if matched == 0 and score == 0.0:
        return 0.0, ""
    start = max(0, first_pos - 40) if first_pos >= 0 else 0
    snippet = re.sub(r"\s+", " ", text[start : start + 180]).strip()
    return score, snippet


class AISearchService:
    """Universal AI search across local files, workbench SQLite data, and optional public web."""

    def __init__(self, db: WorkbenchDB, llm: LLMAdapter, config: AppConfig) -> None:
        self.db = db
        self.llm = llm
        self.config = config
        self.web_adapter = WebSearchAdapter()

    def default_local_folders(self) -> List[Path]:
        folders: List[Path] = []
        for p in (get_archives_dir(), get_exports_dir()):
            if p.exists() and p.is_dir():
                folders.append(p)
        return folders

    def _search_local_files(
        self,
        query: str,
        terms: List[str],
        folders: List[Path],
        max_files: int = 120,
    ) -> List[SearchHit]:
        hits: List[SearchHit] = []
        scanned = 0
        seen: set[str] = set()
        skip_dirs = {
            ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
            "AppData", "Windows", "Program Files", "Program Files (x86)", "$Recycle.Bin",
        }
        for root in folders:
            if not root.exists() or scanned >= max_files:
                continue
            if root.is_file():
                file_iter = [root]
            else:
                def _walk_files(base: Path):
                    for dirpath, dirnames, filenames in os.walk(base):
                        dirnames[:] = [
                            d for d in dirnames
                            if d not in skip_dirs and not d.startswith(".")
                        ]
                        for fn in filenames:
                            yield Path(dirpath) / fn
                file_iter = _walk_files(root)

            for fp in file_iter:
                if scanned >= max_files:
                    break
                if fp.name.startswith("~$") or fp.name.startswith("."):
                    continue
                if fp.suffix.lower() not in SUPPORTED_DOC_EXTENSIONS:
                    continue
                if not fp.is_file():
                    continue
                rp = str(fp.resolve())
                if rp in seen:
                    continue
                seen.add(rp)
                scanned += 1

                name_score, _ = _score_text(fp.name, terms, query)
                body_text = ""
                try:
                    # Read content for matching (fast pure-local extraction, no OCR)
                    if fp.stat().st_size <= 8 * 1024 * 1024:
                        body_text = parse_document(fp).text[:12000]
                except Exception:
                    body_text = ""

                body_score, snippet = _score_text(body_text, terms, query)
                total = name_score * 2.2 + body_score
                if total > 0:
                    hits.append(
                        SearchHit(
                            source_type="local_file",
                            source_label="本機文件",
                            title=fp.name,
                            snippet=snippet or f"檔名符合（{fp.parent.name}）",
                            location=rp,
                            score=round(total, 2),
                            open_target=rp,
                        )
                    )
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:20]

    def _search_workbench_db(self, query: str, terms: List[str]) -> List[SearchHit]:
        hits: List[SearchHit] = []

        # 1. Inventory items
        for it in self.db.list_inventory_items():
            blob = f"{it.get('name', '')} {it.get('category', '')} {it.get('location', '')} {it.get('last_note', '')}"
            sc, snip = _score_text(blob, terms, query)
            if sc > 0:
                hits.append(
                    SearchHit(
                        source_type="workbench_db",
                        source_label="物資庫存",
                        title=f"{it['name']}（餘 {float(it.get('quantity') or 0):g}{it.get('unit', '')}）",
                        snippet=snip or f"位置：{it.get('location', '')}，安全庫存：{it.get('min_stock', 5)}",
                        location=f"存放位置：{it.get('location', '總倉')}",
                        score=round(sc + 0.5, 2),
                    )
                )

        # 2. Field dispatches
        for t in self.db.list_field_dispatches(100):
            blob = f"{t.get('site_name', '')} {t.get('service_item', '')} {t.get('assignee_name', '')} {t.get('status', '')} {t.get('review_note', '')}"
            sc, snip = _score_text(blob, terms, query)
            if sc > 0:
                hits.append(
                    SearchHit(
                        source_type="workbench_db",
                        source_label="外勤派班",
                        title=f"#{t['task_id']} {t.get('site_name', '')}（{t.get('assignee_name', '')}）",
                        snippet=f"{t.get('task_date', '')} {t.get('service_item', '')}｜狀態：{t.get('status', '')}",
                        location=str(t.get("site_address") or t.get("site_name") or ""),
                        score=round(sc, 2),
                    )
                )

        # 3. Quotes & Products
        for q in self.db.list_quotes(80):
            blob = f"{q.get('quote_no', '')} {q.get('customer_name', '')} {q.get('status', '')} {q.get('items_json', '')}"
            sc, snip = _score_text(blob, terms, query)
            if sc > 0:
                out_p = str(q.get("export_path") or "")
                hits.append(
                    SearchHit(
                        source_type="workbench_db",
                        source_label="歷史報價",
                        title=f"{q['quote_no']} — {q.get('customer_name', '')}",
                        snippet=f"總額 {float(q.get('grand_total') or 0):,.2f}｜狀態：{q.get('status', '')}",
                        location=out_p or "報價資料庫",
                        score=round(sc + 0.3, 2),
                        open_target=out_p if out_p and Path(out_p).exists() else "",
                    )
                )

        # 4. HR Employees
        for e in self.db.list_hr_employees():
            blob = f"{e.get('emp_id', '')} {e.get('name', '')} {e.get('department', '')} {e.get('position', '')} {e.get('special_cert_name', '')}"
            sc, _ = _score_text(blob, terms, query)
            if sc > 0:
                hits.append(
                    SearchHit(
                        source_type="workbench_db",
                        source_label="員工名冊",
                        title=f"{e.get('name', '')}（{e.get('department', '')} · {e.get('position', '')}）",
                        snippet=f"狀態：{e.get('status', '')}｜職安卡：{e.get('safety_card_expiry') or '未填'}｜藍卡：{e.get('blue_card_expiry') or '無'}",
                        location=f"工號：{e.get('emp_id', '')}",
                        score=round(sc, 2),
                    )
                )

        # 5. Knowledge Base chunks (FTS)
        for doc in self.db.list_kb_documents():
            blob = f"{doc.get('filename', '')} {doc.get('source_path', '')}"
            sc, _ = _score_text(blob, terms, query)
            if sc > 0:
                sp = str(doc.get("source_path") or "")
                hits.append(
                    SearchHit(
                        source_type="workbench_db",
                        source_label="企業知識庫",
                        title=str(doc.get("filename") or ""),
                        snippet=f"已索引 {doc.get('chunk_count', 0)} 個片段",
                        location=sp,
                        score=round(sc, 2),
                        open_target=sp if sp and Path(sp).exists() else "",
                    )
                )

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:20]

    def _search_web(self, query: str, max_results: int = 8) -> List[SearchHit]:
        hits: List[SearchHit] = []
        try:
            kws = [t for t in re.split(r"[\s,，、]+", str(query or "").strip()) if t][:5] or [query]
            items, _warns = self.web_adapter.search(
                kws,
                online_enabled=True,
                channel_filter="全部",
                max_results=max_results,
            )
            # If a long multi-keyword query is too narrow for news RSS, broaden once with shorter terms
            if not items and len(kws) >= 2:
                broad_q = f"{kws[0]} {kws[-1]}" if len(kws) >= 3 else kws[0]
                items, _warns = self.web_adapter.search(
                    [broad_q],
                    online_enabled=True,
                    channel_filter="新聞動態",
                    max_results=max_results,
                )
            for idx, it in enumerate(items[:max_results]):
                hits.append(
                    SearchHit(
                        source_type="web",
                        source_label=f"外網｜{it.source or '網頁'}",
                        title=str(it.title or ""),
                        snippet=str(it.snippet or "")[:180],
                        location=str(it.url or ""),
                        score=round(max(1.0, 4.0 - idx * 0.25), 2),
                        open_target=str(it.url or ""),
                    )
                )
        except Exception:
            pass
        return hits

    def search(
        self,
        query: str,
        search_local: bool = True,
        search_db: bool = True,
        search_web: bool = False,
        local_folders: Optional[List[Path | str]] = None,
    ) -> AISearchResult:
        q = str(query or "").strip()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        if not q:
            return AISearchResult(query="", ai_answer="請先輸入您想搜尋的關鍵詞或問題。", searched_at=now_str)

        terms = _extract_query_terms(q)
        all_hits: List[SearchHit] = []
        counts = {"local_file": 0, "workbench_db": 0, "web": 0}

        if search_local:
            folders = [Path(p) for p in local_folders] if local_folders else self.default_local_folders()
            local_hits = self._search_local_files(q, terms, folders)
            counts["local_file"] = len(local_hits)
            all_hits.extend(local_hits)

        if search_db:
            db_hits = self._search_workbench_db(q, terms)
            counts["workbench_db"] = len(db_hits)
            all_hits.extend(db_hits)

        if search_web:
            web_hits = self._search_web(q, max_results=8)
            counts["web"] = len(web_hits)
            all_hits.extend(web_hits)

        all_hits.sort(key=lambda h: h.score, reverse=True)
        top_hits = all_hits[:30]

        # Synthesize grounded AI answer
        if not top_hits:
            ai_answer = f"在目前勾選的範圍內未找到與「{q}」相符的資料。建議放寬關鍵詞、選擇包含該文件的本機資料夾，或勾選「外網公開搜尋」。"
        elif self.llm.is_live:
            ctx_lines = [
                f"{i}. [{h.source_label}] {h.title} — {h.snippet}（位置：{h.location}）"
                for i, h in enumerate(top_hits[:12], start=1)
            ]
            sys_p = (
                "你是企業 AI 萬能搜尋助手。請嚴格根據下方搜尋到的本機文件、系統資料與網頁線索，"
                "用繁體中文條列（使用 Markdown 編號清單 `1.` `2.` `3.`，每點限 1 句精簡重點）直接回答使用者需求，"
                "網頁來源請用 `[開啟原文](網址)`、本機檔案請附完整路徑（讓使用者可直接點擊），絕不編造未出現的資料。"
            )
            try:
                ai_answer = self.llm.chat(
                    sys_p,
                    f"使用者搜尋需求：{q}\n\n搜尋結果線索：\n" + "\n".join(ctx_lines),
                    temperature=0.2,
                    max_tokens=600,
                )
            except Exception:
                ai_answer = self._fallback_summary(q, top_hits, counts)
        else:
            ai_answer = self._fallback_summary(q, top_hits, counts)

        try:
            self.db.record_user_habit(
                domain="general",
                habit_key="ai_search_recent_topic",
                instruction=f"使用者近期常用 AI 萬能搜尋查詢：「{q[:40]}」",
                source="auto",
            )
        except Exception:
            pass

        return AISearchResult(
            query=q,
            ai_answer=ai_answer,
            hits=top_hits,
            counts=counts,
            searched_at=now_str,
        )

    @staticmethod
    def _fallback_summary(query: str, hits: List[SearchHit], counts: Dict[str, int]) -> str:
        top_lines: List[str] = []
        for idx, h in enumerate(hits[:5], start=1):
            snip = str(h.snippet or "").strip().replace("\n", " ")
            if len(snip) > 65:
                snip = snip[:65].rstrip() + "…"
            target = str(h.open_target or "").strip()
            if target.startswith(("http://", "https://")):
                link_part = f" — [開啟原文]({target})"
            elif target:
                link_part = f" — {target}"
            else:
                link_part = ""
            body = f"：{snip}" if snip else ""
            top_lines.append(f"{idx}. **[{h.source_label}] {h.title}**{body}{link_part}")
        return (
            f"共找到 **{len(hits)}** 筆與「{query}」相關的資料"
            f"（本機文件 {counts.get('local_file', 0)} · 系統業務資料 {counts.get('workbench_db', 0)} · 外網 {counts.get('web', 0)}）：\n\n"
            + "\n".join(top_lines)
        )
