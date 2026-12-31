"""Application configuration loader supporting .env and runtime Mock/Live mode switching."""

from __future__ import annotations

import io
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import dotenv_values, load_dotenv

from core.paths import get_env_file_path
from core.sanitize import safe_float, safe_int
from core.secret_store import decrypt_secret, encrypt_secret, is_encrypted_secret
from core.version import DEFAULT_UPDATE_REPO

DEFAULT_IDLE_REAUTH_DAYS = 30

SECRET_ENV_KEYS = (
    "LLM_API_KEY",
    "EMBEDDING_API_KEY",
    "VIDEO_API_KEY",
    "UPDATE_GITHUB_TOKEN",
    "MQTT_PASSWORD",
    "CCTV_DEFAULT_PASSWORD",
)

ALL_TOGGLEABLE_MODULES: list[tuple[str, str]] = [
    ("ai_search", "AI 萬能搜尋"),
    ("quote", "報價方案"),
    ("report", "標書情報"),
    ("video", "腳本剪輯"),
    ("image", "工程巡查"),
    ("dispatch", "外勤派班打卡"),
    ("inventory", "物資清點庫存"),
    ("cctv", "監控電視牆"),
    ("hr", "人力資源"),
    ("doc", "文檔歸檔"),
    ("kb", "企業知識庫"),
    ("log", "工作紀錄"),
]

INDUSTRY_PROFILES: dict[str, tuple[str, list[str]]] = {
    "full": (
        "全功能標準版（顯示全部模組）",
        ["ai_search", "quote", "report", "video", "image", "dispatch", "inventory", "cctv", "hr", "doc", "kb", "log"],
    ),
    "engineering": (
        "工程／機電公司模版（招標＋報價＋巡查＋監控＋人事）",
        ["ai_search", "quote", "report", "image", "cctv", "hr", "doc", "kb", "log"],
    ),
    "cleaning": (
        "清潔／外判服務公司模版（派班打卡＋物資清點＋報價＋人事）",
        ["ai_search", "dispatch", "inventory", "quote", "hr", "doc", "kb", "log"],
    ),
    "property": (
        "物業設施管理模版（派班打卡＋物資清點＋監控電視牆＋巡查＋報價＋人事）",
        ["ai_search", "dispatch", "inventory", "cctv", "image", "quote", "hr", "doc", "kb", "log"],
    ),
    "general": (
        "一般商務行政模版（報價＋人事＋文檔＋知識庫）",
        ["ai_search", "quote", "hr", "doc", "kb", "log"],
    ),
    "custom": (
        "自訂啟用模組（手動勾選）",
        ["ai_search", "quote", "report", "video", "image", "dispatch", "inventory", "cctv", "hr", "doc", "kb", "log"],
    ),
}


