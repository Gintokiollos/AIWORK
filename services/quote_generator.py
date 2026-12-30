"""Module 4: Company Quote Generator with deterministic Python pricing engine."""

from __future__ import annotations

import copy
import csv
import io
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from jinja2 import Environment
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Alignment, Font, PatternFill

from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import read_text_with_fallback
from core.llm_adapter import LLMAdapter
from core.paths import get_exports_dir
from core.sanitize import clean_xml_text, safe_float, safe_int, sanitize_path_component

_JINJA_ENV = Environment(autoescape=True)

_CURRENCY_CODES = ("HKD", "MOP", "TWD", "NTD", "RMB", "CNY", "USD")
# Reference FX rates normalized to HKD (deterministic Decimal conversion)
DEFAULT_FX_TO_HKD: Dict[str, Decimal] = {
    "HKD": Decimal("1.0000"),
    "MOP": Decimal("0.9709"),
    "CNY": Decimal("1.0800"),
    "RMB": Decimal("1.0800"),
    "TWD": Decimal("0.2400"),
    "NTD": Decimal("0.2400"),
    "USD": Decimal("7.7800"),
}


def convert_currency_amount(amount: float, from_cur: str, to_cur: str) -> tuple[float, Decimal]:
    """Deterministically convert unit price between supported currencies via HKD pivot."""
    fc = (from_cur or "").strip().upper()
    tc = (to_cur or "").strip().upper()
    if not fc or not tc or fc == tc:
        return _money(amount), Decimal("1")
    r_from = DEFAULT_FX_TO_HKD.get(fc)
    r_to = DEFAULT_FX_TO_HKD.get(tc)
    if not r_from or not r_to:
        return _money(amount), Decimal("1")
    ratio = (r_from / r_to).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    converted = _money(Decimal(str(amount)) * ratio)
    return converted, ratio
