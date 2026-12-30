"""Module 10 Service: Cleaning Supplies Inventory with Conversational Intake & Auto-Synced CSV.

Allows cleaners/supervisors to type plain Chinese sentences like:
  - "剛進貨 20 瓶漂白水、15 支拖把、30 卷大垃圾袋放總倉"
  - "皇朝廣場領用 5 瓶漂白水、2 支拖把"
  - "盤點玻璃清潔劑剩 8 支"
Automatically parses (Live LLM with deterministic regex fallback), updates SQLite, and
syncs a live Excel-safe CSV file (`data/inventory/cleaning_inventory.csv`).
"""

from __future__ import annotations

import csv
import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.paths import get_data_dir


def sanitize_csv_cell(val: str) -> str:
    s = str(val or "").replace("\r", " ").replace("\n", " ")
    if s and s[0] in ("=", "+", "-", "@", "\t"):
        return "'" + s
    return s

_UNITS = (
    "瓶", "支", "卷", "箱", "包", "桶", "把", "塊", "條", "雙", "對", "個", "組", "套", "升", "公升", "公斤", "盒", "袋", "罐", "張", "台"
)
_UNIT_PAT = "|".join(_UNITS)

_CATEGORY_HINTS: List[Tuple[str, Tuple[str, ...]]] = [
    ("清潔劑／消毒液", ("漂白水", "清潔劑", "消毒", "酒精", "洗潔精", "除油", "除垢", "去污", "玻璃水", "潔廁", "洗手液")),
    ("清潔工具", ("拖把", "地拖", "掃把", "塵推", "抹布", "百潔布", "刷子", "刮水", "水桶", "吸塵", "洗地")),
    ("耗材與垃圾袋", ("垃圾袋", "紙巾", "抹手紙", "廁紙", "手套", "口罩", "海綿", "濾網", "香薰")),
]

_IN_WORDS = ("進貨", "入庫", "補貨", "購入", "買了", "剛買", "採購", "新增")
_OUT_WORDS = ("領用", "領走", "領了", "消耗", "用掉", "用了", "出庫", "拿走", "發出", "扣除", "減少")
_SET_WORDS = ("盤點", "剩餘", "剩下", "實盤", "清點剩", "目前剩", "改為", "設為")


def _infer_category(item_name: str) -> str:
    for cat, kws in _CATEGORY_HINTS:
        if any(k in item_name for k in kws):
            return cat
    return "清潔耗材"


def _extract_location(text: str) -> str:
    m = re.search(r"(?:放(?:在|進|入)?|存(?:放|在)|入)([\u4e00-\u9fffA-Za-z0-9]{1,12}(?:倉|庫|室|間|點|樓|廣場|大廈))", text)
    if m:
        return m.group(1).strip()
    return ""


