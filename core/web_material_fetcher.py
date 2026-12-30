"""Real original source material downloader: unwraps Google News links, downloads original PDFs/articles/embedded videos."""

from __future__ import annotations

import base64
import html
import json
import re
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from core.file_parsers import parse_document
from core.paths import get_exports_dir
from core.sanitize import clean_xml_text, is_safe_http_url, sanitize_filename_with_ext
from core.video_clipper import download_public_video
from core.web_search_adapter import unwrap_bing_redirect_url

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_MAX_ARTICLE_BYTES = 8 * 1024 * 1024   # 8 MB for HTML / PDF / DOCX attachments
_MAX_IMAGE_BYTES = 6 * 1024 * 1024     # 6 MB per image

_VIDEO_HOSTS = (
    "youtube.com",
    "youtu.be",
    "bilibili.com",
    "b23.tv",
    "vimeo.com",
    "dailymotion.com",
    "douyin.com",
    "tiktok.com",
)
_DIRECT_VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
_DOC_EXTS = (".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx")
_DOC_CONTENT_TYPES = (
    ("application/pdf", ".pdf"),
    ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    ("application/msword", ".doc"),
    ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    ("application/vnd.ms-excel", ".xls"),
)
_BOILERPLATE_ONLY = {"google news", "google 新聞", "redirecting", "just a moment..."}


@dataclass
class DownloadedMaterial:
    """Downloaded original source material (resolved URL, original PDF/DOC/article, embedded/original video, images)."""

    title: str
    url: str
    source: str
    channel: str
    published_date: str
    snippet: str
    material_type: str  # "video" | "document" | "article"
    resolved_url: str = ""
    article_text: str = ""
    article_path: str = ""
    original_file_path: str = ""
    video_path: str = ""
    subtitle_path: str = ""
    attachment_paths: List[str] = field(default_factory=list)
    image_paths: List[str] = field(default_factory=list)
    download_status: str = ""
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _is_google_interstitial_host(host: str) -> bool:
    h = (host or "").strip().lower()
    return h == "google.com" or h.endswith(".google.com")


def is_google_news_url(url: str) -> bool:
    try:
        p = urlparse((url or "").strip())
        return (p.hostname or "").lower() == "news.google.com" and "/articles/" in (p.path or "")
    except Exception:
        return False


def _decode_classic_gnews_base64(token: str) -> str:
    """Decode older Google News CBMi... base64 protobuf payloads that directly contain an http(s) URL."""
    try:
        pad = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(pad.encode("ascii"))
        # Skip AU_yqL tokens (those require batchexecute)
        if b"AU_yqL" in raw[:24]:
            return ""
        m = re.search(rb"https?://[^\x00-\x20\x7f-\xff\"'<>]+", raw)
        if m:
            candidate = m.group(0).decode("utf-8", errors="ignore").strip()
            if is_safe_http_url(candidate) and not _is_google_interstitial_host(urlparse(candidate).hostname or ""):
                return candidate
    except Exception:
        pass
    return ""


