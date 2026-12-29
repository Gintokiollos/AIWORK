"""Unified multimodal LLM adapter (OpenAI-compatible) with Mock fallback and JSON retry."""

from __future__ import annotations

import base64
import io
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.config import AppConfig
from core.sanitize import is_safe_http_url

PRESET_MODEL_CATALOG: Dict[str, List[str]] = {
    "text": [
        "qwen3.8-flash",
        "doubao-seed-2-1-pro-260915",
        "gpt-4o-mini",
        "gpt-4o",
        "deepseek-chat",
        "qwen-plus",
        "gemini-2.5-flash",
    ],
    "vision": [
        "doubao-seed-2-1-pro-260915",
        "gpt-4o",
        "gpt-4o-mini",
        "qwen-vl-max",
        "gemini-2.5-flash",
        "glm-4v-plus",
    ],
    "video": [
        "doubao-seedance-2-5-260628",
        "doubao-seedance-2-0-260128",
        "sora-2",
        "kling-v2",
        "wanx2.1-t2v-turbo",
        "veo-2",
    ],
    "embedding": [
        "text-embedding-3-small",
        "text-embedding-3-large",
        "text-embedding-v3",
        "bge-m3",
    ],
}

_NON_CHAT_MEDIA_RE = re.compile(
    r"(?:whisper|tts|asr|speech|audio|dall-e|flux|midjourney|sdxl|stable-diffusion|"
    r"seedream|imagen|ideogram|gpt-image|cogview|qwen-image|kolors|recraft|"
    r"(?:^|[-_/])(?:t2i|i2i)(?:[-_./]|$)|rerank|moderation|realtime|transcribe)",
    re.IGNORECASE,
)
_VIDEO_MODEL_RE = re.compile(
    r"(?:seedance|kling|wanx|wan2|wan-|cogvideo|vidu|hailuo|minimax-video|"
    r"runway|hunyuan-video|jimeng|dreamina|t2v|i2v|video|"
    r"(?:^|[-_/])(?:sora|veo|luma|pika)(?:[-_.\d/]|$))",
    re.IGNORECASE,
)
_EMBEDDING_MODEL_RE = re.compile(
    r"(?:embed|bge[-_]|e5[-_]|gte[-_]|m3e|voyage)",
    re.IGNORECASE,
)
_VISION_MODEL_RE = re.compile(
    r"(?:[-_]vl\b|vl[-_]|vision|doubao-seed(?!ance)|gpt-4o|gpt-4\.1|gpt-5|gemini-|"
    r"claude-3|claude-4|claude-sonnet|claude-opus|glm-4v|glm-4\.5v|internvl|minicpm-v|"
    r"pixtral|llava|qvq|omni|multimodal|step-1v|kimi-latest)",
    re.IGNORECASE,
)


def classify_model_categories(model_id: str) -> set[str]:
    """Classify a model ID into one or more functional categories: video, embedding, vision, text."""
    mid = (model_id or "").strip()
    if not mid:
        return set()
    if _EMBEDDING_MODEL_RE.search(mid):
        return {"embedding"}
    if _NON_CHAT_MEDIA_RE.search(mid):
        return set()
    if _VIDEO_MODEL_RE.search(mid):
        return {"video"}
    cats = {"text"}
    if _VISION_MODEL_RE.search(mid):
        cats.add("vision")
    return cats


def categorize_model_ids(model_ids: List[str]) -> Dict[str, List[str]]:
    """Group raw model IDs into sorted, deduplicated category buckets."""
    buckets: Dict[str, List[str]] = {
        "text": [],
        "vision": [],
        "video": [],
        "embedding": [],
        "all": [],
    }
    seen_all: set[str] = set()
    for raw in model_ids:
        mid = str(raw or "").strip()
        if not mid or mid in seen_all:
            continue
        seen_all.add(mid)
        buckets["all"].append(mid)
        for cat in classify_model_categories(mid):
            buckets[cat].append(mid)
    for k in buckets:
        buckets[k].sort(key=lambda s: s.lower())
    return buckets


def _encode_image_for_vision(image_path: Path, max_side: int = 1600) -> str:
    """Resize large images safely with Pillow and encode as data URI with accurate MIME type."""
    from PIL import Image

    ext = image_path.suffix.lower()
    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/png",
    }
    with Image.open(image_path) as img:
        w, h = img.size
        if max(w, h) > max_side:
            img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        if ext == ".png" and img.mode in ("RGBA", "LA", "P"):
            img.save(buf, format="PNG", optimize=True)
            mime = "image/png"
        elif ext == ".webp":
            img.convert("RGB").save(buf, format="WEBP", quality=85)
            mime = "image/webp"
        else:
            # Always match MIME to the exact serialized format (JPEG)
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            mime = "image/jpeg"
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:{mime};base64,{b64}"


