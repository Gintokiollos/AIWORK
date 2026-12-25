"""Module 8 Service: Field Dispatch, Shift Assignment & Photo Check-in (Cleaning / Property / Engineering).

Works 100% locally today (manual photo import / proof-of-work review / client completion report),
while exposing clean RemoteSyncClient hooks so connecting a company server + domain later
enables real-time mobile worker check-ins without rewriting business logic.
"""

from __future__ import annotations

import html
import shutil
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import openpyxl

from core.config import AppConfig
from core.db import WorkbenchDB
from core.paths import get_data_dir
from core.remote_sync import RemoteSyncClient, SyncResult
from core.sanitize import clean_xml_text, is_safe_http_url


class FieldDispatchService:
    """Manage field shift dispatch, worker photo check-ins, supervisor review, and remote sync hooks."""

    def __init__(self, db: WorkbenchDB, config: AppConfig) -> None:
        self.db = db
        self.config = config
        self.sync_client = RemoteSyncClient(config)

    def _photo_storage_dir(self) -> Path:
        d = get_data_dir() / "checkins"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def load_sample_data(self) -> int:
        today = date.today().isoformat()
        samples = [
            {
                "task_date": today,
                "time_slot": "08:30-11:30",
                "site_name": "皇朝廣場商廈大堂及公共洗手間",
                "site_address": "澳門宋玉生廣場 180 號",
                "service_item": "大堂地板打蠟＋洗手間深層消毒",
                "assignee_name": "陳秀英（清潔組 A）",
                "status": "待驗收",
                "checkin_time": f"{today} 08:28",
                "checkout_time": f"{today} 11:25",
                "gps_note": "澳門宋玉生廣場（本機模擬打卡）",
                "sync_state": "本機儲存",
            },
            {
                "task_date": today,
                "time_slot": "13:30-16:30",
                "site_name": "氹仔中央公園會所玻璃幕牆",
                "site_address": "澳門氹仔成都街",
                "service_item": "內外玻璃清潔＋茶水間除油",
                "assignee_name": "王志豪（清潔組 B）",
                "status": "進行中",
                "checkin_time": f"{today} 13:26",
                "checkout_time": "",
                "gps_note": "氹仔成都街（本機模擬打卡）",
                "sync_state": "本機儲存",
            },
            {
                "task_date": today,
                "time_slot": "17:00-19:30",
                "site_name": "南灣商業中心 12 樓寫字樓",
                "site_address": "澳門南灣大馬路",
                "service_item": "下班後日常保潔＋垃圾清運",
                "assignee_name": "張麗芳（晚班組）",
                "status": "待出發",
                "checkin_time": "",
                "checkout_time": "",
                "gps_note": "",
                "sync_state": "本機儲存",
            },
        ]
        for s in samples:
            self.db.add_field_dispatch(s)
        return len(samples)

    def attach_checkin_photo(
        self,
        task_id: int,
        photo_path: Path,
        kind: str = "checkin",  # "checkin" | "checkout"
        gps_note: str = "",
    ) -> Path:
        """Copy worker check-in/check-out photo into local data/checkins and stamp timestamp."""
        if self.db.get_field_dispatch(task_id) is None:
            raise ValueError(f"找不到派單 #{task_id}")
        src = Path(photo_path)
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"找不到照片檔案：{src}")
        safe_kind = "checkout" if kind == "checkout" else "checkin"
        ext = src.suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
            ext = ".jpg"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = self._photo_storage_dir() / f"task{int(task_id)}_{safe_kind}_{stamp}_{uuid.uuid4().hex[:6]}{ext}"
        shutil.copy2(src, dest)
        now_txt = datetime.now().strftime("%Y-%m-%d %H:%M")

        updates: Dict[str, Any] = {}
        if safe_kind == "checkin":
            updates["checkin_photo"] = str(dest)
            updates["checkin_time"] = now_txt
            updates["status"] = "進行中"
        else:
            updates["checkout_photo"] = str(dest)
            updates["checkout_time"] = now_txt
            updates["status"] = "待驗收"
        if gps_note.strip():
            updates["gps_note"] = gps_note.strip()
        self.db.update_field_dispatch(task_id, updates)
        return dest

    def review_task(self, task_id: int, approved: bool, note: str = "") -> SyncResult:
        new_status = "已驗收通過" if approved else "退回重做"
        self.db.update_field_dispatch(
            task_id,
            {"status": new_status, "supervisor_note": note.strip()},
        )
        return self.sync_client.submit_review(task_id, approved=approved, review_note=note)

    def push_pending_to_server(self) -> SyncResult:
        tasks = self.db.list_field_dispatches(100)
        pending = [t for t in tasks if t.get("status") in ("待出發", "進行中")]
        res = self.sync_client.push_dispatches(pending)
        if res.ok and res.mode == "remote":
            for t in pending:
                self.db.update_field_dispatch(int(t["task_id"]), {"sync_state": "已推送至伺服器"})
        return res

    def pull_remote_checkins(self) -> SyncResult:
        res = self.sync_client.pull_mobile_checkins()
        if res.ok and res.mode == "remote" and isinstance(res.data, dict):
            checkins = res.data.get("checkins")
            if not isinstance(checkins, list):
                return res
            for item in checkins:
                if not isinstance(item, dict):
                    continue
                try:
                    tid = int(item.get("task_id") or 0)
                except (TypeError, ValueError):
                    continue
                if tid <= 0:
                    continue
                updates: Dict[str, Any] = {"sync_state": "已從手機端同步"}
                if item.get("checkin_type") == "checkout":
                    updates["checkout_time"] = str(item.get("timestamp", ""))
                    updates["checkout_photo"] = str(item.get("photo_url", ""))
                    updates["status"] = "待驗收"
                else:
                    updates["checkin_time"] = str(item.get("timestamp", ""))
                    updates["checkin_photo"] = str(item.get("photo_url", ""))
                    updates["status"] = "進行中"
                if item.get("note"):
                    updates["gps_note"] = str(item["note"])
                self.db.update_field_dispatch(tid, updates)
        return res

    def export_completion_report(self, out_dir: Path) -> tuple[Path, Path]:
        """Export daily dispatch & photo check-in completion report (Excel + Printable HTML)."""
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        xlsx_path = out_dir / f"外勤派班打卡紀錄_{stamp}.xlsx"
        html_path = out_dir / f"外勤完工驗收報告_{stamp}.html"

        tasks = self.db.list_field_dispatches(200)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "派班打卡紀錄"
        ws.append([
            "派單號", "日期", "時段", "服務地點", "作業項目", "指派員工",
            "狀態", "到場打卡", "完工打卡", "地點／備註", "主管驗收意見",
        ])
        for t in tasks:
            ws.append([
                t["task_id"],
                clean_xml_text(t["task_date"]),
                clean_xml_text(t["time_slot"]),
                clean_xml_text(t["site_name"]),
                clean_xml_text(t["service_item"]),
                clean_xml_text(t["assignee_name"]),
                clean_xml_text(t["status"]),
                clean_xml_text(t["checkin_time"]),
                clean_xml_text(t["checkout_time"]),
                clean_xml_text(t["gps_note"]),
                clean_xml_text(t["supervisor_note"]),
            ])
        wb.save(str(xlsx_path))

        def _render_photo_html(raw_path: Any) -> str:
            val = str(raw_path or "").strip()
            if not val:
                return "未附照"
            if is_safe_http_url(val):
                return f'<img src="{html.escape(val, quote=True)}" width="120">'
            if "\x00" in val:
                return "未附照"
            try:
                p = Path(val)
                if p.exists() and p.is_file():
                    uri = f"file:///{p.resolve().as_posix()}"
                    return f'<img src="{html.escape(uri, quote=True)}" width="120">'
            except (OSError, ValueError):
                pass
            return "未附照"

        comp = html.escape(self.config.company_name or "企業外勤派班管理")
        rows_html = []
        for t in tasks:
            p_in = _render_photo_html(t.get("checkin_photo"))
            p_out = _render_photo_html(t.get("checkout_photo"))
            rows_html.append(
                f"<tr><td>#{t['task_id']}</td><td>{html.escape(str(t.get('task_date') or ''))}<br>{html.escape(str(t.get('time_slot') or ''))}</td>"
                f"<td><strong>{html.escape(str(t.get('site_name') or ''))}</strong><br><small>{html.escape(str(t.get('service_item') or ''))}</small></td>"
                f"<td>{html.escape(str(t.get('assignee_name') or ''))}</td><td>{html.escape(str(t.get('status') or ''))}</td>"
                f"<td>{html.escape(str(t.get('checkin_time') or '-'))}<br>{p_in}</td>"
                f"<td>{html.escape(str(t.get('checkout_time') or '-'))}<br>{p_out}</td>"
                f"<td>{html.escape(str(t.get('supervisor_note') or '-'))}</td></tr>"
            )
        doc_html = f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<title>{comp} 外勤派班與照片打卡驗收報告</title>
