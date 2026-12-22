"""Local FFmpeg/FFprobe highlight video auto-clipper & short-video assembler."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from core.paths import get_app_root, get_exports_dir, get_resource_root, hidden_subprocess_kwargs
from core.sanitize import is_safe_http_url, safe_float, safe_int, sanitize_filename_with_ext


SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}

DEFAULT_BUSINESS_KEYWORDS = [
    "節能", "環保", "空氣品質", "IAQ", "物聯網", "IoT", "監測", "感測",
    "空調", "碳中和", "ESG", "污水", "水質", "機械人", "清潔", "自動化", "智慧建築",
]


@dataclass
class VideoHighlightClip:
    clip_no: int
    start_sec: float
    end_sec: float
    title: str
    reason: str
    relevance_score: int = 80
    selected: bool = True

    @property
    def duration_sec(self) -> float:
        return max(0.5, round(self.end_sec - self.start_sec, 2))

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["duration_sec"] = self.duration_sec
        return d


@dataclass
class HighlightReelResult:
    success: bool
    message: str
    output_video_path: str = ""
    report_md_path: str = ""
    report_json_path: str = ""
    total_duration_sec: float = 0.0
    clip_count: int = 0


def _find_bundled_or_path_bin(name: str) -> Optional[str]:
    """Locate a CLI binary bundled inside app_root/bin or resource_root/bin before falling back to PATH."""
    exe_names = [f"{name}.exe", name] if sys.platform == "win32" else [name]
    for base in (get_app_root(), get_resource_root()):
        for sub in ("bin", ""):
            for fname in exe_names:
                cand = (base / sub / fname) if sub else (base / fname)
                if cand.is_file():
                    return str(cand)
    return shutil.which(name)


def find_ffmpeg_bins() -> tuple[Optional[str], Optional[str]]:
    return _find_bundled_or_path_bin("ffmpeg"), _find_bundled_or_path_bin("ffprobe")


def probe_video_info(video_path: Path | str) -> Dict[str, Any]:
    """Probe duration, resolution, and audio presence via ffprobe."""
    p = Path(video_path)
    if not p.exists():
        raise FileNotFoundError(f"找不到影片檔案：{p}")
    _, ffprobe = find_ffmpeg_bins()
    if not ffprobe:
        return {"duration_sec": 30.0, "width": 1280, "height": 720, "has_audio": False}

    cmd = [
        ffprobe, "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(p),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=True, **hidden_subprocess_kwargs())
    data = json.loads(proc.stdout or "{}")
    duration = float(data.get("format", {}).get("duration", 0.0) or 0.0)
    width, height = 1280, 720
    has_audio = False
    for st in data.get("streams", []):
        if st.get("codec_type") == "video":
            width = int(st.get("width", width) or width)
            height = int(st.get("height", height) or height)
        elif st.get("codec_type") == "audio":
            has_audio = True
    return {
        "duration_sec": round(duration, 2),
        "width": width,
        "height": height,
        "has_audio": has_audio,
    }


def _parse_ts(ts: str) -> float:
    clean = ts.strip().replace(",", ".")
    parts = clean.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(clean)


def parse_subtitle_cues(subtitle_path: Path | str) -> List[Dict[str, Any]]:
    """Parse SRT or WebVTT subtitles into [{start_sec, end_sec, text}]."""
    p = Path(subtitle_path)
    if not p.exists():
        return []
    raw = p.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = raw.decode("utf-8", errors="replace")

    cues: List[Dict[str, Any]] = []
    blocks = re.split(r"\r?\n\r?\n+", text.strip())
    ts_re = re.compile(r"(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}|\d{1,2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}|\d{1,2}:\d{2}[,.]\d{1,3})")
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = next((i for i, ln in enumerate(lines) if ts_re.search(ln)), -1)
        if ts_idx < 0:
            continue
        m = ts_re.search(lines[ts_idx])
        if not m:
            continue
        body = " ".join(lines[ts_idx + 1 :]).strip()
        body = re.sub(r"<[^>]+>", "", body).strip()
        if body:
            cues.append(
                {
                    "start_sec": round(_parse_ts(m.group(1)), 2),
                    "end_sec": round(_parse_ts(m.group(2)), 2),
                    "text": body,
                }
            )
    return cues


def detect_highlight_clips(
    video_path: Path | str,
    business_keywords: Optional[List[str]] = None,
    subtitle_path: Optional[Path | str] = None,
    llm: Optional[Any] = None,
    max_clips: int = 4,
    clip_duration: float = 8.0,
) -> List[VideoHighlightClip]:
    """Identify business-relevant video highlight segments via subtitle cues (LLM or keyword scoring) or duration slicing."""
    p = Path(video_path)
    info = probe_video_info(p)
    total_dur = max(2.0, float(info.get("duration_sec", 30.0)))
    kws = [k.strip() for k in (business_keywords or DEFAULT_BUSINESS_KEYWORDS) if k and k.strip()]
    if not kws:
        kws = list(DEFAULT_BUSINESS_KEYWORDS)

    # Auto-discover matching .srt/.vtt beside the video if subtitle_path is omitted
    sub_p = Path(subtitle_path) if subtitle_path else None
    if sub_p is None:
        for cand_ext in (".srt", ".vtt"):
            cand = p.with_suffix(cand_ext)
            if cand.exists():
                sub_p = cand
                break

    cues = parse_subtitle_cues(sub_p) if (sub_p and sub_p.exists()) else []

    if cues:
        # Try LLM semantic selection when live
        if llm is not None and (llm.is_live or llm._raw_caller is not None):
            cue_lines = "\n".join(
                f"[{c['start_sec']:.1f}-{c['end_sec']:.1f}] {c['text']}" for c in cues[:80]
            )
            sys_prompt = (
                "你是企業短影音剪輯策劃師。請從帶時間軸的字幕中，挑選最精彩、且與公司業務關鍵詞高度相關的片段，"
                "嚴格回傳 JSON：{\"clips\": [{\"start_sec\": 數字, \"end_sec\": 數字, \"title\": \"片段標題\", "
                "\"reason\": \"入選理由\", \"relevance_score\": 0到100整數}]}。"
            )
            usr_prompt = f"業務關鍵詞：{', '.join(kws)}\n最多挑 {max_clips} 段，影片總長 {total_dur:.1f} 秒。\n字幕：\n{cue_lines}"
            try:
                data = llm.complete_json(sys_prompt, usr_prompt)
                raw_clips = data.get("clips")
                if isinstance(raw_clips, list) and raw_clips:
                    out: List[VideoHighlightClip] = []
                    for i, rc in enumerate(raw_clips[:max_clips], start=1):
                        s = max(0.0, min(total_dur - 1.0, float(rc.get("start_sec", 0.0))))
                        e = max(s + 1.0, min(total_dur, float(rc.get("end_sec", s + clip_duration))))
                        out.append(
                            VideoHighlightClip(
                                clip_no=i,
                                start_sec=round(s, 2),
                                end_sec=round(e, 2),
                                title=str(rc.get("title", f"精華片段 {i}")).strip(),
                                reason=str(rc.get("reason", "與業務核心主題高度相關")).strip(),
                                relevance_score=max(0, min(100, int(rc.get("relevance_score", 85)))),
                                selected=True,
                            )
                        )
                    if out:
                        return out
            except Exception:
                pass

        # Deterministic keyword scoring over subtitle cues + merge adjacent hits
        scored_cues = []
        for c in cues:
            txt_l = c["text"].lower()
            hits = [k for k in kws if k.lower() in txt_l]
            if hits:
                score = min(100, 55 + len(hits) * 18)
                scored_cues.append((score, hits, c))

        scored_cues.sort(key=lambda x: (x[0], -x[2]["start_sec"]), reverse=True)
        chosen: List[VideoHighlightClip] = []
        used_ranges: List[tuple[float, float]] = []
        for score, hits, c in scored_cues:
            # Skip cues that start beyond the actual video duration
            if c["start_sec"] >= total_dur - 0.5:
                continue
            s = max(0.0, min(total_dur - 1.0, round(c["start_sec"] - 0.5, 2)))
            e = min(total_dur, round(max(c["end_sec"] + 0.5, s + min(clip_duration, total_dur - s)), 2))
            if e <= s + 0.25:
                continue
            if any(not (e <= us or s >= ue) for us, ue in used_ranges):
                continue
            used_ranges.append((s, e))
            chosen.append(
                VideoHighlightClip(
                    clip_no=len(chosen) + 1,
                    start_sec=s,
                    end_sec=e,
                    title=f"業務亮點：{'、'.join(hits[:2])}",
                    reason=f"字幕提及「{c['text'][:45]}」",
                    relevance_score=score,
                    selected=True,
                )
            )
            if len(chosen) >= max_clips:
                break
        if chosen:
            chosen.sort(key=lambda x: x.start_sec)
            for idx, ch in enumerate(chosen, start=1):
                ch.clip_no = idx
            return chosen

    # Fallback when no subtitles match or no subtitle provided: smart evenly-spaced highlight windows
    n = min(max_clips, max(1, int(total_dur // 4)))
    seg_len = min(clip_duration, max(2.0, total_dur / max(1, n * 1.4)))
    clips: List[VideoHighlightClip] = []
    step = (total_dur - seg_len) / max(1, n - 1) if n > 1 else 0.0
    labels = ["開場亮點摘要", "核心技術／產品展示", "現場應用實景", "效益數據與結尾"]
    for i in range(n):
        s = round(min(max(0.0, i * step), max(0.0, total_dur - 1.5)), 2)
        e = round(min(total_dur, s + seg_len), 2)
        clips.append(
            VideoHighlightClip(
                clip_no=i + 1,
                start_sec=s,
                end_sec=e,
                title=labels[i % len(labels)],
                reason="未偵測到外掛字幕，依時間軸自動切分重點候選片段（可雙擊調整秒數）",
                relevance_score=72,
                selected=True,
            )
        )
    return clips


def render_highlight_reel(
    video_path: Path | str,
    clips: List[VideoHighlightClip],
    output_dir: Optional[Path] = None,
    aspect_mode: str = "original",  # "original" | "16:9" | "9:16"
    project_title: str = "業務精華短片",
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> HighlightReelResult:
    """Cut selected segments from video_path via FFmpeg and stitch into a single ready-to-share .mp4."""
    src = Path(video_path)
    if not src.exists():
        return HighlightReelResult(False, f"找不到原始影片：{src}")

    selected = [
        c
        for c in clips
        if c.selected
        and safe_float(c.end_sec, default=-1.0) > safe_float(c.start_sec, default=-1.0) >= 0.0
    ]
    if not selected:
        return HighlightReelResult(False, "請至少勾選一段有效的剪輯片段。")

    out_dir = Path(output_dir) if output_dir else get_exports_dir("video_clips")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", project_title).strip("_")[:28] or "short_video"
    out_mp4 = out_dir / f"{safe_name}_{stamp}.mp4"
    rep_md = out_dir / f"{safe_name}_{stamp}_clips.md"
    rep_json = out_dir / f"{safe_name}_{stamp}_clips.json"

    # Always export clip timeline metadata
    total_dur = round(sum(c.duration_sec for c in selected), 2)
    rep_json.write_text(
        json.dumps(
            {
                "source_video": str(src.resolve()),
                "aspect_mode": aspect_mode,
                "total_duration_sec": total_dur,
                "clips": [c.to_dict() for c in selected],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    md_lines = [
        f"# 短片剪輯清單：{project_title}",
        f"- 原始影片：{src.name}",
        f"- 輸出比例：{aspect_mode}",
        f"- 精華總長：{total_dur:.1f} 秒（共 {len(selected)} 段）",
        "",
        "| 片段 | 起訖時間 | 時長 | 標題 | 入選理由 |",
        "| :---: | :---: | :---: | --- | --- |",
    ]
    for c in selected:
        c_title = re.sub(r"[\r\n]+", " ", str(c.title or "")).replace("|", "/")
        c_reason = re.sub(r"[\r\n]+", " ", str(c.reason or "")).replace("|", "/")
        md_lines.append(
            f"| {c.clip_no} | {c.start_sec:.1f}s ~ {c.end_sec:.1f}s | {c.duration_sec:.1f}s | {c_title} | {c_reason} |"
        )
    rep_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    ffmpeg, _ = find_ffmpeg_bins()
    if not ffmpeg:
        return HighlightReelResult(
            success=False,
            message="本機未安裝 FFmpeg，已保留剪輯時間軸清單（安裝 FFmpeg 後即可直接自動成片）。",
            report_md_path=str(rep_md.resolve()),
            report_json_path=str(rep_json.resolve()),
            total_duration_sec=total_dur,
            clip_count=len(selected),
        )

    info = probe_video_info(src)
    has_audio = bool(info.get("has_audio", False))
    vf_map = {
        "16:9": "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
        "9:16": "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
    }
    vf = vf_map.get(aspect_mode, "scale=trunc(iw/2)*2:trunc(ih/2)*2")

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        part_files: List[Path] = []
        total_steps = len(selected) + 1
        for idx, c in enumerate(selected, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消短片剪輯")
            if progress_cb:
                progress_cb(idx, total_steps, f"正在裁剪第 {idx}/{len(selected)} 段：{c.title}…")
            part_p = td_p / f"part_{idx:02d}.mp4"
            dur = max(0.5, c.end_sec - c.start_sec)
            cmd = [
                ffmpeg, "-y",
                "-ss", f"{c.start_sec:.2f}",
                "-t", f"{dur:.2f}",
                "-i", str(src),
                "-vf", vf,
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p",
            ]
            if has_audio:
                cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"]
            else:
                cmd += ["-an"]
            cmd.append(str(part_p))
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, **hidden_subprocess_kwargs())
            if proc.returncode != 0 or not part_p.exists():
                return HighlightReelResult(
                    success=False,
                    message=f"裁剪第 {idx} 段失敗：{proc.stderr[-240:]}",
                    report_md_path=str(rep_md.resolve()),
                    report_json_path=str(rep_json.resolve()),
                )
            part_files.append(part_p)

        if progress_cb:
            progress_cb(total_steps, total_steps, "正在無縫拼接精華片段為最終短片…")

        if len(part_files) == 1:
            shutil.copy2(part_files[0], out_mp4)
        else:
            list_txt = td_p / "concat_list.txt"
            concat_lines = [
                "file '" + pf.as_posix().replace("'", "'\\''") + "'"
                for pf in part_files
            ]
            list_txt.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            cmd_concat = [
                ffmpeg, "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(list_txt),
                "-c", "copy",
                str(out_mp4),
            ]
            proc = subprocess.run(cmd_concat, capture_output=True, text=True, timeout=120, **hidden_subprocess_kwargs())
            if proc.returncode != 0 or not out_mp4.exists():
                return HighlightReelResult(
                    success=False,
                    message=f"拼接短片失敗：{proc.stderr[-240:]}",
                    report_md_path=str(rep_md.resolve()),
                    report_json_path=str(rep_json.resolve()),
                )

    return HighlightReelResult(
        success=True,
        message=f"已自動剪輯並拼接 {len(selected)} 段精華（總長 {total_dur:.1f} 秒）為短片 MP4！",
        output_video_path=str(out_mp4.resolve()),
        report_md_path=str(rep_md.resolve()),
        report_json_path=str(rep_json.resolve()),
        total_duration_sec=total_dur,
        clip_count=len(selected),
    )


_DIRECT_VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
_MAX_DIRECT_VIDEO_BYTES = 150 * 1024 * 1024  # 150 MB safety cap


def _find_ytdlp_cmd() -> Optional[List[str]]:
    exe = _find_bundled_or_path_bin("yt-dlp")
    if exe:
        return [exe]
    if not getattr(sys, "frozen", False) and importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return None


def extract_video_keyframes(
    video_path: Path | str,
    num_frames: int = 6,
    output_dir: Optional[Path] = None,
) -> List[tuple[float, Path]]:
    """Extract evenly spaced representative JPEG keyframes with timestamps via FFmpeg for AI video watching."""
    src = Path(video_path)
    if not src.exists():
        return []
    ffmpeg, _ = find_ffmpeg_bins()
    if not ffmpeg:
        return []
    try:
        info = probe_video_info(src)
    except Exception:
        return []

    total_dur = max(1.0, safe_float(info.get("duration_sec", 0.0), default=0.0, min_val=0.0))
    count = max(1, min(int(num_frames), 8))
    if total_dur < 3.0:
        timestamps = [round(total_dur * 0.5, 2)]
    else:
        lo = min(1.0, total_dur * 0.06)
        hi = max(lo + 0.5, total_dur * 0.92)
        if count == 1:
            timestamps = [round((lo + hi) * 0.5, 2)]
        else:
            step = (hi - lo) / (count - 1)
            timestamps = [round(lo + i * step, 2) for i in range(count)]

    out_dir = Path(output_dir) if output_dir else (get_exports_dir("web_materials") / f"frames_{src.stem[:24]}")
    out_dir.mkdir(parents=True, exist_ok=True)

    frames: List[tuple[float, Path]] = []
    for idx, ts in enumerate(timestamps, start=1):
        out_jpg = out_dir / f"frame_{idx:02d}_{int(ts):04d}s.jpg"
        cmd = [
            ffmpeg, "-y",
            "-ss", f"{ts:.2f}",
            "-i", str(src),
            "-frames:v", "1",
            "-vf", "scale='min(960,iw)':-2",
            "-q:v", "4",
            str(out_jpg),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25, **hidden_subprocess_kwargs())
            if proc.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 0:
                frames.append((ts, out_jpg))
        except Exception:
            continue
    return frames


def download_public_video(url: str, output_dir: Optional[Path] = None) -> tuple[bool, str, Optional[Path], Optional[Path]]:
    """Fetch a public online video (direct media URL or via yt-dlp with subtitles when installed)."""
    clean_url = (url or "").strip()
    if not is_safe_http_url(clean_url):
        return False, "影片網址格式無效，僅支援 http:// 或 https:// 公開網址。", None, None

    out_dir = Path(output_dir) if output_dir else get_exports_dir("video_downloads")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 1. Direct media file URL (.mp4/.mov/.webm/.mkv) — stream download directly without requiring yt-dlp
    parsed = urlparse(clean_url)
    url_path = (parsed.path or "").lower()
    if url_path.endswith(_DIRECT_VIDEO_EXTS):
        ext = Path(url_path).suffix or ".mp4"
        dest = out_dir / f"online_{stamp}{ext}"
        req = urllib.request.Request(
            clean_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
        )
        try:
            total_read = 0
            head_bytes = b""
            with urllib.request.urlopen(req, timeout=45) as resp:
                ctype = str(resp.headers.get("Content-Type", "") or "").lower()
                if any(bad in ctype for bad in ("text/html", "text/plain", "application/json", "application/xml")):
                    raise ValueError(f"目標網址回傳非影片格式（Content-Type: {ctype.split(';')[0]}），可能被網站防爬攔截")
                with open(dest, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        if len(head_bytes) < 64:
                            head_bytes += chunk[: 64 - len(head_bytes)]
                        total_read += len(chunk)
                        if total_read > _MAX_DIRECT_VIDEO_BYTES:
                            raise ValueError("影片檔案超過 150 MB 安全上限")
                        f.write(chunk)
            head_low = head_bytes.lstrip().lower()
            is_html_stub = head_low.startswith((b"<html", b"<!doctype", b"<head", b"<body", b"<?xml", b"{"))
            has_media_magic = (
                b"ftyp" in head_bytes[:32]
                or b"moov" in head_bytes[:32]
                or b"mdat" in head_bytes[:32]
                or head_bytes.startswith(b"\x1a\x45\xdf\xa3")  # MKV / WebM EBML
                or head_bytes.startswith(b"RIFF")              # AVI
            )
            if is_html_stub or not has_media_magic:
                raise ValueError("下載內容並非有效影片檔案（疑似網頁錯誤頁或防爬攔截頁）")
            if dest.exists() and dest.stat().st_size > 0:
                return True, f"已直接下載原片：{dest.name}", dest, None
            return False, "下載的影片檔案為空。", None, None
        except Exception as exc:
            if dest.exists():
                dest.unlink(missing_ok=True)
            return False, f"直接下載影片失敗：{exc}", None, None

    # 2. Platform video page (YouTube / Bilibili / etc.):
    # Prefer in-process Python yt_dlp library (works inside frozen AIWORK.exe with ZERO CMD popup!)
    out_tpl = str(out_dir / f"online_{stamp}.%(ext)s")
    ffmpeg_bin, _ = find_ffmpeg_bins()

    try:
        import yt_dlp  # type: ignore[import-not-found]
    except Exception:
        yt_dlp = None

    if yt_dlp is not None:
        # Prefer HLS (m3u8) streams first to avoid YouTube HTTPS DASH 403 PO-token blocks,
        # falling back cleanly to standard MP4/best for Bilibili and other platforms.
        fmt_candidates = [
            "bestvideo[height<=720][protocol^=m3u8]+bestaudio[protocol^=m3u8]/bestvideo[height<=720][ext=mp4]+bestaudio/best[height<=720]/best",
            "best[height<=720]/best",
        ]
        last_err = ""
        for fmt_spec in fmt_candidates:
            ydl_opts: Dict[str, Any] = {
                "format": fmt_spec,
                "merge_output_format": "mp4",
                "outtmpl": out_tpl,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": ["zh-Hant", "zh-Hans", "zh", "en"],
                "max_filesize": _MAX_DIRECT_VIDEO_BYTES,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "noprogress": True,
                "socket_timeout": 30,
            }
            if ffmpeg_bin:
                ydl_opts["ffmpeg_location"] = str(Path(ffmpeg_bin).parent)
                ydl_opts["postprocessors"] = [{"key": "FFmpegSubtitlesConvertor", "format": "srt"}]
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([clean_url])
                vids = sorted(
                    p for p in out_dir.glob(f"online_{stamp}*")
                    if p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS and p.stat().st_size > 0
                )
                subs = sorted(
                    p for p in out_dir.glob(f"online_{stamp}*")
                    if p.suffix.lower() in (".srt", ".vtt") and p.stat().st_size > 0
                )
                if vids:
                    return True, f"已下載原片：{vids[0].name}", vids[0], (subs[0] if subs else None)
                last_err = "下載完成但未找到可用影片檔案（可能超過大小上限或受地區限制）。"
            except Exception as exc:
                last_err = str(exc)[:220]
                continue
        return False, f"下載平台影片失敗：{last_err}", None, None

    # Fallback: external yt-dlp CLI
    ytdlp_cmd = _find_ytdlp_cmd()
    if not ytdlp_cmd:
        return (
            False,
            "本機尚未安裝 yt-dlp（可於終端執行 pip install yt-dlp 啟用 YouTube/平台影片自動下載），您也可貼上 .mp4 直鏈或選擇本機影片。",
            None,
            None,
        )
    cmd = ytdlp_cmd + [
        "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[ext=mp4]/best",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--write-auto-subs", "--write-subs", "--sub-langs", "zh-Hant,zh-Hans,zh,en",
        "--convert-subs", "srt",
        "-o", out_tpl,
        "--",
        clean_url,
    ]
    if ffmpeg_bin:
        cmd.insert(len(ytdlp_cmd), str(Path(ffmpeg_bin).parent))
        cmd.insert(len(ytdlp_cmd), "--ffmpeg-location")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, **hidden_subprocess_kwargs())
        if proc.returncode != 0:
            return False, f"下載影片失敗：{proc.stderr[-240:]}", None, None
        vids = sorted(
            p for p in out_dir.glob(f"online_{stamp}*")
            if p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS and p.stat().st_size > 0
        )
        subs = sorted(
            p for p in out_dir.glob(f"online_{stamp}*")
            if p.suffix.lower() in (".srt", ".vtt") and p.stat().st_size > 0
        )
        if not vids:
            return False, "下載完成但未找到 MP4 檔案。", None, None
        return True, f"已下載原片：{vids[0].name}", vids[0], (subs[0] if subs else None)
    except Exception as exc:
        return False, f"下載影片異常：{exc}", None, None