def parse_inventory_dialogue_deterministic(text: str) -> List[Dict[str, Any]]:
    """Deterministic parser for Chinese cleaning-supply intake, checkout, and stocktake sentences."""
    raw = str(text or "").strip()
    if not raw:
        return []

    mode = "in"
    if any(w in raw for w in _SET_WORDS):
        mode = "set"
    elif any(w in raw for w in _OUT_WORDS):
        mode = "out"

    location = _extract_location(raw)
    # Split clauses by common punctuation/conjunctions
    clauses = [c.strip() for c in re.split(r"[、,，;；\n]+|以及|還有|跟|和", raw) if c.strip()]

    entries: List[Dict[str, Any]] = []
    # Pattern 1: "<qty> <unit> <name>" e.g. "20 瓶漂白水", "15支拖把"
    p_qty_first = re.compile(rf"(\d+(?:\.\d+)?)\s*({_UNIT_PAT})\s*([^\d\s，,、;；。]+)")
    # Pattern 2: "<name> <qty> <unit>" e.g. "漂白水 20 瓶", "玻璃清潔劑剩 8 支"
    p_name_first = re.compile(rf"([^\d\s，,、;；。]+?)\s*(?:剩餘|剩下|剩|有|為|共|進貨|買了|購入|入庫|領用|領走|用了|出庫)?\s*(\d+(?:\.\d+)?)\s*({_UNIT_PAT})")

    strip_prefixes = (
        "剛買了", "買了", "剛進貨", "進貨", "購入", "補貨", "入庫", "新增", "領用", "領走", "領了",
        "消耗", "用掉", "用了", "出庫", "拿走", "盤點", "清點", "剩下", "剩餘", "剩", "幫忙", "把", "有",
    )
    strip_suffixes = ("放總倉", "放在總倉", "入庫", "備用")

    def _clean_item_name(name: str) -> str:
        s = name.strip(" ：:，,。")
        # Strip trailing location phrase like "放總倉"
        s = re.sub(r"(?:放(?:在|進|入)?|存(?:放|在))[\u4e00-\u9fffA-Za-z0-9]{2,12}(?:倉|庫|室|間|點|樓|廣場|大廈)$", "", s)
        for pre in strip_prefixes:
            if s.startswith(pre) and len(s) > len(pre):
                s = s[len(pre):].strip()
        for suf in strip_suffixes:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[:-len(suf)].strip()
        # Strip leading site prefix like "皇朝廣場領用" -> already stripped if matched
        s = re.sub(r"^[\u4e00-\u9fffA-Za-z0-9]{2,10}(?:領用|領走|領了|拿走|消耗)", "", s)
        return s.strip()

    for clause in clauses:
        # Check per-clause mode override (explicit in/out/set beats global mode)
        c_mode = mode
        if any(w in clause for w in _SET_WORDS):
            c_mode = "set"
        elif any(w in clause for w in _OUT_WORDS):
            c_mode = "out"
        elif any(w in clause for w in _IN_WORDS):
            c_mode = "in"
        c_loc = _extract_location(clause) or location
        work_clause = re.sub(
            r"(?:放(?:在|進|入)?|存(?:放|在)|入)[\u4e00-\u9fffA-Za-z0-9]{1,12}(?:倉|庫|室|間|點|樓|廣場|大廈)",
            "",
            clause,
        ).strip()

        m1 = p_qty_first.search(work_clause)
        if m1:
            qty = float(m1.group(1))
            unit = m1.group(2)
            name = _clean_item_name(m1.group(3))
            if name and qty >= 0:
                entries.append({
                    "name": name,
                    "qty": qty,
                    "unit": unit,
                    "mode": c_mode,
                    "category": _infer_category(name),
                    "location": c_loc,
                    "note": raw[:80],
                })
                continue

        m2 = p_name_first.search(work_clause)
        if m2:
            name = _clean_item_name(m2.group(1))
            qty = float(m2.group(2))
            unit = m2.group(3)
            if name and qty >= 0:
                entries.append({
                    "name": name,
                    "qty": qty,
                    "unit": unit,
                    "mode": c_mode,
                    "category": _infer_category(name),
                    "location": c_loc,
                    "note": raw[:80],
                })
    return entries


