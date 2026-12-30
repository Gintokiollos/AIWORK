"""Module 7 Service: Human Resources Management for Engineering & Property Companies.

Features:
- Employee directory & Macau engineering certificate expiry tracking (職安卡 / 外僱藍卡 / 專業牌照)
- Leave & shift approval workflow (AI/system prepares, supervisor approves)
- Deterministic Python payroll calculator (base salary + OT + site allowance - unpaid leave - Macau FSS)
- AI Job Description generator & batch resume screening (PDF / DOCX / TXT / pasted text)
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.file_parsers import parse_document
from core.sanitize import clean_xml_text, safe_float, sanitize_path_component


@dataclass
class CertAlert:
    emp_id: str
    emp_name: str
    department: str
    cert_type: str
    expiry_date: str
    days_left: int
    level: str  # "已過期" | "即將到期" | "正常"


@dataclass
class PayrollRow:
    emp_id: str
    emp_name: str
    department: str
    position: str
    currency: str
    base_salary: float
    overtime_pay: float
    allowance: float
    unpaid_leave_days: float
    leave_deduction: float
    fss_deduction: float
    net_pay: float


@dataclass
class CandidateResult:
    cand_id: int
    job_title: str
    name: str
    source_file: str
    score: float
    highlights: str
    risks: str
    status: str


class HRService:
    """Human resources, cert compliance, deterministic payroll, and AI recruiting service."""

    def __init__(
        self,
        db: WorkbenchDB,
        llm: LLMAdapter,
        config: AppConfig,
    ) -> None:
        self.db = db
        self.llm = llm
        self.config = config

    # ---- Sample Data ----
    def load_sample_data(self) -> Dict[str, int]:
        today = date.today()
        d_exp = (today - timedelta(days=5)).isoformat()
        d_soon1 = (today + timedelta(days=12)).isoformat()
        d_soon2 = (today + timedelta(days=24)).isoformat()
        d_ok = (today + timedelta(days=210)).isoformat()

        samples = [
            {
                "emp_id": "EMP-001",
                "name": "陳志明",
                "department": "機電工程部",
                "position": "高級機電工程師",
                "employment_type": "全職",
                "base_salary": 28000.0,
                "currency": "MOP",
                "hire_date": "2023-03-15",
                "phone": "6612-3401",
                "status": "在職",
                "safety_card_expiry": d_ok,
                "blue_card_expiry": "",
                "special_cert_name": "註冊機電工程師牌",
                "special_cert_expiry": d_soon1,
                "notes": "負責政府大樓空調智控專案",
            },
            {
                "emp_id": "EMP-002",
                "name": "林俊傑",
                "department": "機電工程部",
                "position": "冷氣及電工技師",
                "employment_type": "外僱藍卡",
                "base_salary": 16500.0,
                "currency": "MOP",
                "hire_date": "2024-06-01",
                "phone": "6688-9021",
                "status": "在職",
                "safety_card_expiry": d_exp,
                "blue_card_expiry": d_soon2,
                "special_cert_name": "高空工作證",
                "special_cert_expiry": d_ok,
                "notes": "需盡快安排職安卡續期",
            },
            {
                "emp_id": "EMP-003",
                "name": "黃嘉欣",
                "department": "物業巡查部",
                "position": "物業設施主任",
                "employment_type": "全職",
                "base_salary": 21000.0,
                "currency": "MOP",
                "hire_date": "2022-09-10",
                "phone": "6633-1189",
                "status": "在職",
                "safety_card_expiry": d_ok,
                "blue_card_expiry": "",
                "special_cert_name": "密閉空間作業證",
                "special_cert_expiry": d_ok,
                "notes": "負責每週工地巡查與報告",
            },
            {
                "emp_id": "EMP-004",
                "name": "李偉強",
                "department": "環保節能部",
                "position": "現場安裝技術員",
                "employment_type": "外僱藍卡",
                "base_salary": 15000.0,
                "currency": "MOP",
                "hire_date": "2025-01-20",
                "phone": "6655-7742",
                "status": "試用",
                "safety_card_expiry": d_soon1,
                "blue_card_expiry": d_ok,
                "special_cert_name": "電工安全證",
                "special_cert_expiry": d_ok,
                "notes": "IAQS 感測器現場安裝",
            },
            {
                "emp_id": "EMP-005",
                "name": "何美儀",
                "department": "行政與商務部",
                "position": "報價及投標專員",
                "employment_type": "全職",
                "base_salary": 18500.0,
                "currency": "MOP",
                "hire_date": "2023-11-01",
                "phone": "6699-4410",
                "status": "在職",
                "safety_card_expiry": "",
                "blue_card_expiry": "",
                "special_cert_name": "",
                "special_cert_expiry": "",
                "notes": "負責政府標書追蹤與報價",
            },
        ]
        for emp in samples:
            self.db.upsert_hr_employee(emp)

        added_leaves = 0
        if not self.db.list_hr_leaves(10):
            ym = today.strftime("%Y-%m")
            leaves = [
                {
                    "emp_id": "EMP-002",
                    "emp_name": "林俊傑",
                    "leave_type": "事假",
                    "start_date": f"{ym}-10",
                    "end_date": f"{ym}-11",
                    "days": 2.0,
                    "reason": "回鄉辦理藍卡續期證明",
                    "status": "已批准",
                },
                {
                    "emp_id": "EMP-003",
                    "emp_name": "黃嘉欣",
                    "leave_type": "年假",
                    "start_date": (today + timedelta(days=5)).isoformat(),
                    "end_date": (today + timedelta(days=6)).isoformat(),
                    "days": 2.0,
                    "reason": "家庭出遊",
                    "status": "待審批",
                },
                {
                    "emp_id": "EMP-004",
                    "emp_name": "李偉強",
                    "leave_type": "病假",
                    "start_date": today.isoformat(),
                    "end_date": today.isoformat(),
                    "days": 1.0,
                    "reason": "感冒就診（附醫生紙）",
                    "status": "待審批",
                },
            ]
            for lv in leaves:
                self.db.add_hr_leave(lv)
                added_leaves += 1

        return {"employees": len(samples), "leaves": added_leaves}

    # ---- Certificates & Expiry Alerts ----
    def get_cert_alerts(self, within_days: int = 30) -> List[CertAlert]:
        today = date.today()
        alerts: List[CertAlert] = []
        for emp in self.db.list_hr_employees():
            if emp.get("status") == "離職":
                continue
            checks = [
                ("職安卡（平安卡）", str(emp.get("safety_card_expiry") or "").strip()),
                ("外僱藍卡", str(emp.get("blue_card_expiry") or "").strip()),
                (
                    str(emp.get("special_cert_name") or "專業牌照").strip() or "專業牌照",
                    str(emp.get("special_cert_expiry") or "").strip(),
                ),
            ]
            for cert_label, raw_date in checks:
                if not raw_date:
                    continue
                try:
                    dt = datetime.strptime(raw_date[:10], "%Y-%m-%d").date()
                except ValueError:
                    continue
                days_left = (dt - today).days
                if days_left < 0:
                    level = "已過期"
                elif days_left <= within_days:
                    level = "即將到期"
                else:
                    continue
                alerts.append(
                    CertAlert(
                        emp_id=str(emp["emp_id"]),
                        emp_name=str(emp["name"]),
                        department=str(emp.get("department", "")),
                        cert_type=cert_label,
                        expiry_date=dt.isoformat(),
                        days_left=days_left,
                        level=level,
                    )
                )
        alerts.sort(key=lambda a: a.days_left)
        return alerts

    # ---- CSV Import / Export ----
    def export_employees_csv(self, output_path: Path) -> Path:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fields = [
            "emp_id", "name", "department", "position", "employment_type",
            "base_salary", "currency", "hire_date", "phone", "status",
            "safety_card_expiry", "blue_card_expiry",
            "special_cert_name", "special_cert_expiry", "notes",
        ]
        headers = [
            "工號", "姓名", "部門", "職位", "僱傭類型",
            "月薪", "幣別", "入職日期", "電話", "狀態",
            "職安卡到期日", "藍卡到期日", "專業牌照名稱", "專業牌照到期日", "備註",
        ]
        def _safe_csv_cell(val: Any) -> Any:
            if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
                return f"'{val}"
            return val

        emps = self.db.list_hr_employees()
        with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for e in emps:
                writer.writerow([_safe_csv_cell(e.get(k, "")) for k in fields])
        self.db.log_task(
            "人力資源管理",
            f"匯出員工名冊 CSV（共 {len(emps)} 人）",
            "完成",
            f"已匯出 {len(emps)} 名員工資料",
            str(output_path.resolve()),
        )
        return output_path

    def import_employees_csv(self, csv_path: Path) -> int:
        csv_path = Path(csv_path)
        raw_bytes = csv_path.read_bytes()
        text = None
        for enc in ("utf-8-sig", "utf-8", "cp950", "big5", "gbk"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = raw_bytes.decode("utf-8", errors="replace")

        col_map = {
            "工號": "emp_id", "emp_id": "emp_id",
            "姓名": "name", "name": "name",
            "部門": "department", "department": "department",
            "職位": "position", "position": "position",
            "僱傭類型": "employment_type", "employment_type": "employment_type",
            "月薪": "base_salary", "底薪": "base_salary", "base_salary": "base_salary",
            "幣別": "currency", "currency": "currency",
            "入職日期": "hire_date", "hire_date": "hire_date",
            "電話": "phone", "phone": "phone",
            "狀態": "status", "status": "status",
            "職安卡到期日": "safety_card_expiry", "safety_card_expiry": "safety_card_expiry",
            "藍卡到期日": "blue_card_expiry", "blue_card_expiry": "blue_card_expiry",
            "專業牌照名稱": "special_cert_name", "special_cert_name": "special_cert_name",
            "專業牌照到期日": "special_cert_expiry", "special_cert_expiry": "special_cert_expiry",
            "備註": "notes", "notes": "notes",
        }

        existing_ids = {
            str(e.get("emp_id") or "").strip()
            for e in self.db.list_hr_employees()
            if str(e.get("emp_id") or "").strip()
        }
        next_auto_num = 1
        reader = csv.DictReader(io.StringIO(text.replace("\x00", "")))
        count = 0
        for row in reader:
            norm: Dict[str, Any] = {}
            for k, v in row.items():
                if k is None:
                    continue
                mapped = col_map.get(k.strip())
                if mapped:
                    norm[mapped] = (v or "").strip()
            if not norm.get("name"):
                continue
            if not norm.get("emp_id"):
                while f"EMP-{next_auto_num:03d}" in existing_ids:
                    next_auto_num += 1
                norm["emp_id"] = f"EMP-{next_auto_num:03d}"
                next_auto_num += 1
            existing_ids.add(norm["emp_id"])
            self.db.upsert_hr_employee(norm)
            count += 1
        self.db.log_task(
            "人力資源管理",
            f"匯入員工名冊 CSV（{count} 人）",
            "完成",
            f"來源：{csv_path.name}",
            str(csv_path.resolve()),
        )
        return count

    # ---- Deterministic Payroll Calculation ----
    def calculate_payroll(
        self,
        month_ym: str,
        overtime_map: Optional[Dict[str, float]] = None,
        allowance_map: Optional[Dict[str, float]] = None,
        fss_employee_fee: float = 30.0,
    ) -> List[PayrollRow]:
        """Strictly deterministic Python math for monthly payroll draft (never uses LLM math)."""
        overtime_map = overtime_map or {}
        allowance_map = allowance_map or {}
        fss_employee_fee = safe_float(fss_employee_fee, default=30.0, min_val=0.0)
        ym = (month_ym or "").strip()
        leaves = self.db.list_hr_leaves(500)
        unpaid_by_emp: Dict[str, float] = {}
        if ym:
            for lv in leaves:
                if lv.get("status") != "已批准":
                    continue
                if lv.get("leave_type") != "事假":
                    continue
                if str(lv.get("start_date", "")).startswith(ym):
                    eid = str(lv["emp_id"])
                    unpaid_by_emp[eid] = unpaid_by_emp.get(eid, 0.0) + safe_float(lv.get("days", 0.0), default=0.0, min_val=0.0)

        rows: List[PayrollRow] = []
        for emp in self.db.list_hr_employees():
            if emp.get("status") == "離職":
                continue
            eid = str(emp["emp_id"])
            base = round(safe_float(emp.get("base_salary", 0.0), default=0.0, min_val=0.0), 2)
            ot = round(safe_float(overtime_map.get(eid, 0.0), min_val=0.0), 2)
            allow = round(safe_float(allowance_map.get(eid, 0.0), min_val=0.0), 2)
            unpaid_days = round(unpaid_by_emp.get(eid, 0.0), 2)
            leave_deduct = round((base / 30.0) * unpaid_days, 2) if base > 0 and unpaid_days > 0 else 0.0
            # Macau FSS employee contribution applies to local full-time staff (外僱藍卡 exempt from local FSS employee share)
            fss = round(fss_employee_fee, 2) if emp.get("employment_type") == "全職" and base > 0 else 0.0
            net = round(max(0.0, base + ot + allow - leave_deduct - fss), 2)
            rows.append(
                PayrollRow(
                    emp_id=eid,
                    emp_name=str(emp["name"]),
                    department=str(emp.get("department", "")),
                    position=str(emp.get("position", "")),
                    currency=str(emp.get("currency", "MOP") or "MOP"),
                    base_salary=base,
                    overtime_pay=ot,
                    allowance=allow,
                    unpaid_leave_days=unpaid_days,
                    leave_deduction=leave_deduct,
                    fss_deduction=fss,
                    net_pay=net,
                )
            )
        total_net = sum(r.net_pay for r in rows)
        self.db.log_task(
            "人力資源管理",
            f"薪資試算（{month_ym}，{len(rows)} 人）",
            "完成",
            f"實發總計 {total_net:,.2f}",
        )
        return rows

    def export_payroll_report(
        self,
        month_ym: str,
        rows: List[PayrollRow],
        out_dir: Path,
    ) -> tuple[Path, Path]:
        """Export deterministic payroll Excel summary + printable HTML payslip draft (待主管審核)."""
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_ym = sanitize_path_component(month_ym, fallback="month", max_len=20)
        xlsx_path = out_dir / f"薪資試算草稿_{safe_ym}_{stamp}.xlsx"
        html_path = out_dir / f"薪資試算糧單_{safe_ym}_{stamp}.html"

        wb = openpyxl.Workbook()
        ws = wb.active
        safe_sheet_ym = re.sub(r"[\[\]:*?/\\]+", "_", safe_ym)
        ws.title = f"薪資試算_{safe_sheet_ym}"[:31]
        headers = [
            "工號", "姓名", "部門", "職位", "幣別",
            "底薪", "加班費", "工地／交通津貼", "事假天數", "事假扣款", "社保(FSS)", "實發薪資",
        ]
        ws.append(headers)
        total_net = 0.0
        for r in rows:
            ws.append([
                clean_xml_text(r.emp_id), clean_xml_text(r.emp_name), clean_xml_text(r.department),
                clean_xml_text(r.position), clean_xml_text(r.currency),
                r.base_salary, r.overtime_pay, r.allowance,
                r.unpaid_leave_days, r.leave_deduction, r.fss_deduction, r.net_pay,
            ])
            total_net += r.net_pay
        ws.append(["", "", "", "", "合計", "", "", "", "", "", "", round(total_net, 2)])
        wb.save(str(xlsx_path))

        comp = html.escape(self.config.company_name or "企業 AI 辦公工作台")
        tr_html = "\n".join(
            f"<tr><td>{html.escape(r.emp_id)}</td><td>{html.escape(r.emp_name)}</td>"
            f"<td>{html.escape(r.department)}</td><td>{r.base_salary:,.2f}</td>"
            f"<td>{r.overtime_pay:,.2f}</td><td>{r.allowance:,.2f}</td>"
            f"<td>-{r.leave_deduction:,.2f}</td><td>-{r.fss_deduction:,.2f}</td>"
            f"<td><strong>{html.escape(r.currency)} {r.net_pay:,.2f}</strong></td></tr>"
            for r in rows
        )
        doc_html = f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<title>{comp} 薪資試算草稿 ({html.escape(month_ym)})</title>
<style>
body{{font-family:"Microsoft JhengHei",sans-serif;margin:28px;color:#1e293b;}}
h1{{margin:0 0 6px 0;color:#0f2a4a;}}
.badge{{display:inline-block;background:#fef3c7;color:#92400e;padding:4px 10px;border-radius:6px;font-weight:700;}}
table{{width:100%;border-collapse:collapse;margin-top:16px;}}
th,td{{border:1px solid #cbd5e1;padding:8px 10px;text-align:right;}}
th{{background:#0f2a4a;color:#fff;text-align:center;}}
td:nth-child(1),td:nth-child(2),td:nth-child(3){{text-align:left;}}
.sign{{margin-top:28px;display:flex;justify-content:space-between;}}
</style></head><body>
<h1>{comp} — {html.escape(month_ym)} 月度薪資試算表</h1>
<p><span class="badge">草稿－待主管與財務核對確認</span>　共 {len(rows)} 名員工　合計實發：<strong>{total_net:,.2f}</strong></p>
<table><thead><tr>
<th>工號</th><th>姓名</th><th>部門</th><th>底薪</th><th>加班費</th><th>津貼</th><th>事假扣款</th><th>社保(FSS)</th><th>實發薪資</th>
</tr></thead><tbody>{tr_html}</tbody></table>
<div class="sign"><div>製表（人事）：____________________</div><div>主管審核批示：____________________</div></div>
</body></html>"""
        html_path.write_text(doc_html, encoding="utf-8")

        self.db.log_task(
            "人力資源",
            f"薪資試算草稿 ({month_ym})",
            "完成",
            f"共 {len(rows)} 名員工，實發合計 {total_net:,.2f}",
            str(xlsx_path),
        )
        return xlsx_path, html_path

    # ---- AI Recruiting: JD Generator & Resume Screening ----
    def generate_jd(self, job_title: str, department: str, requirements: str) -> str:
        job_title = job_title.strip() or "機電工程師"
        department = department.strip() or "工程部"
        requirements = requirements.strip() or "熟悉澳門機電／空調系統維護、持有效職安卡"
        comp = self.config.company_name or "本公司"

        if self.config.is_live_llm or self.llm._raw_caller is not None:
            prompt = (
                f"請為澳門工程企業「{comp}」撰寫一份專業繁體中文職位說明書（JD）及 5 題面試評估問題。\n"
                f"職位：{job_title}\n部門：{department}\n核心條件：{requirements}\n"
                "請包含：1. 崗位職責 2. 入職要求（含澳門相關安全證照） 3. 福利待遇亮點 4. 5 題實務面試問題。"
            )
            try:
                resp = self.llm.complete_text(
                    system_prompt="你是資深澳門工程及物業行業人力資源顧問，請輸出清晰、可直接發布的繁體中文內容。",
                    user_prompt=prompt,
                )
                if resp and resp.strip():
                    self.db.log_task(
                        "人力資源管理",
                        f"AI 生成職位說明書：{job_title}",
                        "完成",
                        f"部門：{department}",
                    )
                    return resp.strip()
            except Exception:
                pass

        draft = (
            f"【職位說明書（草稿－待主管確認）】\n"
            f"公司：{comp}｜部門：{department}｜職位：{job_title}\n\n"
            f"一、崗位職責\n"
            f"1. 負責澳門區工程／機電／物業設施之日常巡查、安裝調試與預防性維護。\n"
            f"2. 協助編製現場巡查報告、物料清單及施工進度匯報。\n"
            f"3. 嚴格遵守澳門職安健規範，配合項目主管完成驗收與整改跟進。\n\n"
            f"二、入職要求\n"
            f"1. {requirements}\n"
            f"2. 持有有效澳門建築業職安卡（平安卡），具備相關專業牌照者優先。\n"
            f"3. 具備良好團隊溝通能力與責任心，能閱讀基本工程圖紙。\n\n"
            f"三、建議面試提問（5 題）\n"
            f"1. 請分享一個您曾處理過的現場緊急機電／設備故障案例與解決步驟。\n"
            f"2. 在多項目並行時，您如何安排巡查優先次序並確保不遺漏安全隱患？\n"
            f"3. 您目前持有哪些有效安全證照或專業牌照？有效日期至何時？\n"
            f"4. 面對客戶或業主臨時變更需求時，您會如何回報與協作？\n"
            f"5. 您對本崗位未來 1 年的期望薪資與發展目標是什麼？"
        )
        self.db.log_task(
            "人力資源管理",
            f"AI 生成職位說明書：{job_title}",
            "完成",
            f"部門：{department}",
        )
        return draft

    def screen_resumes(
        self,
        job_title: str,
        requirements: str,
        resume_items: List[tuple[str, str]],
    ) -> List[CandidateResult]:
        """Screen a list of (source_label, resume_text) against job requirements."""
        job_title = job_title.strip() or "工程技術人員"
        req_tokens = [
            tok.strip()
            for tok in re.split(r"[,，、;\s\n]+", requirements or "")
            if len(tok.strip()) >= 2
        ]
        results: List[CandidateResult] = []
        for label, content in resume_items:
            text = (content or "").strip()
            if not text:
                continue
            # Extract candidate name heuristically from first line or filename
            first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), label)
            m_name = re.search(r"(?:姓名|Name)[：:\s]+([^\s,，]{2,12})", text)
            cand_name = m_name.group(1) if m_name else Path(label).stem[:24] or first_line[:18]

            matched = [kw for kw in req_tokens if kw.lower() in text.lower()]
            missing = [kw for kw in req_tokens if kw.lower() not in text.lower()]

            base_score = 55.0
            if req_tokens:
                base_score = round(40.0 + 60.0 * (len(matched) / len(req_tokens)), 1)
            else:
                base_score = 72.0

            highlights = (
                f"命中條件：{', '.join(matched[:6])}" if matched else "具備基礎履歷資料，建議人工檢視細節"
            )
            risks = (
                f"未明確提及：{', '.join(missing[:5])}" if missing else "核心條件均已覆蓋"
            )

            if self.config.is_live_llm or self.llm._raw_caller is not None:
                prompt = (
                    f"請評估以下應徵者是否符合澳門工程公司「{job_title}」要求（條件：{requirements}）。\n"
                    f"請僅以 JSON 回覆：{{\"score\": 0-100數字, \"highlights\": \"1句亮點\", \"risks\": \"1句風險或待確認項\"}}\n"
                    f"履歷內容：\n{text[:2500]}"
                )
                try:
                    raw = self.llm.complete_text(
                        system_prompt="你是專業 HR 篩選助手，只輸出合法 JSON。",
                        user_prompt=prompt,
                    )
                    m_json = re.search(r"\{.*\}", raw, re.DOTALL)
                    if m_json:
                        parsed = json.loads(m_json.group(0))
                        base_score = safe_float(parsed.get("score"), default=base_score, min_val=0.0, max_val=100.0)
                        highlights = str(parsed.get("highlights") or highlights).strip()
                        risks = str(parsed.get("risks") or risks).strip()
                except Exception:
                    pass

            status = "建議面試" if base_score >= 70 else "待篩選"
            cid = self.db.add_hr_candidate(
                {
                    "job_title": job_title,
                    "name": cand_name,
                    "source_file": label,
                    "score": base_score,
                    "highlights": highlights,
                    "risks": risks,
                    "status": status,
                }
            )
            results.append(
                CandidateResult(
                    cand_id=cid,
                    job_title=job_title,
                    name=cand_name,
                    source_file=label,
                    score=base_score,
                    highlights=highlights,
                    risks=risks,
                    status=status,
                )
            )
        results.sort(key=lambda r: r.score, reverse=True)
        self.db.log_task(
            "人力資源管理",
            f"AI 履歷篩選：{job_title}（{len(results)} 份）",
            "完成",
            f"最高分：{results[0].name} ({results[0].score}分)" if results else "無有效履歷",
        )
        return results

    def screen_resume_files(
        self,
        job_title: str,
        requirements: str,
        file_paths: List[Path],
    ) -> List[CandidateResult]:
        items: List[tuple[str, str]] = []
        for p in file_paths:
            path = Path(p)
            if not path.exists():
                continue
            try:
                parsed = parse_document(path).text
                items.append((path.name, parsed))
            except Exception:
                continue
        return self.screen_resumes(job_title, requirements, items)
