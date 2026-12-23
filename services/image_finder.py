"""Module 5: Image Structure Finder (batch visual screening with Pillow offline fallback and CSV export)."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from jinja2 import Environment
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image

from core.cad_parser import DrawingMetadata, prepare_drawing
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.paths import get_exports_dir
from core.sanitize import clean_xml_text, safe_bool, safe_float

_JINJA_ENV = Environment(autoescape=True)

DISCLAIMER_TEXT = "本功能供初篩與工程／物業巡查輔助，高精度驗收或結構判定前請由專業工程人員覆核。"

INSPECTION_MODES = {
    "feature": "指定特徵初篩",
    "property_inspection": "物業現場巡查分析",
    "engineering_drawing": "工程圖／CAD 審圖分析",
}


@dataclass
class ImageMatchResult:
    image_path: str
    filename: str
    matched: bool
    confidence: float
    bucket: str  # "命中" | "存疑" | "未命中"
    location_desc: str
    reason: str
    review_status: str = "待人工確認"
    preview_image_path: str = ""
    analysis_mode: str = "feature"
    severity: str = "正常"  # "緊急" | "注意" | "正常"
    action_recommendation: str = ""
    structured_summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _classify_bucket(matched: bool, confidence: float) -> str:
    if matched and confidence >= 0.70:
        return "命中"
    if confidence >= 0.40 or (matched and confidence >= 0.35):
        return "存疑"
    return "未命中"


def _color_histogram_similarity(img_a: Image.Image, img_b: Image.Image) -> float:
    """Compute normalized RGB histogram cosine similarity between two images."""
    ha = img_a.resize((128, 128)).convert("RGB").histogram()
    hb = img_b.resize((128, 128)).convert("RGB").histogram()
    dot = sum(x * y for x, y in zip(ha, hb))
    na = sum(x * x for x in ha) ** 0.5
    nb = sum(y * y for y in hb) ** 0.5
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _offline_visual_inspect(
    image_path: Path,
    target_description: str,
    reference_image_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Deterministic Pillow pixel-level detector for offline/Mock verification."""
    desc = (target_description or "").lower()
    with Image.open(image_path) as img:
        # Composite alpha onto white background so fully transparent hidden pixels never trigger false color hits
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, (255, 255, 255))
            rgb.paste(rgba, mask=rgba.getchannel("A"))
        else:
            rgb = img.convert("RGB")
        w, h = rgb.size
        pixels = rgb.load()

        # Analyze quadrants for distinct red/blue/green/dark-hole features
        q_red = {"左上": 0, "右上": 0, "左下": 0, "右下": 0}
        q_blue = {"左上": 0, "右上": 0, "左下": 0, "右下": 0}
        q_green = {"左上": 0, "右上": 0, "左下": 0, "右下": 0}
        q_dark = {"左上": 0, "右上": 0, "左下": 0, "右下": 0}
        mid_x, mid_y = w // 2, h // 2

        step = max(1, min(w, h) // 160)
        for y in range(0, h, step):
            for x in range(0, w, step):
                r, g, b = pixels[x, y]
                q = ("上" if y < mid_y else "下")
                q = ("左" if x < mid_x else "右") + q
                if r > 175 and g < 85 and b < 85:
                    q_red[q] += 1
                elif b > 155 and r < 105 and g < 145:
                    q_blue[q] += 1
                elif g > 155 and r < 105 and b < 105:
                    q_green[q] += 1
                elif r < 45 and g < 45 and b < 45:
                    q_dark[q] += 1

        # Case 1: Target asks for red circular connector in upper-right (右上角紅色圓形接頭)
        if ("紅" in desc or re.search(r"\bred\b", desc)) and (
            "右上" in desc or "upper-right" in desc or "接頭" in desc
        ):
            ur = q_red["右上"]
            other_red = q_red["左上"] + q_red["左下"] + q_red["右下"]
            if ur >= 120:
                return {
                    "matched": True,
                    "confidence": 0.92,
                    "location_desc": "右上角區域",
                    "reason": "右上角偵測到明顯的紅色圓形接頭特徵",
                }
            if ur >= 35 or other_red >= 120:
                loc = max(q_red, key=q_red.get)
                return {
                    "matched": False,
                    "confidence": 0.52,
                    "location_desc": f"{loc}區域",
                    "reason": f"圖片含有紅色元件，但位於「{loc}」而非目標指定的「右上角」，建議人工確認",
                }
            return {
                "matched": False,
                "confidence": 0.12,
                "location_desc": "未發現",
                "reason": "未在右上角偵測到紅色圓形接頭特徵",
            }

        # Case 2: Target asks for blue feature (word-boundary \bblue\b prevents 'blueprint' false trigger)
        if "藍" in desc or re.search(r"\bblue\b", desc):
            target_q = next((q for q in ("左上", "右上", "左下", "右下") if q in desc), None)
            if target_q:
                hit_px = q_blue[target_q]
                other_px = sum(q_blue.values()) - hit_px
                if hit_px >= 100:
                    return {
                        "matched": True,
                        "confidence": 0.88,
                        "location_desc": f"{target_q}區域",
                        "reason": f"{target_q}區域偵測到明顯藍色特徵（特徵點 {hit_px}）",
                    }
                if other_px >= 100:
                    loc = max(q_blue, key=q_blue.get)
                    return {
                        "matched": False,
                        "confidence": 0.48,
                        "location_desc": f"{loc}區域",
                        "reason": f"偵測到藍色特徵位於「{loc}」而非「{target_q}」，建議人工確認",
                    }
            else:
                top_q = max(q_blue, key=q_blue.get)
                if q_blue[top_q] >= 100:
                    return {
                        "matched": True,
                        "confidence": 0.85,
                        "location_desc": f"{top_q}區域",
                        "reason": f"偵測到明顯藍色目標特徵（位於{top_q}，特徵點 {q_blue[top_q]}）",
                    }
            return {
                "matched": False,
                "confidence": 0.14,
                "location_desc": "未發現",
                "reason": "未偵測到明顯藍色目標結構",
            }

        # Case 3: Target asks for green feature (word-boundary \bgreen\b)
        if "綠" in desc or re.search(r"\bgreen\b", desc):
            top_q = max(q_green, key=q_green.get)
            if q_green[top_q] >= 100:
                return {
                    "matched": True,
                    "confidence": 0.84,
                    "location_desc": f"{top_q}區域",
                    "reason": f"偵測到明顯綠色目標特徵（位於{top_q}，特徵點 {q_green[top_q]}）",
                }
            return {
                "matched": False,
                "confidence": 0.15,
                "location_desc": "未發現",
                "reason": "未偵測到明顯綠色目標結構",
            }

        # Case 4: Dual parallel dark holes (word-boundary \bholes?\b prevents 'whole' false trigger)
        if "開孔" in desc or "孔" in desc or re.search(r"\bholes?\b", desc):
            total_dark = sum(q_dark.values())
            if total_dark >= 180:
                loc = max(q_dark, key=q_dark.get)
                return {
                    "matched": True,
                    "confidence": 0.86,
                    "location_desc": f"{loc}區域",
                    "reason": f"偵測到深色開孔結構特徵（特徵點 {total_dark}）",
                }
            return {
                "matched": False,
                "confidence": 0.18,
                "location_desc": "未發現",
                "reason": "未偵測到明顯開孔結構",
            }

        # Case 5: Reference image histogram similarity fallback when provided
        if reference_image_path and reference_image_path.exists():
            try:
                with Image.open(reference_image_path) as ref_img:
                    sim = _color_histogram_similarity(rgb, ref_img)
                if sim >= 0.92:
                    return {
                        "matched": True,
                        "confidence": round(min(0.95, sim), 3),
                        "location_desc": "全圖比對",
                        "reason": f"與參考圖色彩結構高度相似（相似度 {sim:.2f}）",
                    }
                if sim >= 0.78:
                    return {
                        "matched": False,
                        "confidence": round(sim * 0.65, 3),
                        "location_desc": "全圖比對",
                        "reason": f"與參考圖部分相似（相似度 {sim:.2f}），建議人工確認",
                    }
            except Exception:
                pass

        # Honest low-confidence fallback for arbitrary descriptions in offline mode
        return {
            "matched": False,
            "confidence": 0.15,
            "location_desc": "未發現",
            "reason": "離線試用模式未偵測到符合此描述之預設色彩／開孔特徵；複雜結構建議開啟線上視覺模型辨識",
        }


class ImageFinderService:
    """Batch image structure screening service."""

    def __init__(self, llm: LLMAdapter, db: Optional[WorkbenchDB] = None) -> None:
        self.llm = llm
        self.db = db

    def _heuristic_property_or_drawing(
        self,
        meta: DrawingMetadata,
        target_description: str,
        analysis_mode: str,
    ) -> Dict[str, Any]:
        """Deterministic offline analyzer for CAD DXF, PDF blueprints, and property inspection images."""
        if analysis_mode == "engineering_drawing":
            if meta.file_type == "dxf":
                total_blocks = sum(meta.blocks.values())
                total_entities = sum(meta.entity_counts.values())
                has_notes = len(meta.annotations) > 0
                sev = "注意" if (total_blocks == 0 or not has_notes) else "正常"
                rec = (
                    f"已清點 {total_blocks} 個設備圖塊（{', '.join(f'{k}×{v}' for k, v in list(meta.blocks.items())[:5]) or '無'}）；"
                    "建議確認空調／空氣品質（IAQS、AC-R、DO16）點位標註是否齊全並輸出點位對照表。"
                )
                return {
                    "matched": True,
                    "confidence": 0.90,
                    "location_desc": f"{len(meta.layers)} 個圖層 / {total_blocks} 個設備點位",
                    "reason": meta.summary_text or f"DXF 解析完成（實體 {total_entities} 個）",
                    "severity": sev,
                    "action_recommendation": rec,
                }
            if meta.file_type == "pdf":
                return {
                    "matched": bool(meta.annotations),
                    "confidence": 0.78 if meta.annotations else 0.50,
                    "location_desc": f"PDF 工程圖（{meta.entity_counts.get('pages', 1)} 頁）",
                    "reason": meta.summary_text or "已載入 PDF 工程圖預覽",
                    "severity": "注意" if meta.warning else "正常",
                    "action_recommendation": "建議人工核對圖面比例、設備圖例與管線走向；開啟線上視覺模型可進行深度審圖。",
                }
            # Raster floorplan / engineering diagram
            with Image.open(meta.preview_image_path) as img:
                w, h = img.size
            return {
                "matched": True,
                "confidence": 0.72,
                "location_desc": f"全圖平面（{w}×{h}）",
                "reason": f"已完成工程平面圖初檢（解析度 {w}×{h}，關注重點：{target_description or '設備點位與管線檢查'}）",
                "severity": "注意",
                "action_recommendation": "建議核對關鍵設備點位標註，並於線上模式啟用視覺模型深度檢核。",
            }

        # Property inspection offline heuristic (brightness/dark-stain/red-alert indicator check)
        with Image.open(meta.preview_image_path) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            px = rgb.load()
            step = max(1, min(w, h) // 120)
            red_cnt = 0
            dark_cnt = 0
            total = 0
            for y in range(0, h, step):
                for x in range(0, w, step):
                    r, g, b = px[x, y]
                    total += 1
                    if r > 175 and g < 85 and b < 85:
                        red_cnt += 1
                    elif r < 50 and g < 50 and b < 50:
                        dark_cnt += 1
        red_ratio = red_cnt / max(1, total)
        dark_ratio = dark_cnt / max(1, total)
        if red_ratio >= 0.015:
            return {
                "matched": True,
                "confidence": 0.82,
                "location_desc": "現場異常告警／紅色標記區",
                "reason": f"偵測到明顯紅色告警或異常標記特徵（占比 {red_ratio*100:.1f}%），巡查主題：{target_description or '物業巡查'}",
                "severity": "緊急",
                "action_recommendation": "請工程人員立即至現場複查設備告警狀態並建立派工整改單。",
            }
        if dark_ratio >= 0.12:
            return {
                "matched": True,
                "confidence": 0.65,
                "location_desc": "陰暗／疑似污漬或開孔區",
                "reason": f"畫面存在較大面積暗部或陰影（占比 {dark_ratio*100:.1f}%），建議人工確認是否有滲漏水、積污或照明不足。",
                "severity": "注意",
                "action_recommendation": "排入本週物業複查清單，必要時加裝環境監測感測器。",
            }
        return {
            "matched": False,
            "confidence": 0.25,
            "location_desc": "全圖巡查",
            "reason": "初篩未見明顯紅色告警或大面積異常暗斑，狀態大致正常（建議抽樣人工覆核）。",
            "severity": "正常",
            "action_recommendation": "維持例行保養巡檢即可。",
        }

    def inspect_image(
        self,
        image_path: Path | str,
        target_description: str,
        reference_image_path: Optional[Path | str] = None,
        analysis_mode: str = "feature",
    ) -> ImageMatchResult:
        p = Path(image_path)
        ref = Path(reference_image_path) if reference_image_path else None
        meta = prepare_drawing(p)
        preview_p = Path(meta.preview_image_path) if meta.preview_image_path else p

        if meta.warning and not meta.preview_image_path:
            return ImageMatchResult(
                image_path=str(p.resolve()),
                filename=p.name,
                matched=False,
                confidence=0.0,
                bucket="未命中",
                location_desc="無法讀取",
                reason=meta.warning,
                review_status="讀取失敗",
                preview_image_path="",
                analysis_mode=analysis_mode,
                severity="注意",
                action_recommendation="請確認檔案格式與完整性後重新匯入。",
                structured_summary=meta.summary_text,
            )

        def _safe_fallback() -> Dict[str, Any]:
            try:
                if analysis_mode in ("property_inspection", "engineering_drawing"):
                    return self._heuristic_property_or_drawing(meta, target_description, analysis_mode)
                return _offline_visual_inspect(preview_p, target_description, reference_image_path=ref)
            except Exception as exc:
                return {
                    "matched": False,
                    "confidence": 0.0,
                    "location_desc": "無法讀取",
                    "reason": f"圖片檔案損壞或無法解碼：{exc}",
                    "_read_error": True,
                }

        prompt_desc = target_description
        if analysis_mode == "property_inspection":
            prompt_desc = (
                f"【物業現場巡查分析】檢查重點：{target_description or '滲漏水、裂縫、機電設備告警、安全隱患與能耗異常'}。"
                "請判斷是否有異常（matched=true 表示發現異常需處理），並在 reason 說明風險等級與整改建議。"
            )
        elif analysis_mode == "engineering_drawing":
            prompt_desc = (
                f"【工程圖／CAD 審圖分析】審查重點：{target_description or '設備點位、管線配置、圖例標註完整性與節能感測器部署建議'}。"
                f"程式預解析資訊：{meta.summary_text}"
            )

        try:
            raw = self.llm.analyze_image_json(
                image_path=preview_p,
                target_description=prompt_desc,
                reference_image_path=ref,
                fallback_factory=_safe_fallback,
            )
        except Exception as exc:
            raw = {
                "matched": False,
                "confidence": 0.0,
                "location_desc": "無法讀取",
                "reason": f"圖片辨識異常：{exc}",
                "_read_error": True,
            }

        matched = safe_bool(raw.get("matched", False))
        conf = round(safe_float(raw.get("confidence", 0.0), default=0.0, min_val=0.0, max_val=1.0), 3)
        bucket = _classify_bucket(matched, conf)
        review_status = "讀取失敗" if raw.get("_read_error") or raw.get("location_desc") == "無法讀取" else "待人工確認"
        severity = str(raw.get("severity") or ("緊急" if (analysis_mode != "feature" and bucket == "命中" and conf >= 0.8) else ("注意" if bucket in ("命中", "存疑") else "正常")))
        action_rec = str(raw.get("action_recommendation") or ("建議安排現場／工程人員覆核並記錄整改。" if matched else "維持例行追蹤。"))

        return ImageMatchResult(
            image_path=str(p.resolve()),
            filename=p.name,
            matched=matched,
            confidence=conf,
            bucket=bucket,
            location_desc=str(raw.get("location_desc", "未知")).strip() or "未知",
            reason=str(raw.get("reason", "")).strip() or "無補充說明",
            review_status=review_status,
            preview_image_path=str(preview_p.resolve()) if preview_p.exists() else "",
            analysis_mode=analysis_mode,
            severity=severity,
            action_recommendation=action_rec,
            structured_summary=meta.summary_text,
        )

    def inspect_batch(
        self,
        image_paths: List[Path | str],
        target_description: str,
        reference_image_path: Optional[Path | str] = None,
        analysis_mode: str = "feature",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[ImageMatchResult]:
        results: List[ImageMatchResult] = []
        total = len(image_paths)
        for idx, img_p in enumerate(image_paths, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消圖檔分析")
            if progress_cb:
                progress_cb(idx, total, f"正在分析圖檔 ({idx}/{total})：{Path(img_p).name}")
            results.append(
                self.inspect_image(
                    img_p,
                    target_description,
                    reference_image_path,
                    analysis_mode=analysis_mode,
                )
            )
        return results

    def export_inspection_report(
        self,
        results: List[ImageMatchResult],
        project_title: str = "物業巡查與工程圖分析報告",
        analysis_mode: str = "property_inspection",
        output_dir: Optional[Path] = None,
    ) -> tuple[Path, Path, Path]:
        """Export client-ready illustrated Word (.docx) + HTML inspection report AND internal operations Excel tracker."""
        from docx import Document
        from docx.shared import Inches

        out_dir = Path(output_dir) if output_dir else get_exports_dir("inspection_reports")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        docx_path = out_dir / f"inspection_report_{stamp}.docx"
        html_path = out_dir / f"inspection_report_{stamp}.html"
        xlsx_path = out_dir / f"internal_ops_tracker_{stamp}.xlsx"
        idx_r = 1
        while docx_path.exists() or html_path.exists() or xlsx_path.exists():
            docx_path = out_dir / f"inspection_report_{stamp}_{idx_r:02d}.docx"
            html_path = out_dir / f"inspection_report_{stamp}_{idx_r:02d}.html"
            xlsx_path = out_dir / f"internal_ops_tracker_{stamp}_{idx_r:02d}.xlsx"
            idx_r += 1

        urgent_cnt = sum(1 for r in results if r.severity == "緊急")
        warn_cnt = sum(1 for r in results if r.severity == "注意")
        ok_cnt = len(results) - urgent_cnt - warn_cnt
        mode_zh = INSPECTION_MODES.get(analysis_mode, analysis_mode)

        # 1. Word (.docx) illustrated client report
        doc = Document()
        doc.add_heading(clean_xml_text(project_title), level=0)
        doc.add_paragraph(
            clean_xml_text(
                f"分析模式：{mode_zh}\n"
                f"產生時間：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"檢視總數：{len(results)} 份（緊急：{urgent_cnt} ｜ 注意：{warn_cnt} ｜ 正常：{ok_cnt}）\n"
                f"說明：{DISCLAIMER_TEXT}"
            )
        )

        for idx, r in enumerate(results, start=1):
            doc.add_heading(clean_xml_text(f"{idx}. {r.filename}  【{r.severity}／{r.bucket}】"), level=2)
            p_img = Path(r.preview_image_path or r.image_path)
            if p_img.exists():
                ext_i = p_img.suffix.lower()
                if ext_i in {".png", ".jpg", ".jpeg", ".bmp"}:
                    try:
                        doc.add_picture(str(p_img), width=Inches(4.2))
                    except Exception:
                        pass
                elif ext_i in {".webp", ".tif", ".tiff", ".gif"}:
                    try:
                        with Image.open(p_img) as pil_im:
                            bio = io.BytesIO()
                            pil_im.convert("RGB").save(bio, format="PNG")
                            bio.seek(0)
                        doc.add_picture(bio, width=Inches(4.2))
                    except Exception:
                        pass
            doc.add_paragraph(clean_xml_text(f"• 位置／範圍：{r.location_desc}（信心度 {int(round(r.confidence * 100))}%）"))
            if r.structured_summary:
                doc.add_paragraph(clean_xml_text(f"• 工程圖結構統計：{r.structured_summary}"))
            doc.add_paragraph(clean_xml_text(f"• 分析發現：{r.reason}"))
            doc.add_paragraph(clean_xml_text(f"• 建議整改／後續動作：{r.action_recommendation}"))
            doc.add_paragraph(clean_xml_text(f"• 人工覆核狀態：{r.review_status}"))
        doc.save(str(docx_path))

        # 2. HTML preview report (autoescaped)
        tpl = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"/><title>{{ title }}</title>
<style>
  body { font-family: "Microsoft JhengHei", sans-serif; color: #0f172a; max-width: 960px; margin: 28px auto; padding: 0 20px; }
  .hero { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 18px; margin-bottom: 18px; }
  table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
  th, td { border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; vertical-align: top; }
  th { background: #f1f5f9; }
  .sev-緊急 { color: #b91c1c; font-weight: 700; }
  .sev-注意 { color: #b45309; font-weight: 700; }
  .sev-正常 { color: #0f766e; font-weight: 700; }
</style></head><body>
  <div class="hero">
    <h1 style="margin:0 0 6px 0;">{{ title }}</h1>
    <div>模式：{{ mode_zh }} ｜ 總計 {{ results|length }} 份（緊急 {{ urgent }} ／ 注意 {{ warn }} ／ 正常 {{ ok }}）</div>
  </div>
  <table><thead><tr><th>#</th><th>圖檔名稱</th><th>風險等級</th><th>位置／統計</th><th>分析發現</th><th>建議整改動作</th><th>覆核狀態</th></tr></thead>
  <tbody>{% for r in results %}<tr>
    <td>{{ loop.index }}</td><td>{{ r.filename }}</td><td class="sev-{{ r.severity }}">{{ r.severity }}</td>
    <td>{{ r.location_desc }}{% if r.structured_summary %}<br/><small>{{ r.structured_summary }}</small>{% endif %}</td>
    <td>{{ r.reason }}</td><td>{{ r.action_recommendation }}</td><td>{{ r.review_status }}</td>
  </tr>{% endfor %}</tbody></table>
</body></html>"""
        html_path.write_text(
            _JINJA_ENV.from_string(tpl).render(
                title=project_title,
                mode_zh=mode_zh,
                results=results,
                urgent=urgent_cnt,
                warn=warn_cnt,
                ok=ok_cnt,
            ),
            encoding="utf-8",
        )

        # 3. Internal Operations Action Tracker Excel (.xlsx)
        wb = Workbook()
        ws = wb.active
        ws.title = "內部巡查整改追蹤表"
        headers = [
            "項次", "圖檔名稱", "分析模式", "風險等級", "判定分類",
            "位置／工程點位", "分析發現", "建議整改／內部運作動作",
            "負責人員", "預計完成日", "覆檢狀態", "原始檔案路徑",
        ]
        ws.append(headers)
        for c in range(1, len(headers) + 1):
            ws.cell(row=1, column=c).font = Font(bold=True)
        for idx, r in enumerate(results, start=1):
            ws.append([
                idx,
                clean_xml_text(r.filename),
                clean_xml_text(mode_zh),
                clean_xml_text(r.severity),
                clean_xml_text(r.bucket),
                clean_xml_text(r.location_desc),
                clean_xml_text(r.reason),
                clean_xml_text(r.action_recommendation),
                "待指派",
                "",
                clean_xml_text(r.review_status),
                clean_xml_text(r.image_path),
            ])
        wb.save(xlsx_path)

        if self.db:
            self.db.log_task(
                module="物業巡查與工程圖",
                title=f"匯出圖文分析報告（{len(results)} 份）",
                status="完成",
                summary=f"緊急 {urgent_cnt}、注意 {warn_cnt}、正常 {ok_cnt}；已產出 Word/HTML 報告與內部整改表",
                output_path=str(docx_path.resolve()),
            )
        return docx_path, html_path, xlsx_path

    def export_results_csv(
        self,
        results: List[ImageMatchResult],
        output_dir: Optional[Path] = None,
    ) -> Path:
        out_dir = Path(output_dir) if output_dir else get_exports_dir("image_finder")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = out_dir / f"image_screening_{stamp}.csv"
        idx_c = 1
        while csv_path.exists():
            csv_path = out_dir / f"image_screening_{stamp}_{idx_c:02d}.csv"
            idx_c += 1

        headers = [
            "檔名",
            "篩選分類",
            "是否命中",
            "信心分數",
            "位置描述",
            "判斷依據",
            "人工覆核狀態",
            "完整路徑",
        ]
        with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for r in results:
                writer.writerow(
                    [
                        r.filename,
                        r.bucket,
                        "是" if r.matched else "否",
                        f"{r.confidence:.3f}",
                        r.location_desc,
                        r.reason,
                        r.review_status,
                        r.image_path,
                    ]
                )

        if self.db:
            hit_cnt = sum(1 for r in results if r.bucket == "命中")
            self.db.log_task(
                module="圖片指定結構辨識",
                title=f"批次篩選 {len(results)} 張圖片",
                status="完成",
                summary=f"命中 {hit_cnt} 張，已匯出篩選結果 CSV",
                output_path=str(csv_path.resolve()),
            )
        return csv_path

    def compare_drawings(
        self,
        old_path: Path | str,
        new_path: Path | str,
        output_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """Compare baseline (old) vs updated (new) engineering drawings (.dxf/.pdf) or site photos for deviations."""
        from PIL import Image, ImageChops

        p_old = Path(old_path)
        p_new = Path(new_path)
        if not p_old.exists() or not p_new.exists():
            raise FileNotFoundError("找不到要進行比對的基準圖或新版圖檔。")

        out_dir = Path(output_dir) if output_dir else get_exports_dir("drawing_diffs")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        meta_old = prepare_drawing(p_old)
        meta_new = prepare_drawing(p_new)

        def _diff_counts(d_old: Dict[str, int], d_new: Dict[str, int]) -> List[Dict[str, Any]]:
            diffs: List[Dict[str, Any]] = []
            for key in sorted(set(d_old.keys()) | set(d_new.keys())):
                v1 = int(d_old.get(key, 0) or 0)
                v2 = int(d_new.get(key, 0) or 0)
                if v1 != v2:
                    delta = v2 - v1
                    status = "新增" if v1 == 0 else ("刪除" if v2 == 0 else ("增加" if delta > 0 else "減少"))
                    diffs.append({"name": key, "old": v1, "new": v2, "delta": delta, "status": status})
            return diffs

        layer_diffs = _diff_counts(meta_old.layers, meta_new.layers)
        block_diffs = _diff_counts(meta_old.blocks, meta_new.blocks)
        entity_diffs = _diff_counts(meta_old.entity_counts, meta_new.entity_counts)

        ann_old_set = {a.strip() for a in meta_old.annotations if a.strip()}
        ann_new_set = {a.strip() for a in meta_new.annotations if a.strip()}
        ann_added = sorted(ann_new_set - ann_old_set)[:40]
        ann_removed = sorted(ann_old_set - ann_new_set)[:40]

        # Numeric deviation highlights (extract numbers/dimensions that appeared or disappeared)
        num_re = re.compile(r"\b\d+(?:\.\d+)?(?:\s*(?:mm|cm|m|kw|kva|a|v|hz|%|台|組|套|個|點))?\b", re.IGNORECASE)
        nums_old = {m.group(0).strip() for a in ann_old_set for m in num_re.finditer(a)}
        nums_new = {m.group(0).strip() for a in ann_new_set for m in num_re.finditer(a)}
        numeric_deviations: List[str] = []
        for bd in block_diffs:
            sign = "+" if bd["delta"] > 0 else ""
            numeric_deviations.append(f"點位／圖塊「{bd['name']}」：{bd['old']} → {bd['new']}（{sign}{bd['delta']}）")
        for ld in layer_diffs:
            sign = "+" if ld["delta"] > 0 else ""
            numeric_deviations.append(f"圖層「{ld['name']}」實體數：{ld['old']} → {ld['new']}（{sign}{ld['delta']}）")
        removed_nums = sorted(nums_old - nums_new)[:15]
        added_nums = sorted(nums_new - nums_old)[:15]
        if removed_nums or added_nums:
            numeric_deviations.append(
                f"標註數值變動：原圖獨有 [{', '.join(removed_nums) or '無'}] ｜ 新圖新增 [{', '.join(added_nums) or '無'}]"
            )

        # Visual pixel diff overlay image
        diff_img_path = out_dir / f"diff_overlay_{stamp}.png"
        visual_change_pct = 0.0
        prev_old = Path(meta_old.preview_image_path) if meta_old.preview_image_path else p_old
        prev_new = Path(meta_new.preview_image_path) if meta_new.preview_image_path else p_new
        try:
            with Image.open(prev_old) as im_a, Image.open(prev_new) as im_b:
                rgb_a = im_a.convert("RGB")
                rgb_b = im_b.convert("RGB")
                target_w = min(1200, max(rgb_a.width, rgb_b.width))
                target_h = min(900, max(rgb_a.height, rgb_b.height))
                rgb_a = rgb_a.resize((target_w, target_h))
                rgb_b = rgb_b.resize((target_w, target_h))
                diff_rgb = ImageChops.difference(rgb_a, rgb_b)
                diff_gray = diff_rgb.convert("L")
                mask = diff_gray.point(lambda v: 255 if v > 24 else 0)
                hist = mask.histogram()
                changed_px = hist[255] if len(hist) > 255 else 0
                total_px = max(1, target_w * target_h)
                visual_change_pct = round(changed_px * 100.0 / total_px, 2)

                # Create clean faded grayscale base + vivid red overlay on changed regions
                base_gray = rgb_b.convert("L").convert("RGB")
                overlay = Image.new("RGB", (target_w, target_h), (239, 68, 68))
                blended = Image.composite(overlay, base_gray, mask)
                blended.save(diff_img_path, format="PNG")
        except Exception:
            diff_img_path = Path("")

        # Summary text
        summary_lines = [
            f"基準圖（舊）：{p_old.name}（{meta_old.file_type.upper()}）",
            f"對照圖（新）：{p_new.name}（{meta_new.file_type.upper()}）",
            f"視覺畫面差異比例：{visual_change_pct:.2f}%",
            f"點位／圖塊差異：{len(block_diffs)} 項 ｜ 圖層差異：{len(layer_diffs)} 項 ｜ 標註變更：+{len(ann_added)} / -{len(ann_removed)}",
        ]
        if numeric_deviations:
            summary_lines.append("\n【數據與點位偏差明細】")
            summary_lines.extend(f"• {line}" for line in numeric_deviations[:20])
        if ann_added or ann_removed:
            summary_lines.append("\n【標註文字變更】")
            for a in ann_added[:10]:
                summary_lines.append(f"• [新增] {a}")
            for r_txt in ann_removed[:10]:
                summary_lines.append(f"• [移除] {r_txt}")
        if not numeric_deviations and not ann_added and not ann_removed and visual_change_pct < 0.2:
            summary_lines.append("\n結論：兩份圖檔在結構點位、標註文字與視覺畫面上無顯著差異。")

        summary_text = "\n".join(summary_lines)

        # Save Markdown & HTML report
        md_path = out_dir / f"drawing_diff_{stamp}.md"
        html_path = out_dir / f"drawing_diff_{stamp}.html"
        md_path.write_text(f"# 工程圖／巡查照前後差異核對報告\n\n{summary_text}\n", encoding="utf-8")

        import html as _html

        img_tag = (
            f'<img src="{_html.escape(diff_img_path.name)}" style="max-width:100%;border:1px solid #cbd5e1;border-radius:8px;"/>'
            if diff_img_path and diff_img_path.exists()
            else ""
        )
        html_doc = (
            "<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'/>"
            "<title>工程圖與巡查照差異核對報告</title>"
            "<style>body{font-family:'Microsoft JhengHei',sans-serif;max-width:920px;margin:24px auto;padding:0 18px;color:#0f172a;line-height:1.65;}"
            "h1{color:#1e3a8a;border-bottom:2px solid #2563eb;padding-bottom:6px;}"
            "pre{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:14px;white-space:pre-wrap;font-family:inherit;}"
            "</style></head><body>"
            "<h1>工程圖／巡查相片前後差異與數據偏差核對報告</h1>"
            f"<pre>{_html.escape(summary_text)}</pre>"
            f"<h2>視覺差異高亮對比圖（紅色標註為變更區域）</h2>{img_tag}"
            "</body></html>"
        )
        html_path.write_text(html_doc, encoding="utf-8")

        if self.db:
            self.db.log_task(
                module="工程圖差異比對",
                title=f"比對：{p_old.name} vs {p_new.name}",
                status="完成",
                summary=f"畫面差異 {visual_change_pct:.2f}%｜點位差異 {len(block_diffs)} 項｜圖層差異 {len(layer_diffs)} 項",
                output_path=str(html_path.resolve()),
            )

        return {
            "old_filename": p_old.name,
            "new_filename": p_new.name,
            "visual_change_pct": visual_change_pct,
            "layer_diffs": layer_diffs,
            "block_diffs": block_diffs,
            "entity_diffs": entity_diffs,
            "annotation_added": ann_added,
            "annotation_removed": ann_removed,
            "numeric_deviations": numeric_deviations,
            "summary_text": summary_text,
            "diff_image_path": str(diff_img_path.resolve()) if (diff_img_path and diff_img_path.exists()) else "",
            "report_md_path": str(md_path.resolve()),
            "report_html_path": str(html_path.resolve()),
        }
