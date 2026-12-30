"""Pluggable external web search adapter (Bing News/Web RSS + Google News RSS + Wikipedia zh) with 429 failover & cache."""

from __future__ import annotations

import email.utils
import base64
import html
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
import os
from typing import Any, Callable, Dict, List, Optional

from core.sanitize import is_safe_http_url

PRESET_MONITOR_SITES: Dict[str, List[str]] = {
    "澳門 5 大官方招標與政策新聞（預設）": [
        "dsop.gov.mo",
        "iam.gov.mo",
        "dsscu.gov.mo",
        "bo.io.gov.mo",
        "gcs.gov.mo",
    ],
    "澳門政府標書＋澳門日報": ["gov.mo", "macaodaily.com"],
    "港澳政府採購與公開標書": ["gov.mo", "gov.hk"],
    "澳門日報與產業媒體": ["macaodaily.com"],
    "全網公開來源（不限網域）": [],
}

MACAU_OFFICIAL_DEPARTMENTS: Dict[str, tuple[str, str]] = {
    "dsop.gov.mo": ("公共建設局 (DSOP)", "公開標書"),
    "iam.gov.mo": ("市政署 (IAM)", "公開標書"),
    "dsscu.gov.mo": ("土地工務局 (DSSCU)", "公開標書"),
    "bo.io.gov.mo": ("澳門特區公報 (BO)", "公開標書"),
    "gcs.gov.mo": ("澳門新聞局 (GCS)", "新聞文章"),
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
    """Classify tender/video/article, tag Macau official departments, extract deadline, and score relevance."""
    url_host = (urllib.parse.urlparse(item.url or "").hostname or "").lower()
    for dom, (dept_label, default_type) in MACAU_OFFICIAL_DEPARTMENTS.items():
        if url_host == dom or url_host.endswith("." + dom):
            item.source = dept_label
            if default_type == "公開標書" and item.channel != "行業視頻":
                item.item_type = "公開標書"
            elif default_type == "新聞文章" and item.channel != "行業視頻":
                item.item_type = "新聞文章"
            break

    blob = f"{item.title} {item.snippet} {item.source} {item.url}"
    blob_l = blob.lower()

    if item.channel == "行業視頻" or "youtube.com" in blob_l or "youtu.be" in blob_l or "bilibili.com" in blob_l:
        item.item_type = "行業視頻"
    elif "gcs.gov.mo" in url_host:
        item.item_type = "新聞文章"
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

    kw_hits = 0
    partial_hits = 0
    for k in keywords:
        if not k:
            continue
        kl = k.lower()
        if kl in blob_l:
            kw_hits += 1
        elif len(kl) >= 4:
            # Match meaningful 2-3 char sub-phrases (e.g. '抗生素濫用' -> '抗生素', '細菌耐藥' -> '細菌'/'耐藥')
            parts = [kl[:3], kl[:2], kl[-2:]]
            if any(p in blob_l for p in parts):
                partial_hits += 1
    biz_hits = sum(1 for k in BUSINESS_RELEVANCE_TERMS if k.lower() in blob_l)
    score = min(
        100,
        30 + kw_hits * 25 + partial_hits * 15 + biz_hits * 8 + (15 if item.item_type == "公開標書" else 0),
    )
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


def _build_or_query(keywords: List[str], max_terms: int = 5) -> str:
    """Join 3+ keywords with OR so multi-topic searches don't over-constrain engines to 0 hits."""
    terms = [k.strip() for k in keywords if k and k.strip()][:max_terms]
    if not terms:
        return ""
    if len(terms) <= 2:
        return " ".join(terms)
    return " OR ".join(f'"{t}"' if " " in t else t for t in terms)


def _extract_yt_initial_data(page_html: str) -> Optional[Dict[str, Any]]:
    """Extract ytInitialData JSON payload embedded in a YouTube search results page."""
    if not page_html:
        return None
    for marker in (
        "var ytInitialData = ",
        "window[\"ytInitialData\"] = ",
        "window['ytInitialData'] = ",
        "ytInitialData = ",
    ):
        pos = page_html.find(marker)
        if pos < 0:
            continue
        start = page_html.find("{", pos + len(marker))
        if start < 0:
            continue
        try:
            obj, _ = json.JSONDecoder().raw_decode(page_html, start)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def _iter_video_renderers(node: Any):
    """Recursively yield YouTube videoRenderer dicts from ytInitialData."""
    if isinstance(node, dict):
        vr = node.get("videoRenderer")
        if isinstance(vr, dict):
            yield vr
        for v in node.values():
            if isinstance(v, (dict, list)):
                yield from _iter_video_renderers(v)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                yield from _iter_video_renderers(item)


def _yt_text(obj: Any) -> str:
    if not isinstance(obj, dict):
        return ""
    if isinstance(obj.get("simpleText"), str):
        return obj["simpleText"].strip()
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(str(r.get("text") or "") for r in runs if isinstance(r, dict)).strip()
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


def _matches_target_sites(url: str, target_sites: List[str]) -> bool:
    """Return True if url's host matches any configured target site (or gov.mo portal when *.gov.mo is targeted)."""
    if not target_sites:
        return True
    try:
        host = (urllib.parse.urlsplit((url or "").strip()).hostname or "").lower().lstrip(".")
    except Exception:
        return False
    if not host:
        return False
    has_gov_mo = False
    for raw_s in target_sites:
        s = raw_s.strip().lower().lstrip(".")
        if not s:
            continue
        if "://" in s:
            s = (urllib.parse.urlsplit(s).hostname or "").lower().lstrip(".")
        if s.endswith(".gov.mo") or s == "gov.mo":
            has_gov_mo = True
        if host == s or host.endswith(f".{s}"):
            return True
    # Macau government news & tender notices are also mirrored on the official gov.mo portal
    if has_gov_mo and (host == "gov.mo" or host == "www.gov.mo"):
        return True
    return False


def _unwrap_ddg_url(href: str) -> str:
    raw = html.unescape((href or "").strip())
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        parsed = urllib.parse.urlsplit(raw)
        if "duckduckgo.com" in (parsed.hostname or "").lower():
            qs = urllib.parse.parse_qs(parsed.query)
            target = (qs.get("uddg") or [""])[0].strip()
            if target and is_safe_http_url(target):
                return target
    except Exception:
        pass
    return raw if is_safe_http_url(raw) else ""


def _is_google_wrapper_or_sorry(url: str) -> bool:
    """True for Google News wrapper URLs or Google Sorry/Consent anti-bot interstitials."""
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
    except Exception:
        return False
    if host in ("news.google.com", "consent.google.com"):
        return True
    if (host == "google.com" or host.endswith(".google.com")) and (
        "/sorry" in path or "/rss/articles" in path or path.startswith("/articles/")
    ):
        return True
    return False


def _try_decode_gnews_url_offline(url: str) -> str:
    """Decode legacy base64 Google News article tokens offline (zero HTTP calls to Google)."""
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
        if (parsed.hostname or "").lower() != "news.google.com":
            return url
        parts = [p for p in parsed.path.split("/") if p]
        if not parts:
            return ""
        token = parts[-1]
        if not token.startswith(("CBM", "CAIi")):
            return ""
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        m = re.search(rb"https?://[^\x00-\x20\"'<>\\\x7f-\xff]+", raw)
        if m:
            cand = m.group(0).decode("ascii", errors="ignore").strip()
            if is_safe_http_url(cand) and not _is_google_wrapper_or_sorry(cand):
                return cand
    except Exception:
        pass
    return ""


class WebSearchAdapter:
    """Fetches public external web search results with Bing/Google failover, 429 cooldown, and TTL cache."""

    _CACHE_TTL_SEC = 300.0
    _GNEWS_COOLDOWN_SEC = 180.0
    _GNEWS_MIN_INTERVAL_SEC = 0.75

    _SOFT_404_RE = re.compile(
        r"<title[^>]*>[^<]{0,120}(?:404|not\s+found|找不到|不存在|錯誤頁面|error\s+page|page\s+cannot\s+be\s+found)",
        re.IGNORECASE,
    )

    def __init__(
        self,
        timeout_seconds: int = 12,
        custom_fetcher: Optional[Callable[[str, str, int], List[WebSearchItem]]] = None,
        verify_urls: Optional[bool] = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self._custom_fetcher = custom_fetcher
        # Default ON in real desktop usage; default OFF under pytest unless explicitly requested
        self.verify_urls = (not bool(os.environ.get("PYTEST_CURRENT_TEST"))) if verify_urls is None else bool(verify_urls)
        self._cache: Dict[tuple, tuple[float, List[WebSearchItem], List[str]]] = {}
        self._gnews_cooldown_until: float = 0.0
        self._last_gnews_ts: float = 0.0

    def verify_url_alive(self, url: str, timeout: float = 3.5) -> tuple[bool, str]:
        """Verify a URL is reachable (filters 404/410/5xx, connection errors, soft-404, and Google Sorry/wrappers).

        Returns (is_alive, final_url). Treats 401/403/429 WAF responses as alive so valid gov/media sites still open in browser.
        """
        raw = str(url or "").strip()
        if not raw or not is_safe_http_url(raw):
            return False, raw
        # Never probe Google News wrappers or Google Sorry pages (avoids triggering Google anti-bot IP blocks)
        if _is_google_wrapper_or_sorry(raw):
            return False, raw
        headers = {"User-Agent": _USER_AGENT, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.7"}
        parsed_u = urllib.parse.urlsplit(raw)
        ascii_url = urllib.parse.urlunsplit((
            parsed_u.scheme,
            parsed_u.netloc,
            urllib.parse.quote(parsed_u.path, safe="/:@!$&'()*+,;=-._~%"),
            urllib.parse.quote(parsed_u.query, safe="=&/:@!$'()*+,;?-._~%"),
            urllib.parse.quote(parsed_u.fragment, safe="-._~%"),
        ))

        def _probe(method: str) -> tuple[int, str, str]:
            hdrs = dict(headers)
            if method == "GET":
                hdrs["Range"] = "bytes=0-4095"
            req = urllib.request.Request(ascii_url, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200) or 200)
                final_u = str(resp.geturl() or raw)
                snippet = ""
                if method == "GET":
                    ctype = str(resp.headers.get("Content-Type") or "").lower()
                    if "html" in ctype or not ctype:
                        snippet = resp.read(4096).decode("utf-8", errors="ignore")
                return code, final_u, snippet

        try:
            code, final_u, snippet = _probe("HEAD")
            if code in (405, 501):
                code, final_u, snippet = _probe("GET")
        except urllib.error.HTTPError as exc:
            if exc.code in (405, 501):
                try:
                    code, final_u, snippet = _probe("GET")
                except urllib.error.HTTPError as exc2:
                    if exc2.code in (401, 403, 429):
                        return True, raw
                    return False, raw
                except Exception:
                    return False, raw
            elif exc.code in (401, 403, 429):
                return True, raw
            else:
                return False, raw
        except urllib.error.URLError as exc:
            # Government portals (e.g. dsop.gov.mo) sometimes omit intermediate CA certs that Windows browsers fetch via AIA
            if isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError):
                return True, raw
            return False, raw
        except Exception:
            return False, raw

        if code >= 400:
            return False, raw
        if _is_google_wrapper_or_sorry(final_u):
            return False, raw
        if snippet and (
            self._SOFT_404_RE.search(snippet)
            or "automated queries" in snippet.lower()
            or "google.com/sorry" in snippet.lower()
        ):
            return False, raw
        if not is_safe_http_url(final_u):
            final_u = raw
        return True, final_u

    def filter_live_items(
        self,
        items: List[WebSearchItem],
        max_workers: int = 8,
    ) -> tuple[List[WebSearchItem], int]:
        """Concurrently verify URLs and filter out broken/404/unreachable links while preserving order."""
        if not items:
            return [], 0
        results: Dict[int, tuple[bool, str]] = {}
        with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
            futs = {pool.submit(self.verify_url_alive, it.url): idx for idx, it in enumerate(items)}
            for fut in as_completed(futs):
                idx = futs[fut]
                try:
                    results[idx] = fut.result()
                except Exception:
                    results[idx] = (False, items[idx].url)

        alive: List[WebSearchItem] = []
        dropped = 0
        for idx, it in enumerate(items):
            ok, final_u = results.get(idx, (False, it.url))
            if ok:
                it.url = final_u
                alive.append(it)
            else:
                dropped += 1
        return alive, dropped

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
        or_query = _build_or_query(clean_kws, max_terms=5)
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

        # 1. Public tenders (government sites such as dsop/iam/dsscu/bo.io.gov.mo / gov.hk)
        if channel_filter in ("全部", "公開標書"):
            gov_sites = [
                s for s in clean_sites
                if "gov" in s.lower() and "gcs.gov.mo" not in s.lower()
            ] or (clean_sites if clean_sites else ["dsop.gov.mo", "iam.gov.mo", "dsscu.gov.mo", "bo.io.gov.mo"])
            t_items: List[WebSearchItem] = []
            t_warns: List[str] = []
            target_limit = max(8, max_results) if channel_filter == "公開標書" else max(6, max_results // 2)
            per_site_limit = max(3, (target_limit + len(gov_sites) - 1) // max(1, len(gov_sites)) + 1)

            # Query each specified site sequentially via DuckDuckGo HTML (stop early if DDG returns 202 rate-limit)
            for idx_s, site in enumerate(gov_sites[:4]):
                if idx_s > 0:
                    time.sleep(0.25)
                try:
                    ddg_batch = self._fetch_duckduckgo_html(
                        f"site:{site} {query}",
                        clean_kws,
                        limit=per_site_limit,
                        channel_label="公開標書",
                    )
                    t_items.extend(ddg_batch)
                except RuntimeError as exc:
                    if "202" in str(exc):
                        break
                    t_warns.append(str(exc))
                except Exception as exc:
                    t_warns.append(str(exc))

            # Supplement with Bing News RSS on gov.mo (returns fresh official gov.mo tender/engineering announcements)
            if any(s.lower().endswith(".gov.mo") or s.lower() == "gov.mo" for s in gov_sites):
                try:
                    bn_items = self._fetch_bing_rss(
                        f"site:gov.mo {query}",
                        clean_kws,
                        limit=max(6, target_limit // 2),
                        channel_label="公開標書",
                        web_mode=False,
                    )
                    t_items.extend(bn_items)
                except Exception as exc:
                    t_warns.append(str(exc))

            # Strictly keep only results belonging to the user's configured target sites
            t_items = [it for it in t_items if _matches_target_sites(it.url, gov_sites)]
            # Deduplicate by URL while preserving order
            seen_t: set[str] = set()
            dedup_t: List[WebSearchItem] = []
            for it in t_items:
                u_low = it.url.strip().lower()
                if u_low and u_low not in seen_t:
                    seen_t.add(u_low)
                    dedup_t.append(it)
            items.extend(dedup_t[:target_limit])
            if t_warns and not dedup_t:
                warnings.append(f"公開標書來源連線異常（{t_warns[0]}）")

        # 2. Policy News & Daily Newspapers (gcs.gov.mo, macaodaily.com + general news)
        if channel_filter in ("全部", "新聞動態"):
            news_sites = [
                s for s in clean_sites
                if ("gov" not in s.lower()) or ("gcs.gov.mo" in s.lower())
            ]
            n_items: List[WebSearchItem] = []
            n_warn = ""
            if news_sites:
                for ns in news_sites[:3]:
                    try:
                        n_items.extend(
                            self._fetch_duckduckgo_html(
                                f"site:{ns} {query}",
                                clean_kws,
                                limit=max(4, max_results // max(2, len(news_sites))),
                                channel_label="新聞動態",
                            )
                        )
                    except RuntimeError as exc:
                        if "202" in str(exc):
                            break
                        n_warn = str(exc)
                    except Exception as exc:
                        n_warn = str(exc)
                if len(n_items) < max(4, max_results // 3):
                    news_q = f"({' OR '.join(f'site:{s}' for s in news_sites[:4])}) ({or_query})"
                    fb_items, fb_warn = self._fetch_with_failover(
                        news_q,
                        clean_kws,
                        limit=max(6, max_results // 2),
                        channel_label="新聞動態",
                        prefer_bing_web=False,
                    )
                    n_items.extend(fb_items)
                    if fb_warn and not n_items:
                        n_warn = fb_warn
                n_items = [it for it in n_items if _matches_target_sites(it.url, news_sites)]
            else:
                n_items, n_warn = self._fetch_with_failover(
                    or_query,
                    clean_kws,
                    limit=max_results,
                    channel_label="新聞動態",
                    prefer_bing_web=False,
                )
            items.extend(n_items)
            if not n_items and n_warn:
                warnings.append(f"新聞來源連線異常（{n_warn}）")

        # 3. Industry videos: search YouTube directly first (direct watch?v= URLs, never Google News wrappers!)
        if channel_filter in ("全部", "行業視頻"):
            vid_limit = max(6, min(14, max_results)) if channel_filter == "行業視頻" else max(4, min(10, max_results // 2))
            v_items: List[WebSearchItem] = []
            v_warn = ""
            try:
                v_items = self._fetch_youtube_direct(clean_kws, limit=vid_limit)
            except Exception as exc:
                v_warn = str(exc)
            # Supplement via Bing Web RSS (direct YouTube/Bilibili URLs, never Google News RSS!)
            if len(v_items) < vid_limit:
                compact_q = " ".join(clean_kws[:2])
                for site_expr in ("site:youtube.com/watch", "site:bilibili.com/video"):
                    if len(v_items) >= vid_limit:
                        break
                    try:
                        b_vids = self._fetch_bing_rss(
                            f"{site_expr} {compact_q}",
                            clean_kws,
                            limit=vid_limit - len(v_items),
                            channel_label="行業視頻",
                            web_mode=True,
                        )
                        seen_u = {x.url for x in v_items}
                        for bv in b_vids:
                            if bv.url and bv.url not in seen_u and "news.google.com" not in bv.url.lower():
                                v_items.append(bv)
                                seen_u.add(bv.url)
                    except Exception as exc:
                        if not v_warn:
                            v_warn = str(exc)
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
        if self.verify_urls and final_items:
            final_items, dropped_cnt = self.filter_live_items(final_items)
            if dropped_cnt > 0:
                warnings.append(f"已自動核實並過濾 {dropped_cnt} 筆失效／報錯連結，確保清單網址皆可開啟")
        # Never cache partial-failure results that contain channel errors/429 warnings
        if final_items and not any("異常" in w or "429" in w for w in warnings):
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

        # Step 1: Try Bing RSS first (provides direct original URLs & avoids Google Sorry/429 blocks)
        try:
            first_mode = bool(prefer_bing_web)
            b_items = self._fetch_bing_rss(query, keywords, limit=limit, channel_label=channel_label, web_mode=first_mode)
            collected.extend(b_items)
            if len(collected) < max(4, limit // 2):
                b2_items = self._fetch_bing_rss(
                    query, keywords, limit=limit, channel_label=channel_label, web_mode=(not first_mode)
                )
                seen_u = {x.url for x in collected}
                for it in b2_items:
                    if it.url and it.url not in seen_u:
                        collected.append(it)
                        seen_u.add(it.url)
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

    def _fetch_youtube_direct(
        self,
        keywords: List[str],
        limit: int = 8,
        youtube_origin: str = "https://www.youtube.com",
    ) -> List[WebSearchItem]:
        """Query YouTube search directly and parse ytInitialData for real keyword-relevant watch?v= URLs."""
        clean_kws = [k.strip() for k in keywords if k and k.strip()]
        if not clean_kws:
            return []

        # Split long keyword lists into 1-2 compact queries so YouTube returns highly relevant hits
        if len(clean_kws) <= 2:
            sub_queries = [" ".join(clean_kws)]
        elif len(clean_kws) <= 4:
            sub_queries = [" ".join(clean_kws[:2]), " ".join(clean_kws[2:4])]
        else:
            sub_queries = [" ".join(clean_kws[:2]), " ".join(clean_kws[2:4]), " ".join(clean_kws[4:6])]

        results: List[WebSearchItem] = []
        seen_ids: set[str] = set()
        per_q_cap = max(3, (limit + len(sub_queries) - 1) // len(sub_queries) + 1)

        for sq in sub_queries:
            if len(results) >= limit:
                break
            url = f"{youtube_origin.rstrip('/')}/results?search_query={urllib.parse.quote(sq)}"
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Accept-Language": "zh-TW,zh-HK;q=0.9,zh;q=0.8,en;q=0.7",
                    "Cookie": "CONSENT=YES+cb.20210328-17-p0.en+FX+667; SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiAo_CmBg",
                },
            )
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw_html = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")

            data = _extract_yt_initial_data(raw_html)
            if not data:
                continue

            added_this_q = 0
            for vr in _iter_video_renderers(data):
                vid = str(vr.get("videoId") or "").strip()
                if not re.match(r"^[A-Za-z0-9_-]{8,16}$", vid) or vid in seen_ids:
                    continue
                title = _yt_text(vr.get("title"))
                if not title:
                    continue
                owner = _yt_text(vr.get("ownerText")) or _yt_text(vr.get("longBylineText")) or "YouTube"
                length_txt = _yt_text(vr.get("lengthText"))
                pub_txt = _yt_text(vr.get("publishedTimeText"))
                snippets: List[str] = []
                for sn in vr.get("detailedMetadataSnippets", []) or []:
                    if isinstance(sn, dict):
                        stxt = _yt_text(sn.get("snippetText"))
                        if stxt:
                            snippets.append(stxt)
                meta_bits = [b for b in (f"片長 {length_txt}" if length_txt else "", pub_txt, " ".join(snippets)) if b]
                desc = "｜".join(meta_bits)[:260]
                matched = [k for k in clean_kws if k.lower() in f"{title} {desc} {owner}".lower()]
                seen_ids.add(vid)
                results.append(
                    WebSearchItem(
                        title=title,
                        source=f"YouTube · {owner}" if owner != "YouTube" else "YouTube",
                        published_date="",
                        snippet=desc or f"YouTube 影片（{owner}）",
                        url=f"https://www.youtube.com/watch?v={vid}",
                        channel="行業視頻",
                        matched_keyword="、".join(matched) if matched else sq,
                    )
                )
                added_this_q += 1
                if len(results) >= limit or added_this_q >= per_q_cap:
                    break
        return results[:limit]

    def _fetch_duckduckgo_html(
        self,
        query: str,
        keywords: List[str],
        limit: int,
        channel_label: str = "公開標書",
    ) -> List[WebSearchItem]:
        """Search via DuckDuckGo HTML endpoint (honors site: filters & yields direct publisher URLs)."""
        url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote(query)}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept-Language": "zh-TW,zh-HK;q=0.9,zh;q=0.8,en;q=0.7",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            if int(getattr(resp, "status", 200) or 200) == 202:
                raise RuntimeError("DuckDuckGo HTTP 202 rate-limit")
            raw_html = resp.read(300_000).decode("utf-8", errors="ignore")

        link_matches = list(
            re.finditer(
                r'(?is)<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                raw_html,
            )
        )
        results: List[WebSearchItem] = []
        for idx_m, m_link in enumerate(link_matches):
            direct_url = _unwrap_ddg_url(m_link.group(1))
            if not direct_url or _is_google_wrapper_or_sorry(direct_url):
                continue
            title = _strip_html(m_link.group(2))
            if not title:
                continue
            seg_end = link_matches[idx_m + 1].start() if idx_m + 1 < len(link_matches) else m_link.end() + 2000
            seg = raw_html[m_link.end() : seg_end]
            m_snip = re.search(
                r'(?is)class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>',
                seg,
            )
            desc = _strip_html(m_snip.group(1)) if m_snip else ""
            source_name = urllib.parse.urlsplit(direct_url).hostname or "官方網站"
            matched = [k for k in keywords if k.lower() in f"{title} {desc}".lower()]
            results.append(
                WebSearchItem(
                    title=title,
                    source=source_name,
                    published_date="",
                    snippet=desc[:260],
                    url=direct_url,
                    channel=channel_label,
                    matched_keyword="、".join(matched) if matched else (keywords[0] if keywords else ""),
                )
            )
            if len(results) >= limit:
                break
        return results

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
            if _is_google_wrapper_or_sorry(link):
                link = _try_decode_gnews_url_offline(link)
            if not link or _is_google_wrapper_or_sorry(link):
                continue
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
