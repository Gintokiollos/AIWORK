"""Pluggable external web search adapter (Bing News/Web RSS + Google News RSS + Wikipedia zh) with 429 failover & cache."""

from __future__ import annotations

import email.utils
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional

from core.sanitize import is_safe_http_url

PRESET_MONITOR_SITES: Dict[str, List[str]] = {
    "澳門政府標書＋澳門日報（預設）": ["gov.mo", "macaodaily.com"],
    "港澳政府採購與公開標書": ["gov.mo", "gov.hk"],
    "澳門日報與產業媒體": ["macaodaily.com"],
    "全網公開來源（不限網域）": [],
}

BUSINESS_RELEVANCE_TERMS = [
    "節能", "環保", "減碳", "碳中和", "ESG", "空氣品質", "IAQ", "物聯網", "IoT",
    "空調", "冷氣", "監測", "感測", "污水", "水質", "機械人", "清潔", "智慧建築",
    "物業", "機電", "招標", "標書", "詢價", "採購", "公開競投",
]

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class WebSearchItem:
    title: str
    source: str
    published_date: str  # YYYY-MM-DD or ""
    snippet: str
    url: str
    channel: str  # "公開標書" | "新聞動態" | "行業視頻" | "百科知識"
    matched_keyword: str = ""
    item_type: str = "新聞文章"  # "公開標書" | "新聞文章" | "行業視頻" | "百科知識"
    deadline: str = ""
    relevance_score: int = 0
    recommended_action: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def enrich_search_item(item: WebSearchItem, keywords: List[str]) -> WebSearchItem:
    """Classify tender/video/article, extract tender deadline, and score relevance to company business."""
    blob = f"{item.title} {item.snippet} {item.source} {item.url}"
    blob_l = blob.lower()

    if item.channel == "行業視頻" or "youtube.com" in blob_l or "youtu.be" in blob_l or "bilibili.com" in blob_l:
        item.item_type = "行業視頻"
    elif item.channel == "公開標書" or any(
        k in blob for k in ("招標", "標書", "公開競投", "詢價", "採購公告", "承攬", "開標")
    ) or "gov.mo" in blob_l or "gov.hk" in blob_l:
        item.item_type = "公開標書"
    elif item.channel == "百科知識":
        item.item_type = "百科知識"
    else:
        item.item_type = "新聞文章"

    m_dl = re.search(
        r"(?:截標|截止|開標|交標|遞交)[^0-9]{0,10}(20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}/\d{1,2}/20\d{2})",
        blob,
    )
    if m_dl and not item.deadline:
        item.deadline = m_dl.group(1)

    kw_hits = sum(1 for k in keywords if k and k.lower() in blob_l)
    biz_hits = sum(1 for k in BUSINESS_RELEVANCE_TERMS if k.lower() in blob_l)
    score = min(100, 30 + kw_hits * 20 + biz_hits * 10 + (15 if item.item_type == "公開標書" else 0))
    item.relevance_score = score
    if item.item_type == "公開標書" and score >= 75:
        item.recommended_action = "建議立即評估投標"
    elif item.item_type == "行業視頻" and score >= 65:
        item.recommended_action = "建議轉 AI 短片／原片剪輯"
    elif score >= 70:
        item.recommended_action = "高相關－建議整理推送"
    else:
        item.recommended_action = "一般追蹤參考"
    return item


def _strip_html(raw: str) -> str:
    txt = html.unescape(raw or "")
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _parse_rss_date(pub_date: str) -> str:
    if not pub_date:
        return ""
    try:
        dt = email.utils.parsedate_to_datetime(pub_date)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


def unwrap_bing_redirect_url(raw_url: str) -> str:
    """Extract the real publisher URL from Bing News RSS apiclick.aspx?url=... redirect links."""
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    try:
        parsed = urllib.parse.urlparse(clean)
        host = (parsed.hostname or "").lower()
        if (host == "bing.com" or host.endswith(".bing.com")) and "apiclick" in (parsed.path or "").lower():
            qs = urllib.parse.parse_qs(parsed.query)
            target = (qs.get("url") or [""])[0].strip()
            if target and is_safe_http_url(target):
                return target
    except Exception:
        pass
    return clean


