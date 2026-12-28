"""Cross-Module Workspace Self-Learning & Enterprise Data Intelligence Service.

Continuously learns from ALL data held across the workbench (inventory, field dispatches,
HR employees/certs/leaves, quotes/products, CCTV cameras, knowledge base, and task logs),
persists learned summaries into `workspace_memory`, and answers natural-language questions
across every module.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter


class WorkspaceMemoryService:
    """Learns holistic business context from all workbench SQLite tables and answers cross-module Q&A."""

    def __init__(self, db: WorkbenchDB, llm: LLMAdapter, config: AppConfig) -> None:
        self.db = db
        self.llm = llm
        self.config = config

    def learn_from_workspace(self) -> Dict[str, Any]:
        """Scan all modules' data, synthesize structured insights, and persist to workspace_memory."""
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

        # Learn top frequent service sites & top inventory items
        site_counts: Dict[str, int] = {}
        for t in dispatches:
            s = str(t.get("site_name") or "").strip()
            if s:
                site_counts[s] = site_counts.get(s, 0) + 1
        top_sites = [k for k, _ in sorted(site_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]]

        # Persist learned memories per domain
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
            },
            "low_stock_items": low_stock,
            "pending_review_tasks": pending_review,
            "pending_leaves": pending_leaves,
            "top_sites": top_sites,
            "recent_inv_logs": inv_logs[:8],
            "memories": self.db.list_workspace_memory(),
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
                f"{q['quote_no']} {q['customer_name']} 總額{q['grand_total']}"
                for q in quotes
            ))
        return "\n".join(lines)

    def ask_workspace(self, question: str) -> str:
        """Answer any natural-language question using learned cross-module data."""
        q = str(question or "").strip()
        snap = self.learn_from_workspace()
        digest = self.build_context_digest()

        if self.llm.is_live and q:
            sys_prompt = (
                "你是這家公司的 AI 數據管家，已學習系統內所有模組（物資清點、外勤派班、人力資源、報價、監控、知識庫與紀錄）的真實數據。"
                "請嚴格根據下方數據快照用簡潔繁體中文回答使用者問題，不要編造不存在的數字。"
            )
            try:
                return self.llm.chat(sys_prompt, f"{digest}\n\n使用者問題：{q}", temperature=0.2)
            except Exception:
                pass

        # Deterministic grounded answer when offline or as fallback
        ql = q.lower()
        parts: List[str] = []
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
                f"🧠 **系統已自動學習全部模組數據**（{snap['learned_at']}）：",
                *[f"• **{m['category']}**：{m['summary']}" for m in snap["memories"]],
            ]
        return "\n".join(parts)
