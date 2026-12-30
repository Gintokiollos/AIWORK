"""Pluggable AI video generation adapter supporting async submit, polling, MP4 download, and multi-shot stitching."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.config import AppConfig
from core.paths import get_exports_dir, hidden_subprocess_kwargs
from core.sanitize import is_safe_http_url, safe_float, safe_int, sanitize_filename_with_ext
from core.video_clipper import find_ffmpeg_bins, probe_video_info

_MAX_DOWNLOAD_VIDEO_BYTES = 200 * 1024 * 1024  # 200 MB cap
_USER_AGENT = "CompanyAIWorkbench/1.0"


@dataclass
class VideoJobResult:
    mode: str  # "live" | "fallback_pack"
    status: str  # "completed" | "submitted" | "degraded_exported" | "error_degraded"
    message: str
    job_id: str = ""
    video_url: str = ""
    output_video_path: str = ""
    pack_json_path: str = ""
    pack_md_path: str = ""
    shot_video_paths: List[str] = field(default_factory=list)


def _extract_task_id(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for k in ("id", "task_id", "job_id", "request_id"):
        v = data.get(k)
        if isinstance(v, (str, int)) and str(v).strip():
            return str(v).strip()
    for nest in ("data", "output", "result"):
        sub = data.get(nest)
        if isinstance(sub, dict):
            tid = _extract_task_id(sub)
            if tid:
                return tid
    return ""


def _extract_status(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for k in ("status", "state", "task_status"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip().lower()
    for nest in ("data", "output", "result"):
        sub = data.get(nest)
        if isinstance(sub, dict):
            st = _extract_status(sub)
            if st:
                return st
    return ""


def _extract_video_url(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for k in ("video_url", "url", "download_url", "file_url"):
        v = data.get(k)
        if isinstance(v, str) and is_safe_http_url(v.strip()):
            return v.strip()
    for nest in ("content", "output", "result", "video", "data"):
        sub = data.get(nest)
        if isinstance(sub, dict):
            u = _extract_video_url(sub)
            if u:
                return u
        elif isinstance(sub, list):
            for item in sub:
                u = _extract_video_url(item)
                if u:
                    return u
    return ""


def _extract_error_msg(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    err = data.get("error") or data.get("error_message") or data.get("fail_reason")
    if isinstance(err, dict):
        return str(err.get("message") or err.get("code") or err)
    if err:
        return str(err)
    for nest in ("data", "output"):
        sub = data.get(nest)
        if isinstance(sub, dict):
            m = _extract_error_msg(sub)
            if m:
                return m
    return ""


def _encode_ref_image(path: Path) -> str:
    from PIL import Image
    import io

    with Image.open(path) as im:
        im.thumbnail((1280, 1280))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


class VideoAdapter:
    """Real AI Video Generation Model API adapter (Seedance/Ark + OpenAI-compatible + async polling & MP4 download)."""

    def __init__(
        self,
        config: AppConfig,
        http_sender: Optional[Callable[[str, Dict[str, Any], int], Dict[str, Any]]] = None,
        http_poller: Optional[Callable[[str, int], Dict[str, Any]]] = None,
    ) -> None:
        self.config = config
        self._http_sender = http_sender
        self._http_poller = http_poller

    @property
    def is_live(self) -> bool:
        return self.config.is_live_video or self._http_sender is not None

    def export_storyboard_pack(
        self,
        project_meta: Dict[str, Any],
        scenes: List[Dict[str, Any]],
        output_dir: Optional[Path] = None,
    ) -> tuple[Path, Path]:
        """Export complete storyboard + prompt JSON and Markdown production package."""
        target_dir = Path(output_dir) if output_dir else get_exports_dir("video_packs")
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_title = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(project_meta.get("topic", "video_project")))
        safe_title = re.sub(r"_+", "_", safe_title).strip(" _-")[:32] or "video_project"

        json_path = target_dir / f"{safe_title}_{stamp}_pack.json"
        md_path = target_dir / f"{safe_title}_{stamp}_storyboard.md"
        idx = 1
        while json_path.exists() or md_path.exists():
            json_path = target_dir / f"{safe_title}_{stamp}_{idx:02d}_pack.json"
            md_path = target_dir / f"{safe_title}_{stamp}_{idx:02d}_storyboard.md"
            idx += 1

        clean_scenes = [s for s in scenes if isinstance(s, dict)]
        payload = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "project": project_meta,
            "model": self.config.video_model_name,
            "total_duration_seconds": sum(safe_int(s.get("duration_sec", 0), default=0, min_val=0) for s in clean_scenes),
            "scenes": clean_scenes,
        }
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        md_lines = [
            f"# 影片分鏡製作包：{project_meta.get('topic', '未命名專案')}",
            "",
            f"- **影片生成模型**：{self.config.video_model_name or '未指定'}",
            f"- **目標受眾**：{project_meta.get('audience', '')}",
            f"- **總片長**：{payload['total_duration_seconds']} 秒",
            f"- **風格**：{project_meta.get('style', '')}",
            f"- **匯出時間**：{payload['generated_at']}",
            "",
            "| 鏡頭 | 秒數 | 畫面描述 | 旁白 | 視覺生成 Prompt |",
            "| :---: | :---: | --- | --- | --- |",
        ]
        for s in clean_scenes:
            vis_s = re.sub(r"[\r\n]+", " ", str(s.get("visual", ""))).replace("|", "/")
            vo_s = re.sub(r"[\r\n]+", " ", str(s.get("voiceover", ""))).replace("|", "/")
            pr_s = re.sub(r"[\r\n]+", " ", str(s.get("prompt", ""))).replace("|", "/")
            md_lines.append(
                f"| {s.get('shot_no', '')} | {s.get('duration_sec', 0)}s | {vis_s} | {vo_s} | {pr_s} |"
            )
        md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return json_path, md_path

    def _build_candidates(
        self,
        base_url: str,
        model: str,
        prompt_text: str,
        duration_sec: int,
        aspect_ratio: str,
        ref_image_uri: str = "",
        resolution: str = "480p",
    ) -> List[tuple[str, str, Dict[str, Any]]]:
        clean_ratio = aspect_ratio if aspect_ratio in ("9:16", "16:9", "1:1") else "9:16"
        clean_res = resolution.lower().strip() if str(resolution or "").lower().strip() in ("480p", "720p", "1080p") else "480p"
        size_map = {
            ("480p", "9:16"): "480x854",
            ("480p", "16:9"): "854x480",
            ("480p", "1:1"): "480x480",
            ("720p", "9:16"): "720x1280",
            ("720p", "16:9"): "1280x720",
            ("720p", "1:1"): "720x720",
            ("1080p", "9:16"): "1080x1920",
            ("1080p", "16:9"): "1920x1080",
            ("1080p", "1:1"): "1080x1080",
        }
        size_str = size_map[(clean_res, clean_ratio)]
        dur = max(4, min(12, int(duration_sec or 5)))

        ark_content: List[Dict[str, Any]] = [{"type": "text", "text": prompt_text}]
        if ref_image_uri:
            ark_content.append({"type": "image_url", "image_url": {"url": ref_image_uri}})
        ark_payload: Dict[str, Any] = {
            "model": model,
            "content": ark_content,
            "ratio": clean_ratio,
            "resolution": clean_res,
            "duration": dur,
        }

        gen_payload: Dict[str, Any] = {
            "model": model,
            "prompt": prompt_text,
            "duration": dur,
            "aspect_ratio": clean_ratio,
            "ratio": clean_ratio,
            "resolution": clean_res,
            "size": size_str,
        }
        if ref_image_uri:
            gen_payload["image_url"] = ref_image_uri

        openai_videos_payload: Dict[str, Any] = {
            "model": model,
            "prompt": prompt_text,
            "seconds": str(dur),
            "size": size_str,
        }

        # Allow explicit full endpoint URL if user entered one directly
        low_base = base_url.lower()
        if any(
            low_base.endswith(ep)
            for ep in ("/contents/generations/tasks", "/videos/generations", "/video/generations", "/videos")
        ):
            proto = "ark_tasks" if low_base.endswith("/contents/generations/tasks") else "videos_generations"
            pay = ark_payload if proto == "ark_tasks" else gen_payload
            return [(proto, base_url, pay)]

        prefer_ark = any(k in model.lower() for k in ("seedance", "doubao")) or "ark." in low_base or "/api/v3" in low_base
        ark_item = ("ark_tasks", f"{base_url}/contents/generations/tasks", ark_payload)
        vgen_item = ("videos_generations", f"{base_url}/videos/generations", gen_payload)
        vid_gen_item = ("video_generations", f"{base_url}/video/generations", gen_payload)
        oai_vid_item = ("openai_videos", f"{base_url}/videos", openai_videos_payload)

        if prefer_ark:
            return [ark_item, vgen_item, vid_gen_item, oai_vid_item]
        return [vgen_item, oai_vid_item, vid_gen_item, ark_item]

    def _http_json(
        self,
        url: str,
        method: str = "GET",
        payload: Optional[Dict[str, Any]] = None,
        timeout: int = 60,
    ) -> tuple[int, Dict[str, Any], str]:
        if not is_safe_http_url(url):
            raise ValueError("影片 API 網址僅允許 http:// 或 https:// 協定")
        api_key = self.config.effective_video_api_key
        headers = {
            "Authorization": f"Bearer {api_key}",
            "User-Agent": _USER_AGENT,
        }
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200))
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw) if raw.strip() else {}
                except Exception:
                    parsed = {}
                return code, parsed if isinstance(parsed, dict) else {}, raw
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                err_body = str(exc)
            try:
                parsed = json.loads(err_body)
            except Exception:
                parsed = {}
            return int(exc.code), parsed if isinstance(parsed, dict) else {}, err_body

    def _download_video_binary(self, url: str, dest: Path, with_auth: bool = False) -> Path:
        if not is_safe_http_url(url):
            raise ValueError(f"不安全的影片下載網址：{url}")
        headers = {"User-Agent": _USER_AGENT}
        if with_auth and self.config.effective_video_api_key:
            headers["Authorization"] = f"Bearer {self.config.effective_video_api_key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        total = 0
        try:
            with urllib.request.urlopen(req, timeout=max(90, self.config.video_timeout_seconds)) as resp, open(dest, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_DOWNLOAD_VIDEO_BYTES:
                        raise ValueError("生成影片檔案超過 200 MB 安全上限")
                    f.write(chunk)
            if not dest.exists() or dest.stat().st_size == 0:
                raise ValueError("下載生成的影片檔為空")
            return dest
        except Exception:
            if dest.exists():
                dest.unlink(missing_ok=True)
            raise

    def _submit_and_poll_single(
        self,
        prompt_text: str,
        duration_sec: int,
        aspect_ratio: str,
        dest_mp4: Path,
        ref_image_path: Optional[Path] = None,
        shot_label: str = "",
        resolution: str = "480p",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> tuple[str, str, Optional[Path]]:
        """Submit one video generation job, poll until ready, and download the generated MP4."""
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消 AI 影片生成")

        model = self.config.video_model_name.strip() or "doubao-seedance-2-5-260628"
        ref_uri = ""
        if ref_image_path and ref_image_path.exists():
            try:
                ref_uri = _encode_ref_image(ref_image_path)
            except Exception:
                ref_uri = ""

        # ---- Injected test http_sender mode ----
        if self._http_sender is not None:
            payload = {
                "model": model,
                "prompt": prompt_text,
                "duration": duration_sec,
                "aspect_ratio": aspect_ratio,
            }
            data = self._http_sender(
                self.config.effective_video_base_url or "mock://video",
                payload,
                self.config.video_timeout_seconds,
            )
            task_id = _extract_task_id(data)
            video_url = _extract_video_url(data)
            if not task_id and not video_url:
                raise ValueError("影片 API 回傳格式不完整，缺少任務編號或影片網址")

            if not video_url and task_id and self._http_poller is not None:
                last_poll_state = _extract_status(data)
                for _ in range(12):
                    if cancel_check and cancel_check():
                        raise InterruptedError("使用者已取消 AI 影片生成")
                    poll_data = self._http_poller(task_id, self.config.video_timeout_seconds)
                    st = _extract_status(poll_data)
                    if st:
                        last_poll_state = st
                    video_url = _extract_video_url(poll_data)
                    if video_url or st in ("completed", "succeeded", "success", "done"):
                        break
                    if st in ("failed", "error", "cancelled", "canceled"):
                        raise RuntimeError(f"影片生成任務失敗：{_extract_error_msg(poll_data) or poll_data}")
                    time.sleep(0.05)
                if not video_url and last_poll_state in ("completed", "succeeded", "success", "done"):
                    raise RuntimeError(f"AI 影片任務已完成（任務 {task_id}），但 API 未回傳可下載的影片網址")

            local_p: Optional[Path] = None
            if video_url and is_safe_http_url(video_url):
                try:
                    local_p = self._download_video_binary(video_url, dest_mp4)
                except Exception:
                    local_p = None
            return task_id, video_url, local_p

        # ---- Live HTTP multi-protocol submission ----
        base_url = self.config.normalized_base_url(self.config.effective_video_base_url)
        if not is_safe_http_url(base_url):
            raise ValueError("影片 API 網址僅允許 http:// 或 https:// 協定")

        candidates = self._build_candidates(
            base_url, model, prompt_text, duration_sec, aspect_ratio, ref_uri, resolution=resolution
        )
        chosen_proto = ""
        chosen_endpoint = ""
        submit_data: Dict[str, Any] = {}
        route_errors: List[str] = []

        for proto, ep, payload in candidates:
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消 AI 影片生成")
            if progress_cb:
                progress_cb(1, 10, f"正在提交 AI 影片生成任務{shot_label}（模型：{model}）…")
            code, data, raw_txt = self._http_json(
                ep, method="POST", payload=payload, timeout=self.config.video_timeout_seconds
            )
            if 200 <= code < 300:
                chosen_proto = proto
                chosen_endpoint = ep
                submit_data = data
                break
            if code in (404, 405):
                route_errors.append(f"{ep} -> HTTP {code}")
                continue
            # Non-404 API error (e.g. 400 param error, 401 auth, 402 balance, 429 rate limit) — report immediately!
            detail = _extract_error_msg(data) or raw_txt[:240]
            raise RuntimeError(f"影片模型 API 回應錯誤（HTTP {code}，{ep}）：{detail}")

        if not chosen_endpoint:
            raise RuntimeError(
                f"找不到支援的影片生成端點（已嘗試：{'；'.join(route_errors)}）。"
                "請在「系統設定 → 進階／資訊人員連線設定」確認影片服務網址或模型名稱。"
            )

        task_id = _extract_task_id(submit_data)
        video_url = _extract_video_url(submit_data)
        if not task_id and not video_url:
            raise ValueError(f"影片 API 回傳格式不完整，缺少任務編號或影片網址：{str(submit_data)[:240]}")

        # ---- Async polling until video generation completes ----
        max_wait_sec = max(240, self.config.video_timeout_seconds * 4)
        poll_start = time.monotonic()
        poll_interval = 4.0
        safe_tid = urllib.parse.quote(task_id, safe="")
        poll_urls = [f"{chosen_endpoint.rstrip('/')}/{safe_tid}"]
        if chosen_proto != "openai_videos":
            poll_urls.append(f"{base_url}/videos/{safe_tid}")
        if chosen_proto != "ark_tasks":
            poll_urls.append(f"{base_url}/contents/generations/tasks/{safe_tid}")

        last_state = _extract_status(submit_data) or "queued"
        while not video_url and task_id and last_state not in ("succeeded", "completed", "success", "done"):
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消 AI 影片生成")
            elapsed = int(time.monotonic() - poll_start)
            if elapsed > max_wait_sec:
                raise TimeoutError(f"AI 影片生成等待逾時（已等待 {elapsed} 秒，任務編號：{task_id}，最後狀態：{last_state}）")

            if progress_cb:
                pct = min(8, 2 + int((elapsed / max(30, max_wait_sec)) * 6))
                progress_cb(
                    pct,
                    10,
                    f"AI 模型（{model}）正在渲染影片{shot_label}（狀態：{last_state}，已耗時 {elapsed} 秒）…",
                )

            # Interruptible sleep so Stop button reacts within 0.5s
            slept = 0.0
            while slept < poll_interval:
                if cancel_check and cancel_check():
                    raise InterruptedError("使用者已取消 AI 影片生成")
                time.sleep(0.5)
                slept += 0.5

            polled_ok = False
            for p_url in poll_urls:
                p_code, p_data, p_raw = self._http_json(p_url, method="GET", timeout=30)
                if 200 <= p_code < 300 and p_data:
                    polled_ok = True
                    st = _extract_status(p_data)
                    if st:
                        last_state = st
                    video_url = _extract_video_url(p_data)
                    if last_state in ("failed", "error", "cancelled", "canceled"):
                        err_detail = _extract_error_msg(p_data) or p_raw[:240]
                        raise RuntimeError(f"AI 影片生成失敗（任務 {task_id}）：{err_detail}")
                    break
                if p_code in (404, 405):
                    continue
            if not polled_ok:
                poll_interval = min(8.0, poll_interval + 1.0)
            else:
                poll_interval = min(6.0, poll_interval + 0.5)

        # ---- Download generated AI MP4 ----
        if progress_cb:
            progress_cb(9, 10, f"AI 影片渲染完成{shot_label}，正在下載生成的 MP4 檔案…")

        local_p: Optional[Path] = None
        if video_url:
            local_p = self._download_video_binary(video_url, dest_mp4, with_auth=False)
        elif chosen_proto == "openai_videos" and task_id:
            content_url = f"{base_url}/videos/{safe_tid}/content"
            local_p = self._download_video_binary(content_url, dest_mp4, with_auth=True)
            video_url = content_url
        elif last_state in ("succeeded", "completed", "success", "done"):
            raise RuntimeError(f"AI 影片任務已完成（任務 {task_id}），但 API 未回傳可下載的影片網址")
        return task_id, video_url, local_p

    def _cut_source_clip(
        self,
        src_video: Path,
        start_sec: float,
        end_sec: float,
        dest_mp4: Path,
        aspect_ratio: str = "9:16",
    ) -> Optional[Path]:
        """Cut a relevant segment from a downloaded original video and normalize it for stitching with AI shots."""
        ffmpeg, _ = find_ffmpeg_bins()
        if not ffmpeg or not src_video.exists() or end_sec <= start_sec:
            return None
        vf_map = {
            "16:9": "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=25",
            "9:16": "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=25",
            "1:1": "scale=720:720:force_original_aspect_ratio=decrease,pad=720:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=25",
        }
        vf = vf_map.get(aspect_ratio, vf_map["9:16"])
        try:
            has_audio = bool(probe_video_info(src_video).get("has_audio", False))
        except Exception:
            has_audio = False
        dur = max(0.8, end_sec - start_sec)
        cmd = [
            ffmpeg, "-y",
            "-ss", f"{start_sec:.2f}",
            "-t", f"{dur:.2f}",
            "-i", str(src_video),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p",
        ]
        if has_audio:
            cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"]
        else:
            cmd += ["-an"]
        cmd.append(str(dest_mp4))
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90, **hidden_subprocess_kwargs())
        if proc.returncode == 0 and dest_mp4.exists() and dest_mp4.stat().st_size > 0:
            return dest_mp4
        return None

    def _stitch_shot_videos(
        self,
        shot_files: List[Path],
        out_mp4: Path,
        aspect_ratio: str = "9:16",
    ) -> Path:
        if len(shot_files) == 1:
            shutil.copy2(shot_files[0], out_mp4)
            return out_mp4

        ffmpeg, _ = find_ffmpeg_bins()
        if not ffmpeg:
            shutil.copy2(shot_files[0], out_mp4)
            return out_mp4

        vf_map = {
            "16:9": "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=25",
            "9:16": "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=25",
            "1:1": "scale=720:720:force_original_aspect_ratio=decrease,pad=720:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=25",
        }
        vf = vf_map.get(aspect_ratio, vf_map["9:16"])

        # Inspect whether ANY shot carries audio; if so, synthesize silent stereo AAC for silent shots
        # so FFmpeg concat -c copy preserves original audio instead of stripping it when Shot 1 is silent!
        shot_audio_flags: List[bool] = []
        for sf in shot_files:
            try:
                shot_audio_flags.append(bool(probe_video_info(sf).get("has_audio", False)))
            except Exception:
                shot_audio_flags.append(False)
        any_has_audio = any(shot_audio_flags)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            norm_files: List[Path] = []
            for idx, (sf, has_a) in enumerate(zip(shot_files, shot_audio_flags), start=1):
                np = td_p / f"norm_{idx:02d}.mp4"
                if any_has_audio and has_a:
                    cmd = [
                        ffmpeg, "-y", "-i", str(sf),
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                        str(np),
                    ]
                elif any_has_audio and not has_a:
                    cmd = [
                        ffmpeg, "-y",
                        "-i", str(sf),
                        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                        "-shortest",
                        "-map", "0:v:0", "-map", "1:a:0",
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                        str(np),
                    ]
                else:
                    cmd = [
                        ffmpeg, "-y", "-i", str(sf),
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-pix_fmt", "yuv420p", "-an",
                        str(np),
                    ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90, **hidden_subprocess_kwargs())
                if proc.returncode != 0 and any_has_audio:
                    # Fallback with silent stereo audio if input audio stream was malformed
                    cmd_fb = [
                        ffmpeg, "-y",
                        "-i", str(sf),
                        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                        "-shortest",
                        "-map", "0:v:0", "-map", "1:a:0",
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                        "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                        str(np),
                    ]
                    proc = subprocess.run(cmd_fb, capture_output=True, text=True, timeout=90, **hidden_subprocess_kwargs())
                if proc.returncode == 0 and np.exists():
                    norm_files.append(np)

            if not norm_files:
                shutil.copy2(shot_files[0], out_mp4)
                return out_mp4
            if len(norm_files) == 1:
                shutil.copy2(norm_files[0], out_mp4)
                return out_mp4

            list_txt = td_p / "concat.txt"
            concat_lines = [
                "file '" + p.as_posix().replace("'", "'\\''") + "'"
                for p in norm_files
            ]
            list_txt.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            proc_cat = subprocess.run(
                [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_txt), "-c", "copy", str(out_mp4)],
                capture_output=True,
                text=True,
                timeout=90,
                **hidden_subprocess_kwargs(),
            )
            if proc_cat.returncode != 0 or not out_mp4.exists():
                shutil.copy2(norm_files[0], out_mp4)
        return out_mp4

    def submit_video_job(
        self,
        project_meta: Dict[str, Any],
        scenes: List[Dict[str, Any]],
        output_dir: Optional[Path] = None,
        aspect_ratio: str = "9:16",
        generation_mode: str = "single",  # "single" | "per_shot"
        keyframe_paths: Optional[List[str]] = None,
        source_video_path: str = "",
        resolution: str = "480p",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VideoJobResult:
        """Call AI Video Generation Model API (and weave in clipped original video highlights when present)."""
        clean_scenes = [s for s in scenes if isinstance(s, dict)]
        json_path, md_path = self.export_storyboard_pack(project_meta, clean_scenes, output_dir)

        src_vid = Path(source_video_path) if source_video_path else None
        has_src_vid = bool(src_vid and src_vid.exists())
        has_orig_shots = has_src_vid and any(
            s.get("shot_source") == "original_clip"
            and safe_float(s.get("source_end_sec"), default=-1.0) > safe_float(s.get("source_start_sec"), default=-1.0) >= 0.0
            for s in clean_scenes
        )

        if not self.is_live and not has_orig_shots:
            return VideoJobResult(
                mode="fallback_pack",
                status="degraded_exported",
                message="未設定影片生成 API 金鑰或模型，已自動降級匯出完整分鏡腳本與 Prompt 製作包。",
                pack_json_path=str(json_path),
                pack_md_path=str(md_path),
            )

        vid_out_dir = Path(output_dir) if output_dir else get_exports_dir("video_clips")
        vid_out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        topic = str(project_meta.get("topic") or "ai_video")
        safe_mp4_name = sanitize_filename_with_ext(
            f"{topic}_{stamp}.mp4", fallback_stem=f"ai_video_{stamp}", ext=".mp4", max_len=72
        )
        final_mp4 = vid_out_dir / safe_mp4_name
        valid_kfs = [Path(p) for p in (keyframe_paths or []) if p and Path(p).exists()]

        try:
            # Hybrid Mode: weave real cut clips from downloaded original video WITH AI-generated shots in storyboard order!
            if has_orig_shots and src_vid is not None and self._http_sender is None:
                shot_files: List[Path] = []
                job_ids: List[str] = []
                video_urls: List[str] = []
                orig_cnt = 0
                ai_cnt = 0
                ai_errors: List[str] = []
                total_shots = len(clean_scenes)
                for idx, sc in enumerate(clean_scenes, start=1):
                    if cancel_check and cancel_check():
                        raise InterruptedError("使用者已取消混合影片生成")
                    shot_dest = vid_out_dir / f"{Path(safe_mp4_name).stem}_shot{idx:02d}.mp4"
                    st_sec = safe_float(sc.get("source_start_sec"), default=-1.0)
                    ed_sec = safe_float(sc.get("source_end_sec"), default=-1.0)
                    if sc.get("shot_source") == "original_clip" and ed_sec > st_sec >= 0.0:
                        if progress_cb:
                            progress_cb(
                                min(8, idx),
                                max(total_shots + 1, 2),
                                f"正在從下載原片裁剪第 {idx}/{total_shots} 幕精彩片段（{st_sec:.1f}s~{ed_sec:.1f}s）…",
                            )
                        cut_p = self._cut_source_clip(src_vid, st_sec, ed_sec, shot_dest, aspect_ratio=aspect_ratio)
                        if cut_p:
                            shot_files.append(cut_p)
                            orig_cnt += 1
                    elif self.is_live:
                        shot_dur = max(4, min(10, safe_int(sc.get("duration_sec", 5), default=5, min_val=4)))
                        shot_prompt = (
                            f"{sc.get('prompt') or sc.get('visual') or topic}. "
                            f"Visual scene: {sc.get('visual', '')}. "
                            f"Style: {project_meta.get('style', 'professional cinematic')}."
                        ).strip()
                        ref_kf = valid_kfs[(idx - 1) % len(valid_kfs)] if valid_kfs else None
                        try:
                            tid, vurl, local_p = self._submit_and_poll_single(
                                prompt_text=shot_prompt,
                                duration_sec=shot_dur,
                                aspect_ratio=aspect_ratio,
                                dest_mp4=shot_dest,
                                ref_image_path=ref_kf,
                                resolution=resolution,
                                shot_label=f"（第 {idx}/{total_shots} 幕 AI 生成）",
                                progress_cb=progress_cb,
                                cancel_check=cancel_check,
                            )
                            if tid:
                                job_ids.append(tid)
                            if vurl:
                                video_urls.append(vurl)
                            if local_p and local_p.exists():
                                shot_files.append(local_p)
                                ai_cnt += 1
                        except InterruptedError:
                            raise
                        except Exception as ai_exc:
                            ai_errors.append(f"第 {idx} 幕 AI 生成失敗：{ai_exc}")

                if shot_files:
                    if progress_cb:
                        progress_cb(9, 10, f"正在無縫拼接原片剪輯（{orig_cnt} 段）＋ AI 生成畫面（{ai_cnt} 段）…")
                    stitched = self._stitch_shot_videos(shot_files, final_mp4, aspect_ratio=aspect_ratio)
                    err_note = f"（部分 AI 鏡頭跳過：{'；'.join(ai_errors[:2])}）" if ai_errors else ""
                    return VideoJobResult(
                        mode="live" if ai_cnt > 0 else "hybrid_clip",
                        status="completed",
                        message=(
                            f"已完成影片合成：裁剪下載原片精華 {orig_cnt} 段 ＋ 調用 {self.config.video_model_name} 生成 {ai_cnt} 段，"
                            f"共 {len(shot_files)} 幕拼接成完整短片！{err_note}"
                        ),
                        job_id=", ".join(job_ids),
                        video_url=video_urls[0] if video_urls else "",
                        output_video_path=str(stitched.resolve()),
                        pack_json_path=str(json_path),
                        pack_md_path=str(md_path),
                        shot_video_paths=[str(p.resolve()) for p in shot_files],
                    )
                if ai_errors:
                    raise RuntimeError("；".join(ai_errors))
                # Never fall through into live HTTP API calls when hybrid clipping produced no clips (protects offline mock mode!)
                return VideoJobResult(
                    mode="fallback_pack",
                    status="error_degraded",
                    message=(
                        "原片裁剪失敗且目前為離線模式（未發起任何外部 API 請求），已保留本地分鏡製作包。"
                        if not self.is_live
                        else "原片裁剪與 AI 生成皆未產出有效影片片段，已保留本地分鏡製作包。"
                    ),
                    pack_json_path=str(json_path),
                    pack_md_path=str(md_path),
                )

            # Multi-shot AI video generation mode (only when live & >1 scene & explicitly selected)
            if generation_mode == "per_shot" and len(clean_scenes) > 1 and self._http_sender is None:
                shot_files: List[Path] = []
                job_ids: List[str] = []
                video_urls: List[str] = []
                total_shots = len(clean_scenes)
                for idx, sc in enumerate(clean_scenes, start=1):
                    if cancel_check and cancel_check():
                        raise InterruptedError("使用者已取消逐幕 AI 影片生成")
                    shot_dur = max(4, min(10, safe_int(sc.get("duration_sec", 5), default=5, min_val=4)))
                    shot_prompt = (
                        f"{sc.get('prompt') or sc.get('visual') or topic}. "
                        f"Visual scene: {sc.get('visual', '')}. "
                        f"Style: {project_meta.get('style', 'professional cinematic')}."
                    ).strip()
                    ref_kf = valid_kfs[(idx - 1) % len(valid_kfs)] if valid_kfs else None
                    shot_dest = vid_out_dir / f"{Path(safe_mp4_name).stem}_shot{idx:02d}.mp4"
                    tid, vurl, local_p = self._submit_and_poll_single(
                        prompt_text=shot_prompt,
                        duration_sec=shot_dur,
                        aspect_ratio=aspect_ratio,
                        dest_mp4=shot_dest,
                        ref_image_path=ref_kf,
                        resolution=resolution,
                        shot_label=f"（第 {idx}/{total_shots} 幕）",
                        progress_cb=progress_cb,
                        cancel_check=cancel_check,
                    )
                    if tid:
                        job_ids.append(tid)
                    if vurl:
                        video_urls.append(vurl)
                    if local_p and local_p.exists():
                        shot_files.append(local_p)

                if shot_files:
                    if progress_cb:
                        progress_cb(9, 10, f"正在拼接 {len(shot_files)} 幕 AI 生成片段為完整短片…")
                    stitched = self._stitch_shot_videos(shot_files, final_mp4, aspect_ratio=aspect_ratio)
                    return VideoJobResult(
                        mode="live",
                        status="completed",
                        message=f"已調用 {self.config.video_model_name} 逐幕生成 {len(shot_files)} 支 AI 影片並拼接為完整短片！",
                        job_id=", ".join(job_ids),
                        video_url=video_urls[0] if video_urls else "",
                        output_video_path=str(stitched.resolve()),
                        pack_json_path=str(json_path),
                        pack_md_path=str(md_path),
                        shot_video_paths=[str(p.resolve()) for p in shot_files],
                    )
                return VideoJobResult(
                    mode="live",
                    status="submitted",
                    message=f"已向 {self.config.video_model_name} 提交 {len(job_ids)} 個分鏡任務，並保留本地分鏡製作包。",
                    job_id=", ".join(job_ids),
                    video_url=video_urls[0] if video_urls else "",
                    pack_json_path=str(json_path),
                    pack_md_path=str(md_path),
                )

            # Unified single-call AI video generation mode
            unified_prompt = (
                f"Topic: {topic}. Style: {project_meta.get('style', 'professional cinematic')}. "
                + " ".join(
                    f"[Shot {s.get('shot_no', i)}, {safe_int(s.get('duration_sec', 5), default=5, min_val=1)}s] "
                    f"{s.get('prompt') or s.get('visual', '')}"
                    for i, s in enumerate(clean_scenes, start=1)
                )
            ).strip()
            total_dur = sum(safe_int(s.get("duration_sec", 5), default=5, min_val=1) for s in clean_scenes)
            ref_kf = valid_kfs[0] if valid_kfs else None
            tid, vurl, local_p = self._submit_and_poll_single(
                prompt_text=unified_prompt[:2000],
                duration_sec=max(5, min(12, total_dur or 8)),
                aspect_ratio=aspect_ratio,
                dest_mp4=final_mp4,
                ref_image_path=ref_kf,
                resolution=resolution,
                progress_cb=progress_cb,
                cancel_check=cancel_check,
            )
            if local_p and local_p.exists():
                return VideoJobResult(
                    mode="live",
                    status="completed",
                    message=f"已調用 {self.config.video_model_name} 生成真實 AI 影片並自動下載完成！",
                    job_id=tid,
                    video_url=vurl,
                    output_video_path=str(local_p.resolve()),
                    pack_json_path=str(json_path),
                    pack_md_path=str(md_path),
                    shot_video_paths=[str(local_p.resolve())],
                )
            return VideoJobResult(
                mode="live",
                status="submitted",
                message=f"已提交 AI 影片生成任務（模型：{self.config.video_model_name}），並同步保留本地分鏡製作包。",
                job_id=tid,
                video_url=vurl,
                pack_json_path=str(json_path),
                pack_md_path=str(md_path),
            )
        except InterruptedError:
            raise
        except Exception as exc:
            return VideoJobResult(
                mode="fallback_pack",
                status="error_degraded",
                message=f"影片模型 API 呼叫異常（{exc}），已自動降級保留本地分鏡腳本與 Prompt 製作包。",
                pack_json_path=str(json_path),
                pack_md_path=str(md_path),
            )
