"""GitHub Releases remote update checker and zero-CMD Windows in-place updater."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from core.paths import hidden_subprocess_kwargs
from core.sanitize import is_safe_http_url
from core.version import APP_EXECUTABLE_NAME, APP_VERSION, DEFAULT_UPDATE_REPO

_MAX_UPDATE_PACKAGE_BYTES = 1024 * 1024 * 1024  # 1 GB cap


@dataclass
class ReleaseInfo:
    """Metadata describing a published GitHub Release."""

    version: str
    tag_name: str
    title: str
    notes: str
    html_url: str
    asset_name: str = ""
    asset_url: str = ""
    asset_api_url: str = ""
    asset_size: int = 0
    published_at: str = ""

    @property
    def has_zip_package(self) -> bool:
        return bool((self.asset_url or self.asset_api_url) and self.asset_name.lower().endswith(".zip"))

    @property
    def size_mb_label(self) -> str:
        if self.asset_size <= 0:
            return "未知大小"
        return f"{self.asset_size / (1024 * 1024):.1f} MB"


def normalize_version_str(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.lower().startswith("v"):
        txt = txt[1:].strip()
    return txt


def parse_version_tuple(raw: str) -> tuple[int, ...]:
    """Parse a semantic version like 'v1.2.3' or '1.2.3-beta.1' into a comparable integer tuple."""
    clean = normalize_version_str(raw)
    if not clean:
        return (0,)
    # Drop pre-release / build suffix for base numeric tuple
    base = re.split(r"[-+]", clean, maxsplit=1)[0]
    nums = [int(m) for m in re.findall(r"\d+", base)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True iff `latest` is strictly newer than `current`."""
    t_lat = parse_version_tuple(latest)
    t_cur = parse_version_tuple(current)
    max_len = max(len(t_lat), len(t_cur))
    p_lat = t_lat + (0,) * (max_len - len(t_lat))
    p_cur = t_cur + (0,) * (max_len - len(t_cur))
    if p_lat != p_cur:
        return p_lat > p_cur
    # If numeric parts are equal, a stable release (no '-') is newer than a pre-release (has '-')
    lat_pre = "-" in normalize_version_str(latest)
    cur_pre = "-" in normalize_version_str(current)
    return (not lat_pre) and cur_pre


