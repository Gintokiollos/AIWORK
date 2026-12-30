"""Cross-Module Workspace Self-Learning & Persistent User Habit Engine.

Continuously learns from BOTH:
1. All live data held across the workbench (inventory, field dispatches, HR, quotes, CCTV, KB, logs)
2. User habits & preferences — automatically observed from actions across modules AND explicitly
   taught by the user in plain Chinese (e.g. "以後報價預設用 MOP、摘要用三點條列").

Exposes `build_habit_prompt_block()` which is wired into `LLMAdapter.set_habit_context_provider(...)`
so EVERY AI module in the workbench gets smarter and more tailored over time.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.paths import get_archives_dir, get_data_dir, get_exports_dir

_TEACH_PREFIX_RE = re.compile(
    r"^(?:請?記住|幫我記住|記一下|以後|之後|從現在起|習慣上|規定|原則上|一律|記得)[:：，,\s]*(.+)$"
)

_DOMAIN_HINTS = (
    ("quote", ("報價", "折扣", "幣別", "mop", "hkd", "報價單", "價目", "方案書")),
    ("inventory", ("物資", "庫存", "漂白水", "拖把", "垃圾袋", "總倉", "盤點", "領用", "耗材")),
    ("doc", ("歸檔", "資料夾", "文件", "檔案", "重命名", "分類")),
    ("tender", ("標書", "招標", "新聞", "簡報", "關鍵詞")),
    ("inspect", ("巡查", "審圖", "照片", "藍圖", "cad", "配電")),
    ("hr", ("員工", "薪資", "請假", "證照", "藍卡", "職安卡", "招聘", "履歷")),
    ("kb", ("知識庫", "回答", "引用", "手冊")),
)


def infer_habit_domain(text: str) -> str:
    low = str(text or "").lower()
    for dom, kws in _DOMAIN_HINTS:
        if any(k in low for k in kws):
            return dom
    return "general"


class WorkspaceMemoryService:
    """Learns holistic business context + persistent user habits and injects them into all AI calls."""

    def __init__(self, db: WorkbenchDB, llm: LLMAdapter, config: AppConfig) -> None:
        self.db = db
        self.llm = llm
        self.config = config

    # ------------------------------------------------------------------
    # User Habit Management (Explicit Teaching + Implicit Observation)
    # ------------------------------------------------------------------
    def teach_habit(self, text: str, domain: Optional[str] = None) -> Dict[str, Any]:
        """Explicitly teach the AI a permanent preference or workflow rule."""
        clean = str(text or "").strip()
        if not clean:
            raise ValueError("習慣內容不可為空")
        m = _TEACH_PREFIX_RE.match(clean)
        rule = (m.group(1).strip() if m else clean)[:280]
        dom = domain or infer_habit_domain(rule)
        digest = hashlib.sha1(rule.encode("utf-8")).hexdigest()[:12]
        return self.db.record_user_habit(
            domain=dom,
            habit_key=f"user_rule:{digest}",
            instruction=rule,
            source="user",
        )

    def record_behavior(self, domain: str, habit_key: str, instruction: str) -> Optional[Dict[str, Any]]:
        """Silently observe and persist a recurring user behavior/preference."""
        try:
            return self.db.record_user_habit(
                domain=domain,
                habit_key=habit_key,
                instruction=instruction,
                source="auto",
            )
        except Exception:
            return None

    def list_habits(self, domain: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        return self.db.list_user_habits(domain=domain, limit=limit)

    def delete_habit(self, habit_id: int) -> None:
        self.db.delete_user_habit(habit_id)

    def build_habit_prompt_block(self, max_items: int = 16) -> str:
        """Return a compact, token-efficient prompt block of learned user habits for global LLM injection."""
        habits = self.db.list_user_habits(limit=max_items)
        if not habits:
            return ""
        lines: List[str] = []
        for h in habits:
            tag = "明確要求" if h.get("source") == "user" else f"常用習慣×{int(h.get('hit_count') or 1)}"
            lines.append(f"- [{h.get('domain', 'general')}/{tag}] {h.get('instruction', '')}")
        return "\n".join(lines)

    def distill_habits_from_workspace(self, allow_llm_reflection: bool = False) -> int:
        """Extract recurring user habits from existing SQLite tables (and optional live LLM reflection)."""
        learned = 0
        # 1. Learn frequent inventory units & locations
        inv_items = self.db.list_inventory_items()
        for it in inv_items[:12]:
            name = str(it.get("name") or "").strip()
            unit = str(it.get("unit") or "").strip()
            loc = str(it.get("location") or "").strip()
            if name and (unit or loc):
                parts = []
                if unit:
                    parts.append(f"常用單位「{unit}」")
                if loc:
                    parts.append(f"常放「{loc}」")
                self.record_behavior("inventory", f"inv_pref:{name}", f"物資「{name}」{'、'.join(parts)}")
                learned += 1

        # 2. Learn frequent dispatch sites & assignees
        dispatches = self.db.list_field_dispatches(100)
        site_counts: Dict[str, int] = {}
        for t in dispatches:
            s = str(t.get("site_name") or "").strip()
            if s:
                site_counts[s] = site_counts.get(s, 0) + 1
        top_sites = [k for k, _ in sorted(site_counts.items(), key=lambda kv: kv[1], reverse=True)[:4]]
        if top_sites:
            self.record_behavior("general", "top_dispatch_sites", f"公司常駐外勤服務地點：{'、'.join(top_sites)}")
            learned += 1

        # 3. Learn company default currency & industry focus
        if self.config.default_currency:
            self.record_behavior(
                "quote",
                "default_currency_pref",
                f"公司日常報價預設幣別為 {self.config.default_currency}，行業類型為 {self.config.industry_profile}",
            )
            learned += 1

        # 4. Optional Live LLM deep reflection across recent task logs to synthesize higher-level habits
        if allow_llm_reflection and self.llm.is_live:
            logs = self.db.list_task_logs(25)
            if logs:
                log_txt = "\n".join(
                    f"- [{x.get('module')}] {x.get('title')}：{x.get('summary')}" for x in logs[:20]
                )
                sys_p = (
                    "你是企業工作台習慣分析師。請根據使用者近期真實操作紀錄，歸納出 1 至 3 條最有價值的「使用者工作習慣或偏好」（每條限 40 字內繁體中文，一行一條，不要編號前綴）。"
                )
                try:
                    raw = self.llm.chat(sys_p, f"近期工作紀錄：\n{log_txt}", temperature=0.2, max_tokens=260)
                    for line in raw.splitlines():
                        rule = line.strip().lstrip("•-1234567890.、 ")
                        if 6 <= len(rule) <= 120:
                            digest = hashlib.sha1(rule.encode("utf-8")).hexdigest()[:10]
                            self.record_behavior(infer_habit_domain(rule), f"ai_reflect:{digest}", rule)
                            learned += 1
                except Exception:
                    pass
        return learned

    # ------------------------------------------------------------------
    # Cross-Module Workspace Snapshot & Q&A
    # ------------------------------------------------------------------
    def learn_from_workspace(
        self,
        allow_llm_reflection: bool = False,
        distill_habits: bool = False,
    ) -> Dict[str, Any]:
        """Scan all modules' data, synthesize structured insights (and optionally distill habits), and persist."""
        products = self.db.list_products()
        quotes = self.db.list_quotes(50)
        dispatches = self.db.list_field_dispatches(100)
        inv_items = self.db.list_inventory_items()
        inv_logs = self.db.list_inventory_logs(30)
        employees = self.db.list_hr_employees()
        leaves = self.db.list_hr_leaves(50)
        cams = self.db.list_cctv_cameras()
        kb_docs = self.db.list_kb_documents()
        logs = self.db.list_task_logs(30)

        low_stock = [
            it for it in inv_items
            if float(it.get("quantity") or 0) <= float(it.get("min_stock") or 5)
        ]
        pending_review = [t for t in dispatches if t.get("status") == "待驗收"]
        pending_leaves = [lv for lv in leaves if lv.get("status") == "待審批"]

        site_counts: Dict[str, int] = {}
        for t in dispatches:
            s = str(t.get("site_name") or "").strip()
            if s:
                site_counts[s] = site_counts.get(s, 0) + 1
        top_sites = [k for k, _ in sorted(site_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]]

        self.db.upsert_workspace_memory(
            "company_profile",
            "企業概況",
            f"公司：{self.config.company_name}｜行業：{self.config.industry_profile}｜員工 {len(employees)} 人｜產品 {len(products)} 項｜歷史報價 {len(quotes)} 份",
        )
        inv_summary = (
            f"共 {len(inv_items)} 種物資，其中 {len(low_stock)} 項庫存偏低："
            + ("、".join(f"{x['name']}({x['quantity']:g}{x['unit']})" for x in low_stock[:6]) if low_stock else "目前庫存充足")
        )
        self.db.upsert_workspace_memory("inventory_status", "物資清點", inv_summary)

        disp_summary = (
            f"派班共 {len(dispatches)} 筆（待驗收 {len(pending_review)} 筆）"
            + (f"｜常駐地點：{'、'.join(top_sites)}" if top_sites else "")
        )
        self.db.upsert_workspace_memory("dispatch_patterns", "外勤派班", disp_summary)

        hr_summary = f"在職員工 {sum(1 for e in employees if e.get('status') != '離職')} 人｜待審批請假 {len(pending_leaves)} 筆"
        self.db.upsert_workspace_memory("hr_overview", "人力資源", hr_summary)

        infra_summary = f"監控鏡頭 {len(cams)} 支｜知識庫文件 {len(kb_docs)} 份｜近期作業紀錄 {len(logs)} 筆"
        self.db.upsert_workspace_memory("workspace_assets", "資產與知識", infra_summary)

        if distill_habits or allow_llm_reflection:
            self.distill_habits_from_workspace(allow_llm_reflection=allow_llm_reflection)
        habits = self.db.list_user_habits(limit=50)

        return {
            "learned_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "counts": {
                "products": len(products),
                "quotes": len(quotes),
                "dispatches": len(dispatches),
                "pending_review": len(pending_review),
                "inventory": len(inv_items),
                "low_stock": len(low_stock),
                "employees": len(employees),
                "pending_leaves": len(pending_leaves),
                "cameras": len(cams),
                "kb_docs": len(kb_docs),
                "logs": len(logs),
                "habits": len(habits),
            },
            "low_stock_items": low_stock,
            "pending_review_tasks": pending_review,
            "pending_leaves": pending_leaves,
            "top_sites": top_sites,
            "recent_inv_logs": inv_logs[:8],
            "memories": self.db.list_workspace_memory(),
            "habits": habits,
        }

    def build_context_digest(self) -> str:
        """Build a compact factual context string covering every module for LLM reasoning."""
        snap = self.learn_from_workspace()
        lines = [f"【系統已學習全站數據快照 ({snap['learned_at']})】"]
        for m in snap["memories"]:
            lines.append(f"- [{m['category']}] {m['summary']}")
        inv_items = self.db.list_inventory_items()[:20]
        if inv_items:
            lines.append("【物資庫存明細】" + "；".join(
                f"{x['name']}={x['quantity']:g}{x['unit']}(位置:{x['location']},安全線:{x['min_stock']:g})"
                for x in inv_items
            ))
        dispatches = self.db.list_field_dispatches(15)
        if dispatches:
            lines.append("【近期派班】" + "；".join(
                f"#{t['task_id']} {t['site_name']}({t['assignee_name']},{t['status']})"
                for t in dispatches
            ))
        quotes = self.db.list_quotes(10)
        if quotes:
            lines.append("【近期報價】" + "；".join(
                f"{q['quote_no']} {q['customer_name']} 總額{q['grand_total']} 路徑:{q.get('export_path', '')}"
                for q in quotes
            ))
        logs = self.db.list_task_logs(12)
        if logs:
            lines.append("【近期檔案輸出路徑】" + "；".join(
                f"{x['title']}:{x['output_path']}" for x in logs if x.get("output_path")
            ))
        lines.append(
            f"【常用系統資料夾路徑】輸出資料夾：{get_exports_dir().resolve()}；"
            f"歸檔資料夾：{get_archives_dir().resolve()}；"
            f"物資 CSV：{get_data_dir().resolve() / 'inventory' / 'cleaning_inventory.csv'}；"
            f"物資照片：{get_data_dir().resolve() / 'inventory' / 'photos'}"
        )
        return "\n".join(lines)

    def ask_workspace(self, question: str) -> str:
        """Answer any natural-language question OR learn a new explicit habit when user teaches the AI."""
        q = str(question or "").strip()

        # Detect explicit user teaching intent directly in the AI Butler chat box
        if q and _TEACH_PREFIX_RE.match(q):
            saved = self.teach_habit(q)
            return (
                f"✅ **已永久記住您的習慣**（分類：`{saved['domain']}`）：\n"
                f"• {saved['instruction']}\n"
                f"之後系統內所有 AI 功能（報價、標書、文檔歸檔、物資、知識庫、巡查等）都會自動遵循此偏好！"
            )

        snap = self.learn_from_workspace()
        digest = self.build_context_digest()

        if self.llm.is_live and q:
            extra_kb_block = ""
            # Only drill into KB (public role only, 1 hop) when the question is not a pure operational query
            is_pure_ops = any(k in q for k in ("庫存", "物資", "請假", "派班", "打卡", "證照", "監控", "習慣", "偏好"))
            if not is_pure_ops and snap.get("counts", {}).get("kb_docs", 0) > 0:
                try:
                    from services.knowledge_base import KnowledgeBaseService

                    kb_chunks, _hops = KnowledgeBaseService(self.db, self.llm)._ai_retrieve_relevant_chunks(
                        q, user_role="public", max_docs=4, max_chunks=8, max_hops=1
                    )
                    if kb_chunks:
                        extra_kb_block = "\n\n【AI 自主追查到的知識庫原文片段】\n" + "\n".join(
                            f"- {c.citation_tag}：{' '.join(c.content.split())[:220]}"
                            for c in kb_chunks
                        )
                except Exception:
                    pass
            sys_prompt = (
                "你是這家公司的 AI 數據管家，已學習系統內所有模組（物資清點、外勤派班、人力資源、報價、監控、知識庫與紀錄）的真實數據，"
                "並可自主進一步調閱知識庫內文。"
                "請嚴格根據下方數據快照與追查到的原文，用簡潔繁體中文回答使用者問題，不要編造不存在的數字。"
                "如果使用者詢問某個文件、報表或資料夾在哪裡，請務必附上完整本機 Windows 路徑，讓系統自動轉成可點擊開啟的超連結。"
            )
            try:
                return self.llm.chat(sys_prompt, f"{digest}{extra_kb_block}\n\n使用者問題：{q}", temperature=0.2)
            except Exception:
                pass

        # Deterministic grounded answer when offline or as fallback
        ql = q.lower()
        parts: List[str] = []
        if any(k in ql for k in ("在哪", "位置", "資料夾", "文件", "檔案", "路徑", "csv", "照片")):
            found_links: List[str] = []
            inv_csv = get_data_dir().resolve() / "inventory" / "cleaning_inventory.csv"
            inv_photos = get_data_dir().resolve() / "inventory" / "photos"
            found_links.append(f"• **輸出資料夾**：{get_exports_dir().resolve()}")
            found_links.append(f"• **文檔歸檔資料夾**：{get_archives_dir().resolve()}")
            if inv_csv.exists():
                found_links.append(f"• **清潔物資即時 CSV**：{inv_csv}")
            if inv_photos.exists():
                found_links.append(f"• **物資照片夾**：{inv_photos}")
            for lg in self.db.list_task_logs(10):
                op = str(lg.get("output_path") or "").strip()
                if op and Path(op).exists():
                    found_links.append(f"• **{lg.get('title', '近期輸出')}**：{op}")
            parts.append("📂 **相關本機資料夾與檔案位置（點擊直接開啟）**：\n" + "\n".join(found_links[:8]))
        if any(k in ql for k in ("習慣", "偏好", "記得什麼", "學到")):
            habits = snap.get("habits") or []
            if habits:
                parts.append(
                    f"🧠 **目前已學習 {len(habits)} 條使用者習慣**（全模組 AI 自動套用）：\n"
                    + "\n".join(
                        f"• [{'手動教導' if h['source'] == 'user' else '自動學習'}] {h['instruction']}"
                        for h in habits[:10]
                    )
                )
            else:
                parts.append("🧠 目前尚未累積使用者習慣，您可以直接輸入「記住：以後報價預設用 MOP」來教我！")
        if any(k in ql for k in ("物資", "庫存", "漂白", "拖把", "補貨", "缺", "清點", "耗材")):
            low = snap["low_stock_items"]
            if low:
                parts.append(
                    "📦 **物資庫存提醒**（共 "
                    + str(snap["counts"]["inventory"])
                    + " 項，以下 "
                    + str(len(low))
                    + " 項偏低建議補貨）：\n"
                    + "\n".join(f"• {x['name']}：剩 {x['quantity']:g}{x['unit']}（安全庫存 {x['min_stock']:g}，位置：{x['location']}）" for x in low)
                )
            else:
                parts.append(f"📦 目前系統共有 {snap['counts']['inventory']} 項物資，全部高於安全庫存。")
        if any(k in ql for k in ("派班", "驗收", "清潔", "打卡", "地點")):
            pr = snap["pending_review_tasks"]
            parts.append(
                f"🧹 **外勤派班**：共 {snap['counts']['dispatches']} 筆，其中待主管驗收 {len(pr)} 筆"
                + (f"（常駐地點：{'、'.join(snap['top_sites'])}）" if snap["top_sites"] else "")
                + "。"
            )
        if any(k in ql for k in ("員工", "請假", "人事", "人", "證照")):
            parts.append(
                f"👥 **人力資源**：員工 {snap['counts']['employees']} 人，待審批請假 {snap['counts']['pending_leaves']} 筆。"
            )
        if any(k in ql for k in ("監控", "鏡頭", "電視牆")):
            parts.append(f"📹 **監控電視牆**：目前共接入 {snap['counts']['cameras']} 支鏡頭。")
        if not parts:
            parts = [
                f"🧠 **系統已自動學習全部模組數據**（{snap['learned_at']}，已累積 {snap['counts']['habits']} 條習慣）：",
                *[f"• **{m['category']}**：{m['summary']}" for m in snap["memories"]],
            ]
        return "\n".join(parts)
