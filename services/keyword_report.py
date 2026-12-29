"""Module 3: Keyword Data Search & Report Generator (deterministic pandas analytics + LLM summary)."""

from __future__ import annotations

import gzip
import html as html_lib
import io
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlsplit, urlunsplit

import numpy as np
import pandas as pd
from jinja2 import Environment
from openpyxl import Workbook
from openpyxl.styles import Font

from core.db import WorkbenchDB
from core.file_parsers import read_text_with_fallback
from core.llm_adapter import LLMAdapter
from core.notifier import PushResult, compute_deadline_countdown, push_digest
from core.paths import get_exports_dir
from core.sanitize import clean_xml_text, is_safe_http_url
from core.web_search_adapter import WebSearchAdapter, WebSearchItem

_SCRIPT_STYLE_RE = re.compile(
    r"(?is)<(?:script|style|noscript|svg|nav|footer|header)[^>]*>.*?</(?:script|style|noscript|svg|nav|footer|header)>"
)
_HTML_COMMENT_RE = re.compile(r"(?s)<!--.*?-->")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_WS_RE = re.compile(r"\s+")


def _encode_ascii_url(url: str) -> str:
    """Percent-encode non-ASCII characters in URL path/query/fragment for urllib compatibility."""
    parts = urlsplit(url)
    path = quote(parts.path or "", safe="/:@!$&'()*+,;=-._~%")
    query = quote(parts.query or "", safe="=&/:@!$'*+,;?-._~%")
    frag = quote(parts.fragment or "", safe="-._~%")
    return urlunsplit((parts.scheme, parts.netloc, path, query, frag))