class _StripAuthOnCrossHostRedirect(urllib.request.HTTPRedirectHandler):
    """Drop Authorization header when GitHub redirects asset downloads to S3/Azure CDN hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlparse

        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_origin = urlparse(req.full_url).netloc.lower()
        new_origin = urlparse(newurl).netloc.lower()
        if old_origin != new_origin:
            for h in ("Authorization", "authorization"):
                new_req.headers.pop(h, None)
                new_req.unredirected_hdrs.pop(h, None)
        return new_req


def _pick_best_windows_asset(assets: list[dict[str, Any]]) -> tuple[str, str, str, int]:
    """Choose the best Windows zip package (preferred) or exe asset from a GitHub Release."""
    zips: list[tuple[int, str, str, str, int]] = []
    exes: list[tuple[str, str, str, int]] = []
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").strip()
        url = str(a.get("browser_download_url") or "").strip()
        api_url = str(a.get("url") or "").strip()
        size = int(a.get("size") or 0)
        if not name or not (is_safe_http_url(url) or is_safe_http_url(api_url)):
            continue
        if api_url and not is_safe_http_url(api_url):
            api_url = ""
        low = name.lower()
        if low.endswith(".zip"):
            score = 0
            if "win" in low:
                score += 20
            if "aiwork" in low:
                score += 10
            zips.append((score, name, url, api_url, size))
        elif low.endswith(".exe"):
            exes.append((name, url, api_url, size))
    if zips:
        zips.sort(key=lambda x: x[0], reverse=True)
        _, name, url, api_url, size = zips[0]
        return name, url, api_url, size
    if exes:
        return exes[0]
    return "", "", "", 0


def _sanitize_ascii_header(val: str) -> str:
    """Ensure HTTP header values are strictly ASCII so urllib never raises UnicodeEncodeError."""
    return (val or "").encode("ascii", errors="ignore").decode("ascii").strip()


def _quote_non_ascii_url(url: str) -> str:
    """Percent-encode any non-ASCII characters in URL path/query so http.client never raises UnicodeEncodeError."""
    from urllib.parse import quote, urlsplit, urlunsplit

    parts = urlsplit(url)
    path = quote(parts.path, safe="/:@!$&'()*+,;=-._~%")
    query = quote(parts.query, safe="=&/:@!$'()*+,;?-._~%")
    return urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def check_for_update(
    repo: str = DEFAULT_UPDATE_REPO,
    current_version: str = APP_VERSION,
    api_base: str = "https://api.github.com",
    timeout: int = 10,
    token: str = "",
) -> tuple[bool, str, Optional[ReleaseInfo]]:
    """Query GitHub Releases API (supports both public and private repos via optional Bearer token)."""
    clean_repo = (repo or DEFAULT_UPDATE_REPO).strip().strip("/")
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", clean_repo):
        return False, "遠端更新倉庫設定格式無效（應為 owner/repo）。", None

    endpoint = f"{api_base.rstrip('/')}/repos/{clean_repo}/releases/latest"
    if not is_safe_http_url(endpoint):
        return False, "遠端更新網址協定無效。", None

    clean_token = _sanitize_ascii_header(token)
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": _sanitize_ascii_header(f"AIWORK-Updater/{normalize_version_str(current_version)}"),
    }
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"

    req = urllib.request.Request(_quote_non_ascii_url(endpoint), headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 403 and not clean_token:
            return (
                False,
                "GitHub 公開 API 連線次數暫時達上限（辦公室共用 IP 常見），請稍後再試或直接開啟 GitHub Releases 下載。",
                None,
            )
        if exc.code in (401, 403):
            return (
                False,
                f"GitHub 更新權杖驗證失敗（HTTP {exc.code}），請確認 Token 有效且具備該倉庫 Contents: Read-only 權限。",
                None,
            )
        if exc.code == 404:
            if not clean_token:
                return (
                    False,
                    f"目前已是最新版本（v{normalize_version_str(current_version)}），遠端尚未發佈公開版本；"
                    "若為私有倉庫，請於「系統設定 → 進階連線設定」填入 GitHub 唯讀更新權杖。",
                    None,
                )
            return False, f"目前已是最新版本（v{normalize_version_str(current_version)}），遠端尚未發佈新版本。", None
        return False, f"檢查更新失敗（HTTP {exc.code}）。", None
    except Exception as exc:
        return False, f"無法連線至更新伺服器：{exc}", None

    if not isinstance(data, dict):
        return False, "更新伺服器回傳格式異常。", None

    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    ver = normalize_version_str(tag)
    if not ver:
        return False, "遠端版本資訊缺少版本號。", None

    html_url = str(data.get("html_url") or f"https://github.com/{clean_repo}/releases/latest").strip()
    if not is_safe_http_url(html_url):
        html_url = f"https://github.com/{clean_repo}/releases"

    assets = data.get("assets") if isinstance(data.get("assets"), list) else []
    asset_name, asset_url, asset_api_url, asset_size = _pick_best_windows_asset(assets)
    rel = ReleaseInfo(
        version=ver,
        tag_name=tag,
        title=str(data.get("name") or tag).strip(),
        notes=str(data.get("body") or "").strip(),
        html_url=html_url,
        asset_name=asset_name,
        asset_url=asset_url,
        asset_api_url=asset_api_url,
        asset_size=asset_size,
        published_at=str(data.get("published_at") or "").strip(),
    )

    if is_newer_version(ver, current_version):
        return True, f"發現新版本 v{ver}（目前版本 v{normalize_version_str(current_version)}）", rel
    return False, f"目前已是最新版本（v{normalize_version_str(current_version)}）。", rel


def download_update_package(
    release: ReleaseInfo,
    dest_dir: Path,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    timeout: int = 120,
    token: str = "",
) -> Path:
    """Stream-download the release archive (supports private GitHub Releases via API asset endpoint)."""
    clean_token = _sanitize_ascii_header(token)
    # For private GitHub repos, browser_download_url returns 404; must use API asset URL + octet-stream
    target_url = (release.asset_api_url if (clean_token and release.asset_api_url) else release.asset_url).strip()
    if not target_url or not is_safe_http_url(target_url):
        raise ValueError("此版本未提供有效的更新壓縮檔下載連結。")
    target_url = _quote_non_ascii_url(target_url)

    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", release.asset_name or f"AIWORK_v{release.version}.zip")
    out_path = dest_dir / safe_name
    # Clear any stale/corrupt file from a previous run so we never blindly Range-append to unknown bytes
    out_path.unlink(missing_ok=True)

    headers = {
        "Accept": "application/octet-stream",
        "User-Agent": _sanitize_ascii_header(f"AIWORK-Updater/{APP_VERSION}"),
    }
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"

    opener = urllib.request.build_opener(_StripAuthOnCrossHostRedirect())
    total_expected = max(0, int(release.asset_size or 0))
    max_attempts = 3
    last_exc: Optional[Exception] = None

    for attempt in range(1, max_attempts + 1):
        downloaded = out_path.stat().st_size if out_path.exists() else 0
        req_headers = dict(headers)
        if downloaded > 0:
            req_headers["Range"] = f"bytes={downloaded}-"
        req = urllib.request.Request(target_url, headers=req_headers, method="GET")
        try:
            with opener.open(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if downloaded > 0 and status == 206:
                    mode = "ab"
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        total_expected = downloaded + int(cl)
                else:
                    downloaded = 0
                    mode = "wb"
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        total_expected = int(cl)
                with open(out_path, mode) as fh:
                    while True:
                        if is_cancelled and is_cancelled():
                            raise InterruptedError("使用者已取消下載更新。")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > _MAX_UPDATE_PACKAGE_BYTES:
                            raise ValueError("更新檔案超過安全大小上限（1 GB）。")
                        fh.write(chunk)
                        if progress_cb:
                            if total_expected > 0:
                                pct = min(100, int(downloaded * 100 / total_expected))
                                progress_cb(
                                    pct,
                                    100,
                                    f"正在下載更新 v{release.version}（{downloaded / (1024*1024):.1f} / {total_expected / (1024*1024):.1f} MB）…",
                                )
                            else:
                                progress_cb(0, 0, f"正在下載更新 v{release.version}（{downloaded / (1024*1024):.1f} MB）…")
            if total_expected > 0 and downloaded < total_expected:
                raise IOError(f"下載提前中斷（僅收到 {downloaded} / {total_expected} 位元組）")
            last_exc = None
            break
        except (InterruptedError, ValueError):
            out_path.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code == 416:
                out_path.unlink(missing_ok=True)
            if attempt < max_attempts:
                if progress_cb:
                    progress_cb(0, 0, f"網路暫時中斷，正在進行第 {attempt + 1}/{max_attempts} 次重試…")
                time.sleep(1.2 * attempt)
                continue
            out_path.unlink(missing_ok=True)
            raise last_exc
        except Exception as exc:
            last_exc = exc
            if attempt < max_attempts:
                if progress_cb:
                    progress_cb(0, 0, f"網路暫時中斷，正在進行第 {attempt + 1}/{max_attempts} 次續傳重試…")
                time.sleep(1.2 * attempt)
                continue
            out_path.unlink(missing_ok=True)
            raise last_exc

    if not out_path.exists() or out_path.stat().st_size == 0:
        out_path.unlink(missing_ok=True)
        raise RuntimeError("下載的更新檔案為空。")
    return out_path


def extract_update_zip_safe(zip_path: Path, extract_dir: Path) -> Path:
    """Safely extract update zip (blocking Zip Slip) and return the payload root directory."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = extract_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            member_path = (root_resolved / member.filename).resolve()
            try:
                member_path.relative_to(root_resolved)
            except ValueError as exc:
                raise ValueError(f"更新壓縮檔包含不安全路徑：{member.filename}") from exc
        zf.extractall(root_resolved)

    # Unwrap single top-level directory (e.g. AIWORK/AIWORK.exe inside zip)
    entries = [p for p in root_resolved.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return root_resolved


def build_windows_updater_script(
    source_payload_dir: Path,
    target_app_dir: Path,
    staging_root_dir: Path,
    exe_name: str = APP_EXECUTABLE_NAME,
    current_pid: Optional[int] = None,
) -> str:
    """Generate a PowerShell script that waits for exit, preserves .env/data, swaps files, and relaunches."""
    pid = int(current_pid if current_pid is not None else os.getpid())

    def _ps_quote(p: Path | str) -> str:
        return "'" + str(p).replace("'", "''") + "'"

    return f"""$ErrorActionPreference = 'SilentlyContinue'
$pidToWait = {pid}
$src = {_ps_quote(source_payload_dir.resolve())}
$dst = {_ps_quote(target_app_dir.resolve())}
$stage = {_ps_quote(staging_root_dir.resolve())}
$exeName = {_ps_quote(exe_name)}

# 1. Wait up to 30s for the running desktop app to close cleanly
for ($i = 0; $i -lt 60; $i++) {{
    $proc = Get-Process -Id $pidToWait -ErrorAction SilentlyContinue
    if (-not $proc) {{ break }}
    Start-Sleep -Milliseconds 500
}}
Start-Sleep -Milliseconds 400

# 2. Copy updated files into target app directory while preserving user .env and data/
$skipNames = @('.env', 'data')
if (Test-Path $src) {{
    $items = Get-ChildItem -LiteralPath $src -Force
    foreach ($item in $items) {{
        if ($skipNames -contains $item.Name.ToLower()) {{ continue }}
        $destPath = Join-Path $dst $item.Name
        for ($try = 0; $try -lt 6; $try++) {{
            try {{
                if ($item.PSIsContainer) {{
                    Copy-Item -LiteralPath $item.FullName -Destination $dst -Recurse -Force -ErrorAction Stop
                }} else {{
                    Copy-Item -LiteralPath $item.FullName -Destination $destPath -Force -ErrorAction Stop
                }}
                break
            }} catch {{
                Start-Sleep -Milliseconds 500
            }}
        }}
    }}
}}

# 3. Relaunch updated GUI application (no console window)
$exePath = Join-Path $dst $exeName
if (Test-Path $exePath) {{
    Start-Process -FilePath $exePath -WorkingDirectory $dst
}}

# 4. Clean up temporary staging folder
Start-Sleep -Milliseconds 500
if (Test-Path $stage) {{
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}}
"""


def launch_hidden_windows_updater(
    source_payload_dir: Path,
    target_app_dir: Path,
    staging_root_dir: Path,
    exe_name: str = APP_EXECUTABLE_NAME,
    current_pid: Optional[int] = None,
) -> Path:
    """Spawn the PowerShell updater completely invisibly (zero CMD/PowerShell window)."""
    if sys.platform != "win32":
        raise RuntimeError("自動覆寫更新僅支援 Windows 打包版本。")

    script_text = build_windows_updater_script(
        source_payload_dir=source_payload_dir,
        target_app_dir=target_app_dir,
        staging_root_dir=staging_root_dir,
        exe_name=exe_name,
        current_pid=current_pid,
    )
    script_path = Path(tempfile.gettempdir()) / f"aiwork_apply_update_{os.getpid()}.ps1"
    script_path.write_text(script_text, encoding="utf-8-sig")

    ps_exe = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"
    cmd = [
        ps_exe,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(script_path),
    ]
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **hidden_subprocess_kwargs(),
    )
    return script_path