@dataclass
class AppConfig:
    ai_mode: str = "auto"  # "auto" | "mock" | "live"
    llm_base_url: str = "https://router.gpufree.cn/v1"
    llm_api_key: str = ""
    llm_model_name: str = "qwen3.8-flash"
    llm_vision_model: str = "doubao-seed-2-1-pro-260915"
    llm_timeout_seconds: int = 60
    llm_max_retries: int = 2

    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model_name: str = ""

    video_api_base_url: str = ""
    video_api_key: str = ""
    video_model_name: str = "doubao-seedance-2-5-260628"
    video_timeout_seconds: int = 90

    company_name: str = "企業辦公自動化系統"
    default_currency: str = "HKD"
    default_tax_rate: float = 0.05
    enable_web_search: bool = True
    quote_template_path: str = ""
    update_repo: str = DEFAULT_UPDATE_REPO
    update_github_token: str = ""
    auto_check_updates: bool = True
    industry_profile: str = "full"
    enabled_modules: str = ""  # comma-separated module keys for custom profile
    company_bind_code: str = "AIWORK88"  # short code for employee mobile MQTT binding
    company_instance_id: str = ""  # unique owner ID preventing duplicate bind codes across companies
    mqtt_broker_host: str = ""  # e.g. s6c2e6c2.aka.ap-southeast-1.emqxsl.com
    mqtt_broker_port: int = 8883
    mqtt_ws_port: int = 8084
    mqtt_username: str = ""
    mqtt_password: str = ""     # DPAPI encrypted in .env
    mobile_sync_enabled: bool = False
    last_active_at: str = ""    # ISO timestamp for sliding-session inactivity check
    cctv_default_user: str = ""
    cctv_default_password: str = ""  # DPAPI encrypted in .env
    minimize_to_tray: bool = True
    auto_start_on_boot: bool = False
    extra: Dict[str, str] = field(default_factory=dict)

    @property
    def is_mqtt_configured(self) -> bool:
        return bool((self.company_bind_code or "AIWORK88").strip())

    def ensure_company_instance_id(self) -> str:
        """Return a stable unique installation owner ID, generating one on first use."""
        cur = (self.company_instance_id or "").strip()
        if not cur:
            cur = uuid.uuid4().hex[:16]
            self.company_instance_id = cur
        return cur

    def is_idle_expired(self, max_idle_days: int = DEFAULT_IDLE_REAUTH_DAYS, now: Optional[datetime] = None) -> bool:
        """Return True only when the app has been untouched for longer than max_idle_days."""
        raw = (self.last_active_at or "").strip()
        if not raw:
            return False
        try:
            last_dt = datetime.fromisoformat(raw)
        except ValueError:
            return False
        cur = now or datetime.now()
        return (cur - last_dt) > timedelta(days=max_idle_days)

    def touch_activity(self, save: bool = False, env_path: Optional[Path] = None, now: Optional[datetime] = None) -> None:
        """Slide the last-active timestamp forward so active users never need to re-verify."""
        self.last_active_at = (now or datetime.now()).isoformat(timespec="seconds")
        if save:
            try:
                self.save_to_env(env_path)
            except OSError:
                pass

    def get_enabled_module_keys(self) -> set[str]:
        """Return active module keys based on selected industry template (always includes 'home')."""
        profile = (self.industry_profile or "full").strip().lower()
        if profile == "custom" and self.enabled_modules.strip():
            keys = {k.strip().lower() for k in self.enabled_modules.split(",") if k.strip()}
            keys.add("home")
            return keys
        _, preset_keys = INDUSTRY_PROFILES.get(profile, INDUSTRY_PROFILES["full"])
        return {"home", *preset_keys}

    @property
    def is_live_llm(self) -> bool:
        mode = (self.ai_mode or "auto").strip().lower()
        if mode == "mock":
            return False
        return bool(self.llm_api_key.strip() and self.llm_base_url.strip())

    @property
    def is_live_embedding(self) -> bool:
        mode = (self.ai_mode or "auto").strip().lower()
        if mode == "mock":
            return False
        api_key = self.embedding_api_key.strip() or self.llm_api_key.strip()
        base_url = self.embedding_base_url.strip() or self.llm_base_url.strip()
        return bool(self.embedding_model_name.strip() and api_key and base_url)

    @property
    def effective_video_base_url(self) -> str:
        return self.video_api_base_url.strip() or self.llm_base_url.strip()

    @property
    def effective_video_api_key(self) -> str:
        return self.video_api_key.strip() or self.llm_api_key.strip()

    @property
    def is_live_video(self) -> bool:
        mode = (self.ai_mode or "auto").strip().lower()
        if mode == "mock":
            return False
        return bool(
            self.effective_video_base_url
            and self.effective_video_api_key
            and self.video_model_name.strip()
        )

    @property
    def mode_label(self) -> str:
        return "線上 AI 連線模式" if self.is_live_llm else "離線試用模式（不連網）"

    def normalized_base_url(self, url: str) -> str:
        from urllib.parse import urlsplit

        clean = (url or "").strip().rstrip("/")
        if not clean:
            return clean
        parsed = urlsplit(clean)
        path = (parsed.path or "").strip("/")
        # Only append /v1 when the user provided a bare host (no path at all).
        # Preserve explicit API paths such as /v1, /api/v3 (Volcengine Ark),
        # /v1beta/openai (Gemini), /api/paas/v4 (Zhipu), or /compatible-mode/v1.
        if not path:
            clean = f"{clean}/v1"
        return clean

    @classmethod
    def load(cls, env_path: Path | None = None, force_mock: bool = False) -> "AppConfig":
        target = env_path or get_env_file_path()
        file_values: Dict[str, str] = {}
        if target.exists():
            raw_bytes = target.read_bytes()
            env_text = ""
            for enc in ("utf-8-sig", "utf-8", "cp950", "gbk"):
                try:
                    env_text = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                env_text = raw_bytes.decode("utf-8", errors="replace")
            # Only load default .env into os.environ (never pollute os.environ from custom temp env_path)
            if env_path is None:
                load_dotenv(stream=io.StringIO(env_text), override=False)
            raw = dotenv_values(stream=io.StringIO(env_text), interpolate=False)
            file_values = {k: (v or "") for k, v in raw.items() if k}

        def get(key: str, default: str = "") -> str:
            # Explicit system environment variables always override .env; empty .env values fall back to default
            env_val = os.environ.get(key, "").strip()
            if env_val != "":
                return decrypt_secret(env_val) if key in SECRET_ENV_KEYS else env_val
            val = file_values.get(key, "").strip()
            if val != "":
                return decrypt_secret(val) if key in SECRET_ENV_KEYS else val
            return default

        def get_int(key: str, default: int, min_val: int | None = None, max_val: int | None = None) -> int:
            return safe_int(get(key, str(default)), default=default, min_val=min_val, max_val=max_val)

        def get_float(key: str, default: float, min_val: float | None = None, max_val: float | None = None) -> float:
            return safe_float(get(key, str(default)), default=default, min_val=min_val, max_val=max_val)

        ai_mode = "mock" if force_mock else get("AI_MODE", "auto")
        raw_update_repo = get("UPDATE_REPO", DEFAULT_UPDATE_REPO).strip()
        migrated_legacy_repo = raw_update_repo.lower() == "gintokiollos/aiwork"
        effective_update_repo = DEFAULT_UPDATE_REPO if migrated_legacy_repo else (raw_update_repo or DEFAULT_UPDATE_REPO)

        cfg = cls(
            ai_mode=ai_mode,
            llm_base_url=get("LLM_BASE_URL", "https://router.gpufree.cn/v1"),
            llm_api_key=get("LLM_API_KEY", ""),
            llm_model_name=get("LLM_MODEL_NAME", "qwen3.8-flash"),
            llm_vision_model=get("LLM_VISION_MODEL", "doubao-seed-2-1-pro-260915"),
            llm_timeout_seconds=get_int("LLM_TIMEOUT_SECONDS", 60, min_val=1, max_val=600),
            llm_max_retries=get_int("LLM_MAX_RETRIES", 2, min_val=0, max_val=10),
            embedding_base_url=get("EMBEDDING_BASE_URL", ""),
            embedding_api_key=get("EMBEDDING_API_KEY", ""),
            embedding_model_name=get("EMBEDDING_MODEL_NAME", ""),
            video_api_base_url=get("VIDEO_API_BASE_URL", ""),
            video_api_key=get("VIDEO_API_KEY", ""),
            video_model_name=get("VIDEO_MODEL_NAME", "doubao-seedance-2-5-260628"),
            video_timeout_seconds=get_int("VIDEO_TIMEOUT_SECONDS", 90, min_val=1, max_val=600),
            company_name=get("COMPANY_NAME", "示範企業科技有限公司"),
            default_currency=get("DEFAULT_CURRENCY", "HKD"),
            default_tax_rate=get_float("DEFAULT_TAX_RATE", 0.05, min_val=0.0, max_val=1.0),
            enable_web_search=get("ENABLE_WEB_SEARCH", "true").strip().lower() not in ("0", "false", "no", "off"),
            quote_template_path=get("QUOTE_TEMPLATE_PATH", ""),
            update_repo=effective_update_repo,
            update_github_token=get("UPDATE_GITHUB_TOKEN", ""),
            auto_check_updates=get("AUTO_CHECK_UPDATES", "true").strip().lower() not in ("0", "false", "no", "off"),
            industry_profile=get("INDUSTRY_PROFILE", "full").strip().lower() or "full",
            enabled_modules=get("ENABLED_MODULES", ""),
            company_bind_code=get("COMPANY_BIND_CODE", "AIWORK88").strip().upper() or "AIWORK88",
            company_instance_id=get("COMPANY_INSTANCE_ID", "").strip(),
            mqtt_broker_host=get("MQTT_BROKER_HOST", ""),
            mqtt_broker_port=get_int("MQTT_BROKER_PORT", 8883, min_val=1, max_val=65535),
            mqtt_ws_port=get_int("MQTT_WS_PORT", 8084, min_val=1, max_val=65535),
            mqtt_username=get("MQTT_USERNAME", ""),
            mqtt_password=get("MQTT_PASSWORD", ""),
            mobile_sync_enabled=get("MOBILE_SYNC_ENABLED", "false").lower() == "true",
            last_active_at=get("LAST_ACTIVE_AT", ""),
            cctv_default_user=get("CCTV_DEFAULT_USER", ""),
            cctv_default_password=get("CCTV_DEFAULT_PASSWORD", ""),
            minimize_to_tray=get("MINIMIZE_TO_TRAY", "true").strip().lower() not in ("0", "false", "no", "off"),
            auto_start_on_boot=get("AUTO_START_ON_BOOT", "false").strip().lower() in ("1", "true", "yes", "on"),
        )
        # Auto-migrate plaintext API keys to DPAPI and legacy Gintokiollos/AIWORK UPDATE_REPO to triomate/AIWORK
        needs_secret_migration = any(
            file_values.get(k, "").strip() and not is_encrypted_secret(file_values.get(k, ""))
            for k in SECRET_ENV_KEYS
        )
        if (
            env_path is None
            and not force_mock
            and target.exists()
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and (needs_secret_migration or migrated_legacy_repo)
        ):
            try:
                cfg.save_to_env(target)
            except Exception:
                pass
        return cfg

    def save_to_env(self, env_path: Path | None = None) -> Path:
        """Persist configuration safely to local .env file (escaping #, quotes, and stripping newlines)."""
        target = env_path or get_env_file_path()

        def _fmt_env(val: Any) -> str:
            s = str(val or "").replace("\r", " ").replace("\n", " ").strip()
            if not s:
                return ""
            if any(ch in s for ch in ("#", '"', "'", " ", "\t", "=", "$")):
                escaped = s.replace("\\", "\\\\").replace('"', '\\"')
                return f'"{escaped}"'
            return s

        env_updates = {
            "AI_MODE": str(self.ai_mode or "auto").replace("\r", "").replace("\n", "").strip(),
            "LLM_BASE_URL": str(self.llm_base_url or "").replace("\r", "").replace("\n", "").strip(),
            "LLM_API_KEY": str(self.llm_api_key or "").replace("\r", "").replace("\n", "").strip(),
            "LLM_MODEL_NAME": str(self.llm_model_name or "").replace("\r", "").replace("\n", "").strip(),
            "LLM_VISION_MODEL": str(self.llm_vision_model or "").replace("\r", "").replace("\n", "").strip(),
            "LLM_TIMEOUT_SECONDS": str(self.llm_timeout_seconds),
            "LLM_MAX_RETRIES": str(self.llm_max_retries),
            "EMBEDDING_BASE_URL": str(self.embedding_base_url or "").replace("\r", "").replace("\n", "").strip(),
            "EMBEDDING_API_KEY": str(self.embedding_api_key or "").replace("\r", "").replace("\n", "").strip(),
            "EMBEDDING_MODEL_NAME": str(self.embedding_model_name or "").replace("\r", "").replace("\n", "").strip(),
            "VIDEO_API_BASE_URL": str(self.video_api_base_url or "").replace("\r", "").replace("\n", "").strip(),
            "VIDEO_API_KEY": str(self.video_api_key or "").replace("\r", "").replace("\n", "").strip(),
            "VIDEO_MODEL_NAME": str(self.video_model_name or "").replace("\r", "").replace("\n", "").strip(),
            "VIDEO_TIMEOUT_SECONDS": str(self.video_timeout_seconds),
            "COMPANY_NAME": str(self.company_name or "").replace("\r", " ").replace("\n", " ").strip(),
            "DEFAULT_CURRENCY": str(self.default_currency or "HKD").replace("\r", "").replace("\n", "").strip(),
            "DEFAULT_TAX_RATE": str(self.default_tax_rate),
            "ENABLE_WEB_SEARCH": "true" if self.enable_web_search else "false",
            "QUOTE_TEMPLATE_PATH": str(self.quote_template_path or "").replace("\r", "").replace("\n", "").strip(),
            "UPDATE_REPO": str(self.update_repo or DEFAULT_UPDATE_REPO).replace("\r", "").replace("\n", "").strip(),
            "UPDATE_GITHUB_TOKEN": str(self.update_github_token or "").replace("\r", "").replace("\n", "").strip(),
            "AUTO_CHECK_UPDATES": "true" if self.auto_check_updates else "false",
            "INDUSTRY_PROFILE": str(self.industry_profile or "full").replace("\r", "").replace("\n", "").strip(),
            "ENABLED_MODULES": str(self.enabled_modules or "").replace("\r", "").replace("\n", "").strip(),
            "COMPANY_BIND_CODE": str(self.company_bind_code or "AIWORK88").replace("\r", "").replace("\n", "").strip().upper(),
            "COMPANY_INSTANCE_ID": self.ensure_company_instance_id(),
            "MQTT_BROKER_HOST": str(self.mqtt_broker_host or "").replace("\r", "").replace("\n", "").strip(),
            "MQTT_BROKER_PORT": str(self.mqtt_broker_port),
            "MQTT_WS_PORT": str(self.mqtt_ws_port),
            "MQTT_USERNAME": str(self.mqtt_username or "").replace("\r", "").replace("\n", "").strip(),
            "MQTT_PASSWORD": str(self.mqtt_password or "").replace("\r", "").replace("\n", "").strip(),
            "MOBILE_SYNC_ENABLED": "true" if self.mobile_sync_enabled else "false",
            "LAST_ACTIVE_AT": str(self.last_active_at or "").replace("\r", "").replace("\n", "").strip(),
            "CCTV_DEFAULT_USER": str(self.cctv_default_user or "").replace("\r", "").replace("\n", "").strip(),
            "CCTV_DEFAULT_PASSWORD": str(self.cctv_default_password or "").replace("\r", "").replace("\n", "").strip(),
            "MINIMIZE_TO_TRAY": "true" if self.minimize_to_tray else "false",
            "AUTO_START_ON_BOOT": "true" if self.auto_start_on_boot else "false",
        }
        lines = ["# 本機環境設定檔（由桌面工作台自動儲存，金鑰已以系統級 DPAPI 加密保護）"]
        for k, v in env_updates.items():
            disk_val = encrypt_secret(v) if (k in SECRET_ENV_KEYS and v) else v
            lines.append(f"{k}={_fmt_env(disk_val)}")
        lines.append("")
        target.write_text("\n".join(lines), encoding="utf-8")
        for k, v in env_updates.items():
            if v:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)
        return target
