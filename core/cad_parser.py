"""Multi-format engineering drawing & property diagram preprocessor (DXF, PDF, TIFF, PNG/JPG)."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from core.paths import get_data_dir

SUPPORTED_DRAWING_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".dxf", ".pdf"}
_FONT_CACHE: Dict[int, Any] = {}


def _get_cjk_font(size: int = 14):
    """Load a system CJK TrueType font so Chinese labels render cleanly (never tofu boxes)."""
    if size in _FONT_CACHE:
        return _FONT_CACHE[size]
    candidates = [
        Path(r"C:\Windows\Fonts\msjh.ttc"),
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\mingliu.ttc"),
        Path(r"C:\Windows\Fonts\simsun.ttc"),
        Path(r"C:\Windows\Fonts\simhei.ttf"),
        Path(r"C:\Windows\Fonts\YuGothR.ttc"),
        Path(r"C:\Windows\Fonts\msgothic.ttc"),
        Path(r"C:\Windows\Fonts\malgun.ttf"),
        Path(r"C:\Windows\Fonts\msjhbd.ttc"),
        Path(r"C:\Windows\Fonts\msyhbd.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    ]
    for fp in candidates:
        if fp.exists():
            try:
                f = ImageFont.truetype(str(fp), size)
                _FONT_CACHE[size] = f
                return f
            except Exception:
                continue
    f = ImageFont.load_default()
    _FONT_CACHE[size] = f
    return f


@dataclass
class DrawingMetadata:
    source_path: str
    file_type: str  # "image" | "dxf" | "pdf"
    preview_image_path: str
    layers: Dict[str, int] = field(default_factory=dict)
    blocks: Dict[str, int] = field(default_factory=dict)
    entity_counts: Dict[str, int] = field(default_factory=dict)
    annotations: List[str] = field(default_factory=list)
    summary_text: str = ""
    warning: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _preview_cache_path(src: Path, suffix: str = ".png") -> Path:
    cache_dir = get_data_dir() / "drawing_previews"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.md5(f"{src.resolve()}_{src.stat().st_mtime_ns}".encode("utf-8")).hexdigest()[:12]
    return cache_dir / f"{src.stem[:24]}_{key}{suffix}"


def _parse_dxf_ascii(path: Path) -> Dict[str, Any]:
    """Deterministic pure-Python ASCII DXF parser extracting layers, block inserts, lines, circles, and texts."""
    raw = path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "cp950", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = raw.decode("utf-8", errors="replace")

    lines = [ln.rstrip("\r\n") for ln in text.splitlines()]
    pairs: List[Tuple[int, str]] = []
    i = 0
    while i + 1 < len(lines):
        try:
            code = int(lines[i].strip())
        except ValueError:
            i += 1
            continue
        pairs.append((code, lines[i + 1].strip()))
        i += 2

    in_entities = False
    cur_type = ""
    cur_data: Dict[str, Any] = {}
    entities: List[Dict[str, Any]] = []

    def _flush():
        if cur_type:
            entities.append({"type": cur_type, **cur_data})

    idx = 0
    while idx < len(pairs):
        code, val = pairs[idx]
        if code == 0 and val == "SECTION":
            if idx + 1 < len(pairs) and pairs[idx + 1][0] == 2 and pairs[idx + 1][1].upper() == "ENTITIES":
                in_entities = True
                idx += 2
                continue
        if code == 0 and val == "ENDSEC":
            if in_entities:
                _flush()
                cur_type = ""
                cur_data = {}
                in_entities = False
            idx += 1
            continue

        if in_entities:
            if code == 0:
                _flush()
                cur_type = val.upper()
                cur_data = {"layer": "0", "pts": []}
            else:
                if code == 8:
                    cur_data["layer"] = val or "0"
                elif code == 2:
                    cur_data["name"] = val
                elif code == 1:
                    cur_data["text"] = val
                elif code == 10:
                    try:
                        v = float(val)
                        if math.isfinite(v):
                            cur_data.setdefault("x", v)
                            cur_data["last_x"] = v
                    except ValueError:
                        pass
                elif code == 20:
                    try:
                        y_v = float(val)
                        if math.isfinite(y_v):
                            cur_data.setdefault("y", y_v)
                            if "last_x" in cur_data:
                                cur_data["pts"].append((cur_data["last_x"], y_v))
                    except ValueError:
                        pass
                elif code == 11:
                    try:
                        v = float(val)
                        if math.isfinite(v):
                            cur_data["x2"] = v
                    except ValueError:
                        pass
                elif code == 21:
                    try:
                        v = float(val)
                        if math.isfinite(v):
                            cur_data["y2"] = v
                    except ValueError:
                        pass
                elif code == 40:
                    try:
                        v = float(val)
                        if math.isfinite(v) and v >= 0:
                            cur_data["r"] = v
                    except ValueError:
                        pass
        idx += 1

    layers = Counter()
    blocks = Counter()
    entity_counts = Counter()
    annotations: List[str] = []

    for ent in entities:
        et = ent["type"]
        entity_counts[et] += 1
        layers[ent.get("layer", "0")] += 1
        if et == "INSERT" and ent.get("name"):
            blocks[str(ent["name"])] += 1
        elif et in ("TEXT", "MTEXT") and ent.get("text"):
            clean_t = re.sub(r"\\[A-Za-z0-9]+;|\{|\}", "", str(ent["text"])).strip()
            if clean_t:
                annotations.append(clean_t)

    return {
        "entities": entities,
        "layers": dict(layers.most_common(40)),
        "blocks": dict(blocks.most_common(40)),
        "entity_counts": dict(entity_counts),
        "annotations": annotations[:80],
    }


def _render_dxf_preview(parsed: Dict[str, Any], out_path: Path) -> Path:
    """Render parsed DXF entities to a crisp 1100x760 engineering blueprint PNG."""
    w, h = 1100, 760
    img = Image.new("RGB", (w, h), (15, 28, 52))  # Engineering blueprint navy
    draw = ImageDraw.Draw(img)

    # Collect coordinates for bounding box
    xs: List[float] = []
    ys: List[float] = []
    for ent in parsed["entities"]:
        for key_x, key_y in (("x", "y"), ("x2", "y2")):
            if key_x in ent and key_y in ent:
                xs.append(ent[key_x])
                ys.append(ent[key_y])
        for px, py in ent.get("pts", []):
            xs.append(px)
            ys.append(py)
        if ent["type"] == "CIRCLE" and "x" in ent and "y" in ent and "r" in ent:
            xs.extend([ent["x"] - ent["r"], ent["x"] + ent["r"]])
            ys.extend([ent["y"] - ent["r"], ent["y"] + ent["r"]])

    # Subtle blueprint grid
    for gx in range(40, w, 50):
        draw.line([(gx, 30), (gx, h - 40)], fill=(25, 44, 76), width=1)
    for gy in range(30, h - 30, 50):
        draw.line([(40, gy), (w - 40, gy)], fill=(25, 44, 76), width=1)

    font_lbl = _get_cjk_font(13)
    font_foot = _get_cjk_font(13)

    # Filter extreme coordinates (> 1e12) that would overflow max - min into Inf
    xs = [v for v in xs if math.isfinite(v) and abs(v) <= 1e12]
    ys = [v for v in ys if math.isfinite(v) and abs(v) <= 1e12]

    if xs and ys:
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        raw_span_x = max_x - min_x
        raw_span_y = max_y - min_y
        span_x = max(1e-3, raw_span_x) if math.isfinite(raw_span_x) else 1.0
        span_y = max(1e-3, raw_span_y) if math.isfinite(raw_span_y) else 1.0
        pad = 64
        scale = min((w - 2 * pad) / span_x, (h - 2 * pad - 36) / span_y)
        if not math.isfinite(scale) or scale <= 0.0:
            scale = 1.0

        def to_px(x: float, y: float) -> Tuple[int, int]:
            fx = pad + (x - min_x) * scale
            fy = (h - pad - 24) - (y - min_y) * scale
            px = int(max(-w * 2, min(w * 3, fx))) if math.isfinite(fx) else pad
            py = int(max(-h * 2, min(h * 3, fy))) if math.isfinite(fy) else pad
            return px, py

        layer_palette = [
            (147, 197, 253), (94, 234, 212), (253, 224, 71),
            (252, 165, 165), (196, 181, 253), (134, 239, 172),
        ]
        layer_names = list(parsed["layers"].keys())

        def layer_color(layer: str) -> Tuple[int, int, int]:
            idx = layer_names.index(layer) if layer in layer_names else 0
            return layer_palette[idx % len(layer_palette)]

        for ent in parsed["entities"]:
            et = ent["type"]
            col = layer_color(ent.get("layer", "0"))
            if et == "LINE" and all(k in ent for k in ("x", "y", "x2", "y2")):
                draw.line([to_px(ent["x"], ent["y"]), to_px(ent["x2"], ent["y2"])], fill=col, width=2)
            elif et in ("LWPOLYLINE", "POLYLINE") and len(ent.get("pts", [])) >= 2:
                pts = [to_px(px, py) for px, py in ent["pts"]]
                draw.line(pts, fill=col, width=2)
            elif et == "CIRCLE" and all(k in ent for k in ("x", "y", "r")):
                cx, cy = to_px(ent["x"], ent["y"])
                raw_r = ent["r"] * scale
                rr = max(3, min(max(w, h), int(raw_r))) if math.isfinite(raw_r) else 6
                draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=col, width=2)
            elif et == "INSERT" and "x" in ent and "y" in ent:
                cx, cy = to_px(ent["x"], ent["y"])
                draw.rectangle([cx - 6, cy - 6, cx + 6, cy + 6], outline=(251, 191, 36), fill=(217, 119, 6), width=2)
                lbl = str(ent.get("name", ""))[:14]
                if lbl:
                    draw.text((cx + 9, cy - 7), lbl, fill=(254, 240, 138), font=font_lbl)
            elif et in ("TEXT", "MTEXT") and "x" in ent and "y" in ent:
                cx, cy = to_px(ent["x"], ent["y"])
                lbl = str(ent.get("text", ""))[:22]
                if lbl:
                    draw.text((cx, cy), lbl, fill=(226, 232, 240), font=font_lbl)

    # Footer metadata bar
    draw.rectangle([0, h - 34, w, h], fill=(10, 18, 34))
    footer = (
        f"CAD DXF 工程藍圖預覽  |  圖層: {len(parsed['layers'])}  |  "
        f"設備圖塊: {sum(parsed['blocks'].values())}  |  實體: {len(parsed['entities'])}"
    )
    draw.text((16, h - 26), footer, fill=(148, 163, 184), font=font_foot)
    img.save(out_path, format="PNG")
    return out_path


def _prepare_pdf_drawing(path: Path) -> DrawingMetadata:
    """Render first page of a PDF drawing (via pypdfium2/fitz if installed, or embedded image/text preview)."""
    out_png = _preview_cache_path(path, ".png")
    annotations: List[str] = []
    preview_ready = False
    warning = ""

    # 1. Try pypdfium2 if available
    try:
        import pypdfium2 as pdfium  # type: ignore

        pdf = pdfium.PdfDocument(str(path))
        if len(pdf) > 0:
            bmp = pdf[0].render(scale=2.0).to_pil()
            bmp.save(out_png, format="PNG")
            preview_ready = True
    except Exception:
        pass

    # 2. Try PyMuPDF (fitz) if available
    if not preview_ready:
        try:
            import fitz  # type: ignore

            doc = fitz.open(str(path))
            if len(doc) > 0:
                pix = doc[0].get_pixmap(dpi=150)
                pix.save(str(out_png))
                preview_ready = True
            doc.close()
        except Exception:
            pass

    # 3. Extract text and embedded image via pypdf
    from pypdf import PdfReader

    page_count = 0
    try:
        reader = PdfReader(str(path))
        page_count = len(reader.pages)
        for idx, page in enumerate(reader.pages[:5], start=1):
            txt = (page.extract_text() or "").strip()
            if txt:
                for ln in txt.splitlines():
                    s = ln.strip()
                    if s:
                        annotations.append(s[:120])
            if not preview_ready and idx == 1:
                try:
                    imgs = list(getattr(page, "images", []))
                    if imgs:
                        out_png.write_bytes(bytes(imgs[0].data))
                        with Image.open(out_png) as im:
                            im.convert("RGB").save(out_png, format="PNG")
                        preview_ready = True
                except Exception:
                    pass
    except Exception as exc:
        warning = f"PDF 解析異常：{exc}"

    if not preview_ready:
        # Render a clean technical summary card PNG so preview pane always displays cleanly
        img = Image.new("RGB", (900, 600), (248, 250, 252))
        draw = ImageDraw.Draw(img)
        font_hdr = _get_cjk_font(16)
        font_body = _get_cjk_font(14)
        draw.rectangle([0, 0, 900, 56], fill=(30, 58, 138))
        draw.text((20, 18), f"PDF 工程圖摘要：{path.name}（共 {page_count} 頁）", fill=(255, 255, 255), font=font_hdr)
        y = 78
        for ln in (annotations[:18] or ["（此 PDF 為向量／掃描格式，安裝 pypdfium2 可啟用高解析度整頁渲染）"]):
            draw.text((24, y), ln[:68], fill=(30, 41, 59), font=font_body)
            y += 28
        img.save(out_png, format="PNG")
        if not warning:
            warning = "PDF 未內嵌點陣圖且未安裝 pypdfium2，已提取圖面文字並產生摘要預覽。"

    summary = (
        f"PDF 工程圖共 {page_count} 頁，擷取文字標註 {len(annotations)} 行。"
        + (f" 關鍵標註：{' / '.join(annotations[:4])}" if annotations else "")
    )
    return DrawingMetadata(
        source_path=str(path.resolve()),
        file_type="pdf",
        preview_image_path=str(out_png.resolve()),
        entity_counts={"pages": page_count},
        annotations=annotations[:40],
        summary_text=summary,
        warning=warning,
    )


def prepare_drawing(path: Path | str) -> DrawingMetadata:
    """Load any supported property/engineering diagram (DXF, PDF, TIFF, PNG/JPG) into a unified preview + metadata."""
    p = Path(path)
    ext = p.suffix.lower()
    if not p.exists():
        return DrawingMetadata(str(p), "unknown", "", warning="檔案不存在")

    if ext == ".dxf":
        try:
            parsed = _parse_dxf_ascii(p)
            out_png = _render_dxf_preview(parsed, _preview_cache_path(p, ".png"))
            blk_str = "、".join(f"{k}×{v}" for k, v in list(parsed["blocks"].items())[:8]) or "無圖塊插入"
            lay_str = "、".join(f"{k}({v})" for k, v in list(parsed["layers"].items())[:8]) or "預設圖層"
            summary = (
                f"CAD (.dxf) 確定性解析：共 {len(parsed['entities'])} 個幾何實體、"
                f"{len(parsed['layers'])} 個圖層（{lay_str}）；"
                f"偵測設備／圖塊點位共 {sum(parsed['blocks'].values())} 處（{blk_str}）；"
                f"文字標註 {len(parsed['annotations'])} 筆。"
            )
            return DrawingMetadata(
                source_path=str(p.resolve()),
                file_type="dxf",
                preview_image_path=str(out_png.resolve()),
                layers=parsed["layers"],
                blocks=parsed["blocks"],
                entity_counts=parsed["entity_counts"],
                annotations=parsed["annotations"],
                summary_text=summary,
            )
        except Exception as exc:
            return DrawingMetadata(str(p.resolve()), "dxf", "", warning=f"DXF 解析異常：{exc}")

    if ext == ".pdf":
        return _prepare_pdf_drawing(p)

    # Standard raster image (including TIFF)
    if ext in {".tif", ".tiff"}:
        try:
            out_png = _preview_cache_path(p, ".png")
            with Image.open(p) as im:
                im.convert("RGB").save(out_png, format="PNG")
            return DrawingMetadata(
                source_path=str(p.resolve()),
                file_type="image",
                preview_image_path=str(out_png.resolve()),
                summary_text=f"TIFF 高解析圖檔：{p.name}",
            )
        except Exception as exc:
            return DrawingMetadata(str(p.resolve()), "image", "", warning=f"TIFF 無法讀取：{exc}")

    return DrawingMetadata(
        source_path=str(p.resolve()),
        file_type="image",
        preview_image_path=str(p.resolve()),
        summary_text=f"圖檔：{p.name}",
    )