def resolve_google_news_url(
    url: str,
    timeout: int = 12,
    gnews_origin: str = "https://news.google.com",
) -> tuple[str, str]:
    """Resolve a Google News RSS redirect link into the true original publisher URL.

    Returns (resolved_url, warning_or_empty).
    """
    clean = (url or "").strip()
    if not is_google_news_url(clean):
        return clean, ""

    parsed = urlparse(clean)
    parts = [seg for seg in parsed.path.split("/") if seg]
    if "articles" not in parts:
        return clean, ""
    art_idx = parts.index("articles")
    if art_idx + 1 >= len(parts):
        return clean, ""
    gn_id = parts[art_idx + 1]

    # 1. Fast path: classic base64 protobuf containing the publisher URL directly
    direct = _decode_classic_gnews_base64(gn_id)
    if direct:
        return direct, ""

    # 2. Modern AU_yqL token path: try both /rss/articles/ and /articles/ with consent cookie -> POST batchexecute Fbv4je
    origin = gnews_origin.rstrip("/")
    origin_host = urlparse(origin).netloc.lower()
    consent_cookie = "SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiAo_CmBg; CONSENT=YES+cb.20210328-17-p0.en+FX+667"
    try:
        signature = ""
        timestamp = ""
        last_page_err: Optional[Exception] = None
        for candidate_page in (
            f"{origin}/rss/articles/{gn_id}?hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
            f"{origin}/articles/{gn_id}",
        ):
            try:
                req_page = urllib.request.Request(
                    candidate_page,
                    headers={
                        "User-Agent": _USER_AGENT,
                        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "zh-TW,zh-HK;q=0.9,en;q=0.8",
                        "Cookie": consent_cookie,
                    },
                )
                with urllib.request.urlopen(req_page, timeout=timeout) as resp:
                    final_url = str(resp.geturl() or "")
                    final_host = (urlparse(final_url).hostname or "").lower()
                    if (
                        is_safe_http_url(final_url)
                        and urlparse(final_url).netloc.lower() != origin_host
                        and not _is_google_interstitial_host(final_host)
                    ):
                        return final_url, ""
                    page_html = resp.read(512 * 1024).decode("utf-8", errors="replace")

                m_sg = re.search(r"""data-n-a-sg=['"]([^'"]+)['"]""", page_html)
                m_ts = re.search(r"""data-n-a-ts=['"](\d+)['"]""", page_html)
                if m_sg and m_ts:
                    signature = m_sg.group(1)
                    timestamp = m_ts.group(1)
                    break
            except Exception as exc:
                last_page_err = exc
                continue

        if not (signature and timestamp):
            if last_page_err is not None and not signature:
                return clean, f"還原 Google News 原始網址失敗：{last_page_err}"
            return clean, "Google News 頁面未包含跳轉簽章（data-n-a-sg/ts），無法還原真實原文網址"
        rpc_payload = [[
            "Fbv4je",
            json.dumps([
                "garturlreq",
                [
                    [
                        "zh-TW", "TW", ["FINANCE_TOP_INDICES", "WEB_TEST_1_0_0"],
                        None, None, 1, 1, "TW:zh-Hant", None, 180,
                        None, None, None, None, None, 0, None, None,
                        [int(timestamp), 723341000],
                    ],
                    "zh-TW", "TW", 1, [2, 3, 4, 8], 1, 0, "655000234", 0, 0, None, 0,
                ],
                gn_id,
                timestamp,
                signature,
            ]),
            None,
            "generic",
        ]]
        form_body = f"f.req={urllib.parse.quote(json.dumps([rpc_payload]))}".encode("utf-8")
        rpc_url = f"{origin}/_/DotsSplashUi/data/batchexecute"
        req_rpc = urllib.request.Request(
            rpc_url,
            data=form_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "User-Agent": _USER_AGENT,
                "Referer": f"{origin}/",
            },
            method="POST",
        )
        with urllib.request.urlopen(req_rpc, timeout=timeout) as rpc_resp:
            rpc_txt = rpc_resp.read(256 * 1024).decode("utf-8", errors="replace")

        # Parse Google batchexecute response payload (strips leading )]}' line)
        for line in rpc_txt.splitlines():
            s = line.strip()
            if not s.startswith("["):
                continue
            try:
                outer = json.loads(s)
                if isinstance(outer, list) and outer and isinstance(outer[0], list) and len(outer[0]) >= 3:
                    inner_raw = outer[0][2]
                    if isinstance(inner_raw, str):
                        inner = json.loads(inner_raw)
                        if isinstance(inner, list) and len(inner) >= 2 and isinstance(inner[1], str):
                            decoded = inner[1].strip()
                            if is_safe_http_url(decoded) and not _is_google_interstitial_host(urlparse(decoded).hostname or ""):
                                return decoded, ""
            except Exception:
                continue

        # Regex fallback inside rpc response for garturlres URL
        m_url = re.search(r'"(https?://[^"\\]+)"', rpc_txt)
        if m_url:
            cand = m_url.group(1).replace("\\u003d", "=").replace("\\u0026", "&")
            if is_safe_http_url(cand) and not _is_google_interstitial_host(urlparse(cand).hostname or ""):
                return cand, ""
        return clean, "Google News 解碼回傳未含真實來源網址"
    except Exception as exc:
        return clean, f"還原 Google News 原始網址失敗：{exc}"