def _fetch_source_excerpt(url: str, timeout: float = 4.5, max_chars: int = 1200) -> str:
    """Safely fetch and extract plain-text body excerpt from a public web source URL."""
    clean_url = (url or "").strip()
    if not clean_url or not is_safe_http_url(clean_url):
        return ""
    try:
        req = urllib.request.Request(
            _encode_ascii_url(clean_url),
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.7",
                "Accept-Encoding": "identity",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if final_url and not is_safe_http_url(final_url):
                return ""
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype and not any(t in ctype for t in ("text/", "html", "xml", "json")):
                return ""
            raw = resp.read(180_000)
            cenc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in cenc or raw[:2] == b"\x1f\x8b":
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    return ""
        text = ""
        for enc in ("utf-8", "utf-8-sig", "cp950", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not text:
            text = raw.decode("utf-8", errors="replace")
        text = _HTML_COMMENT_RE.sub(" ", text)
        text = _SCRIPT_STYLE_RE.sub(" ", text)
        text = _HTML_TAG_RE.sub(" ", text)
        text = html_lib.unescape(text)
        text = _MULTI_WS_RE.sub(" ", text).strip()
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "…"
        return text
    except Exception:
        return ""

_JINJA_ENV = Environment(autoescape=True)

_COL_ALIASES: Dict[str, List[str]] = {
    "date": ["date", "日期", "時間", "建立日期", "交易日期", "發生日期", "填報日期", "datetime"],
    "amount": ["amount", "金額", "總金額", "總價", "銷售額", "費用", "價格", "單價", "收入", "total", "price"],
    "region": ["region", "地區", "區域", "城市", "門市", "分公司", "區域別", "area", "location"],
    "product_line": ["product_line", "產品線", "產品", "品項", "類別", "分類", "類型", "category", "product"],
    "source_type": ["source_type", "來源", "資料來源", "來源類型", "管道", "source", "channel"],
}


def _resolve_column(columns: List[str], logical_key: str, override: Optional[str] = None) -> Optional[str]:
    if override and override in columns:
        return override
    lower_map = {str(c).strip().lower(): c for c in columns}
    for alias in _COL_ALIASES.get(logical_key, [logical_key]):
        if alias.lower() in lower_map:
            return lower_map[alias.lower()]
    # Substring fallback for headers like '金額(HKD)' or '交易日期'
    for alias in _COL_ALIASES.get(logical_key, []):
        if len(alias) >= 2:
            for c in columns:
                if alias.lower() in str(c).strip().lower():
                    return c
    return None


REPORT_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<title>關鍵詞數據搜查報表</title>
<style>
  body { font-family: "Microsoft JhengHei", "PingFang TC", sans-serif; color: #222; margin: 28px; }
  h1 { font-size: 21px; border-bottom: 2px solid #2b4c7e; padding-bottom: 6px; }
  h2 { font-size: 16px; margin-top: 22px; color: #2b4c7e; }
  .kpi-row { display: flex; gap: 14px; flex-wrap: wrap; margin: 14px 0; }
  .kpi { border: 1px solid #cbd5e1; background: #f8fafc; padding: 10px 14px; min-width: 150px; }
  .kpi .lbl { font-size: 12px; color: #555; }
  .kpi .val { font-size: 18px; font-weight: bold; margin-top: 4px; }
  .summary { background: #f4f7fb; border-left: 4px solid #2b4c7e; padding: 12px 14px; white-space: pre-wrap; }
  .warn { background: #fff8e1; border-left: 4px solid #d97706; padding: 10px 14px; margin-top: 12px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
  th, td { border: 1px solid #cbd5e1; padding: 6px 8px; text-align: left; }
  th { background: #eef2f7; }
  .num { text-align: right; }
</style>
</head>
<body>
  <h1>關鍵詞數據搜查與統計報表</h1>
  <div>產生時間：{{ report.generated_at }} ｜ 關鍵詞：{{ report.keywords | join("、") or "（全部）" }} ｜ 日期區間：{{ report.start_date or "不限" }} ～ {{ report.end_date or "不限" }} ｜ 資料來源：{{ report.source_filter or "全部" }}</div>

  <div class="kpi-row">
    <div class="kpi"><div class="lbl">原始總筆數</div><div class="val">{{ report.total_raw_rows }}</div></div>
    <div class="kpi"><div class="lbl">偵測重複列數</div><div class="val">{{ report.duplicate_rows }}</div></div>
    <div class="kpi"><div class="lbl">命中筆數</div><div class="val">{{ report.matched_rows }}</div></div>
    {% if report.search_mode == "web" %}
    <div class="kpi"><div class="lbl">來源媒體／網站數</div><div class="val">{{ report.by_region | length }}</div></div>
    <div class="kpi"><div class="lbl">連線狀態</div><div class="val">{{ "聯網外網搜尋" if report.online_enabled else "離線模式" }}</div></div>
    {% else %}
    <div class="kpi"><div class="lbl">命中金額加總</div><div class="val">{{ "%.2f"|format(report.amount_sum) }}</div></div>
    <div class="kpi"><div class="lbl">命中平均金額</div><div class="val">{{ "%.2f"|format(report.amount_avg) }}</div></div>
    {% endif %}
  </div>

  <div class="warn">
    <strong>資料品質與缺漏欄位標註：</strong>
    去重模式：{{ "已移除重複列" if report.deduplicate else "保留重複列" }}（原始偵測重複 {{ report.duplicate_rows }} 筆）。
    {% if report.missing_field_counts %}
      各欄位缺漏筆數：
      {% for k, v in report.missing_field_counts.items() %}{{ k }}={{ v }}筆{% if not loop.last %}、{% endif %}{% endfor %}
    {% else %}
      無缺失欄位。
    {% endif %}
  </div>

  <h2>AI 精簡理解報告</h2>
  <div class="summary" style="background: #f7fee7; border-left: 4px solid #65a30d; line-height: 1.75;">{{ report.ai_executive_report or report.narrative_summary }}</div>

  <h2>月份趨勢統計</h2>
  <table>
    <thead><tr><th>月份</th><th class="num">筆數</th>{% if report.search_mode != "web" %}<th class="num">金額加總</th>{% endif %}</tr></thead>
    <tbody>
      {% for row in report.monthly_trend %}
      <tr><td>{{ row.month }}</td><td class="num">{{ row.count }}</td>{% if report.search_mode != "web" %}<td class="num">{{ "%.2f"|format(row.amount_sum) }}</td>{% endif %}</tr>
      {% endfor %}
    </tbody>
  </table>

  <h2>{{ "來源網站分布" if report.search_mode == "web" else "區域分組統計" }}</h2>
  <table>
    <thead><tr><th>{{ "來源網站" if report.search_mode == "web" else "區域" }}</th><th class="num">筆數</th>{% if report.search_mode != "web" %}<th class="num">金額加總</th>{% endif %}</tr></thead>
    <tbody>
      {% for row in report.by_region %}
      <tr><td>{{ row.group }}</td><td class="num">{{ row.count }}</td>{% if report.search_mode != "web" %}<td class="num">{{ "%.2f"|format(row.amount_sum) }}</td>{% endif %}</tr>
      {% endfor %}
    </tbody>
  </table>

  {% if report.search_mode == "web" and report.matched_records %}
  <h2>外網搜尋整理清單（附原始連結）</h2>
  <table>
    <thead><tr><th>日期</th><th>來源</th><th>標題與摘要</th><th>連結</th></tr></thead>
    <tbody>
      {% for rec in report.matched_records %}
      <tr>
        <td>{{ rec.date }}</td>
        <td>{{ rec.source }}</td>
        <td><strong>{{ rec.title }}</strong><br/>{{ rec.snippet }}</td>
        <td>{% if rec.url and (rec.url.startswith('http://') or rec.url.startswith('https://')) %}<a href="{{ rec.url }}" target="_blank" rel="noopener noreferrer">開啟原文</a>{% endif %}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% else %}
  <h2>產品線分組統計</h2>
  <table>
    <thead><tr><th>產品線</th><th class="num">筆數</th><th class="num">金額加總</th></tr></thead>
    <tbody>
      {% for row in report.by_product_line %}
      <tr><td>{{ row.group }}</td><td class="num">{{ row.count }}</td><td class="num">{{ "%.2f"|format(row.amount_sum) }}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}
</body>
</html>
"""


@dataclass
class KeywordReportResult:
    generated_at: str
    keywords: List[str]
    start_date: str
    end_date: str
    source_filter: str
    deduplicate: bool
    total_raw_rows: int
    duplicate_rows: int
    matched_rows: int
    amount_sum: float
    amount_avg: float
    missing_field_counts: Dict[str, int] = field(default_factory=dict)
    monthly_trend: List[Dict[str, Any]] = field(default_factory=list)
    by_region: List[Dict[str, Any]] = field(default_factory=list)
    by_product_line: List[Dict[str, Any]] = field(default_factory=list)
    matched_records: List[Dict[str, Any]] = field(default_factory=list)
    narrative_summary: str = ""
    ai_executive_report: str = ""
    search_mode: str = "local"  # "web" | "local"
    online_enabled: bool = False
    warnings: List[str] = field(default_factory=list)
    export_xlsx_path: str = ""
    export_html_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class KeywordReportService:
    """Deterministic pandas data search, aggregation, and Excel/HTML reporting."""

    def __init__(
        self,
        llm: LLMAdapter,
        db: Optional[WorkbenchDB] = None,
        web_search: Optional[WebSearchAdapter] = None,
    ) -> None:
        self.llm = llm
        self.db = db
        self.web_search = web_search or WebSearchAdapter()

    def search_web_and_aggregate(
        self,
        keywords: List[str],
        online_enabled: bool = True,
        start_date: str = "",
        end_date: str = "",
        channel_filter: str = "全部",
        max_results: int = 25,
        deduplicate: bool = True,
        target_sites: Optional[List[str]] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> KeywordReportResult:
        """Search external web sources (tenders, daily news, videos), deduplicate, score, and summarize."""
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消外網搜尋")
        clean_kws = [k.strip() for k in keywords if k and k.strip()]
        if progress_cb:
            progress_cb(
                1,
                3,
                "正在聯網搜尋政府標書、日報與行業資訊…" if online_enabled else "目前為離線模式，略過外網連線…",
            )

        raw_items, warnings = self.web_search.search(
            clean_kws,
            online_enabled=online_enabled,
            channel_filter=channel_filter,
            max_results=max_results,
            target_sites=target_sites,
        )
        total_raw = len(raw_items)

        # Always count duplicates accurately (even when deduplicate=False) and never collide empty titles
        seen_titles = set()
        seen_urls = set()
        unique_items: List[WebSearchItem] = []
        dup_count = 0
        for it in raw_items:
            t_norm = it.title.strip().lower()
            u_norm = it.url.strip().lower()
            is_dup = (bool(t_norm) and t_norm in seen_titles) or (bool(u_norm) and u_norm in seen_urls)
            if is_dup:
                dup_count += 1
                if deduplicate:
                    continue
            if t_norm:
                seen_titles.add(t_norm)
            if u_norm:
                seen_urls.add(u_norm)
            unique_items.append(it)

        # Optional date filtering
        filtered: List[WebSearchItem] = []
        for it in unique_items:
            d = it.published_date.strip()
            if start_date.strip() and d and d < start_date.strip():
                continue
            if end_date.strip() and d and d > end_date.strip():
                continue
            filtered.append(it)

        if progress_cb:
            progress_cb(2, 3, "正在統計外網來源分布與時間趨勢…")

        missing_counts: Dict[str, int] = {}
        miss_date = sum(1 for it in filtered if not it.published_date.strip())
        miss_snip = sum(1 for it in filtered if not it.snippet.strip())
        if miss_date:
            missing_counts["發布日期"] = miss_date
        if miss_snip:
            missing_counts["內容摘要"] = miss_snip

        # Monthly trend
        month_counter: Dict[str, int] = {}
        source_counter: Dict[str, int] = {}
        channel_counter: Dict[str, int] = {}
        for it in filtered:
            m = it.published_date[:7] if len(it.published_date) >= 7 else "日期未標註"
            month_counter[m] = month_counter.get(m, 0) + 1
            src = it.source or "未標註來源"
            source_counter[src] = source_counter.get(src, 0) + 1
            ch = it.channel or "其他"
            channel_counter[ch] = channel_counter.get(ch, 0) + 1

        monthly_trend = [
            {"month": m, "count": cnt, "amount_sum": 0.0}
            for m, cnt in sorted(month_counter.items())
        ]
        by_source = [
            {"group": g, "count": cnt, "amount_sum": 0.0}
            for g, cnt in sorted(source_counter.items(), key=lambda x: x[1], reverse=True)
        ]
        by_channel = [
            {"group": g, "count": cnt, "amount_sum": 0.0}
            for g, cnt in sorted(channel_counter.items(), key=lambda x: x[1], reverse=True)
        ]
        # Sort web items by relevance_score descending, then published_date descending
        filtered.sort(key=lambda it: (it.relevance_score, it.published_date), reverse=True)
        records = [
            {
                "date": it.published_date or "未標註",
                "source": it.source,
                "channel": it.item_type or it.channel,
                "item_type": it.item_type or it.channel,
                "relevance_score": it.relevance_score,
                "deadline": it.deadline,
                "recommended_action": it.recommended_action,
                "title": it.title,
                "snippet": it.snippet,
                "url": it.url,
            }
            for it in filtered
        ]

        if progress_cb:
            progress_cb(3, 3, "正在整理外網搜查重點摘要…")

        result = KeywordReportResult(
            generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            keywords=clean_kws,
            start_date=start_date.strip(),
            end_date=end_date.strip(),
            source_filter=channel_filter or "全部",
            deduplicate=deduplicate,
            total_raw_rows=total_raw,
            duplicate_rows=dup_count,
            matched_rows=len(filtered),
            amount_sum=0.0,
            amount_avg=0.0,
            missing_field_counts=missing_counts,
            monthly_trend=monthly_trend,
            by_region=by_source,
            by_product_line=by_channel,
            matched_records=records,
            search_mode="web",
            online_enabled=online_enabled,
            warnings=warnings,
        )
        result.narrative_summary = self._generate_web_summary(result)
        return result

    def _generate_web_summary(self, res: KeywordReportResult) -> str:
        if not res.online_enabled:
            return "目前「聯網搜尋」開關已關閉，未連線外網。若要搜尋外網公開新聞與產業資訊，請先打開上方「允許聯網搜尋」開關。"
        if res.matched_rows == 0:
            warn_txt = "；".join(res.warnings) if res.warnings else "可嘗試換用較簡短或常見的關鍵詞。"
            return f"針對關鍵詞「{'、'.join(res.keywords)}」目前未搜尋到符合條件的外網公開資訊。{warn_txt}"

        top_sources = "、".join(f"{r['group']}({r['count']}篇)" for r in res.by_region[:4])
        headlines = "\n".join(
            f"• [{r['date']}｜{r['source']}] {r['title']}" for r in res.matched_records[:5]
        )
        fallback = (
            f"本次聯網針對「{'、'.join(res.keywords)}」共蒐集 {res.total_raw_rows} 筆外網公開資料，"
            f"去重與條件篩選後整理出 {res.matched_rows} 篇有效資訊（涵蓋 {len(res.by_region)} 個來源網站）。\n"
            f"主要資訊來源：{top_sources}。\n\n重點標題摘錄：\n{headlines}"
        )
        if self.llm.is_live or self.llm._raw_caller is not None:
            sys_prompt = (
                "你是企業情報與外網資料整理專員。請嚴格根據以下外網搜尋到的真實標題、日期與來源，"
                "用繁體中文撰寫 4～6 句重點整理（包含主要趨勢、代表性事件或產品資訊），嚴禁編造清單以外的內容。"
            )
            usr_prompt = (
                f"搜尋關鍵詞：{res.keywords}\n"
                f"有效篇數：{res.matched_rows} 篇，主要來源：{top_sources}\n"
                f"搜尋結果摘錄：\n"
                + "\n".join(
                    f"- ({r['date']} / {r['source']}) {r['title']}：{r['snippet'][:120]}"
                    for r in res.matched_records[:12]
                )
            )
            try:
                return self.llm.complete_text(sys_prompt, usr_prompt, max_tokens=650)
            except Exception:
                return fallback
        return fallback

    def load_dataframe(self, file_path: Path | str) -> pd.DataFrame:
        p = Path(file_path)
        if p.suffix.lower() in {".xlsx", ".xls"}:
            df = pd.read_excel(p)
        else:
            raw_text = read_text_with_fallback(p)
            if not raw_text.strip():
                return pd.DataFrame()
            try:
                df = pd.read_csv(io.StringIO(raw_text))
            except pd.errors.EmptyDataError:
                return pd.DataFrame()
            except pd.errors.ParserError:
                try:
                    df = pd.read_csv(io.StringIO(raw_text), on_bad_lines="skip")
                except Exception:
                    df = pd.read_csv(io.StringIO(raw_text), engine="python", on_bad_lines="skip")

        # Stringify and deduplicate column names (prevents int 1 + str '1' colliding into a DataFrame on df[col])
        dedup_cols: List[str] = []
        seen: Dict[str, int] = {}
        for c in df.columns:
            base = str(c)
            if base in seen:
                seen[base] += 1
                dedup_cols.append(f"{base}_{seen[base]}")
            else:
                seen[base] = 0
                dedup_cols.append(base)
        df.columns = dedup_cols
        return df

    def search_and_aggregate(
        self,
        file_path: Path | str,
        keywords: List[str],
        start_date: str = "",
        end_date: str = "",
        source_filter: str = "",
        deduplicate: bool = True,
        match_mode: str = "any",  # "any" | "all"
        col_map: Optional[Dict[str, str]] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> KeywordReportResult:
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消數據搜查")
        if progress_cb:
            progress_cb(1, 3, "正在讀取數據檔案並檢查重複與缺失欄位…")

        df_raw = self.load_dataframe(file_path)
        total_raw_rows = int(len(df_raw))
        duplicate_rows = int(df_raw.duplicated().sum())

        df = df_raw.drop_duplicates().copy() if deduplicate else df_raw.copy()
        cols_list = [str(c) for c in df.columns]
        cmap = col_map or {}
        date_col = _resolve_column(cols_list, "date", cmap.get("date"))
        amount_col = _resolve_column(cols_list, "amount", cmap.get("amount"))
        region_col = _resolve_column(cols_list, "region", cmap.get("region"))
        product_col = _resolve_column(cols_list, "product_line", cmap.get("product_line"))
        source_col = _resolve_column(cols_list, "source_type", cmap.get("source_type"))

        # Normalize expected columns gracefully (supports both English and Chinese headers, and tz-aware ISO timestamps)
        if date_col and date_col in df.columns:
            parsed_dt = pd.to_datetime(df[date_col], errors="coerce")
            if getattr(parsed_dt.dt, "tz", None) is not None:
                parsed_dt = parsed_dt.dt.tz_convert("UTC").dt.tz_localize(None)
            elif parsed_dt.dtype == object:
                parsed_dt = pd.to_datetime(df[date_col], errors="coerce", utc=True).dt.tz_localize(None)
            df["_parsed_date"] = parsed_dt
        else:
            df["_parsed_date"] = pd.NaT

        if amount_col and amount_col in df.columns:
            # Strip currency prefixes/symbols (HKD, NT$, MOP, RMB, USD, $, ¥, commas) before parsing
            cleaned_amt = (
                df[amount_col]
                .astype(str)
                .str.replace(r"(?i)\b(?:HKD|MOP|TWD|NTD|RMB|CNY|USD|EUR|GBP|JPY)\b", "", regex=True)
                .str.replace(r"(?i)(?:NT\$|HK\$|US\$|MOP\$|CN¥|RM|[$,¥€£元\s])", "", regex=True)
                .str.strip()
            )
            num_series = pd.to_numeric(cleaned_amt, errors="coerce")
            # Reject inf / -inf so literal 'inf' values never poison totals or averages
            df["_amount_num"] = num_series.replace([np.inf, -np.inf], np.nan)
        else:
            df["_amount_num"] = 0.0

        # Filter by source_type if provided
        src_clean = (source_filter or "").strip()
        if src_clean and src_clean != "全部" and source_col and source_col in df.columns:
            src_alias_map = {
                "sales": {"sales", "銷售", "銷售紀錄"},
                "support": {"support", "客訴", "客訴服務"},
                "log": {"log", "日誌", "系統日誌"},
            }
            accepted = src_alias_map.get(src_clean.lower(), {src_clean.lower()})
            df = df[df[source_col].astype(str).str.strip().str.lower().isin(accepted)]

        # Filter by date range if provided (date-only end_date covers the entire end day up to 23:59:59.999999)
        if start_date.strip():
            sd = pd.to_datetime(start_date.strip(), errors="coerce")
            if pd.notna(sd):
                if getattr(sd, "tzinfo", None) is not None:
                    sd = sd.tz_convert("UTC").tz_localize(None)
                df = df[df["_parsed_date"] >= sd]
        if end_date.strip():
            raw_end = end_date.strip()
            ed = pd.to_datetime(raw_end, errors="coerce")
            if pd.notna(ed):
                if getattr(ed, "tzinfo", None) is not None:
                    ed = ed.tz_convert("UTC").tz_localize(None)
                if len(raw_end) <= 10 and ed.hour == 0 and ed.minute == 0 and ed.second == 0:
                    ed = ed + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
                df = df[df["_parsed_date"] <= ed]

        # Filter by keywords across all text columns
        clean_kws = [k.strip() for k in keywords if k and k.strip()]
        if clean_kws and not df.empty:
            text_cols = [c for c in df.columns if not c.startswith("_")]
            joined = (
                df[text_cols]
                .astype(object)
                .fillna("")
                .astype(str)
                .agg(" ".join, axis=1)
                .str.lower()
            )
            if match_mode == "all":
                mask = pd.Series(True, index=df.index)
                for kw in clean_kws:
                    mask &= joined.str.contains(kw.lower(), regex=False)
            else:
                mask = pd.Series(False, index=df.index)
                for kw in clean_kws:
                    mask |= joined.str.contains(kw.lower(), regex=False)
            df = df[mask]

        if progress_cb:
            progress_cb(2, 3, "正在以確定性程式計算趨勢與分組統計…")

        # Missing counts on matched dataset (excluding internal helper cols)
        public_cols = [c for c in df.columns if not c.startswith("_")]
        missing_counts: Dict[str, int] = {}
        for c in public_cols:
            na_cnt = int(df[c].apply(lambda v: pd.isna(v) or str(v).strip() == "").sum())
            if na_cnt > 0:
                missing_counts[c] = na_cnt

        matched_rows = int(len(df))
        valid_amounts = df["_amount_num"].dropna()
        amount_sum = round(float(valid_amounts.sum()), 2) if len(valid_amounts) else 0.0
        amount_avg = round(float(valid_amounts.mean()), 2) if len(valid_amounts) else 0.0

        # Monthly trend
        monthly_trend: List[Dict[str, Any]] = []
        if matched_rows > 0:
            df["_month"] = df["_parsed_date"].dt.strftime("%Y-%m").fillna("日期缺漏")
            grp = (
                df.groupby("_month", dropna=False)
                .agg(count=("_month", "size"), amount_sum=("_amount_num", "sum"))
                .reset_index()
                .sort_values("_month")
            )
            for _, r in grp.iterrows():
                monthly_trend.append(
                    {
                        "month": str(r["_month"]),
                        "count": int(r["count"]),
                        "amount_sum": round(float(r["amount_sum"] if pd.notna(r["amount_sum"]) else 0.0), 2),
                    }
                )

        def _group_stats(col_name: str) -> List[Dict[str, Any]]:
            if matched_rows == 0 or col_name not in df.columns:
                return []
            series = df[col_name].apply(
                lambda v: "（未填寫）" if pd.isna(v) or str(v).strip() == "" else str(v).strip()
            )
            tmp = pd.DataFrame({"grp": series, "amt": df["_amount_num"].fillna(0.0)})
            g = (
                tmp.groupby("grp")
                .agg(count=("grp", "size"), amount_sum=("amt", "sum"))
                .reset_index()
                .sort_values(["amount_sum", "count"], ascending=[False, False])
            )
            return [
                {
                    "group": str(r["grp"]),
                    "count": int(r["count"]),
                    "amount_sum": round(float(r["amount_sum"]), 2),
                }
                for _, r in g.iterrows()
            ]

        by_region = _group_stats(region_col) if region_col else []
        by_product_line = _group_stats(product_col) if product_col else []

        records = df[public_cols].astype(object).fillna("").to_dict(orient="records")

        if progress_cb:
            progress_cb(3, 3, "正在產生管理摘要…")

        result = KeywordReportResult(
            generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            keywords=clean_kws,
            start_date=start_date.strip(),
            end_date=end_date.strip(),
            source_filter=src_clean or "全部",
            deduplicate=deduplicate,
            total_raw_rows=total_raw_rows,
            duplicate_rows=duplicate_rows,
            matched_rows=matched_rows,
            amount_sum=amount_sum,
            amount_avg=amount_avg,
            missing_field_counts=missing_counts,
            monthly_trend=monthly_trend,
            by_region=by_region,
            by_product_line=by_product_line,
            matched_records=records,
        )
        result.narrative_summary = self._generate_summary(result)
        return result

    def _generate_summary(self, res: KeywordReportResult) -> str:
        fallback_lines = [
            f"本次針對關鍵詞「{'、'.join(res.keywords) or '全部'}」共篩選出 {res.matched_rows} 筆紀錄（原始資料 {res.total_raw_rows} 筆，偵測重複 {res.duplicate_rows} 筆）。",
            f"命中紀錄金額加總為 {res.amount_sum:,.2f}，平均每筆 {res.amount_avg:,.2f}。",
        ]
        if res.by_region:
            top_r = res.by_region[0]
            fallback_lines.append(
                f"區域表現最高為「{top_r['group']}」（{top_r['count']} 筆，金額 {top_r['amount_sum']:,.2f}）。"
            )
        if res.by_product_line:
            top_p = res.by_product_line[0]
            fallback_lines.append(
                f"產品線表現最高為「{top_p['group']}」（{top_p['count']} 筆，金額 {top_p['amount_sum']:,.2f}）。"
            )
        if res.missing_field_counts:
            zh_map = {
                "record_id": "單號",
                "date": "日期",
                "region": "地區",
                "product_line": "產品線",
                "source_type": "來源",
                "amount": "金額",
                "description": "內容說明",
            }
            miss_str = "、".join(
                f"{zh_map.get(k, k)}({v}筆)" for k, v in res.missing_field_counts.items()
            )
            fallback_lines.append(f"資料品質提醒：發現缺漏欄位 {miss_str}，建議補齊後再行對外彙報。")
        fallback = "\n".join(fallback_lines)

        if self.llm.is_live or self.llm._raw_caller is not None:
            sys_prompt = (
                "你是企業營運數據分析助手。請嚴格依據程式計算出的統計數據撰寫 3～5 句繁體中文摘要，"
                "不可自行重算或改寫任何數字，並務必提及資料缺漏或重複筆數提醒。"
            )
            sample_rows = res.matched_records[:5]
            usr_prompt = (
                f"關鍵詞：{res.keywords}\n"
                f"原始筆數：{res.total_raw_rows}，重複筆數：{res.duplicate_rows}，命中筆數：{res.matched_rows}\n"
                f"命中金額加總：{res.amount_sum}，平均金額：{res.amount_avg}\n"
                f"缺漏欄位：{res.missing_field_counts}\n"
                f"月份趨勢：{res.monthly_trend}\n"
                f"區域統計：{res.by_region}\n"
                f"產品線統計：{res.by_product_line}\n"
                f"抽樣原文（最多5筆）：{sample_rows}"
            )
            try:
                return self.llm.complete_text(sys_prompt, usr_prompt, max_tokens=500)
            except Exception:
                return fallback
        return fallback

    def synthesize_concise_report(
        self,
        report: KeywordReportResult,
        *,
        fetch_source_pages: bool = True,
        max_pages: int = 5,
        page_fetcher: Optional[Callable[[str], str]] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> str:
        """Read top source contents and synthesize a concise executive report via AI (with deterministic fallback)."""
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消精簡報告整理")
        if progress_cb:
            progress_cb(1, 3, "正在讀取來源內容重點…")

        kw_str = "、".join(report.keywords) or "全部"
        records = [r for r in (report.matched_records or []) if isinstance(r, dict)]
        use_llm = bool(self.llm.is_live or self.llm._raw_caller is not None)

        if report.search_mode == "web":
            if not records:
                concise = (
                    f"## 一、核心結論\n"
                    f"本次針對「{kw_str}」未檢索到有效的外網公開來源，建議放寬關鍵詞或調整日期範圍後重新搜尋。"
                )
                report.ai_executive_report = concise
                return concise

            top_recs = records[: max(1, min(len(records), 10))]
            page_excerpts: Dict[str, str] = {}
            should_fetch = bool(
                fetch_source_pages
                and report.online_enabled
                and (page_fetcher is not None or use_llm)
            )
            if should_fetch:
                urls_to_fetch: List[str] = []
                for rec in top_recs:
                    u = str(rec.get("url") or "").strip()
                    if u and u not in urls_to_fetch and is_safe_http_url(u):
                        urls_to_fetch.append(u)
                    if len(urls_to_fetch) >= max_pages:
                        break
                if urls_to_fetch:
                    fetcher = page_fetcher or _fetch_source_excerpt
                    with ThreadPoolExecutor(max_workers=min(5, len(urls_to_fetch))) as pool:
                        fut_map = {pool.submit(fetcher, u): u for u in urls_to_fetch}
                        for fut in as_completed(fut_map):
                            u = fut_map[fut]
                            try:
                                txt = (fut.result() or "").strip()
                                if txt:
                                    page_excerpts[u] = txt
                            except Exception:
                                pass

            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消精簡報告整理")
            if progress_cb:
                progress_cb(2, 3, "AI 正在深度理解來源並撰寫精簡報告…")

            source_blocks: List[str] = []
            for idx, rec in enumerate(top_recs, start=1):
                u = str(rec.get("url") or "").strip()
                dl = str(rec.get("deadline") or "").strip()
                cd = compute_deadline_countdown(dl) if dl else ""
                dl_info = f"｜截標：{dl}（{cd}）" if dl and cd else (f"｜截標：{dl}" if dl else "")
                excerpt = page_excerpts.get(u, "")
                block = (
                    f"[{idx}] 類型：{rec.get('item_type') or rec.get('channel') or '情報'}｜"
                    f"來源：{rec.get('source') or '未知'}｜日期：{rec.get('date') or '未標註'}｜"
                    f"相關度：{rec.get('relevance_score', 0)}分{dl_info}\n"
                    f"標題：{rec.get('title') or ''}\n"
                    f"搜尋摘要：{rec.get('snippet') or '（無）'}\n"
                    f"網址：{u or '（無）'}"
                )
                if excerpt:
                    block += f"\n原文內容摘錄：{excerpt[:900]}"
                source_blocks.append(block)

            # Deterministic concise fallback (always structured and immediately readable)
            tenders = [
                r for r in top_recs
                if (r.get("item_type") == "公開標書" or r.get("channel") == "公開標書")
            ]
            top_sources = "、".join(f"{r['group']}({r['count']})" for r in report.by_region[:4])
            fb_lines = [
                "## 一、核心結論",
                f"本次針對「{kw_str}」共整理出 {report.matched_rows} 筆有效來源（涵蓋 {len(report.by_region)} 個網站：{top_sources or '多來源'}），其中包含 {len(tenders)} 筆標書／招標項目"
                + (f"，並已深度讀取 {len(page_excerpts)} 篇來源內文。" if page_excerpts else "。"),
                "",
                "## 二、重點項目精選",
            ]
            for idx, rec in enumerate(top_recs[:5], start=1):
                dl = str(rec.get("deadline") or "").strip()
                cd = compute_deadline_countdown(dl) if dl else ""
                dl_str = f"｜截標 {dl}（{cd}）" if dl and cd else (f"｜截標 {dl}" if dl else "")
                snip = str(rec.get("snippet") or "").strip()
                u = str(rec.get("url") or "").strip()
                body_hint = page_excerpts.get(u, "")[:140] or snip[:140]
                fb_lines.append(
                    f"{idx}. **[{rec.get('source') or '來源'}｜相關度 {rec.get('relevance_score', 0)} 分{dl_str}]** {rec.get('title') or ''}"
                )
                if body_hint:
                    fb_lines.append(f"   - 內容重點：{body_hint}")
            fb_lines.extend([
                "",
                "## 三、建議行動",
                f"- 優先審閱相關度最高的前 {min(3, len(top_recs))} 筆來源原文，確認截標時間與投標資格條件。",
                "- 若需與團隊確認是否跟進，可直接轉發本簡報網頁版或勾選主管審核批示欄。",
            ])
            fallback = "\n".join(fb_lines)

            if use_llm:
                sys_prompt = (
                    "你是資深企業情報與招標分析顧問。請仔細閱讀以下搜尋到的標書與行業情報來源（包含實際抓取的原文內容摘錄），"
                    "為忙碌的主管撰寫一份「1 分鐘讀完的精簡報告」（繁體中文 Markdown）。\n"
                    "固定輸出三個小節：\n"
                    "## 一、核心結論\n（用 2～3 句話直接點出本次最重要的商機、標案或行業動向）\n"
                    "## 二、重點項目精選\n（依重要度條列 3～6 筆最關鍵項目，每筆精簡寫出：單位/來源、核心內容與要求、截標日或時程）\n"
                    "## 三、機會與建議行動\n（條列 2～4 點具體下一步建議，指出最應優先跟進的項目與需注意的時限或風險）\n"
                    "規則：嚴格依據提供的來源內容，絕不編造數字、預算或截標日期；語氣俐落、去除廢話。"
                )
                usr_prompt = (
                    f"監控關鍵詞：{kw_str}\n"
                    f"共篩選有效來源：{report.matched_rows} 筆（深度讀取內文 {len(page_excerpts)} 篇）\n\n"
                    + "\n\n---\n\n".join(source_blocks)
                )
                try:
                    concise = (self.llm.complete_text(sys_prompt, usr_prompt, max_tokens=1100) or "").strip()
                    if concise:
                        report.ai_executive_report = concise
                        return concise
                except Exception:
                    pass

            report.ai_executive_report = fallback
            return fallback

        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消精簡報告整理")
        # Local CSV/Excel mode
        if progress_cb:
            progress_cb(2, 3, "AI 正在整理本地數據精簡報告…")
        fallback_local = (
            f"## 一、核心結論\n{report.narrative_summary or '已完成本地數據統計整理。'}\n\n"
            f"## 二、關鍵數據指標\n"
            f"- 有效命中：{report.matched_rows} 筆（原始 {report.total_raw_rows} 筆，重複 {report.duplicate_rows} 筆）\n"
            f"- 金額總計：{report.amount_sum:,.2f}（平均 {report.amount_avg:,.2f}）\n\n"
            f"## 三、建議行動\n"
            f"- 核對缺漏欄位並聚焦金額與筆數最高的區域／產品線進行追蹤。"
        )
        if use_llm:
            sys_prompt = (
                "你是企業營運分析顧問。請依據程式算出的統計數據撰寫一份精簡的繁體中文 Markdown 報告，"
                "分為「## 一、核心結論」「## 二、關鍵發現」「## 三、建議行動」三節，嚴禁改寫任何統計數字。"
            )
            usr_prompt = (
                f"關鍵詞：{kw_str}\n原始筆數：{report.total_raw_rows}，命中：{report.matched_rows}，重複：{report.duplicate_rows}\n"
                f"金額加總：{report.amount_sum}，平均：{report.amount_avg}\n"
                f"月份趨勢：{report.monthly_trend[:12]}\n區域統計：{report.by_region[:8]}\n產品線：{report.by_product_line[:8]}\n"
                f"缺漏欄位：{report.missing_field_counts}\n"
            )
            try:
                concise = (self.llm.complete_text(sys_prompt, usr_prompt, max_tokens=800) or "").strip()
                if concise:
                    report.ai_executive_report = concise
                    return concise
            except Exception:
                pass
        report.ai_executive_report = fallback_local
        return fallback_local

    def export_report(
        self,
        report: KeywordReportResult,
        output_dir: Optional[Path] = None,
        *,
        synthesize_ai: bool = True,
        fetch_source_pages: bool = True,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> tuple[Path, Path]:
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消匯出簡報")
        if synthesize_ai and not report.ai_executive_report:
            self.synthesize_concise_report(
                report,
                fetch_source_pages=fetch_source_pages,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        if progress_cb:
            progress_cb(3, 3, "正在產出網頁版精簡報告與 Excel 報表…")

        out_dir = Path(output_dir) if output_dir else get_exports_dir("keyword_reports")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        xlsx_path = out_dir / f"keyword_report_{stamp}.xlsx"
        html_path = out_dir / f"keyword_report_{stamp}.html"
        idx = 1
        while xlsx_path.exists() or html_path.exists():
            xlsx_path = out_dir / f"keyword_report_{stamp}_{idx:02d}.xlsx"
            html_path = out_dir / f"keyword_report_{stamp}_{idx:02d}.html"
            idx += 1

        html = _JINJA_ENV.from_string(REPORT_HTML_TEMPLATE).render(report=report)
        html_path.write_text(html, encoding="utf-8")

        wb = Workbook()
        ws_sum = wb.active
        ws_sum.title = "報表總覽"
        ws_sum.append(["項目", "數值"])
        ws_sum["A1"].font = Font(bold=True)
        ws_sum["B1"].font = Font(bold=True)
        ws_sum.append(["產生時間", clean_xml_text(report.generated_at)])
        ws_sum.append(["關鍵詞", clean_xml_text("、".join(report.keywords) or "全部")])
        ws_sum.append(["日期區間", clean_xml_text(f"{report.start_date or '不限'} ~ {report.end_date or '不限'}")])
        ws_sum.append(["資料來源", clean_xml_text(report.source_filter)])
        ws_sum.append(["原始總筆數", report.total_raw_rows])
        ws_sum.append(["偵測重複列數", report.duplicate_rows])
        ws_sum.append(["命中筆數", report.matched_rows])
        if report.search_mode == "web":
            ws_sum.append(["來源媒體／網站數", len(report.by_region)])
            ws_sum.append(["連線狀態", "聯網外網搜尋" if report.online_enabled else "離線模式"])
        else:
            ws_sum.append(["命中金額加總", report.amount_sum])
            ws_sum.append(["命中平均金額", report.amount_avg])
        ws_sum.append(["缺漏欄位統計", clean_xml_text(str(report.missing_field_counts))])
        ws_sum.append(["AI 精簡報告", clean_xml_text(report.ai_executive_report or report.narrative_summary)])

        ws_m = wb.create_sheet("月份趨勢")
        if report.search_mode == "web":
            ws_m.append(["月份", "篇數"])
            for r in report.monthly_trend:
                ws_m.append([clean_xml_text(r["month"]), r["count"]])
        else:
            ws_m.append(["月份", "筆數", "金額加總"])
            for r in report.monthly_trend:
                ws_m.append([clean_xml_text(r["month"]), r["count"], r["amount_sum"]])

        ws_g = wb.create_sheet("分組統計")
        if report.search_mode == "web":
            ws_g.append(["維度", "分組", "篇數"])
            for r in report.by_region:
                ws_g.append(["來源網站", clean_xml_text(r["group"]), r["count"]])
            for r in report.by_product_line:
                ws_g.append(["資訊類型", clean_xml_text(r["group"]), r["count"]])
        else:
            ws_g.append(["維度", "分組", "筆數", "金額加總"])
            for r in report.by_region:
                ws_g.append(["區域", clean_xml_text(r["group"]), r["count"], r["amount_sum"]])
            for r in report.by_product_line:
                ws_g.append(["產品線", clean_xml_text(r["group"]), r["count"], r["amount_sum"]])

        ws_rec = wb.create_sheet("命中明細")
        if report.matched_records:
            cols = list(report.matched_records[0].keys())
            ws_rec.append([clean_xml_text(c) for c in cols])
            for rec in report.matched_records:
                ws_rec.append([clean_xml_text(rec.get(c, "")) for c in cols])

        wb.save(xlsx_path)

        report.export_xlsx_path = str(xlsx_path.resolve())
        report.export_html_path = str(html_path.resolve())

        if self.db:
            self.db.log_task(
                module="關鍵詞數據報表",
                title=f"報表匯出（{'、'.join(report.keywords) or '全部'}）",
                status="完成",
                summary=f"命中 {report.matched_rows} 筆，金額總計 {report.amount_sum:,.2f}",
                output_path=report.export_xlsx_path,
            )
            try:
                kws = [k.strip() for k in (report.keywords or []) if k.strip()]
                if kws:
                    self.db.record_user_habit(
                        domain="tender",
                        habit_key="tender_top_keywords",
                        instruction=f"使用者常搜尋關注的標書／情報關鍵詞：{'、'.join(kws[:8])}",
                        source="auto",
                    )
            except Exception:
                pass
        return xlsx_path, html_path

    def push_report_digest(
        self,
        report: KeywordReportResult,
        webhook_url: str = "",
        smtp_config: Optional[Dict[str, Any]] = None,
        output_dir: Optional[Path] = None,
        *,
        synthesize_ai: bool = True,
        fetch_source_pages: bool = True,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> PushResult:
        """Synthesize concise AI report from sources, format digest briefing, and push via Webhook/SMTP."""
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消推送簡報")
        if synthesize_ai and not report.ai_executive_report:
            self.synthesize_concise_report(
                report,
                fetch_source_pages=fetch_source_pages,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
        if progress_cb:
            progress_cb(3, 3, "正在產生與推送精簡簡報…")
        title = f"行業情報與標書簡報（{'、'.join(report.keywords) or '綜合'}）"
        res = push_digest(
            title=title,
            keywords=report.keywords,
            summary=report.ai_executive_report or report.narrative_summary,
            records=report.matched_records,
            webhook_url=webhook_url,
            smtp_config=smtp_config,
            output_dir=output_dir,
        )
        if self.db:
            self.db.log_task(
                module="行業情報推送",
                title=f"推送簡報（{res.channel}）",
                status="完成" if res.delivered else "已降級完成",
                summary=res.message,
                output_path=res.digest_html_path,
            )
        return res