class WebSearchAdapter:
    """Fetches public external web search results with Bing/Google failover, 429 cooldown, and TTL cache."""

    _CACHE_TTL_SEC = 300.0
    _GNEWS_COOLDOWN_SEC = 180.0
    _GNEWS_MIN_INTERVAL_SEC = 0.75

    def __init__(
        self,
        timeout_seconds: int = 12,
        custom_fetcher: Optional[Callable[[str, str, int], List[WebSearchItem]]] = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self._custom_fetcher = custom_fetcher
        self._cache: Dict[tuple, tuple[float, List[WebSearchItem], List[str]]] = {}
        self._gnews_cooldown_until: float = 0.0
        self._last_gnews_ts: float = 0.0

    def search(
        self,
        keywords: List[str],
        online_enabled: bool = True,
        channel_filter: str = "全部",  # "全部" | "公開標書" | "新聞動態" | "行業視頻" | "百科知識"
        max_results: int = 25,
        target_sites: Optional[List[str]] = None,
    ) -> tuple[List[WebSearchItem], List[str]]:
        """Search external web sources (tenders, daily news, videos, wiki) with strict online/offline toggle."""
        clean_kws = [k.strip() for k in keywords if k and k.strip()]
        if not clean_kws:
            return [], ["請先輸入至少一個搜尋關鍵詞。"]

        if not online_enabled:
            return [], ["目前「聯網搜尋」開關已關閉（離線模式），系統不會連線外網。請開啟聯網開關，或切換為「本地表格統計」模式。"]

        query = " ".join(clean_kws)
        if self._custom_fetcher is not None:
            fetched = self._custom_fetcher(query, channel_filter, max_results)
            return [enrich_search_item(it, clean_kws) for it in fetched], []

        clean_sites = [s.strip() for s in (target_sites or []) if s and s.strip()]
        cache_key = (query.lower(), channel_filter, tuple(sorted(clean_sites)), int(max_results))
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached and (now - cached[0]) < self._CACHE_TTL_SEC:
            # Return fresh copies so downstream mutations never corrupt cache
            return [WebSearchItem(**it.to_dict()) for it in cached[1]], list(cached[2])

        items: List[WebSearchItem] = []
        warnings: List[str] = []

        # 1. Public tenders (government sites such as gov.mo / gov.hk)
        if channel_filter in ("全部", "公開標書"):
            gov_sites = [s for s in clean_sites if "gov" in s.lower()] or ["gov.mo", "gov.hk"]
            site_clause = " OR ".join(f"site:{s}" for s in gov_sites[:4])
            tender_q = f"({site_clause}) ({query}) (招標 OR 標書 OR 詢價 OR 公開競投 OR 採購)"
            t_items, t_warn = self._fetch_with_failover(
                tender_q,
                clean_kws,
                limit=max(5, max_results // 2),
                channel_label="公開標書",
                prefer_bing_web=True,
            )
            items.extend(t_items)
            if t_warn and not t_items:
                warnings.append(f"公開標書來源連線異常（{t_warn}）")

        # 2. News & Daily Newspapers (e.g. macaodaily.com + general news — merged to avoid 429 burst)
        if channel_filter in ("全部", "新聞動態"):
            news_sites = [s for s in clean_sites if "gov" not in s.lower()]
            news_q = (
                f"({' OR '.join(f'site:{s}' for s in news_sites[:3])}) ({query})"
                if news_sites
                else query
            )
            n_items, n_warn = self._fetch_with_failover(
                news_q,
                clean_kws,
                limit=max(8, max_results // 2) if news_sites else max_results,
                channel_label="新聞動態",
                prefer_bing_web=False,
            )
            items.extend(n_items)
            # If site-restricted news returned too few results, also query broad news via Bing News RSS (no Google 429)
            if news_sites and len(n_items) < max(4, max_results // 3):
                broad_items, broad_warn = self._fetch_with_failover(
                    query,
                    clean_kws,
                    limit=max(6, max_results // 2),
                    channel_label="新聞動態",
                    prefer_bing_web=False,
                )
                items.extend(broad_items)
                if not n_items and not broad_items and (broad_warn or n_warn):
                    warnings.append(f"新聞來源連線異常（{broad_warn or n_warn}）")
            elif not n_items and n_warn:
                warnings.append(f"新聞來源連線異常（{n_warn}）")

        # 3. Industry videos (public video search — Bing Web RSS yields direct YouTube/Bilibili links without 429)
        if channel_filter in ("全部", "行業視頻"):
            vid_q = f"(site:youtube.com OR site:youtu.be OR site:bilibili.com) ({query})"
            v_items, v_warn = self._fetch_with_failover(
                vid_q,
                clean_kws,
                limit=max(4, min(10, max_results // 2)),
                channel_label="行業視頻",
                prefer_bing_web=True,
            )
            items.extend(v_items)
            if v_warn and not v_items:
                warnings.append(f"行業視頻來源連線異常（{v_warn}）")

        # 4. Wikipedia knowledge entries
        if channel_filter in ("全部", "百科知識"):
            try:
                wiki_limit = max(3, min(8, max_results // 3)) if channel_filter == "全部" else max_results
                wiki_items = self._fetch_wikipedia_zh(query, clean_kws, limit=wiki_limit)
                items.extend(wiki_items)
            except Exception as exc:
                warnings.append(f"百科來源連線異常（{exc}）")

        enriched = [enrich_search_item(it, clean_kws) for it in items]
        final_items = enriched[: max_results + 12]
        # Never cache partial-failure results that contain channel errors/429 warnings
        if final_items and not warnings:
            self._cache[cache_key] = (
                time.monotonic(),
                [WebSearchItem(**it.to_dict()) for it in final_items],
                [],
            )
        return final_items, warnings

    def _fetch_with_failover(
        self,
        query: str,
        keywords: List[str],
        limit: int,
        channel_label: str,
        prefer_bing_web: bool = False,
    ) -> tuple[List[WebSearchItem], str]:
        """Use Bing RSS (direct publisher URLs, no 429) first, supplementing/failing over cleanly with Google News RSS."""
        collected: List[WebSearchItem] = []
        last_err = ""

        # Step 1: Try Bing RSS first (provides direct original URLs & avoids Google News 429 rate-limits)
        try:
            if prefer_bing_web:
                b_items = self._fetch_bing_rss(query, keywords, limit=limit, channel_label=channel_label, web_mode=True)
                if not b_items:
                    b_items = self._fetch_bing_rss(query, keywords, limit=limit, channel_label=channel_label, web_mode=False)
            else:
                b_items = self._fetch_bing_rss(query, keywords, limit=limit, channel_label=channel_label, web_mode=False)
                if not b_items:
                    b_items = self._fetch_bing_rss(query, keywords, limit=limit, channel_label=channel_label, web_mode=True)
            collected.extend(b_items)
        except Exception as exc:
            last_err = str(exc)

        # Step 2: Supplement with Google News RSS if we still want more items AND Google News is not in 429 cooldown
        now = time.monotonic()
        if len(collected) < max(3, limit // 2) and now >= self._gnews_cooldown_until:
            gap = now - self._last_gnews_ts
            if self._last_gnews_ts > 0 and gap < self._GNEWS_MIN_INTERVAL_SEC:
                time.sleep(self._GNEWS_MIN_INTERVAL_SEC - gap)
            self._last_gnews_ts = time.monotonic()
            try:
                g_items = self._fetch_google_news_rss(
                    query, keywords, limit=max(3, limit - len(collected)), channel_label=channel_label
                )
                collected.extend(g_items)
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 503):
                    # Enter cooldown so subsequent channels/clicks do not spam Google News
                    self._gnews_cooldown_until = time.monotonic() + self._GNEWS_COOLDOWN_SEC
                last_err = f"HTTP Error {exc.code}: {exc.reason}"
            except Exception as exc:
                last_err = str(exc)

        return collected[:limit], ("" if collected else last_err)

    def _fetch_bing_rss(
        self,
        query: str,
        keywords: List[str],
        limit: int,
        channel_label: str = "新聞動態",
        web_mode: bool = False,
    ) -> List[WebSearchItem]:
        q = urllib.parse.quote(query)
        if web_mode:
            url = f"https://www.bing.com/search?q={q}&format=rss&setlang=zh-hant"
        else:
            url = f"https://www.bing.com/news/search?q={q}&format=rss&setlang=zh-hant"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept-Language": "zh-TW,zh-HK;q=0.9,zh;q=0.8,en;q=0.7",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        results: List[WebSearchItem] = []
        for node in root.findall(".//item")[:limit]:
            raw_title = _strip_html(node.findtext("title") or "")
            if not raw_title:
                continue
            raw_link = (node.findtext("link") or "").strip()
            real_link = unwrap_bing_redirect_url(raw_link)
            pub = _parse_rss_date((node.findtext("pubDate") or "").strip())
            desc = _strip_html(node.findtext("description") or "")

            # Bing News RSS often puts publisher in <News:Source> or domain of real_link
            source_name = ""
            for child in list(node):
                if child.tag.lower().endswith("source") and (child.text or "").strip():
                    source_name = child.text.strip()
                    break
            if not source_name and real_link:
                source_name = urllib.parse.urlparse(real_link).hostname or "網路來源"

            matched = [k for k in keywords if k.lower() in f"{raw_title} {desc}".lower()]
            results.append(
                WebSearchItem(
                    title=raw_title,
                    source=source_name or "網路來源",
                    published_date=pub,
                    snippet=desc[:260],
                    url=real_link,
                    channel=channel_label,
                    matched_keyword="、".join(matched) if matched else keywords[0],
                )
            )
        return results

    def _fetch_google_news_rss(
        self, query: str, keywords: List[str], limit: int, channel_label: str = "新聞動態"
    ) -> List[WebSearchItem]:
        q = urllib.parse.quote(query)
        url = f"https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": _USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            raw = resp.read()
        root = ET.fromstring(raw)
        results: List[WebSearchItem] = []
        for node in root.findall(".//item")[:limit]:
            raw_title = (node.findtext("title") or "").strip()
            source_el = node.find("source")
            source_name = (source_el.text or "").strip() if source_el is not None else ""
            if not source_name and " - " in raw_title:
                parts = raw_title.rsplit(" - ", 1)
                raw_title, source_name = parts[0].strip(), parts[1].strip()
            link = (node.findtext("link") or "").strip()
            pub = _parse_rss_date((node.findtext("pubDate") or "").strip())
            desc = _strip_html(node.findtext("description") or "")
            matched = [k for k in keywords if k.lower() in f"{raw_title} {desc}".lower()]
            results.append(
                WebSearchItem(
                    title=raw_title,
                    source=source_name or "網路新聞",
                    published_date=pub,
                    snippet=desc[:260],
                    url=link,
                    channel=channel_label,
                    matched_keyword="、".join(matched) if matched else keywords[0],
                )
            )
        return results

    def _fetch_wikipedia_zh(
        self, query: str, keywords: List[str], limit: int
    ) -> List[WebSearchItem]:
        q = urllib.parse.quote(query)
        url = (
            f"https://zh.wikipedia.org/w/api.php?action=query&list=search"
            f"&srsearch={q}&format=json&srlimit={limit}"
        )
        req = urllib.request.Request(
            url, headers={"User-Agent": "CompanyAIWorkbench/1.0"}
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results: List[WebSearchItem] = []
        for entry in data.get("query", {}).get("search", []):
            title = str(entry.get("title", "")).strip()
            snippet = _strip_html(str(entry.get("snippet", "")))
            ts = str(entry.get("timestamp", ""))[:10]
            page_url = f"https://zh.wikipedia.org/wiki/{urllib.parse.quote(title)}"
            matched = [k for k in keywords if k.lower() in f"{title} {snippet}".lower()]
            results.append(
                WebSearchItem(
                    title=title,
                    source="維基百科",
                    published_date=ts,
                    snippet=snippet[:260],
                    url=page_url,
                    channel="百科知識",
                    matched_keyword="、".join(matched) if matched else keywords[0],
                )
            )
        return results