class _ArticleHTMLParser(HTMLParser):
    """HTML extractor capturing clean article text PLUS embedded videos, PDF/DOCX attachments, and images."""

    _HARD_SKIP_TAGS = {"script", "style", "noscript", "svg"}
    _LAYOUT_SKIP_TAGS = {"nav", "footer", "aside", "form"}
    _SKIP_TAGS = _HARD_SKIP_TAGS | _LAYOUT_SKIP_TAGS
    _BLOCK_TAGS = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "li", "br", "tr", "blockquote"}

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_stack: List[str] = []
        self._in_title = False
        self._in_main = 0
        self.title_parts: List[str] = []
        self.main_parts: List[str] = []
        self.body_parts: List[str] = []
        self.video_urls: List[str] = []
        self.attachment_urls: List[str] = []
        self.image_urls: List[str] = []

    @property
    def _skip_depth(self) -> int:
        return len(self._skip_stack)

    def _add_unique(self, target: List[str], raw_url: str) -> None:
        u = (raw_url or "").strip()
        if not u or u.startswith(("data:", "javascript:", "#")):
            return
        full = urljoin(self.base_url, u) if self.base_url else u
        if is_safe_http_url(full) and full not in target:
            target.append(full)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        # Discover embedded media & original attachments regardless of skip depth
        if t == "meta":
            prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content", "")
            if prop in ("og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"):
                self._add_unique(self.video_urls, content)
            elif prop in ("og:image", "twitter:image"):
                self._add_unique(self.image_urls, content)
        elif t == "video":
            if attr_map.get("src"):
                self._add_unique(self.video_urls, attr_map["src"])
        elif t == "source":
            src = attr_map.get("src", "")
            stype = attr_map.get("type", "").lower()
            if src and ("video" in stype or urlparse(src).path.lower().endswith(_DIRECT_VIDEO_EXTS)):
                self._add_unique(self.video_urls, src)
        elif t == "iframe":
            src = attr_map.get("src", "")
            if src and is_video_url(src):
                self._add_unique(self.video_urls, src)
        elif t == "a":
            href = attr_map.get("href", "")
            if href:
                low_p = urlparse(href).path.lower()
                if low_p.endswith(_DOC_EXTS):
                    self._add_unique(self.attachment_urls, href)
                elif low_p.endswith(_DIRECT_VIDEO_EXTS):
                    self._add_unique(self.video_urls, href)
        elif t == "img" and self._skip_depth == 0:
            src = attr_map.get("src") or attr_map.get("data-src") or ""
            if src:
                low_p = urlparse(src).path.lower()
                if not any(b in low_p for b in ("logo", "icon", "avatar", "sprite", "pixel", "spacer")):
                    self._add_unique(self.image_urls, src)

        # Entering <article> or <main> recovers from unclosed layout tags like <nav> / <aside> / <form>
        if t in ("article", "main"):
            while self._skip_stack and self._skip_stack[-1] in self._LAYOUT_SKIP_TAGS:
                self._skip_stack.pop()
            self._in_main += 1

        if t in self._SKIP_TAGS:
            self._skip_stack.append(t)
            return
        if t == "title":
            self._in_title = True
        if self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.body_parts.append("\n")
            if self._in_main > 0:
                self.main_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_stack:
            for i in range(len(self._skip_stack) - 1, -1, -1):
                if self._skip_stack[i] == t:
                    self._skip_stack.pop(i)
                    break
            return
        if t == "title":
            self._in_title = False
        if t in ("article", "main") and self._in_main > 0:
            self._in_main -= 1
        if self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.body_parts.append("\n")
            if self._in_main > 0:
                self.main_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._skip_depth > 0:
            return
        txt = data.strip()
        if not txt:
            return
        self.body_parts.append(txt + " ")
        if self._in_main > 0:
            self.main_parts.append(txt + " ")

    def extract(self) -> tuple[str, str]:
        title = re.sub(r"\s+", " ", "".join(self.title_parts)).strip()
        raw_main = "".join(self.main_parts)
        raw_body = "".join(self.body_parts)
        chosen = raw_main if len(raw_main.strip()) >= 120 else raw_body
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in chosen.splitlines()]
        clean_lines = [ln for ln in lines if ln]
        return title, "\n".join(clean_lines)


def is_video_url(url: str, channel: str = "") -> bool:
    """Return True when the URL or channel represents a video resource."""
    ch = (channel or "").strip()
    if any(k in ch for k in ("視頻", "影片", "影音", "video")):
        return True
    clean = (url or "").strip()
    if not clean:
        return False
    try:
        parsed = urlparse(clean)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").lower()
        if any(host == h or host.endswith("." + h) for h in _VIDEO_HOSTS):
            return True
        if path.endswith(_DIRECT_VIDEO_EXTS):
            return True
    except Exception:
        return False
    return False