<style>
body{{font-family:"Microsoft JhengHei",sans-serif;margin:24px;color:#1e293b;}}
h1{{color:#0f2a4a;margin-bottom:4px;}}
table{{width:100%;border-collapse:collapse;margin-top:14px;}}
th,td{{border:1px solid #cbd5e1;padding:8px;vertical-align:top;}}
th{{background:#0f2a4a;color:#fff;}}
img{{border-radius:6px;border:1px solid #cbd5e1;margin-top:4px;}}
</style></head><body>
<h1>{comp} — 外勤派班與照片打卡驗收報告</h1>
<p>產出時間：{datetime.now().strftime('%Y-%m-%d %H:%M')}　｜　共 {len(tasks)} 筆派班任務</p>
<table><thead><tr>
<th>單號</th><th>日期時段</th><th>服務地點與項目</th><th>員工</th><th>狀態</th><th>到場打卡</th><th>完工打卡</th><th>主管驗收</th>
</tr></thead><tbody>{''.join(rows_html)}</tbody></table>
</body></html>"""
        html_path.write_text(doc_html, encoding="utf-8")

        self.db.log_task(
            "外勤派班打卡",
            f"外勤完工驗收報告 ({len(tasks)} 筆)",
            "完成",
            f"匯出 {len(tasks)} 筆派班與打卡照片紀錄",
            str(xlsx_path),
        )
        return xlsx_path, html_path
