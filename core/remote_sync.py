"""Reserved Remote Server & Domain Sync Client for Field Dispatch & Mobile Photo Check-in.

Zero external dependencies (uses stdlib urllib.request).
When no company server/domain is configured (SYNC_SERVER_URL is empty), all methods
gracefully return a clear local/offline status without raising network errors.
Once a server + domain is provisioned, configure SYNC_SERVER_URL & SYNC_API_TOKEN in Settings.

Expected REST API Contract (v1):
- GET  {base}/api/v1/health                  -> {"status": "ok", "version": "..."}
- POST {base}/api/v1/dispatch/push           -> {"synced_ids": [...]}
- GET  {base}/api/v1/checkin/pull?since=...  -> {"checkins": [{task_id, emp_name, checkin_type, photo_url, lat, lng, timestamp, note}]}
- POST {base}/api/v1/checkin/{id}/review     -> {"ok": true}
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List

from core.config import AppConfig
from core.sanitize import is_safe_http_url


@dataclass
class SyncResult:
    ok: bool
    mode: str  # "local_stub" | "remote"
    message: str
    data: Any = None


class RemoteSyncClient:
    """Pluggable HTTP client reserving full server/domain integration for mobile worker check-ins."""

    def __init__(self, config: AppConfig, timeout_seconds: float = 10.0) -> None:
        self.config = config
        self.timeout_seconds = timeout_seconds

    @property
    def base_url(self) -> str:
        return (self.config.sync_server_url or "").strip().rstrip("/")

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url)

    def _headers(self) -> Dict[str, str]:
        hdrs = {"Accept": "application/json", "Content-Type": "application/json"}
        tok = (self.config.sync_api_token or "").strip()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        return hdrs

    def _request_json(self, method: str, path: str, payload: Any = None) -> tuple[int, Any]:
        if not is_safe_http_url(self.base_url):
            raise ValueError("不合法的同步伺服器網址，僅支援 http:// 或 https://")
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")[:160]
            return e.code, body

    def health_check(self) -> SyncResult:
        if not self.is_configured:
            return SyncResult(
                ok=False,
                mode="local_stub",
                message="尚未設定遠端同步伺服器網址（SYNC_SERVER_URL）。目前以本機單機模式運行，已預留 API 接口。",
            )
        try:
            code, data = self._request_json("GET", "/api/v1/health")
            if code == 200:
                return SyncResult(True, "remote", f"遠端同步伺服器連線正常（{self.base_url}）。", data)
            return SyncResult(False, "remote", f"伺服器回應 HTTP {code}：{str(data)[:160]}")
        except Exception as exc:
            return SyncResult(False, "remote", f"無法連線至同步伺服器：{exc}")

    def push_dispatches(self, tasks: List[Dict[str, Any]]) -> SyncResult:
        """Push scheduled field dispatch tasks to remote server so mobile staff receive assignments."""
        if not self.is_configured:
            return SyncResult(
                ok=True,
                mode="local_stub",
                message=f"本機模式：已將 {len(tasks)} 筆派班單存入本機資料庫（待配置 Server／域名後即可自動推送到員工手機）。",
                data={"queued_local": len(tasks)},
            )
        try:
            code, data = self._request_json("POST", "/api/v1/dispatch/push", {"tasks": tasks})
            if 200 <= code < 300:
                return SyncResult(True, "remote", f"已成功推送 {len(tasks)} 筆派班任務至伺服器。", data)
            return SyncResult(False, "remote", f"推送失敗（HTTP {code}）：{str(data)[:160]}")
        except Exception as exc:
            return SyncResult(False, "remote", f"推送派班至伺服器時發生錯誤：{exc}")

    def pull_mobile_checkins(self, since_iso: str = "") -> SyncResult:
        """Pull worker photo check-ins uploaded from mobile web/app via remote server."""
        if not self.is_configured:
            return SyncResult(
                ok=True,
                mode="local_stub",
                message="本機模式：尚未設定遠端伺服器網址，請直接使用「上傳到場／完工打卡照」本機驗收，或在「系統設定」填入伺服器域名。",
                data={"checkins": []},
            )
        try:
            qs = f"?since={urllib.parse.quote(since_iso)}" if since_iso else ""
            code, payload = self._request_json("GET", f"/api/v1/checkin/pull{qs}")
            if 200 <= code < 300:
                raw_items = payload.get("checkins", []) if isinstance(payload, dict) else []
                items = raw_items if isinstance(raw_items, list) else []
                return SyncResult(True, "remote", f"已從伺服器拉取 {len(items)} 筆員工手機打卡紀錄。", payload)
            return SyncResult(False, "remote", f"拉取打卡失敗（HTTP {code}）：{str(payload)[:160]}")
        except Exception as exc:
            return SyncResult(False, "remote", f"拉取員工打卡紀錄失敗：{exc}")

    def submit_review(self, task_id: int, approved: bool, review_note: str = "") -> SyncResult:
        """Sync supervisor approval/rejection of a photo check-in back to remote server."""
        if not self.is_configured:
            return SyncResult(
                ok=True,
                mode="local_stub",
                message="本機模式：主管驗收結果已記錄於本機（預留遠端回傳接口）。",
            )
        try:
            code, data = self._request_json(
                "POST",
                f"/api/v1/checkin/{int(task_id)}/review",
                {"approved": approved, "review_note": review_note},
            )
            if 200 <= code < 300:
                return SyncResult(True, "remote", "主管驗收結果已同步至伺服器。", data)
            return SyncResult(False, "remote", f"同步驗收失敗（HTTP {code}）")
        except Exception as exc:
            return SyncResult(False, "remote", f"同步驗收結果失敗：{exc}")