_ZH_DIGIT_MAP = {
    "零": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _parse_zh_or_int_qty(token: str) -> Optional[int]:
    t = (token or "").strip()
    if not t:
        return None
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if t == "十":
        return 10
    if "十" in t:
        parts = t.split("十", 1)
        tens = _ZH_DIGIT_MAP.get(parts[0], 1) if parts[0] else 1
        ones = _ZH_DIGIT_MAP.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    if len(t) == 1 and t in _ZH_DIGIT_MAP:
        return _ZH_DIGIT_MAP[t]
    return None


def _parse_zh_discount(raw_digits: str) -> float:
    """Convert Chinese discount: '10' -> 0.0 (no discount), '8' -> 0.20, '85' -> 0.15, '8.5' -> 0.15, '95' -> 0.05."""
    s = (raw_digits or "").strip()
    if not s:
        return 0.0
    try:
        val = float(s)
    except ValueError:
        return 0.0
    if not math.isfinite(val):
        return 0.0
    if val == 10.0:
        return 0.0
    if "." in s:
        ratio = val / 10.0
    elif len(s) == 2:
        ratio = val / 100.0
    else:
        ratio = val / 10.0
    return safe_float(round(1.0 - ratio, 4), default=0.0, min_val=0.0, max_val=1.0)


def _detect_currency_tag(text: str) -> str:
    upper = (text or "").upper()
    for code in _CURRENCY_CODES:
        if code in upper:
            return "TWD" if code == "NTD" else ("CNY" if code == "RMB" else code)
    if "港幣" in text or "港元" in text:
        return "HKD"
    if "澳門" in text or "葡幣" in text:
        return "MOP"
    if "台幣" in text or "新台幣" in text:
        return "TWD"
    if "人民幣" in text:
        return "CNY"
    if "美金" in text or "美元" in text:
        return "USD"
    return ""


def _money(val: float | Decimal) -> float:
    try:
        if isinstance(val, Decimal):
            if not val.is_finite():
                return 0.0
            d = val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        else:
            f = safe_float(val, default=0.0)
            d = Decimal(str(f)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return float(d)
    except (InvalidOperation, ValueError, TypeError):
        return 0.0


@dataclass
class QuoteLineItem:
    raw_query: str
    sku: str = ""
    product_name: str = ""
    unit: str = "台"
    qty: int = 1
    unit_price: float = 0.0
    discount_rate: float = 0.0
    max_discount: float = 0.15
    tax_rate: float = 0.05
    gross_amount: float = 0.0
    discount_amount: float = 0.0
    net_amount: float = 0.0
    tax_amount: float = 0.0
    line_total: float = 0.0
    match_status: str = "已匹配"  # "已匹配" | "查無品項" | "已停售"
    warning: str = ""
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class QuoteDraft:
    quote_no: str
    company_name: str
    customer_name: str
    created_at: str
    valid_until: str
    status: str = "報價草稿－待審核"
    currency: str = "HKD"
    project_name: str = ""
    items: List[QuoteLineItem] = field(default_factory=list)
    subtotal: float = 0.0
    discount_total: float = 0.0
    net_total: float = 0.0
    tax_total: float = 0.0
    grand_total: float = 0.0
    warnings: List[str] = field(default_factory=list)
    export_html_path: str = ""
    export_xlsx_path: str = ""
    export_docx_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["items"] = [i.to_dict() for i in self.items]
        return d


QUOTE_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<title>報價單 {{ quote.quote_no }}</title>
<style>
  body { font-family: "Microsoft JhengHei", "PingFang TC", sans-serif; color: #222; margin: 28px; }
  .banner { background: #fff3cd; border: 1px solid #e0a800; color: #7a5200; padding: 8px 14px; font-weight: bold; margin-bottom: 16px; }
  h1 { margin: 0 0 6px 0; font-size: 22px; }
  .meta { display: flex; justify-content: space-between; margin-bottom: 16px; font-size: 13px; border-bottom: 2px solid #333; padding-bottom: 10px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }
  th, td { border: 1px solid #bbb; padding: 6px 8px; text-align: left; }
  th { background: #f2f4f7; }
  .num { text-align: right; }
  .warn { color: #b00020; font-weight: bold; }
  .totals { width: 320px; margin-left: auto; margin-top: 16px; }
  .totals td { border: none; border-bottom: 1px solid #ddd; padding: 5px 8px; }
  .grand { font-size: 16px; font-weight: bold; background: #f2f4f7; }
</style>
</head>
<body>
  <div class="banner">【{{ quote.status }}】本報價單金額由系統確定性計價引擎產生，正式對外寄出前須經人工覆核簽章。</div>
  <h1>{{ quote.company_name }} — 產品報價單</h1>
  <div class="meta">
    <div>
      <div><strong>報價單號：</strong>{{ quote.quote_no }}</div>
      <div><strong>客戶名稱：</strong>{{ quote.customer_name or "未填寫" }}</div>
      <div><strong>報價幣別：</strong>{{ quote.currency }}</div>
    </div>
    <div>
      <div><strong>建立日期：</strong>{{ quote.created_at }}</div>
      <div><strong>有效期限：</strong>{{ quote.valid_until }}</div>
    </div>
  </div>
  {% if quote.warnings %}
  <div class="warn" style="margin-bottom: 12px;">
    注意事項：<br/>
    {% for w in quote.warnings %}• {{ w }}<br/>{% endfor %}
  </div>
  {% endif %}
  <table>
    <thead>
      <tr>
        <th>#</th>
        <th>料號 SKU</th>
        <th>品項名稱</th>
        <th>匹配狀態</th>
        <th class="num">數量</th>
        <th>單位</th>
        <th class="num">單價 ({{ quote.currency }})</th>
        <th class="num">折扣</th>
        <th class="num">稅率</th>
        <th class="num">小計（含稅 {{ quote.currency }}）</th>
        <th>備註／警示</th>
      </tr>
    </thead>
    <tbody>
      {% for it in quote.items %}
      <tr>
        <td>{{ loop.index }}</td>
        <td>{{ it.sku or "-" }}</td>
        <td>{{ it.product_name or it.raw_query }}</td>
        <td class="{{ 'warn' if it.match_status != '已匹配' else '' }}">{{ it.match_status }}</td>
        <td class="num">{{ it.qty }}</td>
        <td>{{ it.unit }}</td>
        <td class="num">{{ "%.2f"|format(it.unit_price) }}</td>
        <td class="num">{{ "%.1f"|format(it.discount_rate * 100) }}%</td>
        <td class="num">{{ "%.1f"|format(it.tax_rate * 100) }}%</td>
        <td class="num">{{ "%.2f"|format(it.line_total) }}</td>
        <td class="{{ 'warn' if it.warning else '' }}">{{ it.warning or it.notes }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  <table class="totals">
    <tr><td>未折小計</td><td class="num">{{ quote.currency }} {{ "%.2f"|format(quote.subtotal) }}</td></tr>
    <tr><td>折扣總額</td><td class="num">-{{ quote.currency }} {{ "%.2f"|format(quote.discount_total) }}</td></tr>
    <tr><td>未稅淨額</td><td class="num">{{ quote.currency }} {{ "%.2f"|format(quote.net_total) }}</td></tr>
    <tr><td>稅額合計</td><td class="num">{{ quote.currency }} {{ "%.2f"|format(quote.tax_total) }}</td></tr>
    <tr class="grand"><td>含稅總計</td><td class="num">{{ quote.currency }} {{ "%.2f"|format(quote.grand_total) }}</td></tr>
  </table>
</body>
</html>
"""


class QuoteGeneratorService:
    """Deterministic pricing engine + LLM requirement extractor for company quotations."""

    def __init__(self, db: WorkbenchDB, llm: LLMAdapter, config: AppConfig) -> None:
        self.db = db
        self.llm = llm
        self.config = config

    def import_products_csv(self, csv_path: Path | str) -> int:
        p = Path(csv_path)
        raw_text = read_text_with_fallback(p).replace("\x00", "")
        if not raw_text.strip():
            return 0
        products = []
        reader = csv.DictReader(io.StringIO(raw_text))
        for row in reader:
            if not isinstance(row, dict):
                continue
            sku = (row.get("sku") or "").strip()
            name = (row.get("name") or "").strip()
            if not sku or not name:
                continue
            raw_price = (row.get("unit_price") or "").replace(",", "").strip()
            price_val = safe_float(raw_price, default=-1.0)
            if price_val < 0:
                continue
            products.append(
                {
                    "sku": sku,
                    "name": name,
                    "category": (row.get("category") or "").strip(),
                    "unit": (row.get("unit") or "").strip() or "台",
                    "unit_price": price_val,
                    "max_discount": safe_float(row.get("max_discount"), default=0.15, min_val=0.0, max_val=1.0),
                    "tax_rate": safe_float(row.get("tax_rate"), default=self.config.default_tax_rate, min_val=0.0, max_val=1.0),
                    "status": (row.get("status") or "").strip() or "active",
                    "specs": (row.get("specs") or "").strip(),
                    "aliases": (row.get("aliases") or "").strip(),
                    "currency": (row.get("currency") or "").strip().upper(),
                    "cost_price": safe_float(row.get("cost_price"), default=0.0, min_val=0.0),
                }
            )
        return self.db.upsert_products(products) if products else 0

    def import_products_excel(self, xlsx_path: Path | str) -> int:
        """Import product catalog rows from an Excel (.xlsx) price list with Chinese or English column headers."""
        p = Path(xlsx_path)
        wb = load_workbook(str(p), data_only=True)
        ws = wb.active
        if ws is None:
            wb.close()
            return 0
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        if len(rows) < 2:
            return 0

        # Find header row containing name/sku + price
        header_idx = -1
        headers: List[str] = []
        for idx, r in enumerate(rows[:15]):
            h_cells = [str(c).strip() if c is not None else "" for c in r]
            if any(any(k in c.lower() for k in ("品名", "名稱", "產品", "name", "項目")) for c in h_cells) and any(
                any(k in c.lower() for k in ("單價", "價格", "售價", "price", "市場價")) for c in h_cells
            ):
                header_idx = idx
                headers = h_cells
                break
        if header_idx < 0:
            return 0

        def _col(keys: tuple[str, ...]) -> int:
            for k in keys:
                for i, h in enumerate(headers):
                    if k in h.lower():
                        return i
            return -1

        sku_i = _col(("sku", "料號", "型號", "編號", "model"))
        name_i = _col(("品名", "名稱", "產品", "name", "項目", "規格"))
        price_i = _col(("市場價", "售價", "單價", "unit_price", "價格", "price"))
        unit_i = _col(("單位", "unit"))
        cat_i = _col(("類別", "分類", "category"))
        cur_i = _col(("幣別", "貨幣", "currency"))
        disc_i = _col(("max_discount", "折扣上限"))
        tax_i = _col(("tax_rate", "稅率"))
        specs_i = _col(("規格", "說明", "specs", "備註"))
        if name_i < 0 or price_i < 0:
            return 0

        def _parse_rate(raw_cell: str, default_val: float) -> float:
            s = (raw_cell or "").strip()
            if not s:
                return default_val
            if s.endswith("%"):
                return safe_float(s[:-1].strip(), default=default_val * 100.0, min_val=0.0, max_val=100.0) / 100.0
            return safe_float(s, default=default_val, min_val=0.0, max_val=1.0)

        default_cur = _detect_currency_tag(headers[price_i]) or self.config.default_currency or "HKD"
        products: List[Dict[str, Any]] = []
        seq = 1
        for r in rows[header_idx + 1 :]:
            cells = [str(c).strip() if c is not None else "" for c in r]
            if max(name_i, price_i) >= len(cells):
                continue
            name_val = cells[name_i]
            raw_price = cells[price_i]
            if not name_val or any(k in name_val for k in ("合計", "總計", "小計", "總價")):
                continue
            m_num = re.search(r"\d[\d,]*(?:\.\d+)?", raw_price)
            if not m_num:
                continue
            price_val = safe_float(m_num.group(0).replace(",", ""), default=0.0)
            if price_val <= 0:
                continue
            sku_val = cells[sku_i] if (0 <= sku_i < len(cells) and cells[sku_i]) else f"XLS-{seq:03d}"
            row_cur = (
                (cells[cur_i] if (0 <= cur_i < len(cells) and cells[cur_i]) else "")
                or _detect_currency_tag(raw_price)
                or default_cur
            )
            products.append(
                {
                    "sku": sku_val,
                    "name": name_val,
                    "category": cells[cat_i] if (0 <= cat_i < len(cells)) else "Excel匯入品項",
                    "unit": (cells[unit_i] if (0 <= unit_i < len(cells) and cells[unit_i]) else "台"),
                    "unit_price": price_val,
                    "max_discount": _parse_rate(cells[disc_i], 0.15) if (0 <= disc_i < len(cells)) else 0.15,
                    "tax_rate": _parse_rate(cells[tax_i], self.config.default_tax_rate) if (0 <= tax_i < len(cells)) else self.config.default_tax_rate,
                    "status": "active",
                    "specs": cells[specs_i] if (0 <= specs_i < len(cells)) else "",
                    "aliases": f"{name_val}|{sku_val}",
                    "currency": row_cur.upper(),
                }
            )
            seq += 1
        return self.db.upsert_products(products) if products else 0

    def export_blank_pricelist_template(self, output_path: Path | str) -> Path:
        """Write a clean standard CSV price list template that any company can fill and import."""
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        headers = ["sku", "name", "category", "unit", "unit_price", "cost_price", "currency", "max_discount", "tax_rate", "status", "specs", "aliases"]
        sample_row = ["SKU-001", "範例產品名稱", "標準分類", "台", "1000", "750", self.config.default_currency or "HKD", "0.15", str(self.config.default_tax_rate), "active", "請填寫產品規格", "別名1|別名2"]
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerow(sample_row)
        return p

    def preview_products_docx(
        self,
        docx_path: Path | str,
        price_col_index: Optional[int] = None,
        prefer_currency: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Inspect Word (.docx / .doc) quotation tables, detect 2-row merged headers, market vs cost prices, and conflicts."""
        import tempfile
        from docx import Document
        from core.file_parsers import convert_legacy_doc_to_docx

        p = Path(docx_path)
        if p.suffix.lower() == ".doc":
            with tempfile.TemporaryDirectory() as td:
                converted = convert_legacy_doc_to_docx(p, Path(td))
                if not converted:
                    raise ValueError(
                        "讀取舊版 .doc 價目表需要本機安裝 Microsoft Word、WPS 或 LibreOffice 進行無損轉檔，或請先將檔案另存為 .docx。"
                    )
                return self.preview_products_docx(
                    converted,
                    price_col_index=price_col_index,
                    prefer_currency=prefer_currency,
                )
        doc = Document(str(p))
        target_cur = (prefer_currency or self.config.default_currency or "HKD").upper()
        existing_map = {pr["sku"]: pr for pr in self.db.list_products(include_inactive=True)}

        detected_price_columns: List[Dict[str, Any]] = []
        products: List[Dict[str, Any]] = []
        warnings: List[str] = []
        conflicts: List[Dict[str, Any]] = []
        seq = 1

        for table in doc.tables:
            if len(table.rows) < 2:
                continue
            row0 = [c.text.strip().replace("\n", " ") for c in table.rows[0].cells]
            row1 = [c.text.strip().replace("\n", " ") for c in table.rows[1].cells] if len(table.rows) > 2 else []

            # Detect 2-row merged headers (e.g. Row0='單價（拿貨價）'/'市場價', Row1='USD'/'MOP'/'RMB')
            is_two_row_header = bool(
                row1
                and len(row1) == len(row0)
                and any(_detect_currency_tag(c) for c in row1)
                and not any(re.fullmatch(r"\d+", c) for c in row1[:1])
            )
            data_start = 2 if is_two_row_header else 1
            combined_headers: List[str] = []
            for idx, h0 in enumerate(row0):
                if is_two_row_header and idx < len(row1) and row1[idx] and row1[idx] != h0:
                    combined_headers.append(f"{h0} - {row1[idx]}")
                else:
                    combined_headers.append(h0)

            name_idx = next(
                (i for i, h in enumerate(combined_headers) if any(k in h for k in ("品名", "規格", "產品", "項目", "名稱"))),
                -1,
            )
            unit_idx = next((i for i, h in enumerate(combined_headers) if "單位" in h), -1)
            if name_idx < 0:
                continue

            # Find all candidate price columns (excluding 總價/小計/合計)
            price_candidates: List[Dict[str, Any]] = []
            for i, h in enumerate(combined_headers):
                if any(bad in h for bad in ("總價", "小計", "合計", "總計")):
                    continue
                if any(k in h for k in ("單價", "市場價", "售價", "價格", "報價")):
                    is_cost = any(k in h for k in ("拿貨", "成本", "進價", "底價"))
                    is_market = any(k in h for k in ("市場", "售價", "牌價", "對外"))
                    col_cur = _detect_currency_tag(h)
                    score = 0
                    if is_market:
                        score += 100
                    elif not is_cost:
                        score += 60
                    else:
                        score -= 80
                    if col_cur == target_cur:
                        score += 40
                    elif target_cur in ("HKD", "MOP") and col_cur in ("HKD", "MOP"):
                        score += 30
                    elif col_cur in ("CNY", "TWD"):
                        score += 10
                    price_candidates.append(
                        {
                            "index": i,
                            "label": h,
                            "is_cost": is_cost,
                            "is_market": is_market,
                            "currency": col_cur,
                            "score": score,
                        }
                    )

            if not price_candidates:
                continue

            detected_price_columns = price_candidates
            if price_col_index is not None and any(c["index"] == price_col_index for c in price_candidates):
                chosen = next(c for c in price_candidates if c["index"] == price_col_index)
            else:
                chosen = max(price_candidates, key=lambda c: c["score"])

            cost_col = next(
                (c for c in price_candidates if c["is_cost"] and (c["currency"] == chosen["currency"] or not chosen["currency"])),
                None,
            )
            if chosen["is_cost"]:
                warnings.append(f"注意：所選價格欄「{chosen['label']}」含成本／拿貨字眼，對外報價前請確認是否需加價。")

            seen_currencies = set()
            for row in table.rows[data_start:]:
                cells = [c.text.strip() for c in row.cells]
                if max(name_idx, chosen["index"]) >= len(cells):
                    continue
                raw_name = cells[name_idx]
                raw_price = cells[chosen["index"]]
                # Skip repeated mid-table headers or summary rows
                if not raw_name or any(k in raw_name for k in ("合計", "總計", "小計", "總價", "品名/規格")):
                    continue
                if raw_price.upper() in _CURRENCY_CODES or any(k in raw_price for k in ("單價", "市場價")):
                    continue

                m_num = re.search(r"\d[\d,]*(?:\.\d+)?", raw_price)
                if not m_num:
                    continue
                price_val = safe_float(m_num.group(0).replace(",", ""), default=0.0)
                if price_val <= 0:
                    continue

                inline_cur = _detect_currency_tag(raw_price)
                row_cur = inline_cur or chosen["currency"] or target_cur
                seen_currencies.add(row_cur)

                cost_val = 0.0
                if cost_col is not None and cost_col["index"] < len(cells):
                    m_cost = re.search(r"\d[\d,]*(?:\.\d+)?", cells[cost_col["index"]])
                    if m_cost:
                        cost_val = safe_float(m_cost.group(0).replace(",", ""), default=0.0, min_val=0.0)

                # Capture full model code including spaces & slashes before '(' or EOL
                m_model = re.search(
                    r"(?:Model|型號)\s*[:：]\s*([A-Za-z0-9][A-Za-z0-9._/\- ]{0,40}?)(?=\s*[\(（]|$|\n)",
                    raw_name,
                    re.IGNORECASE,
                )
                if m_model:
                    sku = re.sub(r"\s+", " ", m_model.group(1)).strip(" -/")
                else:
                    sku = f"DOCX-{seq:03d}"

                first_line = raw_name.splitlines()[0].strip()
                clean_name = re.split(r"\s*(?:Model|型號)\s*[:：]", first_line, maxsplit=1, flags=re.IGNORECASE)[0].strip(" /")
                if not clean_name:
                    clean_name = first_line
                unit = cells[unit_idx].strip() if (0 <= unit_idx < len(cells) and cells[unit_idx].strip()) else "台"

                if sku in existing_map and abs(float(existing_map[sku]["unit_price"]) - price_val) > 1e-6:
                    conflicts.append(
                        {
                            "sku": sku,
                            "name": clean_name,
                            "old_price": existing_map[sku]["unit_price"],
                            "old_currency": existing_map[sku].get("currency") or target_cur,
                            "new_price": price_val,
                            "new_currency": row_cur,
                        }
                    )

                products.append(
                    {
                        "sku": sku,
                        "name": clean_name,
                        "category": "Word匯入品項",
                        "unit": unit,
                        "unit_price": price_val,
                        "max_discount": 0.15,
                        "tax_rate": self.config.default_tax_rate,
                        "status": "active",
                        "specs": raw_name.replace("\n", " "),
                        "aliases": f"{clean_name}|{sku}",
                        "currency": row_cur,
                        "cost_price": cost_val,
                    }
                )
                seq += 1

            if len(seen_currencies) > 1:
                warnings.append(
                    f"偵測到同一份表格混含多種幣別（{', '.join(sorted(seen_currencies))}），已逐列標記幣別，請於報價前核對匯率。"
                )

        return {
            "price_columns": detected_price_columns,
            "selected_column": chosen if detected_price_columns else None,
            "products": products,
            "conflicts": conflicts,
            "warnings": warnings,
        }

    def import_products_docx(
        self,
        docx_path: Path | str,
        price_col_index: Optional[int] = None,
        prefer_currency: Optional[str] = None,
    ) -> int:
        """Import product catalog rows directly from Word (.docx) quotation tables (preferring market price & currency)."""
        preview = self.preview_products_docx(
            docx_path,
            price_col_index=price_col_index,
            prefer_currency=prefer_currency,
        )
        products = preview["products"]
        return self.db.upsert_products(products) if products else 0

    def _match_product(self, query: str, products: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        q = (query or "").strip().lower()
        if not q:
            return None
        # 1. Exact SKU
        for p in products:
            if p["sku"].lower() == q:
                return p
        # 2. Exact name or alias
        for p in products:
            if p["name"].lower() == q:
                return p
            aliases = [a.strip().lower() for a in str(p.get("aliases", "")).split("|") if a.strip()]
            if q in aliases:
                return p
        # 3. SKU contained in query or query contained in name/alias (prefer longest match)
        best: Optional[Dict[str, Any]] = None
        best_score = 0
        for p in products:
            candidates = [p["sku"].lower(), p["name"].lower()] + [
                a.strip().lower() for a in str(p.get("aliases", "")).split("|") if a.strip()
            ]
            for c in candidates:
                if not c:
                    continue
                if c in q or q in c:
                    score = min(len(c), len(q)) * 10
                    if p["status"] == "active":
                        score += 1
                    if score > best_score:
                        best_score = score
                        best = p
        if best and best_score >= 20:
            return best
        return None

    def extract_requirements(self, customer_text: str) -> List[Dict[str, Any]]:
        """Extract structured {sku_or_name, qty, discount_rate, notes} without computing any prices."""
        text = (customer_text or "").strip()
        if not text:
            return []

        fallback = lambda: {"items": self._heuristic_extract(text)}
        if self.llm.is_live or self.llm._raw_caller is not None:
            sys_prompt = (
                "你是報價需求解析專員。請從客戶白話需求中抽取出產品清單，嚴禁自行計算任何價格或金額。"
                "請嚴格回傳 JSON 物件：{\"items\": [{\"sku_or_name\": \"品名或料號\", \"qty\": 整數數量, "
                "\"discount_rate\": 0到1之間小數(未提則0), \"notes\": \"備註\"}]}。"
            )
            usr_prompt = f"客戶需求文字：\n{text}"
            data = self.llm.complete_json(sys_prompt, usr_prompt, fallback_factory=fallback)
            raw_items = data.get("items")
            if isinstance(raw_items, list) and raw_items:
                return raw_items
        return self._heuristic_extract(text)

    def _heuristic_extract(self, text: str) -> List[Dict[str, Any]]:
        """Deterministic fallback parser for Chinese/English customer quote requests."""
        items: List[Dict[str, Any]] = []
        segments = [s.strip() for s in re.split(r"[\n;；，,、]+", text) if s.strip()]
        zh_num_pat = r"(?:-?\d+|[一二兩两三四五六七八九]?十[一二三四五六七八九]?|[一二兩两三四五六七八九])"
        unit_pat = r"(?:台|臺|套|組|個|顆|支|式|件|箱|批|部|條|pcs|PCS|ST)"

        for seg in segments:
            # Parse optional discount e.g. 折扣25% / 打8折 / 打85折 / 打8.5折 / 20%折扣
            discount_rate = 0.0
            has_discount = False
            m_pct = re.search(r"折扣\s*(\d+(?:\.\d+)?)\s*%|(\d+(?:\.\d+)?)\s*%\s*折扣", seg)
            m_zh = re.search(r"打\s*(\d{1,2}(?:\.\d)?)\s*折", seg)
            if m_pct:
                val = float(m_pct.group(1) or m_pct.group(2))
                discount_rate = round(val / 100.0, 4)
                has_discount = True
                seg = re.sub(r"折扣\s*\d+(?:\.\d+)?\s*%|\d+(?:\.\d+)?\s*%\s*折扣", "", seg)
            elif m_zh:
                discount_rate = _parse_zh_discount(m_zh.group(1))
                has_discount = True
                seg = re.sub(r"打\s*\d{1,2}(?:\.\d)?\s*折", "", seg)

            # If segment was purely a discount modifier (e.g. "我要3台A，打85折"), attach to previous item
            if has_discount and not seg.strip(" ：:，,。") and items:
                items[-1]["discount_rate"] = discount_rate
                continue

            # Parse quantity e.g. "x3", "*3", "數量 5", "數量：-2", "3台", "兩台", "3臺" without matching "MIEC-x1"
            qty = 1
            qty_re = rf"(?:數量\s*[:：]?\s*({zh_num_pat})|(?<![A-Za-z0-9_-])[xX\*×]\s*(-?\d+)\b|({zh_num_pat})\s*{unit_pat})"
            m_qty = re.search(qty_re, seg)
            if m_qty:
                raw_q = m_qty.group(1) or m_qty.group(2) or m_qty.group(3)
                parsed_q = _parse_zh_or_int_qty(raw_q)
                if parsed_q is not None:
                    qty = parsed_q
                seg = re.sub(qty_re, "", seg, count=1)

            name_clean = re.sub(
                r"^(?:我要|需要|採購|訂購|報價|請報|另外|以及|還有|型號|料號|品項|[:：\s])+",
                "",
                seg,
            ).strip(" ：:")
            if name_clean:
                items.append(
                    {
                        "sku_or_name": name_clean,
                        "qty": qty,
                        "discount_rate": discount_rate,
                        "notes": "",
                    }
                )
        return items

    def calculate_quote(
        self,
        customer_name: str,
        raw_items: List[Dict[str, Any]],
        valid_days: int = 15,
        quote_no: Optional[str] = None,
        project_name: str = "",
        auto_convert_currency: bool = False,
    ) -> QuoteDraft:
        """Deterministic pricing engine: matches DB products and computes exact amounts in Python."""
        products = self.db.list_products(include_inactive=True)
        now = datetime.now()
        q_no = quote_no or f"QUO-OTH-{now.strftime('%m%d-%H%M%S')}"
        safe_days = safe_int(valid_days, default=15, min_val=1, max_val=3650)
        valid_until = (now + timedelta(days=safe_days)).strftime("%Y-%m-%d")

        line_items: List[QuoteLineItem] = []
        warnings: List[str] = []

        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            query = str(raw.get("sku_or_name") or raw.get("sku") or raw.get("product_name") or "").strip()
            try:
                raw_qty = raw.get("qty", 1)
                if isinstance(raw_qty, float) and not math.isfinite(raw_qty):
                    qty = 0
                else:
                    qty = int(raw_qty)
            except (TypeError, ValueError, OverflowError):
                qty = 0
            disc = safe_float(raw.get("discount_rate", 0.0), default=0.0, min_val=0.0, max_val=1.0)
            notes = str(raw.get("notes", "")).strip()

            prod = self._match_product(query, products)
            if prod is None:
                # Allow explicit human-entered custom service price (never AI-fabricated)
                if (raw.get("manual_price") or raw.get("is_custom")) and raw.get("unit_price") is not None:
                    custom_p = _money(safe_float(raw.get("unit_price"), default=0.0, min_val=0.0))
                    custom_warns: List[str] = []
                    effective_qty = qty
                    if qty <= 0:
                        w_q = f"自訂品項「{query}」數量異常（{qty}），須大於 0"
                        custom_warns.append(w_q)
                        warnings.append(w_q)
                        effective_qty = 0
                    tax_rate = safe_float(self.config.default_tax_rate, default=0.05, min_val=0.0, max_val=1.0)
                    gross = _money(Decimal(str(custom_p)) * Decimal(str(effective_qty)))
                    discount_amt = _money(Decimal(str(gross)) * Decimal(str(disc)))
                    net_amt = _money(Decimal(str(gross)) - Decimal(str(discount_amt)))
                    tax_amt = _money(Decimal(str(net_amt)) * Decimal(str(tax_rate)))
                    line_total = _money(Decimal(str(net_amt)) + Decimal(str(tax_amt)))
                    line_items.append(
                        QuoteLineItem(
                            raw_query=query,
                            sku="CUSTOM",
                            product_name=query,
                            unit=str(raw.get("unit") or "式"),
                            qty=qty,
                            unit_price=custom_p,
                            discount_rate=disc,
                            max_discount=1.0,
                            tax_rate=tax_rate,
                            gross_amount=gross,
                            discount_amount=discount_amt,
                            net_amount=net_amt,
                            tax_amount=tax_amt,
                            line_total=line_total,
                            match_status="自訂品項",
                            warning="；".join(custom_warns),
                            notes=notes or "人工輸入自訂單價",
                        )
                    )
                    continue
                msg = f"品項「{query}」查無資料，請人工從價目表選取（嚴禁腦補價格）"
                warnings.append(msg)
                line_items.append(
                    QuoteLineItem(
                        raw_query=query,
                        product_name=query,
                        qty=qty,
                        discount_rate=disc,
                        match_status="查無品項",
                        warning=msg,
                        notes=notes,
                    )
                )
                continue

            item_warns: List[str] = []
            prod_cur = (prod.get("currency") or "").strip().upper()
            cfg_cur = (self.config.default_currency or "HKD").strip().upper()
            raw_unit_price = _money(prod["unit_price"])
            if prod_cur and prod_cur != cfg_cur:
                if auto_convert_currency:
                    converted_price, fx_ratio = convert_currency_amount(raw_unit_price, prod_cur, cfg_cur)
                    fx_note = f"匯率換算({prod_cur} {raw_unit_price:,.2f} × {fx_ratio} → {cfg_cur} {converted_price:,.2f})"
                    notes = f"{notes}；{fx_note}".strip("；")
                    raw_unit_price = converted_price
                else:
                    w_cur = f"品項 {prod['sku']} 價目表幣別為 {prod_cur}，與報價幣別 {cfg_cur} 不同，請人工核對匯率或勾選自動換算"
                    item_warns.append(w_cur)
                    warnings.append(w_cur)

            match_status = "已匹配"
            effective_qty = qty

            if prod["status"] != "active":
                match_status = "已停售"
                w = f"品項 {prod['sku']}（{prod['name']}）已停售，不可直接報價"
                item_warns.append(w)
                warnings.append(w)
                effective_qty = 0

            if qty <= 0:
                w = f"品項 {prod['sku']} 數量異常（{qty}），須大於 0"
                item_warns.append(w)
                warnings.append(w)
                effective_qty = 0

            max_disc = safe_float(prod.get("max_discount"), default=0.15, min_val=0.0, max_val=1.0)
            if disc > max_disc + 1e-9:
                w = (
                    f"品項 {prod['sku']} 折扣 {disc*100:.1f}% 超過上限 "
                    f"{max_disc*100:.1f}%，需主管審核"
                )
                item_warns.append(w)
                warnings.append(w)

            unit_price = raw_unit_price
            cost_price = safe_float(prod.get("cost_price"), default=0.0, min_val=0.0)
            if cost_price > 0 and prod_cur and prod_cur != cfg_cur and auto_convert_currency:
                cost_price, _ = convert_currency_amount(cost_price, prod_cur, cfg_cur)
            net_unit_price = float(_money(Decimal(str(unit_price)) * (Decimal("1") - Decimal(str(disc)))))
            if cost_price > 0 and net_unit_price + 1e-6 < cost_price:
                w = (
                    f"品項 {prod['sku']} 折後單價 {net_unit_price:,.2f} 低於成本底線 "
                    f"{cost_price:,.2f}（防報蝕警示），需主管審核"
                )
                item_warns.append(w)
                warnings.append(w)

            tax_rate = safe_float(prod.get("tax_rate"), default=self.config.default_tax_rate, min_val=0.0, max_val=1.0)
            gross = _money(Decimal(str(unit_price)) * Decimal(str(effective_qty)))
            discount_amt = _money(Decimal(str(gross)) * Decimal(str(disc)))
            net_amt = _money(Decimal(str(gross)) - Decimal(str(discount_amt)))
            tax_amt = _money(Decimal(str(net_amt)) * Decimal(str(tax_rate)))
            line_total = _money(Decimal(str(net_amt)) + Decimal(str(tax_amt)))

            line_items.append(
                QuoteLineItem(
                    raw_query=query,
                    sku=prod["sku"],
                    product_name=prod["name"],
                    unit=prod["unit"],
                    qty=qty,
                    unit_price=unit_price,
                    discount_rate=disc,
                    max_discount=float(prod["max_discount"]),
                    tax_rate=tax_rate,
                    gross_amount=gross,
                    discount_amount=discount_amt,
                    net_amount=net_amt,
                    tax_amount=tax_amt,
                    line_total=line_total,
                    match_status=match_status,
                    warning="；".join(item_warns),
                    notes=notes,
                )
            )

        subtotal = _money(sum(Decimal(str(i.gross_amount)) for i in line_items))
        discount_total = _money(sum(Decimal(str(i.discount_amount)) for i in line_items))
        net_total = _money(sum(Decimal(str(i.net_amount)) for i in line_items))
        tax_total = _money(sum(Decimal(str(i.tax_amount)) for i in line_items))
        grand_total = _money(Decimal(str(net_total)) + Decimal(str(tax_total)))

        draft = QuoteDraft(
            quote_no=q_no,
            company_name=self.config.company_name,
            customer_name=customer_name.strip(),
            created_at=now.strftime("%Y-%m-%d %H:%M:%S"),
            valid_until=valid_until,
            status="報價草稿－待審核",
            currency=self.config.default_currency or "HKD",
            project_name=project_name.strip(),
            items=line_items,
            subtotal=subtotal,
            discount_total=discount_total,
            net_total=net_total,
            tax_total=tax_total,
            grand_total=grand_total,
            warnings=warnings,
        )
        return draft

    def _persist_quote(self, draft: QuoteDraft, export_path: str) -> None:
        self.db.save_quote(
            {
                "quote_no": draft.quote_no,
                "customer_name": draft.customer_name,
                "status": draft.status,
                "subtotal": draft.subtotal,
                "discount_total": draft.discount_total,
                "tax_total": draft.tax_total,
                "grand_total": draft.grand_total,
                "created_at": draft.created_at,
                "valid_until": draft.valid_until,
                "items": [i.to_dict() for i in draft.items],
                "export_path": export_path,
            }
        )

    def export_quote(
        self, draft: QuoteDraft, output_dir: Optional[Path] = None
    ) -> tuple[Path, Path]:
        """Export quote draft to HTML and Excel (.xlsx) and persist to SQLite."""
        out_dir = Path(output_dir) if output_dir else get_exports_dir("quotes")
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_qno = sanitize_path_component(draft.quote_no, fallback="quote", max_len=60)
        html_path = out_dir / f"{safe_qno}.html"
        xlsx_path = out_dir / f"{safe_qno}.xlsx"
        idx = 1
        while html_path.exists() or xlsx_path.exists():
            html_path = out_dir / f"{safe_qno}_{idx:02d}.html"
            xlsx_path = out_dir / f"{safe_qno}_{idx:02d}.xlsx"
            idx += 1

        html = _JINJA_ENV.from_string(QUOTE_HTML_TEMPLATE).render(quote=draft)
        html_path.write_text(html, encoding="utf-8")

        wb = Workbook()
        ws = wb.active
        ws.title = "報價單"
        cur = draft.currency or self.config.default_currency or "HKD"
        ws["A1"] = clean_xml_text(f"{draft.company_name} 產品報價單（{draft.status}）")
        ws["A1"].font = Font(size=14, bold=True)
        ws["A2"] = clean_xml_text(f"報價單號：{draft.quote_no}")
        ws["D2"] = clean_xml_text(f"客戶名稱：{draft.customer_name or '未填寫'}")
        ws["G2"] = clean_xml_text(f"幣別：{cur}")
        ws["A3"] = clean_xml_text(f"建立時間：{draft.created_at}")
        ws["D3"] = clean_xml_text(f"有效期限：{draft.valid_until}")

        headers = ["項次", "料號 SKU", "品項名稱", "匹配狀態", "數量", "單位", f"單價 ({cur})", "折扣率", "稅率", f"含稅小計 ({cur})", "備註／警示"]
        ws.append([])
        ws.append(headers)
        header_row = ws.max_row
        fill = PatternFill("solid", fgColor="E9EEF5")
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=header_row, column=col_idx)
            c.font = Font(bold=True)
            c.fill = fill
            c.alignment = Alignment(horizontal="center")

        for seq, it in enumerate(draft.items, start=1):
            ws.append(
                [
                    seq,
                    clean_xml_text(it.sku or "-"),
                    clean_xml_text(it.product_name or it.raw_query),
                    clean_xml_text(it.match_status),
                    it.qty,
                    clean_xml_text(it.unit),
                    it.unit_price,
                    it.discount_rate,
                    it.tax_rate,
                    it.line_total,
                    clean_xml_text(it.warning or it.notes),
                ]
            )

        ws.append([])
        ws.append(["", "", "", "", "", "", "", "", "未折小計", draft.subtotal, ""])
        ws.append(["", "", "", "", "", "", "", "", "折扣總額", -draft.discount_total, ""])
        ws.append(["", "", "", "", "", "", "", "", "未稅淨額", draft.net_total, ""])
        ws.append(["", "", "", "", "", "", "", "", "稅額合計", draft.tax_total, ""])
        ws.append(["", "", "", "", "", "", "", "", "含稅總計", draft.grand_total, clean_xml_text(draft.status)])
        wb.save(xlsx_path)

        draft.export_html_path = str(html_path.resolve())
        draft.export_xlsx_path = str(xlsx_path.resolve())
        self._persist_quote(draft, draft.export_xlsx_path)
        self.db.log_task(
            module="報價方案",
            title=f"匯出報價單 {draft.quote_no}",
            status="完成",
            summary=f"客戶：{draft.customer_name or '未填寫'}，含稅總計：{draft.currency} {draft.grand_total:,.2f}",
            output_path=draft.export_xlsx_path,
        )
        try:
            cust = (draft.customer_name or "").strip()
            if cust:
                self.db.record_user_habit(
                    domain="quote",
                    habit_key=f"quote_cust:{cust[:32]}",
                    instruction=f"常合作客戶「{cust}」報價常用幣別為 {draft.currency}",
                    source="auto",
                )
        except Exception:
            pass
        return html_path, xlsx_path

    def export_quote_docx(
        self,
        draft: QuoteDraft,
        output_dir: Optional[Path] = None,
        template_path: Optional[Path | str] = None,
    ) -> Path:
        """Export Word (.docx) quotation: fills user's reference .docx template if provided, else uses clean neutral layout."""
        tpl_p = Path(template_path) if template_path else (
            Path(self.config.quote_template_path) if self.config.quote_template_path else None
        )
        if tpl_p and tpl_p.exists() and tpl_p.suffix.lower() in (".docx", ".doc"):
            return self.export_quote_from_template(draft, tpl_p, output_dir=output_dir)

        from docx import Document
        from docx.shared import Pt

        out_dir = Path(output_dir) if output_dir else get_exports_dir("quotes")
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_qno = sanitize_path_component(draft.quote_no, fallback="quote", max_len=60)
        docx_path = out_dir / f"{safe_qno}.docx"
        idx = 1
        while docx_path.exists():
            docx_path = out_dir / f"{safe_qno}_{idx:02d}.docx"
            idx += 1

        cur = draft.currency or self.config.default_currency or "HKD"
        doc = Document()
        title_p = doc.add_heading(clean_xml_text(draft.company_name), level=1)
        title_p.runs[0].font.size = Pt(16)
        sub_p = doc.add_paragraph(clean_xml_text(f"QUOTATION 報價單  【{draft.status}】"))
        sub_p.runs[0].bold = True

        # Standard neutral meta table
        meta_tbl = doc.add_table(rows=4, cols=4)
        meta_tbl.style = "Table Grid"
        meta_rows = [
            ("報價單號 Ref No：", draft.quote_no, "建立日期 Date：", draft.created_at[:10]),
            ("客戶名稱 Client：", draft.customer_name or "未填寫", "有效期限 Valid Until：", draft.valid_until),
            ("專案名稱 Project：", draft.project_name or "專案報價", "報價幣別 Currency：", cur),
            ("審核狀態 Status：", draft.status, "稅額合計 Tax：", f"{cur} {draft.tax_total:,.2f}"),
        ]
        for r_idx, (k1, v1, k2, v2) in enumerate(meta_rows):
            row = meta_tbl.rows[r_idx].cells
            row[0].text, row[1].text, row[2].text, row[3].text = (
                clean_xml_text(k1), clean_xml_text(v1), clean_xml_text(k2), clean_xml_text(v2)
            )

        doc.add_paragraph("")
        tbl = doc.add_table(rows=1, cols=7)
        tbl.style = "Table Grid"
        headers = ["序", "品名 / 規格", "數量", "單位", f"單價 ({cur})", f"含稅小計 ({cur})", "備註"]
        for c_idx, h in enumerate(headers):
            tbl.rows[0].cells[c_idx].text = clean_xml_text(h)
            for run in tbl.rows[0].cells[c_idx].paragraphs[0].runs:
                run.bold = True

        for seq, it in enumerate(draft.items, start=1):
            row = tbl.add_row().cells
            sku_txt = f"\nModel: {it.sku}" if it.sku and it.sku != "CUSTOM" else ""
            disc_txt = f"（折扣 {it.discount_rate*100:.1f}%）" if it.discount_rate > 0 else ""
            row[0].text = str(seq)
            row[1].text = clean_xml_text(f"{it.product_name or it.raw_query}{sku_txt}")
            row[2].text = str(it.qty)
            row[3].text = clean_xml_text(it.unit)
            row[4].text = f"{it.unit_price:,.2f}"
            row[5].text = f"{it.line_total:,.2f}"
            row[6].text = clean_xml_text((it.warning or it.notes or "") + disc_txt)

        tot_rows = [
            ("原價小計：", f"{cur} {draft.subtotal:,.2f}"),
            ("折扣減免：", f"-{cur} {draft.discount_total:,.2f}"),
            ("未稅淨額：", f"{cur} {draft.net_total:,.2f}"),
            ("營業稅額：", f"{cur} {draft.tax_total:,.2f}"),
            ("總價合計（含稅）：", f"{cur} {draft.grand_total:,.2f}"),
        ]
        for lbl, val in tot_rows:
            row = tbl.add_row().cells
            row[4].text = lbl
            row[5].text = val
            if "總價合計" in lbl:
                for cell in (row[4], row[5]):
                    for run in cell.paragraphs[0].runs:
                        run.bold = True

        doc.add_paragraph("")
        doc.add_paragraph("條款說明：")
        doc.add_paragraph(f"1. 本報價單有效期限至 {draft.valid_until}，金額由確定性計價引擎核計。")
        doc.add_paragraph("2. 交貨與實施期程將於客戶確認回簽後正式排程。")
        if draft.warnings:
            doc.add_paragraph(clean_xml_text("3. 內部審核提醒：" + "；".join(draft.warnings)))

        doc.add_paragraph("")
        sig_tbl = doc.add_table(rows=2, cols=2)
        sig_tbl.style = "Table Grid"
        sig_tbl.rows[0].cells[0].text = "客戶回簽欄（確認訂購）"
        sig_tbl.rows[0].cells[1].text = clean_xml_text(f"{draft.company_name}（簽章）")
        sig_tbl.rows[1].cells[0].text = "\n\n簽署 / 日期："
        sig_tbl.rows[1].cells[1].text = "\n\n經辦 / 日期："

        doc.save(str(docx_path))
        draft.export_docx_path = str(docx_path.resolve())
        self._persist_quote(draft, draft.export_docx_path)
        self.db.log_task(
            module="報價方案",
            title=f"匯出 Word 報價單 {draft.quote_no}",
            status="完成",
            summary=f"客戶：{draft.customer_name or '未填寫'}，含稅總計：{cur} {draft.grand_total:,.2f}",
            output_path=draft.export_docx_path,
        )
        return docx_path

    def export_quote_from_template(
        self,
        draft: QuoteDraft,
        template_path: Path | str,
        output_dir: Optional[Path] = None,
    ) -> Path:
        """Fill any user-provided reference quotation template (.docx, .doc, or .xlsx) while preserving its layout & style."""
        import tempfile
        from core.file_parsers import convert_legacy_doc_to_docx

        tpl = Path(template_path)
        if not tpl.exists():
            raise FileNotFoundError(f"找不到參考報價單範本：{tpl}")
        ext = tpl.suffix.lower()
        if ext == ".doc":
            with tempfile.TemporaryDirectory() as td:
                converted = convert_legacy_doc_to_docx(tpl, Path(td))
                if not converted:
                    raise ValueError(
                        "套用舊版 .doc 報價單範本需要本機安裝 Microsoft Word、WPS 或 LibreOffice 自動轉檔，或請先將範本另存為 .docx。"
                    )
                return self.export_quote_from_template(draft, converted, output_dir=output_dir)
        out_dir = Path(output_dir) if output_dir else get_exports_dir("quotes")
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_qno = sanitize_path_component(draft.quote_no, fallback="quote", max_len=60)
        out_path = out_dir / f"{safe_qno}{ext}"
        idx = 1
        while out_path.exists():
            out_path = out_dir / f"{safe_qno}_{idx:02d}{ext}"
            idx += 1

        cur = (draft.currency or self.config.default_currency or "HKD").upper()
        placeholders = {
            "{{quote_no}}": clean_xml_text(draft.quote_no),
            "{{customer_name}}": clean_xml_text(draft.customer_name or "未填寫"),
            "{{project_name}}": clean_xml_text(draft.project_name or ""),
            "{{company_name}}": clean_xml_text(draft.company_name),
            "{{date}}": draft.created_at[:10],
            "{{valid_until}}": draft.valid_until,
            "{{currency}}": cur,
            "{{subtotal}}": f"{draft.subtotal:,.2f}",
            "{{discount_total}}": f"{draft.discount_total:,.2f}",
            "{{net_total}}": f"{draft.net_total:,.2f}",
            "{{tax_total}}": f"{draft.tax_total:,.2f}",
            "{{grand_total}}": f"{draft.grand_total:,.2f}",
            "{{status}}": clean_xml_text(draft.status),
        }

        def _replace_placeholders(txt: str) -> str:
            res = txt
            for k, v in placeholders.items():
                if k in res:
                    res = res.replace(k, v)
            return res

        # Strict metadata label matcher (excludes signature blocks like '客戶回簽欄')
        meta_label_rules = [
            (("ref no", "報價單號", "單號", "quote no"), draft.quote_no),
            (("valid until", "有效期限", "有效期"), draft.valid_until),
            (("date", "建立日期", "報價日期", "日期"), draft.created_at[:10]),
            (("client", "customer", "客戶名稱", "客戶"), draft.customer_name or "未填寫"),
            (("project", "專案名稱", "專案", "項目名稱"), draft.project_name or ""),
        ]

        def _match_meta_label(raw_lbl: str) -> Optional[str]:
            clean_l = raw_lbl.strip().rstrip(":：").strip().lower()
            if not clean_l or len(clean_l) > 20:
                return None
            if any(bad in clean_l for bad in ("回簽", "簽章", "簽署", "簽名", "signature")):
                return None
            for keys, new_val in meta_label_rules:
                if new_val and any(clean_l == k or clean_l.startswith(k) for k in keys):
                    return clean_xml_text(new_val)
            return None

        def _summary_row_amount(row_txt: str) -> tuple[bool, float]:
            low = row_txt.lower()
            if any(k in row_txt for k in ("未稅淨額", "未稅小計", "稅前小計", "稅前金額")):
                return True, draft.net_total
            if any(k in row_txt for k in ("營業稅", "稅額", "稅金")):
                return True, draft.tax_total
            if any(k in row_txt for k in ("折扣總額", "折扣減免", "折扣金額")):
                return True, -draft.discount_total
            if any(k in row_txt for k in ("未折小計", "原價小計", "原價合計", "小計")) or "subtotal" in low:
                return True, draft.subtotal
            if any(k in row_txt for k in ("總價合計", "含稅總計", "應付總計", "應付總金額", "總計", "合計")) or "grand total" in low:
                return True, draft.grand_total
            return False, 0.0

        def _map_item_columns(headers: List[str]) -> Dict[str, int]:
            col_map: Dict[str, int] = {}
            price_candidates: List[tuple[int, int]] = []  # (score, col_idx)
            for i, raw_h in enumerate(headers):
                h = raw_h.strip().lower()
                if not h:
                    continue
                if "seq" not in col_map and any(k in h for k in ("序", "項次", "no.", "#")):
                    col_map["seq"] = i
                elif "sku" not in col_map and any(k in h for k in ("料號", "sku", "型號", "model")) and "品名" not in h:
                    col_map["sku"] = i
                elif "name" not in col_map and any(k in h for k in ("品名", "規格", "產品", "名稱", "項目", "description")):
                    col_map["name"] = i
                elif "qty" not in col_map and any(k in h for k in ("數量", "qty")):
                    col_map["qty"] = i
                elif "unit" not in col_map and any(k in h for k in ("單位", "unit")):
                    col_map["unit"] = i
                elif "total" not in col_map and any(k in h for k in ("總價", "小計", "金額", "total", "amount")):
                    col_map["total"] = i
                elif any(k in h for k in ("單價", "價格", "市場價", "售價", "price")):
                    # Prefer market price + matching currency over cost/拿貨價
                    sc = 60
                    if any(k in raw_h for k in ("市場", "售價", "對外")):
                        sc += 100
                    elif any(k in raw_h for k in ("拿貨", "成本", "進價")):
                        sc -= 80
                    h_cur = _detect_currency_tag(raw_h)
                    if h_cur == cur:
                        sc += 40
                    elif cur in ("HKD", "MOP") and h_cur in ("HKD", "MOP"):
                        sc += 30
                    price_candidates.append((sc, i))
                elif "discount" not in col_map and any(k in h for k in ("折扣", "discount")):
                    col_map["discount"] = i
                elif "tax" not in col_map and any(k in h for k in ("稅率", "tax")):
                    col_map["tax"] = i
                elif "notes" not in col_map and any(k in h for k in ("備註", "備注", "remark", "note")):
                    col_map["notes"] = i
            if price_candidates:
                col_map["price"] = max(price_candidates, key=lambda x: x[0])[1]
            return col_map

        def _item_cell_value(col_key: str, seq: int, it: QuoteLineItem) -> str:
            if col_key == "seq":
                return str(seq)
            if col_key == "sku":
                return clean_xml_text(it.sku or "-")
            if col_key == "name":
                if it.sku and it.sku != "CUSTOM":
                    return clean_xml_text(f"{it.product_name or it.raw_query}\nModel: {it.sku}")
                return clean_xml_text(it.product_name or it.raw_query)
            if col_key == "qty":
                return str(it.qty)
            if col_key == "unit":
                return clean_xml_text(it.unit)
            if col_key == "price":
                return f"{it.unit_price:,.2f}"
            if col_key == "discount":
                return f"{it.discount_rate * 100:.1f}%"
            if col_key == "tax":
                return f"{it.tax_rate * 100:.1f}%"
            if col_key == "total":
                return f"{it.line_total:,.2f}"
            if col_key == "notes":
                disc_txt = f"（折扣 {it.discount_rate*100:.1f}%）" if it.discount_rate > 0 else ""
                return clean_xml_text(f"{it.warning or it.notes or ''}{disc_txt}")
            return ""

        if ext == ".docx":
            from docx import Document
            from docx.oxml.ns import qn

            doc = Document(str(tpl))
            for para in doc.paragraphs:
                if "{{" in para.text:
                    para.text = _replace_placeholders(para.text)

            filled_items_table = False
            for table in doc.tables:
                if not table.rows:
                    continue
                for row in table.rows:
                    for cell in row.cells:
                        if "{{" in cell.text:
                            cell.text = _replace_placeholders(cell.text)

                # Skip signature tables so company signature cell is never overwritten
                tbl_all_txt = " ".join(c.text.strip() for r in table.rows for c in r.cells)
                if len(table.rows) <= 3 and any(k in tbl_all_txt for k in ("回簽欄", "簽章", "簽署", "signature")):
                    continue

                # Detect 2-row merged headers (e.g. Row0='單價（拿貨價）'/'市場價', Row1='USD'/'MOP'/'RMB')
                hdr0 = [c.text.strip().replace("\n", " ") for c in table.rows[0].cells]
                hdr1 = [c.text.strip().replace("\n", " ") for c in table.rows[1].cells] if len(table.rows) > 2 else []
                is_two_row_hdr = bool(
                    hdr1
                    and len(hdr1) == len(hdr0)
                    and any(_detect_currency_tag(c) for c in hdr1)
                    and not any(re.fullmatch(r"\d+", c) for c in hdr1[:1])
                )
                eff_hdr0 = list(hdr0)
                if is_two_row_hdr:
                    # Carry forward group header text across empty right-adjacent cells (handles both merged & unmerged group headers)
                    last_grp = ""
                    for i in range(len(eff_hdr0)):
                        if eff_hdr0[i]:
                            last_grp = eff_hdr0[i]
                        elif hdr1[i] and last_grp:
                            eff_hdr0[i] = last_grp
                combined_hdr = [
                    f"{eff_hdr0[i]} - {hdr1[i]}" if (is_two_row_hdr and hdr1[i] and hdr1[i] != eff_hdr0[i]) else eff_hdr0[i]
                    for i in range(len(eff_hdr0))
                ]
                data_start = 2 if is_two_row_hdr else 1

                col_map = _map_item_columns(combined_hdr)
                if not filled_items_table and "name" in col_map and ("price" in col_map or "total" in col_map):
                    filled_items_table = True
                    summary_rows = []
                    sample_rows = []
                    for row in table.rows[data_start:]:
                        row_txt = " ".join(c.text.strip() for c in row.cells)
                        is_sum, _ = _summary_row_amount(row_txt)
                        if is_sum:
                            summary_rows.append(row)
                        else:
                            sample_rows.append(row)

                    # Pick a clean data row (skipping repeated mid-table headers) as prototype and strip any <w:vMerge>
                    proto_row = next(
                        (
                            r
                            for r in sample_rows
                            if not any(k in " ".join(c.text for c in r.cells) for k in ("品名/規格", "單價（拿貨價）"))
                        ),
                        sample_rows[0] if sample_rows else None,
                    )
                    proto_tr = copy.deepcopy(proto_row._tr) if proto_row is not None else None
                    if proto_tr is not None:
                        for vm in proto_tr.findall(f".//{qn('w:vMerge')}"):
                            vm.getparent().remove(vm)

                    insert_before_tr = summary_rows[0]._tr if summary_rows else None

                    for old_r in sample_rows:
                        table._tbl.remove(old_r._tr)

                    for seq, it in enumerate(draft.items, start=1):
                        if proto_tr is not None:
                            new_tr = copy.deepcopy(proto_tr)
                            if insert_before_tr is not None:
                                insert_before_tr.addprevious(new_tr)
                            else:
                                table._tbl.append(new_tr)
                            new_row = table.rows[len(table.rows) - len(summary_rows) - 1]
                        else:
                            new_row = table.add_row()
                            if insert_before_tr is not None:
                                insert_before_tr.addprevious(new_row._tr)
                        seen_tc = set()
                        for cell in new_row.cells:
                            if id(cell._tc) in seen_tc:
                                continue
                            seen_tc.add(id(cell._tc))
                            cell.text = ""
                        for key, c_idx in col_map.items():
                            if 0 <= c_idx < len(new_row.cells):
                                new_row.cells[c_idx].text = _item_cell_value(key, seq, it)

                    if summary_rows:
                        for s_row in summary_rows:
                            row_txt = " ".join(c.text.strip() for c in s_row.cells)
                            _, amt = _summary_row_amount(row_txt)
                            target_idx = col_map.get("total", col_map.get("price", len(s_row.cells) - 1))
                            if 0 <= target_idx < len(s_row.cells):
                                s_row.cells[target_idx].text = f"{amt:,.2f}"
                    else:
                        # Append a clean total row if the reference table had no trailing summary row
                        tot_r = table.add_row()
                        tot_col = col_map.get("total", col_map.get("price", len(tot_r.cells) - 1))
                        lbl_col = max(0, tot_col - 1)
                        tot_r.cells[lbl_col].text = f"含稅總計 ({cur})："
                        tot_r.cells[tot_col].text = f"{draft.grand_total:,.2f}"
                    continue

                # Metadata header table (label -> adjacent value cell)
                for row in table.rows:
                    seen_tc = []
                    uniq_cells = []
                    for c in row.cells:
                        if id(c._tc) not in seen_tc:
                            seen_tc.append(id(c._tc))
                            uniq_cells.append(c)
                    for ci, cell in enumerate(uniq_cells):
                        if ci + 1 >= len(uniq_cells):
                            continue
                        new_val = _match_meta_label(cell.text)
                        if new_val is not None:
                            uniq_cells[ci + 1].text = new_val

            doc.save(str(out_path))
            draft.export_docx_path = str(out_path.resolve())
        elif ext == ".xlsx":
            wb = load_workbook(str(tpl))
            ws = wb.active

            def _safe_set_cell(row_i: int, col_i: int, value: Any) -> None:
                cell = ws.cell(row_i, col_i)
                if isinstance(cell, MergedCell):
                    return
                cell.value = clean_xml_text(value) if isinstance(value, str) else value

            item_hdr_row = -1
            col_map: Dict[str, int] = {}
            for r_idx in range(1, ws.max_row + 1):
                row_vals = [str(ws.cell(r_idx, c).value or "").strip() for c in range(1, ws.max_column + 1)]
                for c_idx in range(1, ws.max_column + 1):
                    cell = ws.cell(r_idx, c_idx)
                    if not isinstance(cell, MergedCell) and isinstance(cell.value, str) and "{{" in cell.value:
                        cell.value = _replace_placeholders(cell.value)
                if item_hdr_row < 0:
                    cm = _map_item_columns(row_vals)
                    if "name" in cm and ("price" in cm or "total" in cm):
                        item_hdr_row = r_idx
                        col_map = {k: v + 1 for k, v in cm.items()}  # 1-based for openpyxl
                        continue
                if item_hdr_row < 0:
                    for c_idx, txt in enumerate(row_vals, start=1):
                        if c_idx + 1 > ws.max_column:
                            continue
                        new_val = _match_meta_label(txt)
                        if new_val is not None:
                            # Find first non-merged cell to the right on the same row
                            target_c = c_idx + 1
                            while target_c <= ws.max_column and isinstance(ws.cell(r_idx, target_c), MergedCell):
                                target_c += 1
                            if target_c <= ws.max_column:
                                _safe_set_cell(r_idx, target_c, new_val)

            if item_hdr_row > 0:
                first_summary_row = -1
                for r_idx in range(item_hdr_row + 1, ws.max_row + 1):
                    row_txt = " ".join(str(ws.cell(r_idx, c).value or "") for c in range(1, ws.max_column + 1))
                    is_sum, _ = _summary_row_amount(row_txt)
                    if is_sum:
                        first_summary_row = r_idx
                        break
                existing_slots = (first_summary_row - item_hdr_row - 1) if first_summary_row > 0 else 0
                needed = len(draft.items)
                if first_summary_row > 0:
                    if needed > existing_slots:
                        ws.insert_rows(first_summary_row, amount=needed - existing_slots)
                        first_summary_row += needed - existing_slots
                    elif needed < existing_slots:
                        ws.delete_rows(item_hdr_row + 1 + needed, amount=existing_slots - needed)
                        first_summary_row -= existing_slots - needed
                else:
                    # Template has no summary row: remove leftover sample item rows below the new items
                    extra_start = item_hdr_row + 1 + needed
                    if ws.max_row >= extra_start:
                        ws.delete_rows(extra_start, amount=ws.max_row - extra_start + 1)

                for seq, it in enumerate(draft.items, start=1):
                    target_r = item_hdr_row + seq
                    for key, c_idx in col_map.items():
                        if key == "qty":
                            _safe_set_cell(target_r, c_idx, it.qty)
                        elif key == "price":
                            _safe_set_cell(target_r, c_idx, it.unit_price)
                        elif key == "total":
                            _safe_set_cell(target_r, c_idx, it.line_total)
                        else:
                            _safe_set_cell(target_r, c_idx, _item_cell_value(key, seq, it))

                # Update ALL trailing summary rows (subtotal, discount, net, tax, grand total) accurately
                if first_summary_row > 0:
                    tot_col = col_map.get("total", col_map.get("price", ws.max_column))
                    for r_idx in range(first_summary_row, ws.max_row + 1):
                        row_txt = " ".join(str(ws.cell(r_idx, c).value or "") for c in range(1, ws.max_column + 1))
                        is_sum, amt = _summary_row_amount(row_txt)
                        if is_sum:
                            _safe_set_cell(r_idx, tot_col, amt)

            wb.save(str(out_path))
            draft.export_xlsx_path = str(out_path.resolve())
        else:
            raise ValueError(f"參考報價單範本僅支援 .docx 或 .xlsx 格式（收到：{ext}）")

        self._persist_quote(draft, str(out_path.resolve()))
        self.db.log_task(
            module="報價方案",
            title=f"依參考範本匯出報價單 {draft.quote_no}",
            status="完成",
            summary=f"範本：{tpl.name}，客戶：{draft.customer_name or '未填寫'}，含稅總計：{cur} {draft.grand_total:,.2f}",
            output_path=str(out_path.resolve()),
        )
        return out_path

    def generate_client_proposal(
        self,
        draft: QuoteDraft,
        client_pain_points: str = "",
        kb_service: Optional[Any] = None,
        output_dir: Optional[Path] = None,
    ) -> tuple[Path, Path]:
        """Generate a complete AI-assisted Client Automation Solution Proposal (.docx + .html) grounded in DB & KB."""
        from docx import Document

        out_dir = Path(output_dir) if output_dir else get_exports_dir("proposals")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_cust = sanitize_path_component(draft.customer_name or "客戶", fallback="客戶", max_len=24)
        docx_path = out_dir / f"方案建議書_{safe_cust}_{stamp}.docx"
        html_path = out_dir / f"方案建議書_{safe_cust}_{stamp}.html"
        idx_p = 1
        while docx_path.exists() or html_path.exists():
            docx_path = out_dir / f"方案建議書_{safe_cust}_{stamp}_{idx_p:02d}.docx"
            html_path = out_dir / f"方案建議書_{safe_cust}_{stamp}_{idx_p:02d}.html"
            idx_p += 1

        cur = draft.currency or self.config.default_currency or "HKD"
        proj_title = draft.project_name or f"{draft.customer_name or '貴司'} 智慧節能與 AI 自動化導入方案"

        # Pull grounded product specs from SQLite catalog + optional KB
        catalog_map = {p["sku"]: p for p in self.db.list_products(include_inactive=True)}
        spec_highlights: List[str] = []
        for it in draft.items:
            p = catalog_map.get(it.sku)
            if p and p.get("specs"):
                spec_highlights.append(f"• {it.product_name}（{it.sku}）：{p['specs']}")
            else:
                spec_highlights.append(f"• {it.product_name or it.raw_query}（數量：{it.qty} {it.unit}）")

        kb_snippets: List[str] = []
        if kb_service is not None:
            for query in [f"{draft.company_name} 簡介", " ".join(it.product_name for it in draft.items[:3])]:
                if query.strip():
                    try:
                        hits, _ = kb_service.retrieve(query, user_role="public", top_k=2)
                        for h in hits:
                            if h.score >= 0.35:
                                kb_snippets.append(f"{h.content[:220]} {h.citation_tag}")
                    except Exception:
                        pass

        pain_text = client_pain_points.strip() or "降低人工巡檢與能源管理成本、提升設備自動化監控與報表決策效率。"

        fallback_exec = (
            f"本方案針對「{draft.customer_name or '貴司'}」面臨的核心需求（{pain_text}），"
            f"由「{draft.company_name}」規劃一站式物聯網監測、自動控制與 AI 數據分析架構。"
            f"整體配置共 {len(draft.items)} 項產品與服務，預估含稅總投資金額為 {cur} {draft.grand_total:,.2f}，"
            f"導入後可實現即時告警、遠端自動化控制與可追溯數據管理。"
        )
        if self.llm.is_live or self.llm._raw_caller is not None:
            sys_p = (
                "你是企業自動化與節能解決方案顧問。請嚴格依據提供的『客戶痛點』、『配置品項與規格』與『確定性報價總額』，"
                "撰寫專業、具體、可直接交付客戶的繁體中文執行摘要與架構建議（5～8 句），嚴禁修改或編造任何型號與金額。"
            )
            usr_p = (
                f"提供公司：{draft.company_name}\n客戶：{draft.customer_name or '貴司'}\n專案：{proj_title}\n"
                f"客戶痛點：{pain_text}\n配置品項：\n" + "\n".join(spec_highlights) + "\n"
                f"確定性含稅總計：{cur} {draft.grand_total:,.2f}\n"
                f"公司知識庫參考：\n" + ("\n".join(kb_snippets[:3]) or "（無額外附件）")
            )
            try:
                exec_summary = self.llm.complete_text(sys_p, usr_p, max_tokens=750)
            except Exception:
                exec_summary = fallback_exec
        else:
            exec_summary = fallback_exec

        # Build Word (.docx) proposal (XML control-char sanitized)
        doc = Document()
        doc.add_heading(clean_xml_text(proj_title), level=0)
        doc.add_paragraph(
            clean_xml_text(
                f"提案單位：{draft.company_name}\n"
                f"提案對象：{draft.customer_name or '貴司'}\n"
                f"關聯報價單號：{draft.quote_no}（有效期限：{draft.valid_until}）\n"
                f"文件日期：{draft.created_at[:10]}"
            )
        )
        doc.add_heading("一、方案執行摘要與目標", level=1)
        doc.add_paragraph(clean_xml_text(exec_summary))

        doc.add_heading("二、客戶需求痛點與自動化導入架構", level=1)
        doc.add_paragraph(clean_xml_text(f"• 客戶核心痛點：{pain_text}"))
        doc.add_paragraph("• 感知層：透過物聯網感測器與現場設備採集即時運轉數據。")
        doc.add_paragraph("• 控制與傳輸層：透過雲端傳輸與邏輯控制模組達成遠端排程與異常聯動。")
        doc.add_paragraph("• AI 自動化管理層：自動彙整報表、異常巡檢預警與成本效益追蹤。")

        doc.add_heading("三、推薦設備與規格亮點", level=1)
        for line in spec_highlights:
            doc.add_paragraph(clean_xml_text(line))

        if kb_snippets:
            doc.add_heading("四、公司實力與知識庫佐證資料", level=1)
            for sn in kb_snippets[:3]:
                doc.add_paragraph(clean_xml_text(f"• {sn}"))

        doc.add_heading("五、投資報價明細（確定性計價）", level=1)
        tbl = doc.add_table(rows=1, cols=6)
        tbl.style = "Table Grid"
        for i, h in enumerate(["項次", "品項名稱", "數量", "單位", f"單價 ({cur})", f"含稅小計 ({cur})"]):
            tbl.rows[0].cells[i].text = clean_xml_text(h)
        for seq, it in enumerate(draft.items, start=1):
            r = tbl.add_row().cells
            r[0].text = str(seq)
            r[1].text = clean_xml_text(f"{it.product_name or it.raw_query}" + (f" ({it.sku})" if it.sku else ""))
            r[2].text = str(it.qty)
            r[3].text = clean_xml_text(it.unit)
            r[4].text = f"{it.unit_price:,.2f}"
            r[5].text = f"{it.line_total:,.2f}"
        doc.add_paragraph(
            f"\n未折小計：{cur} {draft.subtotal:,.2f} ｜ 折扣減免：-{cur} {draft.discount_total:,.2f} ｜ "
            f"稅額：{cur} {draft.tax_total:,.2f} ｜ 含稅總計：{cur} {draft.grand_total:,.2f}"
        )

        doc.add_heading("六、實施時程與售後保障", level=1)
        doc.add_paragraph("1. 第 1 週：現場勘查、點位確認與設備備貨。")
        doc.add_paragraph("2. 第 2–3 週：硬體安裝接線、聯網調試與 AI 看板設定。")
        doc.add_paragraph("3. 第 4 週：團隊操作培訓、驗收交付與原廠保固支援。")
        doc.save(str(docx_path))

        # Build clean HTML preview (auto-escaped)
        prop_html_tpl = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"/><title>{{ title }}</title>
<style>
  body { font-family: "Microsoft JhengHei", sans-serif; color: #0f172a; max-width: 920px; margin: 32px auto; line-height: 1.7; padding: 0 20px; }
  .hero { background: linear-gradient(135deg, #eff6ff, #ecfdf5); border: 1px solid #bfdbfe; border-radius: 12px; padding: 24px; margin-bottom: 24px; }
  h1 { margin: 0 0 8px 0; font-size: 24px; color: #1e3a8a; }
  h2 { font-size: 17px; color: #0f766e; border-bottom: 2px solid #e2e8f0; padding-bottom: 6px; margin-top: 26px; }
  table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 14px; }
  th, td { border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }
  th { background: #f8fafc; }
  .num { text-align: right; }
  .total { font-size: 16px; font-weight: 700; color: #1d4ed8; margin-top: 10px; text-align: right; }
</style></head><body>
  <div class="hero">
    <h1>{{ title }}</h1>
    <div>提案單位：{{ draft.company_name }} ｜ 客戶：{{ draft.customer_name or "貴司" }} ｜ 單號：{{ draft.quote_no }} ｜ 有效期至：{{ draft.valid_until }}</div>
  </div>
  <h2>一、方案執行摘要</h2><p style="white-space: pre-wrap;">{{ exec_summary }}</p>
  <h2>二、客戶需求痛點</h2><p>{{ pain_text }}</p>
  <h2>三、推薦設備與規格亮點</h2><ul>{% for s in specs %}<li>{{ s }}</li>{% endfor %}</ul>
  <h2>四、確定性投資報價明細（{{ cur }}）</h2>
  <table><thead><tr><th>#</th><th>品項名稱</th><th class="num">數量</th><th>單位</th><th class="num">單價</th><th class="num">含稅小計</th></tr></thead>
  <tbody>{% for it in draft.items %}<tr><td>{{ loop.index }}</td><td>{{ it.product_name or it.raw_query }}</td><td class="num">{{ it.qty }}</td><td>{{ it.unit }}</td><td class="num">{{ "%.2f"|format(it.unit_price) }}</td><td class="num">{{ "%.2f"|format(it.line_total) }}</td></tr>{% endfor %}</tbody></table>
  <div class="total">含稅總計：{{ cur }} {{ "%.2f"|format(draft.grand_total) }}</div>
</body></html>"""
        html_out = _JINJA_ENV.from_string(prop_html_tpl).render(
            title=proj_title,
            draft=draft,
            exec_summary=exec_summary,
            pain_text=pain_text,
            specs=spec_highlights,
            cur=cur,
        )
        html_path.write_text(html_out, encoding="utf-8")

        self.db.log_task(
            module="客戶方案建議書",
            title=f"產出方案建議書：{proj_title[:24]}",
            status="完成",
            summary=f"客戶：{draft.customer_name or '貴司'}，投資總計：{cur} {draft.grand_total:,.2f}",
            output_path=str(docx_path.resolve()),
        )
        return docx_path, html_path

    # =========================================================================
    # Smart 1-Drop Material Classifier & Auto-Router
    # =========================================================================
    @staticmethod
    def _classify_material_deterministic(path: Path, text: str) -> tuple[str, str]:
        """Pick only quote-relevant files ('pricelist' | 'template' | 'inquiry'); auto-skip everything else ('ignore')."""
        ext = path.suffix.lower()
        name_low = path.name.lower()
        body_low = (text or "").lower()

        is_tpl_ext = ext in (".docx", ".doc", ".xlsx")
        pl_name_hit = any(
            k in name_low
            for k in ("價目", "价目", "價格表", "价格表", "報價明細", "报价明细", "產品清單", "产品清单", "price", "sku")
        )
        inq_name_hit = any(
            k in name_low
            for k in ("詢價", "询价", "採購需求", "采购需求", "採購單", "采购单", "inquiry", "rfq", "請報價", "请报价")
        )
        tpl_name_hit = any(
            k in name_low
            for k in ("範本", "范本", "模板", "template", "報價單", "报价单", "報價書", "报价书", "quotation")
        )
        ignore_name_hit = any(
            k in name_low
            for k in (
                "型錄", "型录", "目錄", "目录", "手冊", "手册", "說明書", "说明书",
                "簡介", "简介", "公司介紹", "公司介绍", "發票", "发票", "invoice",
                "收據", "收据", "receipt", "合約", "合同", "contract", "brochure",
                "datasheet", "manual", "profile", "新聞", "新闻",
            )
        )

        # 1. Explicit quote-specific filenames win first
        if pl_name_hit and ext in (".csv", ".xlsx", ".docx", ".doc"):
            return "pricelist", "檔名含價目表／報價明細關鍵字"
        if inq_name_hit:
            return "inquiry", "檔名含客戶詢價／採購需求關鍵字"
        if is_tpl_ext and tpl_name_hit and not ignore_name_hit:
            return "template", "檔名為公司報價單／報價書範本"

        # 2. Immediately skip obvious non-quote documents (brochures, intros, invoices, manuals, proposals)
        if ignore_name_hit or (ext == ".pdf" and not inq_name_hit):
            return "ignore", "非報價所需（型錄／簡介／發票／PDF 說明檔），已自動略過"

        tpl_body_hit = sum(
            1 for k in ("報價單", "报价单", "quotation", "有效期限", "條款", "条款", "簽名", "签名", "回簽", "客戶確認", "總計", "subtotal", "grand total")
            if k in body_low
        )
        pl_body_hits = sum(
            1 for k in ("sku", "單價", "单价", "unit_price", "市場價", "市场价", "成本價", "成本价", "品名", "單位", "单位")
            if k in body_low
        )
        if ext == ".csv" and pl_body_hits >= 1:
            return "pricelist", "CSV 表格含品名／單價欄位"
        if ext in (".xlsx", ".docx", ".doc") and pl_body_hits >= 2 and tpl_body_hit < 2:
            return "pricelist", "表格含多項品名與單價資訊"
        if is_tpl_ext and tpl_body_hit >= 3:
            return "template", "辨識為公司既有報價單範本（含報價結構與條款）"

        # 3. Only treat short text/doc with explicit buying intent + quantity as customer inquiry
        if ext in (".txt", ".docx", ".doc") and len(text or "") <= 2500:
            inq_body_hits = sum(
                1 for k in ("請問", "请问", "詢價", "询价", "報價給我", "报价给我", "請報價", "请报价", "想買", "採購")
                if k in body_low
            )
            has_qty = bool(re.search(r"\d+\s*(?:台|臺|個|个|套|組|组|批|支|瓶|箱|份|次)", text or ""))
            if inq_body_hits >= 1 and has_qty:
                return "inquiry", "內容為客戶白話詢價與採購數量需求"

        return "ignore", "非價目表、報價範本或客戶詢價，已自動略過"

    def _classify_material_role(self, path: Path, text: str) -> tuple[str, str]:
        """Classify a dropped file using Live LLM with deterministic fallback."""
        det_role, det_reason = self._classify_material_deterministic(path, text)
        if not self.llm.is_live:
            return det_role, det_reason
        sys_p = (
            "你是報價工作台的資料篩選助手。使用者常一次投入整批資料夾，你必須只挑出報價真正需要的檔案，其餘一律略過（四選一）：\n"
            "- 'pricelist'：公司價目表／產品報價明細（Excel/CSV/Word，含品名與單價）\n"
            "- 'template'：公司報價單範本／舊報價書（Word/Excel，用來套用格式）\n"
            "- 'inquiry'：真正的客戶詢價單／採購需求（必須是客戶向我們詢價，絕不可把產品型錄、公司簡介、技術方案誤判為詢價）\n"
            "- 'ignore'：非報價必需檔案（產品型錄、規格手冊、公司簡介、發票、方案文章、無關文件），自動省去略過\n"
            '只輸出 JSON：{"role": "pricelist|template|inquiry|ignore", "reason": "15字內繁中理由"}'
        )
        usr_p = f"檔名：{path.name}\n副檔名：{path.suffix}\n前段內容：\n{(text or '')[:1500]}"
        try:
            data = self.llm.complete_json(sys_p, usr_p, max_retries=1)
            role = str(data.get("role") or "").strip().lower()
            reason = str(data.get("reason") or det_reason).strip()[:40]
            if role in ("template", "pricelist", "inquiry", "ignore"):
                if role == "template" and path.suffix.lower() not in (".docx", ".doc", ".xlsx"):
                    role = "ignore"
                return role, reason
        except Exception:
            pass
        return det_role, det_reason

    def classify_and_ingest_files(
        self,
        file_paths: List[Path | str],
        kb_service: Any = None,
    ) -> Dict[str, Any]:
        """Auto-pick only quote-needed files (pricelist, template, inquiry) and skip irrelevant files."""
        from core.file_parsers import parse_document

        results: List[Dict[str, Any]] = []
        imported_products = 0
        pricelist_replaced_this_batch = False
        template_path = ""
        inquiry_chunks: List[str] = []
        skipped_count = 0

        for raw_p in file_paths:
            p = Path(raw_p)
            if not p.exists() or not p.is_file():
                continue
            try:
                parsed = parse_document(p)
                text = parsed.text or ""
            except Exception:
                text = ""

            role, reason = self._classify_material_role(p, text)
            action_note = ""

            if role == "pricelist":
                # Backup existing products so if the new file fails to parse (0 rows), we never lose the old catalog
                prev_products = self.db.list_products(include_inactive=True) if not pricelist_replaced_this_batch else None
                if not pricelist_replaced_this_batch:
                    self.db.clear_products()
                cnt = 0
                try:
                    ext = p.suffix.lower()
                    if ext == ".csv":
                        cnt = self.import_products_csv(p)
                    elif ext == ".xlsx":
                        cnt = self.import_products_excel(p)
                    elif ext in (".docx", ".doc"):
                        cnt = self.import_products_docx(p)
                except Exception:
                    cnt = 0
                if cnt > 0:
                    pricelist_replaced_this_batch = True
                    imported_products += cnt
                    action_note = f"已覆蓋舊價目表，匯入最新 {cnt} 項"
                else:
                    if prev_products:
                        self.db.upsert_products(prev_products)
                    role = "ignore"
                    skipped_count += 1
                    action_note = "未檢出標準價目欄，已自動略過"

            elif role == "template":
                self.config.quote_template_path = str(p.resolve())
                try:
                    self.config.save_to_env()
                except Exception:
                    pass
                template_path = str(p.resolve())
                action_note = "已覆蓋設為最新公司報價單範本"

            elif role == "inquiry":
                if text.strip():
                    inquiry_chunks.append(text.strip()[:2500])
                    action_note = "已覆蓋帶入最新客戶詢價，準備自動試算"
                else:
                    role = "ignore"
                    skipped_count += 1
                    action_note = "無法提取文字內容，已自動略過"

            else:
                role = "ignore"
                skipped_count += 1
                action_note = "非報價所需，已自動略過"

            role_zh = {
                "pricelist": "價目表",
                "template": "報價單範本",
                "inquiry": "客戶詢價",
                "ignore": "已略過",
            }.get(role, "已略過")
            results.append({
                "filename": p.name,
                "path": str(p.resolve()),
                "role": role,
                "role_zh": role_zh,
                "reason": reason,
                "action": action_note,
            })

        used_parts = [
            f"{r['role_zh']}《{r['filename']}》→ {r['action']}"
            for r in results
            if r["role"] != "ignore"
        ]
        if skipped_count > 0:
            skip_note = f"（已自動略過 {skipped_count} 份非報價檔案）"
        else:
            skip_note = ""
        summary = ("｜".join(used_parts) + skip_note) if used_parts else (
            f"未檢出價目表或報價單範本{skip_note}。" if skipped_count else "未找到可處理的支援檔案。"
        )
        return {
            "items": results,
            "imported_products": imported_products,
            "template_path": template_path,
            "inquiry_text": "\n\n".join(inquiry_chunks),
            "indexed_refs": 0,
            "skipped_count": skipped_count,
            "summary": summary,
        }