class InventoryService:
    """Manages cleaning supply inventory, conversational intake/stocktake, and live CSV sync."""

    def __init__(self, db: WorkbenchDB, llm: Optional[LLMAdapter] = None, csv_path: Optional[Path] = None) -> None:
        self.db = db
        self.llm = llm
        self._csv_path = csv_path

    @property
    def csv_path(self) -> Path:
        if self._csv_path is not None:
            self._csv_path.parent.mkdir(parents=True, exist_ok=True)
            return self._csv_path
        p = get_data_dir() / "inventory" / "cleaning_inventory.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def photos_dir(self) -> Path:
        p = self.csv_path.parent / "photos"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @staticmethod
    def get_item_photos(item: Dict[str, Any]) -> List[str]:
        raw = str(item.get("photo_paths") or "").strip()
        if not raw:
            return []
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                return [str(x) for x in arr if str(x).strip()]
        except Exception:
            pass
        return [raw]

    _ALLOWED_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
    _MAX_PHOTO_BYTES = 20 * 1024 * 1024  # 20 MB per photo

    def _archive_photo_files(self, prefix: str, src_paths: List[Path | str]) -> List[str]:
        """Validate image extension & size (<=20 MB) and copy once into data/inventory/photos/."""
        archived: List[str] = []
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for idx, raw_p in enumerate(src_paths, start=1):
            src = Path(raw_p)
            if not src.exists() or not src.is_file():
                continue
            ext = src.suffix.lower()
            if ext not in self._ALLOWED_PHOTO_EXTS:
                continue
            try:
                sz = src.stat().st_size
            except OSError:
                continue
            if sz <= 0 or sz > self._MAX_PHOTO_BYTES:
                continue
            dst = self.photos_dir / f"{prefix}_{stamp}_{idx}{ext}"
            seq = 1
            while dst.exists():
                dst = self.photos_dir / f"{prefix}_{stamp}_{idx}_{seq}{ext}"
                seq += 1
            shutil.copy2(src, dst)
            archived.append(str(dst.resolve()))
        return archived

    def attach_photos(
        self,
        item_id: int,
        src_paths: List[Path | str],
        note: str = "",
    ) -> Tuple[Dict[str, Any], Path]:
        """Copy selected valid images into permanent data/inventory/photos/ archive and bind to item."""
        archived = self._archive_photo_files(f"inv_{item_id}", src_paths)
        if not archived:
            raise ValueError("所選檔案不是有效圖片（僅支援 JPG/PNG/WEBP/BMP，且單張上限 20 MB）。")
        saved = self.db.attach_inventory_photos(item_id, archived, note=note)
        csv_p = self.sync_csv()
        self.db.log_task(
            "物資清點庫存",
            f"物資匯入照片：{saved['name']} (+{len(archived)} 張)",
            "完成",
            note or f"已匯入 {len(archived)} 張庫存現場／單據照片",
            archived[0],
        )
        return saved, csv_p

    def list_items(self) -> List[Dict[str, Any]]:
        return self.db.list_inventory_items()

    def list_logs(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self.db.list_inventory_logs(limit=limit)

    def get_low_stock_items(self) -> List[Dict[str, Any]]:
        return [
            it for it in self.list_items()
            if float(it.get("quantity") or 0) <= float(it.get("min_stock") or 5)
        ]

    def sync_csv(self, out_path: Optional[Path] = None) -> Path:
        """Write all current inventory items to an Excel-friendly UTF-8-SIG CSV file."""
        target = Path(out_path) if out_path else self.csv_path
        target.parent.mkdir(parents=True, exist_ok=True)
        items = self.list_items()
        with target.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["物資編號", "品名", "分類", "現有庫存", "單位", "安全庫存", "庫存狀態", "存放位置", "照片", "最近備註", "更新時間"])
            for it in items:
                qty = float(it.get("quantity") or 0)
                min_s = float(it.get("min_stock") or 5)
                status = "庫存偏低" if qty <= min_s else "正常"
                qty_txt = f"{qty:g}"
                min_txt = f"{min_s:g}"
                photos = self.get_item_photos(it)
                photo_col = f"{len(photos)} 張 ({'; '.join(Path(p).name for p in photos[-3:])})" if photos else "無"
                writer.writerow([
                    it.get("item_id", ""),
                    sanitize_csv_cell(str(it.get("name") or "")),
                    sanitize_csv_cell(str(it.get("category") or "")),
                    qty_txt,
                    sanitize_csv_cell(str(it.get("unit") or "")),
                    min_txt,
                    status,
                    sanitize_csv_cell(str(it.get("location") or "")),
                    sanitize_csv_cell(photo_col),
                    sanitize_csv_cell(str(it.get("last_note") or "")),
                    sanitize_csv_cell(str(it.get("updated_at") or "")),
                ])
        return target

    def _parse_with_llm(self, text: str) -> List[Dict[str, Any]]:
        if self.llm is None or not self.llm.is_live:
            return []
        system_prompt = (
            "你是清潔公司物資倉管助手。請把使用者的口語入庫、領用或盤點訊息轉成 JSON 陣列，"
            "每個物件包含：name (品名), qty (正數), unit (單位如瓶/支/卷/箱/包/個), "
            "mode ('in'入庫 | 'out'領用出庫 | 'set'盤點設為該數量), category (分類), location (存放位置，可空)。"
            "只回傳純 JSON 陣列，不要任何說明。"
        )
        try:
            raw = self.llm.chat(system_prompt, text, temperature=0.1)
            m = re.search(r"\[[\s\S]*\]", raw)
            if not m:
                return []
            arr = json.loads(m.group(0))
            if not isinstance(arr, list):
                return []
            cleaned: List[Dict[str, Any]] = []
            for obj in arr:
                if not isinstance(obj, dict):
                    continue
                name = str(obj.get("name") or "").strip()
                try:
                    qty = float(obj.get("qty", 0))
                except (TypeError, ValueError):
                    continue
                if not name or not math.isfinite(qty) or qty < 0:
                    continue
                mode = str(obj.get("mode") or "in").strip().lower()
                if mode not in ("in", "out", "set"):
                    mode = "in"
                cleaned.append({
                    "name": name,
                    "qty": qty,
                    "unit": str(obj.get("unit") or "個").strip() or "個",
                    "mode": mode,
                    "category": str(obj.get("category") or _infer_category(name)).strip(),
                    "location": str(obj.get("location") or "").strip(),
                    "note": text.strip()[:80],
                })
            return cleaned
        except Exception:
            return []

    def process_dialogue(
        self,
        text: str,
        photo_paths: Optional[List[Path | str]] = None,
    ) -> Tuple[List[Dict[str, Any]], Path, str]:
        """Parse natural-language inventory message, update SQLite, archive optional proof photos, and sync CSV."""
        entries = self._parse_with_llm(text) or parse_inventory_dialogue_deterministic(text)
        if not entries:
            return [], self.sync_csv(), "未能從輸入中辨識出物資與數量，請試著寫例如：「進貨 20 瓶漂白水、10 支拖把放總倉」。"

        updated: List[Dict[str, Any]] = []
        summary_parts: List[str] = []
        rejected_parts: List[str] = []
        existing_map = {
            str(it.get("name") or "").strip().lower(): it for it in self.list_items()
        }
        for e in entries:
            mode = e["mode"]
            qty = float(e["qty"])
            if not math.isfinite(qty) or qty < 0:
                rejected_parts.append(f"「{e['name']}」數量無效，已略過")
                continue
            cur_it = existing_map.get(str(e["name"]).strip().lower())
            canonical_name = str(cur_it["name"]) if cur_it else e["name"]
            if mode == "set":
                saved = self.db.adjust_inventory_item(
                    name=canonical_name,
                    set_qty=qty,
                    unit=e["unit"],
                    category=e["category"],
                    location=e["location"],
                    note=e["note"],
                    action="盤點",
                )
                existing_map[str(saved["name"]).strip().lower()] = saved
                summary_parts.append(f"{saved['name']} 盤點為 {saved['quantity']:g}{saved['unit']}")
            elif mode == "out":
                if qty <= 0:
                    rejected_parts.append(f"「{e['name']}」領用數量必須大於 0")
                    continue
                if cur_it is None:
                    rejected_parts.append(f"庫存中尚無「{e['name']}」，無法領用 {qty:g}{e['unit']}（請先入庫）")
                    continue
                cur_qty = float(cur_it.get("quantity") or 0.0)
                if cur_qty <= 0 or cur_qty < qty:
                    unit_disp = str(cur_it.get("unit") or e["unit"])
                    rejected_parts.append(f"「{canonical_name}」目前庫存 {cur_qty:g}{unit_disp}，不足以領用 {qty:g}{e['unit']}")
                    continue
                saved = self.db.adjust_inventory_item(
                    name=canonical_name,
                    delta=-qty,
                    unit=e["unit"],
                    category=e["category"],
                    location=e["location"],
                    note=e["note"],
                    action="領用出庫",
                )
                existing_map[str(saved["name"]).strip().lower()] = saved
                summary_parts.append(f"{saved['name']} -{qty:g}{saved['unit']}（餘 {saved['quantity']:g}）")
            else:
                saved = self.db.adjust_inventory_item(
                    name=canonical_name,
                    delta=qty,
                    unit=e["unit"],
                    category=e["category"],
                    location=e["location"],
                    note=e["note"],
                    action="入庫",
                )
                existing_map[str(saved["name"]).strip().lower()] = saved
                summary_parts.append(f"{saved['name']} +{qty:g}{saved['unit']}（現有 {saved['quantity']:g}）")
            updated.append(saved)
            try:
                self.db.record_user_habit(
                    domain="inventory",
                    habit_key=f"inv_pref:{saved['name']}",
                    instruction=f"物資「{saved['name']}」常用單位為「{saved['unit']}」、常存放於「{saved['location']}」",
                    source="auto",
                )
            except Exception:
                pass

        if not updated and rejected_parts:
            return [], self.sync_csv(), "庫存不足，無法領用：" + "；".join(rejected_parts)

        attached_count = 0
        photo_err = ""
        if photo_paths:
            # Copy each valid image ONCE and bind to all updated items (avoids N-way disk duplication & N CSV writes)
            archived_once = self._archive_photo_files("inv_batch", list(photo_paths))
            if not archived_once:
                photo_err = "（照片檔案不存在、非有效圖片或超過 20 MB，未歸檔）"
            else:
                batch_note = f"隨對話入庫附圖：{text.strip()[:50]}"
                for idx_u, saved_it in enumerate(updated):
                    try:
                        updated[idx_u] = self.db.attach_inventory_photos(
                            int(saved_it["item_id"]),
                            archived_once,
                            note=batch_note,
                        )
                        attached_count = len(archived_once)
                    except Exception as exc:
                        photo_err = f"（照片歸檔失敗：{exc}）"

        csv_p = self.sync_csv()
        photo_note = f"（已匯入 {attached_count} 張照片）" if attached_count > 0 else photo_err
        rej_note = f"；以下因庫存不足略過：{'；'.join(rejected_parts)}" if rejected_parts else ""
        self.db.log_task("物資清點庫存", f"對話更新 {len(updated)} 項物資", "完成", "；".join(summary_parts) + photo_note + rej_note, str(csv_p))
        return updated, csv_p, f"已自動處理 {len(updated)} 項並同步 CSV{photo_note}：" + "、".join(summary_parts) + rej_note

    def load_sample_data(self) -> Path:
        samples = [
            ("漂白水 (5L)", "清潔劑／消毒液", 18, "桶", 6, "總倉"),
            ("玻璃清潔劑", "清潔劑／消毒液", 4, "瓶", 5, "總倉"),
            ("超細纖維地拖", "清潔工具", 12, "支", 4, "總倉"),
            ("特厚黑色大垃圾袋", "耗材與垃圾袋", 3, "卷", 8, "總倉"),
            ("防滑橡膠手套", "耗材與垃圾袋", 24, "雙", 10, "總倉"),
        ]
        for name, cat, qty, unit, min_s, loc in samples:
            self.db.adjust_inventory_item(
                name=name, set_qty=qty, unit=unit, category=cat, location=loc, min_stock=min_s,
                note="載入清潔物資範例", action="盤點",
            )
        return self.sync_csv()

    def delete_item(self, item_id: int) -> Path:
        self.db.delete_inventory_item(item_id)
        return self.sync_csv()