def _detect_doc_ext(url: str, content_type: str) -> str:
    ct_low = (content_type or "").lower()
    for mime, ext in _DOC_CONTENT_TYPES:
        if mime in ct_low:
            return ext
    path_low = urlparse(url).path.lower()
    for ext in _DOC_EXTS:
        if path_low.endswith(ext):
            return ext
    return ""


def _decode_html_bytes(raw: bytes, content_type: str = "") -> str:
    m = re.search(r"charset=([A-Za-z0-9_\-]+)", content_type or "", re.IGNORECASE)
    candidates = []
    if m:
        candidates.append(m.group(1).strip())
    head = raw[:2048].decode("ascii", errors="ignore")
    m2 = re.search(r'charset=["\']?\s*([A-Za-z0-9_\-]+)', head, re.IGNORECASE)
    if m2:
        candidates.append(m2.group(1).strip())
    candidates.extend(["utf-8", "cp950", "big5", "gb18030", "latin-1"])
    for enc in candidates:
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def _unique_path(out_dir: Path, filename: str) -> Path:
    """Guarantee collision-free file path when multiple downloads happen within the same second."""
    candidate = out_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        cand = out_dir / f"{stem}_{idx:02d}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


def _is_valid_binary_magic(head: bytes, expected_kind: str, ext: str = "") -> bool:
    head_low = head.lstrip().lower()
    if head_low.startswith((b"<html", b"<!doctype", b"<head", b"<body", b"<?xml")):
        return False
    if expected_kind == "image":
        return (
            head.startswith(b"\xff\xd8\xff")                                  # JPEG
            or head.startswith(b"\x89PNG\r\n\x1a\n")                          # PNG
            or (head.startswith(b"RIFF") and b"WEBP" in head[:16])            # WEBP
            or head.startswith((b"GIF87a", b"GIF89a"))                        # GIF
            or head.startswith(b"BM")                                         # BMP
        )
    if expected_kind == "doc":
        ext_l = (ext or "").lower()
        if ext_l == ".pdf":
            return head.startswith(b"%PDF-")
        if ext_l in (".docx", ".xlsx", ".pptx"):
            return head.startswith(b"PK\x03\x04")
        if ext_l in (".doc", ".xls"):
            return head.startswith(b"\xd0\xcf\x11\xe0")
    return True


def _encode_ascii_url(url: str) -> str:
    p = urllib.parse.urlsplit(str(url or "").strip())
    return urllib.parse.urlunsplit((
        p.scheme,
        p.netloc,
        urllib.parse.quote(p.path, safe="/:@!$&'()*+,;=-._~%"),
        urllib.parse.quote(p.query, safe="=&/:@!$'()*+,;?-._~%"),
        urllib.parse.quote(p.fragment, safe="-._~%"),
    ))


def _download_binary_file(
    url: str,
    dest: Path,
    max_bytes: int,
    timeout: int = 20,
    expected_kind: str = "",
) -> tuple[Optional[Path], str]:
    """Download a binary image/attachment safely: validates Content-Type & magic bytes and rejects >max_bytes truncation."""
    if not is_safe_http_url(url):
        return None, "不安全的下載網址"
    req = urllib.request.Request(_encode_ascii_url(url), headers={"User-Agent": _USER_AGENT})
    try:
        total = 0
        head_bytes = b""
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type", "") or "").lower()
            if expected_kind in ("image", "doc") and any(
                bad in ctype for bad in ("text/html", "text/plain", "application/json")
            ):
                return None, f"遠端回傳非預期內容類型（{ctype.split(';')[0]}）"
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if len(head_bytes) < 64:
                        head_bytes += chunk[: 64 - len(head_bytes)]
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"檔案超過 {max_bytes // (1024 * 1024)} MB 安全下載上限，已取消保存避免檔案損毀")
                    f.write(chunk)
        if not dest.exists() or dest.stat().st_size == 0:
            dest.unlink(missing_ok=True)
            return None, "下載檔案為空"
        if expected_kind and not _is_valid_binary_magic(head_bytes, expected_kind, dest.suffix):
            dest.unlink(missing_ok=True)
            return None, f"下載檔案格式與副檔名（{dest.suffix}）不符（疑似錯誤網頁）"
        return dest, ""
    except Exception as exc:
        if dest.exists():
            dest.unlink(missing_ok=True)
        return None, str(exc)


