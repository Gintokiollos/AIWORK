"""Shared defensive sanitization helpers (XML safety, finite math, paths, URLs, bool parsing)."""

from __future__ import annotations

import math
import re
from typing import Any, Optional
from urllib.parse import urlsplit

# XML 1.0 illegal control characters (excluding \t=0x09, \n=0x0A, \r=0x0D)
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def clean_xml_text(val: Any) -> str:
    """Strip XML 1.0 illegal control characters so openpyxl and python-docx never crash."""
    if val is None:
        return ""
    return _XML_ILLEGAL_RE.sub("", str(val))


def safe_float(
    val: Any,
    default: float = 0.0,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
) -> float:
    """Parse a finite float safely; rejects NaN and Inf and always applies min/max bounds."""
    num: float
    try:
        parsed = float(val)
        num = parsed if math.isfinite(parsed) else default
    except (TypeError, ValueError):
        num = default
    if math.isfinite(num):
        if min_val is not None and num < min_val:
            num = min_val
        if max_val is not None and num > max_val:
            num = max_val
    return num


def safe_int(val: Any, default: int = 0, min_val: Optional[int] = None, max_val: Optional[int] = None) -> int:
    """Parse an integer safely (handles bool, ±inf/nan, '5s', '10.0') and always applies min/max bounds."""
    num: int
    if isinstance(val, bool):
        num = int(val)
    elif isinstance(val, float):
        if math.isfinite(val):
            num = int(val)
        else:
            num = default
    else:
        try:
            num = int(val)
        except (TypeError, ValueError, OverflowError):
            try:
                f = float(val)
                num = int(f) if math.isfinite(f) else default
            except (TypeError, ValueError, OverflowError):
                m = re.search(r"-?\d+", str(val or ""))
                num = int(m.group(0)) if m else default
    if min_val is not None and num < min_val:
        num = min_val
    if max_val is not None and num > max_val:
        num = max_val
    return num


def safe_bool(val: Any, default: bool = False) -> bool:
    """Parse booleans safely so strings like 'false', '0', 'no' return False."""
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return bool(val) if math.isfinite(val) else default
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "y", "on", "是"):
        return True
    if s in ("false", "0", "no", "n", "off", "", "none", "null", "否"):
        return False
    return default


def _guard_windows_reserved(stem: str) -> str:
    base = stem.split(".")[0].strip().upper()
    if base in WINDOWS_RESERVED_NAMES:
        return f"_{stem}"
    return stem


def sanitize_path_component(name: str, fallback: str = "item", max_len: int = 60) -> str:
    """Sanitize a single folder name or filename stem (blocks path traversal & Windows reserved devices)."""
    clean = clean_xml_text(name).replace("..", "_")
    clean = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" ._")
    if not clean:
        clean = fallback
    clean = clean[:max_len].strip(" ._") or fallback
    return _guard_windows_reserved(clean)


def sanitize_filename_with_ext(name: str, fallback_stem: str, ext: str, max_len: int = 120) -> str:
    """Sanitize a filename while ALWAYS preserving a clean single-dot extension and guarding Windows reserved names."""
    ext_body = re.sub(r'[<>:"/\\|?*\r\n\t\s]+', "", ext or "").replace("..", ".").lstrip(".")
    ext_body = re.sub(r"[^A-Za-z0-9_+-]+", "", ext_body)
    clean_ext = f".{ext_body}" if ext_body else ""

    raw = clean_xml_text(name).replace("..", "_")
    raw = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", raw)
    raw = re.sub(r"_+", "_", raw).strip(" ._")

    if clean_ext and raw.lower().endswith(clean_ext.lower()):
        stem = raw[: -len(clean_ext)].strip(" ._")
    else:
        stem = raw

    if not stem:
        stem = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", fallback_stem or "file").strip(" ._") or "file"

    max_stem = max(1, max_len - len(clean_ext))
    stem = stem[:max_stem].strip(" ._") or "file"
    stem = _guard_windows_reserved(stem)
    return f"{stem}{clean_ext}"


def is_safe_http_url(url: str) -> bool:
    """Allow only valid http:// or https:// URLs with a hostname (blocks file://, CRLF injection, flag injection)."""
    raw = (url or "").strip()
    if not raw or raw.startswith("-"):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in raw):
        return False
    try:
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        host = parsed.hostname
        if not host or not host.strip():
            return False
        # Verify port if present is a valid integer
        _ = parsed.port
        return True
    except Exception:
        return False