def extract_json_payload(raw_text: str) -> Any:
    """Extract JSON object or array from raw LLM text, ignoring stray prose brackets like [1]."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty model response")
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        # Prefer JSON objects ({...}) first so prose citations like "Note [1]: {...}" parse the object
        for open_ch in ("{", "["):
            pos = 0
            while True:
                idx = text.find(open_ch, pos)
                if idx < 0:
                    break
                try:
                    obj, _ = decoder.raw_decode(text, idx)
                    return obj
                except json.JSONDecodeError:
                    pos = idx + 1
        raise


class LLMAdapter:
    """Multimodal text/vision adapter supporting live OpenAI-compatible APIs and offline Mock mode."""

    def __init__(
        self,
        config: AppConfig,
        raw_caller: Optional[Callable[[str, str], str]] = None,
    ) -> None:
        self.config = config
        self._raw_caller = raw_caller
        self._client = None
        self._habit_context_provider: Optional[Callable[[], str]] = None

    def set_habit_context_provider(self, provider: Optional[Callable[[], str]]) -> None:
        """Register a callback returning compact learned user habits to inject into all AI calls."""
        self._habit_context_provider = provider

    def _with_habit_context(self, system_prompt: str) -> str:
        if self._habit_context_provider is None:
            return system_prompt
        try:
            ctx = (self._habit_context_provider() or "").strip()
        except Exception:
            ctx = ""
        if not ctx or "已學習的使用者習慣" in system_prompt:
            return system_prompt
        return f"{system_prompt}\n\n【已學習的使用者習慣與公司偏好（請在不違背事實與 JSON 格式前提下優先遵循）】\n{ctx}"

    @property
    def is_live(self) -> bool:
        return self.config.is_live_llm and self._raw_caller is None

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                base_url=self.config.normalized_base_url(self.config.llm_base_url),
                api_key=self.config.llm_api_key,
                timeout=self.config.llm_timeout_seconds,
            )
        return self._client

    def test_connection(self) -> tuple[bool, str]:
        """Verify live API connectivity or confirm Mock mode."""
        if not self.config.is_live_llm:
            return True, "目前為離線 Mock 降級模式，所有核心流程皆可離線運作。"
        try:
            client = self._get_client()
            resp = client.chat.completions.create(
                model=self.config.llm_model_name,
                messages=[{"role": "user", "content": "請只回覆 OK"}],
                max_tokens=16,
            )
            reply = (resp.choices[0].message.content or "").strip()
            return True, f"連線成功（模型：{self.config.llm_model_name}，回覆：{reply}）"
        except Exception as exc:
            return False, f"連線失敗：{exc}"

    def complete_text(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 1200,
        temperature: float = 0.2,
    ) -> str:
        enriched_sys = self._with_habit_context(system_prompt)
        if self._raw_caller is not None:
            return self._raw_caller(enriched_sys, user_prompt)
        if not self.config.is_live_llm:
            return self._mock_text(enriched_sys, user_prompt)
        client = self._get_client()
        resp = client.chat.completions.create(
            model=self.config.llm_model_name,
            messages=[
                {"role": "system", "content": enriched_sys},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return (resp.choices[0].message.content or "").strip()

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        max_tokens: int = 1200,
    ) -> str:
        """Convenience alias for text chat completions with automatic user-habit injection."""
        return self.complete_text(
            system_prompt,
            user_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        fallback_factory: Optional[Callable[[], Dict[str, Any]]] = None,
        max_retries: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Call model and strictly parse JSON, automatically retrying malformed outputs."""
        retries = self.config.llm_max_retries if max_retries is None else max_retries
        last_error: Optional[Exception] = None
        prompt = user_prompt
        for attempt in range(retries + 1):
            try:
                raw = self.complete_text(system_prompt, prompt)
                parsed = extract_json_payload(raw)
                if isinstance(parsed, dict):
                    return parsed
                raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
            except Exception as exc:
                last_error = exc
                prompt = (
                    f"{user_prompt}\n\n"
                    f"【格式修正要求】上一次輸出無法解析為合法 JSON（錯誤：{exc}）。"
                    f"請僅輸出純 JSON 物件，不要加任何額外說明或 Markdown 符號。"
                )
        if fallback_factory is not None:
            data = fallback_factory()
            data["_json_fallback_reason"] = str(last_error or "JSON parse failed")
            return data
        raise ValueError(f"模型連續 {retries + 1} 次輸出非合法 JSON：{last_error}")

    def analyze_image_json(
        self,
        image_path: Path,
        target_description: str,
        reference_image_path: Optional[Path] = None,
        fallback_factory: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Inspect an image for a target structure using live vision model or offline visual heuristic."""
        if not self.config.is_live_llm or self._raw_caller is not None:
            if fallback_factory is not None:
                return fallback_factory()
            return {
                "matched": False,
                "confidence": 0.0,
                "location_desc": "未知",
                "reason": "離線模式未提供分析規則",
            }

        try:
            target_uri = _encode_image_for_vision(image_path)
        except Exception as exc:
            return {
                "matched": False,
                "confidence": 0.0,
                "location_desc": "無法讀取",
                "reason": f"圖片檔案損壞或無法解碼：{exc}",
            }

        content_items: List[Dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"請檢查目標圖片是否包含以下指定結構：「{target_description}」。\n"
                    "請嚴格回傳 JSON 物件，欄位包含：\n"
                    '{"matched": true/false, "confidence": 0.0到1.0數字, '
                    '"location_desc": "結構位置簡述", "reason": "判斷依據簡述"}'
                ),
            },
            {"type": "image_url", "image_url": {"url": target_uri}},
        ]
        if reference_image_path and reference_image_path.exists():
            try:
                ref_uri = _encode_image_for_vision(reference_image_path)
                content_items.append({"type": "text", "text": "以下為參考圖："})
                content_items.append({"type": "image_url", "image_url": {"url": ref_uri}})
            except Exception:
                pass

        client = self._get_client()
        model = self.config.llm_vision_model or self.config.llm_model_name
        last_err: Optional[Exception] = None
        for _ in range(self.config.llm_max_retries + 1):
            try:
                resp = client.chat.completions.create(
                    model=model,
                    messages=[
                        {
                            "role": "system",
                            "content": self._with_habit_context(
                                "你是謹慎的工業與企業圖片初篩助手，只能輸出合法 JSON。"
                            ),
                        },
                        {"role": "user", "content": content_items},
                    ],
                    temperature=0.1,
                    max_tokens=400,
                )
                raw = (resp.choices[0].message.content or "").strip()
                parsed = extract_json_payload(raw)
                if isinstance(parsed, dict):
                    return parsed
            except Exception as exc:
                last_err = exc
        if fallback_factory is not None:
            res = fallback_factory()
            res["reason"] = f"{res.get('reason', '')}（視覺模型降級：{last_err}）"
            return res
        return {
            "matched": False,
            "confidence": 0.0,
            "location_desc": "無法判斷",
            "reason": f"視覺模型呼叫失敗：{last_err}",
        }

    def ocr_image_bytes(self, image_bytes: bytes, mime: str = "image/jpeg", hint: str = "") -> str:
        """Transcribe text from a scanned document image using live Vision LLM; returns '' when offline."""
        if not self.is_live or not image_bytes:
            return ""
        try:
            from PIL import Image

            with Image.open(io.BytesIO(image_bytes)) as img:
                img.thumbnail((1600, 1600))
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=85)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            uri = f"data:image/jpeg;base64,{b64}"
            client = self._get_client()
            model = self.config.llm_vision_model or self.config.llm_model_name
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "system",
                        "content": "你是企業文件 OCR 轉錄助手，請忠實提取圖片中的公司名稱、標題、型號、表格文字與重點，勿編造內容。",
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"請提取這份文件頁面（{hint}）中的文字內容："},
                            {"type": "image_url", "image_url": {"url": uri}},
                        ],
                    },
                ],
                temperature=0.1,
                max_tokens=1000,
            )
            return (resp.choices[0].message.content or "").strip()
        except Exception:
            return ""

    def analyze_video_keyframes(
        self,
        keyframes: List[tuple[float, Path]],
        context_text: str,
        business_keywords: List[str],
        fallback_factory: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Watch multiple timestamped video keyframes + subtitle/article context via multimodal Vision LLM."""
        if not self.config.is_live_llm or self._raw_caller is not None or not keyframes:
            if fallback_factory is not None:
                return fallback_factory()
            return {
                "video_summary": "離線模式未啟用線上視覺模型，已改以字幕與文章文字整理。",
                "visual_observations": [],
                "business_angle": "",
                "suggested_topic": "",
                "target_audience": "企業客戶與專案主管",
                "highlights": [],
            }

        kw_str = "、".join(business_keywords[:12]) if business_keywords else "節能、智慧建築、自動化、物聯網"
        content_items: List[Dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "請仔細觀看以下依時間軸擷取的影片關鍵畫面，並結合附帶的字幕／原文章背景資訊，"
                    f"從本公司核心業務角度（關鍵詞：{kw_str}）進行整理與精彩片段挑選。\n"
                    "請嚴格回傳 JSON 物件，欄位包含：\n"
                    '{"video_summary": "觀看影片後的重點整理（100-220字）", '
                    '"visual_observations": ["00:05 畫面內容說明", "..."], '
                    '"business_angle": "與公司業務的結合切入點與短片賣點", '
                    '"suggested_topic": "適合做成短片的標題", '
                    '"target_audience": "目標受眾", '
                    '"highlights": [{"start_sec": 0.0, "end_sec": 8.0, "title": "精彩片段標題", '
                    '"reason": "為何與公司業務相關且精彩", "relevance_score": 90}]}\n\n'
                    f"【附帶字幕／原文章背景】\n{context_text[:2800]}"
                ),
            }
        ]
        attached = 0
        for ts, img_p in keyframes[:6]:
            if not img_p.exists():
                continue
            try:
                uri = _encode_image_for_vision(img_p)
                content_items.append({"type": "text", "text": f"【影片畫面時間點：{ts:.1f} 秒】"})
                content_items.append({"type": "image_url", "image_url": {"url": uri}})
                attached += 1
            except Exception:
                continue

        if attached == 0:
            return fallback_factory() if fallback_factory else {}

        client = self._get_client()
        model = self.config.llm_vision_model or self.config.llm_model_name
        last_err: Optional[Exception] = None
        for _ in range(self.config.llm_max_retries + 1):
            try:
                resp = client.chat.completions.create(
                    model=model,
                    messages=[
                        {
                            "role": "system",
                            "content": "你是專業的企業短片導演與多模態影片分析師，必須忠實依據看到的畫面與附帶文字輸出繁體中文合法 JSON。",
                        },
                        {"role": "user", "content": content_items},
                    ],
                    temperature=0.2,
                    max_tokens=1000,
                )
                raw = (resp.choices[0].message.content or "").strip()
                parsed = extract_json_payload(raw)
                if isinstance(parsed, dict):
                    return parsed
            except Exception as exc:
                last_err = exc

        if fallback_factory is not None:
            res = fallback_factory()
            res["video_summary"] = f"{res.get('video_summary', '')}（視覺觀影模型降級：{last_err}）"
            return res
        return {"video_summary": f"視覺觀影呼叫失敗：{last_err}", "highlights": []}

    def list_available_models(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: int = 15,
    ) -> tuple[bool, str, Dict[str, List[str]]]:
        """Fetch available model IDs via GET {base_url}/models and group them by category."""
        import urllib.error
        import urllib.request

        eff_base = (base_url if base_url is not None else self.config.llm_base_url).strip()
        eff_key = (api_key if api_key is not None else self.config.llm_api_key).strip()
        if not eff_base or not eff_key:
            return False, "請先填寫服務網址與連線金鑰，再載入可用模型清單。", {}

        endpoint = self.config.normalized_base_url(eff_base) + "/models"
        if not is_safe_http_url(endpoint):
            return False, "服務網址格式無效，僅支援 http:// 或 https:// 協定。", {}

        req = urllib.request.Request(
            endpoint,
            headers={
                "Authorization": f"Bearer {eff_key}",
                "Accept": "application/json",
                "User-Agent": "CompanyAIWorkbench/1.0",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:180]
            except Exception:
                detail = str(exc)
            return False, f"取得模型清單失敗（HTTP {exc.code}）：{detail}", {}
        except Exception as exc:
            return False, f"取得模型清單連線失敗：{exc}", {}

        raw_list = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(raw_list, list) and isinstance(payload, dict):
            raw_list = payload.get("models")
        if not isinstance(raw_list, list):
            return False, "API 回傳格式不包含模型清單（缺少 data/models 陣列）。", {}

        ids: List[str] = []
        for entry in raw_list:
            if isinstance(entry, dict):
                mid = entry.get("id") or entry.get("name") or entry.get("model")
                if mid:
                    ids.append(str(mid).strip())
            elif isinstance(entry, str) and entry.strip():
                ids.append(entry.strip())

        if not ids:
            return False, "此 API 金鑰未回傳任何可用模型。", {}

        cats = categorize_model_ids(ids)
        msg = (
            f"已載入 {len(cats['all'])} 個模型（文字 {len(cats['text'])} ｜ "
            f"視覺 {len(cats['vision'])} ｜ 影片 {len(cats['video'])} ｜ 向量 {len(cats['embedding'])}）"
        )
        return True, msg, cats

    def _mock_text(self, system_prompt: str, user_prompt: str) -> str:
        """Deterministic offline fallback when AI_MODE=mock or API key is empty."""
        return json.dumps(
            {
                "note": "mock_default_response",
                "summary": user_prompt[:120],
            },
            ensure_ascii=False,
        )