def fetch_article_text(
    url: str,
    output_dir: Optional[Path] = None,
    title_hint: str = "",
    timeout: int = 15,
) -> tuple[bool, str, str, Optional[Path]]:
    """Fetch an HTTP/HTTPS web article (unwrapping Google News redirects) and save clean readable text."""
    res = fetch_original_source(url, output_dir=output_dir, title_hint=title_hint, timeout=timeout)
    if not res["ok"]:
        return False, res["message"], "", None
    return True, res["message"], res["text"], Path(res["article_path"]) if res["article_path"] else None


def fetch_original_source(
    url: str,
    output_dir: Optional[Path] = None,
    title_hint: str = "",
    timeout: int = 15,
    gnews_origin: str = "https://news.google.com",
) -> Dict[str, Any]:
    """Download real original source: unwraps Google News, saves PDF/DOCX binaries, extracts full text & embedded media."""
    out: Dict[str, Any] = {
        "ok": False,
        "message": "",
        "resolved_url": (url or "").strip(),
        "material_type": "article",
        "text": "",
        "article_path": "",
        "original_file_path": "",
        "embedded_videos": [],
        "attachment_paths": [],
        "image_paths": [],
        "warnings": [],
    }

    clean_url = unwrap_bing_redirect_url((url or "").strip())
    if not is_safe_http_url(clean_url):
        out["message"] = "原文網址無效，僅支援 http:// 或 https:// 公開網址。"
        return out

    # Step 1: Unwrap Google News RSS redirect link to real publisher URL
    real_url, gnews_warn = resolve_google_news_url(clean_url, timeout=timeout, gnews_origin=gnews_origin)
    out["resolved_url"] = real_url
    if gnews_warn:
        out["warnings"].append(gnews_warn)
    if is_google_news_url(real_url):
        out["message"] = gnews_warn or "無法跳轉 Google News 取得原始發布網站網址（可能受地區網路或防爬限制）。"
        return out

    # If the resolved URL itself is a video site or direct video, hand back immediately for video download
    if is_video_url(real_url):
        out["ok"] = True
        out["material_type"] = "video"
        out["embedded_videos"] = [real_url]
        out["message"] = f"已還原真實影片網址：{real_url}"
        return out

    out_dir = Path(output_dir) if output_dir else get_exports_dir("web_materials")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    req = urllib.request.Request(
        _encode_ascii_url(real_url),
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh-HK;q=0.9,zh;q=0.8,en;q=0.7",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = str(resp.geturl() or real_url)
            out["resolved_url"] = final_url
            ctype = str(resp.headers.get("Content-Type", "") or "")
            raw = resp.read(_MAX_ARTICLE_BYTES + 1)
    except Exception as exc:
        out["message"] = f"抓取原始網頁失敗（{real_url}）：{exc}"
        return out

    if not raw:
        out["message"] = "原始網址回傳內容為空。"
        return out

    truncated = len(raw) > _MAX_ARTICLE_BYTES
    doc_ext = _detect_doc_ext(out["resolved_url"], ctype)
    if not doc_ext and raw.startswith(b"%PDF-"):
        doc_ext = ".pdf"
    if doc_ext:
        if truncated:
            out["message"] = f"原始 {doc_ext.upper()} 檔案超過 {_MAX_ARTICLE_BYTES // (1024 * 1024)} MB 安全下載上限，已取消寫入以免產生損毀檔案。"
            out["warnings"].append(out["message"])
            return out
        if not _is_valid_binary_magic(raw[:64], "doc", doc_ext):
            out["message"] = f"目標網址雖標示為 {doc_ext.upper()}，但實際回傳內容格式無效（可能為錯誤頁）。"
            out["warnings"].append(out["message"])
            return out
        orig_fname = sanitize_filename_with_ext(
            f"{title_hint or 'document'}_{stamp}{doc_ext}",
            fallback_stem=f"document_{stamp}",
            ext=doc_ext,
            max_len=96,
        )
        orig_path = _unique_path(out_dir, orig_fname)
        orig_path.write_bytes(raw)
        out["original_file_path"] = str(orig_path.resolve())
        out["material_type"] = "document"
        parsed_doc = parse_document(orig_path)
        body_text = clean_xml_text(parsed_doc.text or "").strip()
        if len(body_text) > 25000:
            body_text = body_text[:25000] + "\n…（全文過長，已截取前 25,000 字）"
        md_name = sanitize_filename_with_ext(
            f"{title_hint or 'document'}_{stamp}.md",
            fallback_stem=f"document_{stamp}",
            ext=".md",
            max_len=96,
        )
        md_path = _unique_path(out_dir, md_name)
        md_path.write_text(
            f"# {title_hint or orig_path.stem}\n\n"
            f"- **真實原文網址**：{out['resolved_url']}\n"
            f"- **已下載原始檔**：{orig_path.name}\n"
            f"- **下載時間**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"---\n\n{body_text or '（此檔案為掃描件或無內嵌文字，已完整保留原始檔案）'}\n",
            encoding="utf-8",
        )
        out["ok"] = True
        out["text"] = body_text
        out["article_path"] = str(md_path.resolve())
        out["message"] = f"已下載原始 {doc_ext.upper()} 檔案（{orig_path.name}，解析文字 {len(body_text)} 字）"
        return out

    if truncated:
        raw = raw[:_MAX_ARTICLE_BYTES]
        out["warnings"].append("原始網頁超過 8 MB，已僅解析前 8 MB 文字內容。")

    # Step 3: HTML webpage — extract full text + embedded videos + PDF attachments + cover images
    text_decoded = _decode_html_bytes(raw, ctype)
    parser = _ArticleHTMLParser(base_url=out["resolved_url"])
    if "html" in ctype.lower() or "<html" in text_decoded[:600].lower() or "<body" in text_decoded[:1500].lower():
        parser.feed(text_decoded)
        page_title, body_text = parser.extract()
    else:
        page_title = title_hint
        body_text = text_decoded.strip()

    body_text = clean_xml_text(html.unescape(body_text)).strip()
    if body_text.strip().lower() in _BOILERPLATE_ONLY or (len(body_text) < 25 and not parser.video_urls and not parser.attachment_urls):
        out["message"] = f"原始網頁未抓到有效正文（取得內容過短：「{body_text[:40]}」），可能為 JS 動態渲染或受網站防爬限制。"
        return out

    # Download up to 2 key PDF/DOCX attachments linked from the page (e.g., Macao gov tender PDFs!)
    att_texts: List[str] = []
    for a_idx, att_url in enumerate(parser.attachment_urls[:2], start=1):
        a_ext = _detect_doc_ext(att_url, "") or ".pdf"
        a_name = sanitize_filename_with_ext(
            f"{title_hint or page_title or 'attachment'}_附件{a_idx}_{stamp}{a_ext}",
            fallback_stem=f"attachment_{a_idx}_{stamp}",
            ext=a_ext,
            max_len=96,
        )
        saved_att, att_err = _download_binary_file(
            att_url, _unique_path(out_dir, a_name), max_bytes=_MAX_ARTICLE_BYTES, timeout=timeout, expected_kind="doc"
        )
        if saved_att:
            out["attachment_paths"].append(str(saved_att.resolve()))
            try:
                p_att = parse_document(saved_att)
                if p_att.text.strip():
                    att_texts.append(f"\n\n### 附件 {a_idx}（{saved_att.name}）\n{clean_xml_text(p_att.text.strip()[:6000])}")
            except Exception:
                pass
        elif att_err:
            out["warnings"].append(f"附件 {a_idx} 略過：{att_err}")

    # Download up to 2 key article images (useful for AI vision / I2V reference)
    for i_idx, img_url in enumerate(parser.image_urls[:2], start=1):
        i_ext = Path(urlparse(img_url).path).suffix.lower()
        if i_ext not in (".jpg", ".jpeg", ".png", ".webp"):
            i_ext = ".jpg"
        i_name = sanitize_filename_with_ext(
            f"{title_hint or 'img'}_{i_idx}_{stamp}{i_ext}",
            fallback_stem=f"img_{i_idx}_{stamp}",
            ext=i_ext,
            max_len=96,
        )
        saved_img, _img_err = _download_binary_file(
            img_url, _unique_path(out_dir, i_name), max_bytes=_MAX_IMAGE_BYTES, timeout=12, expected_kind="image"
        )
        if saved_img:
            out["image_paths"].append(str(saved_img.resolve()))

    full_body = body_text + "".join(att_texts)
    if len(full_body) > 28000:
        full_body = full_body[:28000] + "\n…（全文過長，已截取前 28,000 字）"

    fname = sanitize_filename_with_ext(
        f"{title_hint or page_title or 'article'}_{stamp}.md",
        fallback_stem=f"article_{stamp}",
        ext=".md",
        max_len=96,
    )
    out_path = _unique_path(out_dir, fname)
    final_title = title_hint or page_title or "網路文章素材"
    att_note = (
        f"- **已下載原始附件**：{', '.join(Path(p).name for p in out['attachment_paths'])}\n"
        if out["attachment_paths"]
        else ""
    )
    vid_note = f"- **偵測到頁面內嵌影片**：{len(parser.video_urls)} 支\n" if parser.video_urls else ""
    md_body = (
        f"# {final_title}\n\n"
        f"- **真實原文網址**：{out['resolved_url']}\n"
        f"{att_note}"
        f"{vid_note}"
        f"- **下載時間**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
        f"---\n\n{full_body}\n"
    )
    out_path.write_text(md_body, encoding="utf-8")

    out["ok"] = True
    out["text"] = full_body
    out["article_path"] = str(out_path.resolve())
    out["embedded_videos"] = list(parser.video_urls)
    extra_bits = []
    if out["attachment_paths"]:
        extra_bits.append(f"原始附件 {len(out['attachment_paths'])} 份")
    if parser.video_urls:
        extra_bits.append(f"內嵌影片 {len(parser.video_urls)} 支")
    if out["image_paths"]:
        extra_bits.append(f"圖片 {len(out['image_paths'])} 張")
    suffix = f"（含{'、'.join(extra_bits)}）" if extra_bits else ""
    out["message"] = f"已下載真實原文（約 {len(full_body)} 字）{suffix}"
    return out


def download_web_material(
    record: Dict[str, Any],
    output_dir: Optional[Path] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    gnews_origin: str = "https://news.google.com",
) -> DownloadedMaterial:
    """Download real original materials: resolves redirects, saves PDF/DOCX/article, and downloads original/embedded video."""
    if cancel_check and cancel_check():
        raise InterruptedError("使用者已取消下載網路素材")

    title = str(record.get("title") or "未命名素材").strip()
    url = str(record.get("url") or "").strip()
    source = str(record.get("source") or "網路來源").strip()
    channel = str(record.get("channel") or "新聞動態").strip()
    pub_date = str(record.get("date") or record.get("published_date") or "").strip()
    snippet = str(record.get("snippet") or "").strip()

    mat_dir = Path(output_dir) if output_dir else get_exports_dir("web_materials")
    mat_dir.mkdir(parents=True, exist_ok=True)

    # First resolve Google News RSS redirect link if needed!
    resolved_url = url
    resolve_warn = ""
    if url and is_google_news_url(url):
        if progress_cb:
            progress_cb(1, 3, f"正在還原真實來源網址：{title[:26]}…")
        resolved_url, resolve_warn = resolve_google_news_url(url, gnews_origin=gnews_origin)

    is_vid = is_video_url(resolved_url, channel)
    mat = DownloadedMaterial(
        title=title,
        url=url,
        resolved_url=resolved_url,
        source=source,
        channel=channel,
        published_date=pub_date,
        snippet=snippet,
        material_type="video" if is_vid else "article",
    )
    if resolve_warn:
        mat.warnings.append(resolve_warn)

    # ---- Case 1: Video link (direct .mp4 or YouTube/Bilibili/etc.) ----
    if is_vid:
        if progress_cb:
            progress_cb(2, 3, f"正在下載原片：{title[:28]}…")
        if resolved_url and not is_google_news_url(resolved_url):
            ok_v, msg_v, vid_p, sub_p = download_public_video(resolved_url, output_dir=mat_dir)
            if ok_v and vid_p and vid_p.exists():
                mat.video_path = str(vid_p.resolve())
                mat.original_file_path = mat.video_path
                if sub_p and sub_p.exists():
                    mat.subtitle_path = str(sub_p.resolve())
                mat.download_status = msg_v + (f"（含字幕：{sub_p.name}）" if sub_p else "")
            else:
                mat.warnings.append(msg_v)
                mat.download_status = f"原片未下載成功（{msg_v}），已保留影片資訊供 AI 整理"
        else:
            msg_no = resolve_warn or "無法解析真實影片網址"
            mat.warnings.append(msg_no)
            mat.download_status = f"無法取得原片網址（{msg_no}）"

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        note_name = sanitize_filename_with_ext(
            f"{title}_info_{stamp}.md", fallback_stem=f"video_info_{stamp}", ext=".md", max_len=96
        )
        note_p = _unique_path(mat_dir, note_name)
        mat.article_text = f"標題：{title}\n來源：{source}\n日期：{pub_date}\n真實網址：{resolved_url}\n摘要：{snippet}".strip()
        note_p.write_text(
            f"# {title}\n\n- 來源：{source}\n- 類型：{channel}\n- 真實網址：{resolved_url}\n"
            f"- 已下載原片：{mat.video_path or '（未下載）'}\n\n{snippet}\n",
            encoding="utf-8",
        )
        mat.article_path = str(note_p.resolve())
        mat.warnings = list(dict.fromkeys(w for w in mat.warnings if w))
        return mat

    # ---- Case 2: Article / Public Tender / Document URL ----
    if progress_cb:
        progress_cb(2, 3, f"正在下載原始資料（文章／附件／內嵌影片）：{title[:24]}…")
    if resolved_url and not is_google_news_url(resolved_url):
        src_res = fetch_original_source(
            resolved_url,
            output_dir=mat_dir,
            title_hint=title,
            gnews_origin=gnews_origin,
        )
        mat.resolved_url = src_res.get("resolved_url") or resolved_url
        mat.warnings.extend(src_res.get("warnings") or [])
        if src_res["ok"]:
            mat.material_type = src_res["material_type"]
            mat.article_text = src_res["text"]
            mat.article_path = src_res["article_path"]
            mat.original_file_path = src_res["original_file_path"]
            mat.attachment_paths = src_res["attachment_paths"]
            mat.image_paths = src_res["image_paths"]
            mat.download_status = src_res["message"]

            # If the webpage embedded a real video, download it automatically so we can clip & weave it in!
            for emb_vid in src_res.get("embedded_videos", [])[:2]:
                if cancel_check and cancel_check():
                    raise InterruptedError("使用者已取消下載內嵌原片")
                ok_ev, msg_ev, ev_p, ev_sub = download_public_video(emb_vid, output_dir=mat_dir)
                if ok_ev and ev_p and ev_p.exists():
                    mat.video_path = str(ev_p.resolve())
                    if ev_sub and ev_sub.exists():
                        mat.subtitle_path = str(ev_sub.resolve())
                    mat.download_status += f" ＋ {msg_ev}"
                    break
                else:
                    mat.warnings.append(f"偵測到頁面內嵌影片（{emb_vid}），但下載未完成：{msg_ev}")
            mat.warnings = list(dict.fromkeys(w for w in mat.warnings if w))
            return mat
        if src_res.get("message"):
            mat.warnings.append(src_res["message"])

    # Graceful honest fallback: save RSS metadata without pretending we got full webpage text
    mat.warnings = list(dict.fromkeys(w for w in mat.warnings if w))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fb_name = sanitize_filename_with_ext(
        f"{title}_摘要_{stamp}.md", fallback_stem=f"article_digest_{stamp}", ext=".md", max_len=96
    )
    fb_p = _unique_path(mat_dir, fb_name)
    fallback_txt = f"標題：{title}\n來源：{source}\n日期：{pub_date}\n真實網址：{mat.resolved_url}\n\n搜尋摘要：\n{snippet or title}"
    fb_p.write_text(
        f"# {title}\n\n"
        f"- **來源**：{source}\n"
        f"- **原始連結**：{mat.resolved_url}\n"
        f"- **狀態提醒**：未能直接抓取原文正文（{'；'.join(mat.warnings) or '來源受限'}），以下為搜尋摘要。\n\n"
        f"---\n\n{snippet or title}\n",
        encoding="utf-8",
    )
    mat.article_text = fallback_txt
    mat.article_path = str(fb_p.resolve())
    mat.download_status = f"未能抓取完整原文（已改存搜尋摘要；原因：{mat.warnings[0] if mat.warnings else '來源受限'}）"
    return mat
