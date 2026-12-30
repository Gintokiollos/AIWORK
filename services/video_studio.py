"""Module 6: AI Video Studio (storyboard generation + pluggable video adapter with graceful fallback)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.sanitize import safe_float, safe_int
from core.video_adapter import VideoAdapter, VideoJobResult
from core.video_clipper import (
    DEFAULT_BUSINESS_KEYWORDS,
    HighlightReelResult,
    VideoHighlightClip,
    detect_highlight_clips,
    download_public_video,
    extract_video_keyframes,
    parse_subtitle_cues,
    probe_video_info,
    render_highlight_reel,
)
from core.web_material_fetcher import DownloadedMaterial, download_web_material


@dataclass
class StoryboardScene:
    shot_no: int
    duration_sec: int
    visual: str
    voiceover: str
    prompt: str
    source_start_sec: Optional[float] = None
    source_end_sec: Optional[float] = None
    shot_source: str = "ai_generate"  # "ai_generate" | "original_clip"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MediaToVideoPackage:
    """End-to-end result of downloading web articles/videos, AI watching/organizing, and generating storyboard."""

    materials: List[DownloadedMaterial]
    primary_video_path: str = ""
    primary_subtitle_path: str = ""
    keyframe_paths: List[str] = field(default_factory=list)
    ai_watch_summary: str = ""
    visual_observations: List[str] = field(default_factory=list)
    business_angle: str = ""
    suggested_topic: str = ""
    target_audience: str = "企業決策主管與潛在客戶"
    suggested_duration: int = 30
    highlights: List[VideoHighlightClip] = field(default_factory=list)
    scenes: List[StoryboardScene] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class VideoStudioService:
    """Generates editable storyboards and dispatches to pluggable VideoAdapter."""

    def __init__(
        self,
        llm: LLMAdapter,
        video_adapter: VideoAdapter,
        db: Optional[WorkbenchDB] = None,
    ) -> None:
        self.llm = llm
        self.video_adapter = video_adapter
        self.db = db

    def _heuristic_storyboard(
        self, topic: str, audience: str, total_duration: int, style: str, brief: str
    ) -> List[Dict[str, Any]]:
        dur = safe_int(total_duration, default=30, min_val=12, max_val=180)
        shot_count = 4 if dur <= 30 else 5
        base = dur // shot_count
        rem = dur % shot_count
        durations = [base + (1 if i < rem else 0) for i in range(shot_count)]

        brief_hint = (brief.strip()[:60] + "…") if len(brief.strip()) > 60 else brief.strip()
        templates = [
            (
                f"開場痛點特寫：{topic} 應用場域全景切換，呈現現代企業實景",
                f"各位{audience}，您是否正在尋找更高效、可靠的{topic}解決方案？",
                f"Cinematic opening shot of modern enterprise facility introducing {topic}, {style} lighting, ultra clean composition, 4k",
            ),
            (
                f"核心亮點展示：聚焦產品本體與關鍵運作細節（{brief_hint or topic}）",
                f"透過我們專業的{topic}，輕鬆整合監測、控制與數據分析，大幅降低人力負擔。",
                f"Close-up product hero shot showcasing {topic} hardware and dashboard interface, smooth dolly camera, {style} aesthetic",
            ),
            (
                f"實際場景運作：工程與管理人員於現場與桌面端同步檢視數據",
                f"無論在現場或辦公室，團隊皆能即時掌握運作狀態與異常預警，決策更快更精準。",
                f"Split workflow visual of engineers checking real-time analytics on desktop monitor, clean corporate {style} tone",
            ),
            (
                f"成效對比與信任背書：呈現節能效益、穩定度與服務實績數據卡",
                f"已協助多家企業顯著提升效率並降低營運成本，品質穩定值得信賴。",
                f"Clean motion graphics showing performance metrics and energy savings growth chart, {style} corporate style",
            ),
            (
                f"結尾行動呼籲：公司標誌、聯絡方式與產品定格畫面",
                f"立即聯繫我們預約專人示範，開啟您的{topic}升級之路。",
                f"Minimalist outro card with company logo reveal and contact call-to-action, crisp {style} finish",
            ),
        ]
        scenes = []
        for idx, sec in enumerate(durations, start=1):
            vis, vo, pr = templates[min(idx - 1, len(templates) - 1)]
            scenes.append(
                {
                    "shot_no": idx,
                    "duration_sec": sec,
                    "visual": vis,
                    "voiceover": vo,
                    "prompt": pr,
                }
            )
        return scenes

    def generate_storyboard(
        self,
        topic: str,
        audience: str,
        total_duration: int = 30,
        style: str = "專業商務科技風",
        brief: str = "",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[StoryboardScene]:
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消分鏡生成")
        if progress_cb:
            progress_cb(1, 2, "正在規劃影片分鏡與視覺 Prompt…")

        fallback = lambda: {
            "scenes": self._heuristic_storyboard(topic, audience, total_duration, style, brief)
        }
        if self.llm.is_live or self.llm._raw_caller is not None:
            sys_prompt = (
                "你是企業宣傳片分鏡導演。請根據主題、受眾、片長與風格產出結構化分鏡腳本。"
                "必須嚴格回傳 JSON 物件：{\"scenes\": [{\"shot_no\": 1, \"duration_sec\": 6, "
                "\"visual\": \"畫面描述\", \"voiceover\": \"繁體中文旁白\", \"prompt\": \"英文影片生成Prompt\"}]}。"
                "所有鏡頭秒數加總應等於指定總片長。"
            )
            usr_prompt = (
                f"主題：{topic}\n目標受眾：{audience}\n總片長：{total_duration} 秒\n"
                f"風格：{style}\n補充產品簡介：{brief[:1500]}"
            )
            data = self.llm.complete_json(sys_prompt, usr_prompt, fallback_factory=fallback)
            raw_scenes = data.get("scenes")
            if not isinstance(raw_scenes, list) or not raw_scenes:
                raw_scenes = fallback()["scenes"]
        else:
            raw_scenes = fallback()["scenes"]

        valid_raw = [s for s in raw_scenes if isinstance(s, dict)]
        if not valid_raw:
            valid_raw = fallback()["scenes"]

        scenes: List[StoryboardScene] = []
        for idx, s in enumerate(valid_raw, start=1):
            sec = safe_int(s.get("duration_sec", 6), default=6, min_val=1)
            scenes.append(
                StoryboardScene(
                    shot_no=idx,
                    duration_sec=sec,
                    visual=str(s.get("visual", "")).strip(),
                    voiceover=str(s.get("voiceover", "")).strip(),
                    prompt=str(s.get("prompt", "")).strip(),
                )
            )
        if progress_cb:
            progress_cb(2, 2, f"已完成 {len(scenes)} 個分鏡鏡頭規劃")
        return scenes

    def generate_or_export_video(
        self,
        project_meta: Dict[str, Any],
        scenes: List[StoryboardScene],
        output_dir: Optional[Path] = None,
        aspect_ratio: str = "9:16",
        generation_mode: str = "single",
        keyframe_paths: Optional[List[str]] = None,
        source_video_path: str = "",
        resolution: str = "480p",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> VideoJobResult:
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消影片輸出")
        if progress_cb:
            progress_cb(1, 10, "正在打包分鏡腳本並調用 AI 影片生成模型 API…")

        result = self.video_adapter.submit_video_job(
            project_meta=project_meta,
            scenes=[s.to_dict() for s in scenes],
            output_dir=output_dir,
            aspect_ratio=aspect_ratio,
            generation_mode=generation_mode,
            keyframe_paths=keyframe_paths,
            source_video_path=source_video_path,
            resolution=resolution,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )

        if self.db:
            self.db.log_task(
                module="AI 影片生成",
                title=f"AI 生成影片：{project_meta.get('topic', '未命名')[:24]}",
                status="完成" if result.status in ("completed", "submitted") else "已降級完成",
                summary=result.message,
                output_path=result.output_video_path or result.pack_md_path,
            )
        if progress_cb:
            progress_cb(10, 10, result.message)
        return result

    def analyze_video_highlights(
        self,
        video_path: Path | str,
        business_keywords: Optional[List[str]] = None,
        subtitle_path: Optional[Path | str] = None,
        max_clips: int = 4,
        clip_duration: float = 8.0,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[VideoHighlightClip]:
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消精華片段偵測")
        if progress_cb:
            progress_cb(1, 2, "正在分析影片時間軸與業務相關精華片段…")
        clips = detect_highlight_clips(
            video_path=video_path,
            business_keywords=business_keywords,
            subtitle_path=subtitle_path,
            llm=self.llm,
            max_clips=max_clips,
            clip_duration=clip_duration,
        )
        if progress_cb:
            progress_cb(2, 2, f"已偵測 {len(clips)} 段業務相關精華片段")
        return clips

    def cut_highlight_short_video(
        self,
        video_path: Path | str,
        clips: List[VideoHighlightClip],
        aspect_mode: str = "original",
        project_title: str = "業務精華短片",
        output_dir: Optional[Path] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> HighlightReelResult:
        res = render_highlight_reel(
            video_path=video_path,
            clips=clips,
            output_dir=output_dir,
            aspect_mode=aspect_mode,
            project_title=project_title,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        if self.db:
            self.db.log_task(
                module="短片自動剪輯",
                title=f"剪輯精華短片：{project_title[:24]}",
                status="完成" if res.success else "已降級完成",
                summary=res.message,
                output_path=res.output_video_path or res.report_md_path,
            )
        return res

    def fetch_online_video(self, url: str, output_dir: Optional[Path] = None):
        return download_public_video(url, output_dir=output_dir)

    def prepare_video_from_web_materials(
        self,
        records: List[Dict[str, Any]],
        business_keywords: Optional[List[str]] = None,
        total_duration: int = 30,
        style: str = "專業商務科技風",
        output_dir: Optional[Path] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> MediaToVideoPackage:
        """Download selected web articles/videos, let AI watch keyframes + read articles, and generate storyboard."""
        if not records:
            raise ValueError("請至少選擇一筆網路文章、標書或影片項目。")

        kws = [k.strip() for k in (business_keywords or DEFAULT_BUSINESS_KEYWORDS[:8]) if k and k.strip()]
        selected_records = [r for r in records[:5] if isinstance(r, dict)]
        if not selected_records:
            raise ValueError("選取的素材格式無效。")

        # ---- Step 1: Download original video(s) and/or original article(s) ----
        materials: List[DownloadedMaterial] = []
        all_warnings: List[str] = []
        for idx, rec in enumerate(selected_records, start=1):
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消下載素材")
            if progress_cb:
                progress_cb(1, 4, f"步驟 1/4：下載原片與原文章 ({idx}/{len(selected_records)})…")
            mat = download_web_material(rec, output_dir=output_dir, cancel_check=cancel_check)
            materials.append(mat)
            for w in mat.warnings:
                if w and w not in all_warnings:
                    all_warnings.append(w)

        primary_video = next((m.video_path for m in materials if m.video_path and Path(m.video_path).exists()), "")
        primary_sub = next((m.subtitle_path for m in materials if m.subtitle_path and Path(m.subtitle_path).exists()), "")

        # Combine downloaded article full text & snippets as AI reading context
        context_blocks: List[str] = []
        for idx, m in enumerate(materials, start=1):
            body_excerpt = (m.article_text or m.snippet or m.title).strip()[:2200]
            context_blocks.append(
                f"【素材 {idx}｜{m.channel}｜{m.source}】{m.title}\n"
                f"網址：{m.url}\n內容：\n{body_excerpt}"
            )
        combined_context = "\n\n".join(context_blocks)
        primary_title = materials[0].title or "行業重點短片"

        # ---- Step 2: AI Watch Video Keyframes + Read Articles & Organize ----
        keyframes: List[tuple[float, Path]] = []
        visual_obs: List[str] = []
        highlights: List[VideoHighlightClip] = []
        ai_summary = ""
        business_angle = ""
        suggested_topic = primary_title[:42]
        target_audience = "企業決策主管與專案採購團隊"

        if primary_video:
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消 AI 觀影分析")
            if progress_cb:
                progress_cb(2, 4, "步驟 2/4：擷取原片關鍵畫面並調用 AI 觀看影片與整理重點…")
            keyframes = extract_video_keyframes(primary_video, num_frames=6, output_dir=output_dir)

            sub_excerpt = ""
            if primary_sub:
                cues = parse_subtitle_cues(Path(primary_sub))
                if cues:
                    sub_excerpt = "\n".join(
                        f"[{c['start_sec']:.1f}s-{c['end_sec']:.1f}s] {c['text']}" for c in cues[:40]
                    )
            watch_context = (
                f"{combined_context}\n\n【原片時間軸字幕】\n{sub_excerpt}" if sub_excerpt else combined_context
            )

            try:
                v_info = probe_video_info(primary_video)
                v_dur = max(1.0, safe_float(v_info.get("duration_sec", 30.0), default=30.0, min_val=1.0))
            except Exception:
                v_dur = 30.0

            def _watch_fallback() -> Dict[str, Any]:
                det = detect_highlight_clips(
                    video_path=primary_video,
                    business_keywords=kws,
                    subtitle_path=primary_sub or None,
                    llm=None,
                    max_clips=4,
                    clip_duration=min(8.0, max(3.0, v_dur / 3.0)),
                )
                obs = [f"第 {ts:.1f} 秒：已擷取原片關鍵畫面（{fp.name}），可供 AI 視覺與分鏡對位" for ts, fp in keyframes]
                kw_hit = [k for k in kws if k.lower() in watch_context.lower()]
                hit_str = "、".join(kw_hit[:5]) if kw_hit else "、".join(kws[:4])
                return {
                    "video_summary": (
                        f"已下載原片（片長約 {v_dur:.1f} 秒）並擷取 {len(keyframes)} 張關鍵畫面，"
                        f"結合原始文章與字幕內容整理：本片核心圍繞「{primary_title}」，"
                        f"涵蓋與本公司業務高度相關之「{hit_str}」議題，適合精剪為節奏明快的短片。"
                    ),
                    "visual_observations": obs,
                    "business_angle": f"可聚焦「{hit_str}」痛點與實景畫面，在短片前 5 秒點出客戶關心的效益與解決方案。",
                    "suggested_topic": f"{primary_title[:28]}｜核心亮點解析",
                    "target_audience": "企業設施管理主管、採購決策人與潛在合作夥伴",
                    "highlights": [c.to_dict() for c in det],
                }

            watch_res = self.llm.analyze_video_keyframes(
                keyframes=keyframes,
                context_text=watch_context,
                business_keywords=kws,
                fallback_factory=_watch_fallback,
            )
            ai_summary = str(watch_res.get("video_summary") or "").strip()
            raw_obs = watch_res.get("visual_observations")
            if isinstance(raw_obs, list):
                visual_obs = [str(x).strip() for x in raw_obs if str(x).strip()]
            business_angle = str(watch_res.get("business_angle") or "").strip()
            suggested_topic = str(watch_res.get("suggested_topic") or suggested_topic).strip() or suggested_topic
            target_audience = str(watch_res.get("target_audience") or target_audience).strip() or target_audience

            raw_hls = watch_res.get("highlights")
            if isinstance(raw_hls, list):
                for idx_h, h in enumerate(raw_hls, start=1):
                    if not isinstance(h, dict):
                        continue
                    st = safe_float(h.get("start_sec", 0.0), default=0.0, min_val=0.0, max_val=max(0.0, v_dur - 0.5))
                    ed = safe_float(h.get("end_sec", st + 5.0), default=st + 5.0, min_val=st + 0.5, max_val=v_dur)
                    if ed > st:
                        highlights.append(
                            VideoHighlightClip(
                                clip_no=idx_h,
                                start_sec=round(st, 2),
                                end_sec=round(ed, 2),
                                title=str(h.get("title") or f"精彩片段 {idx_h}").strip(),
                                reason=str(h.get("reason") or "AI 觀影推薦業務相關亮點").strip(),
                                relevance_score=safe_int(h.get("relevance_score", 85), default=85, min_val=0, max_val=100),
                                selected=True,
                            )
                        )
            if not highlights:
                highlights = detect_highlight_clips(
                    video_path=primary_video,
                    business_keywords=kws,
                    subtitle_path=primary_sub or None,
                    llm=self.llm,
                    max_clips=4,
                )
        else:
            if cancel_check and cancel_check():
                raise InterruptedError("使用者已取消文章整理")
            if progress_cb:
                progress_cb(2, 4, "步驟 2/4：調用 AI 深度閱讀原文章並結合公司業務整理重點…")

            def _article_fallback() -> Dict[str, Any]:
                kw_hit = [k for k in kws if k.lower() in combined_context.lower()]
                hit_str = "、".join(kw_hit[:5]) if kw_hit else "、".join(kws[:4])
                first_art = (materials[0].article_text or materials[0].snippet or primary_title).strip()
                excerpt = first_art[:220].replace("\n", " ")
                return {
                    "video_summary": f"已抓取 {len(materials)} 份原文章素材，重點內容：{excerpt}",
                    "business_angle": f"結合本公司「{hit_str}」核心能力，將政策／新聞趨勢轉化為客戶可落地的解決方案短片。",
                    "suggested_topic": f"{primary_title[:28]}｜商機解讀",
                    "target_audience": "企業管理主管、標案採購單位與潛在客戶",
                }

            if self.llm.is_live or self.llm._raw_caller is not None:
                sys_p = (
                    "你是企業短片企劃與行業分析師。請閱讀以下已下載的原文章／標書全文，並結合公司業務關鍵詞整理成短片企劃重點。"
                    "必須嚴格回傳 JSON："
                    '{"video_summary": "重點摘要(100-200字)", "business_angle": "與公司業務的結合切入點", '
                    '"suggested_topic": "短片標題", "target_audience": "目標觀眾"}'
                )
                usr_p = f"公司業務關鍵詞：{'、'.join(kws)}\n\n已下載素材：\n{combined_context[:3500]}"
                art_res = self.llm.complete_json(sys_p, usr_p, fallback_factory=_article_fallback)
            else:
                art_res = _article_fallback()

            ai_summary = str(art_res.get("video_summary") or "").strip()
            business_angle = str(art_res.get("business_angle") or "").strip()
            suggested_topic = str(art_res.get("suggested_topic") or suggested_topic).strip() or suggested_topic
            target_audience = str(art_res.get("target_audience") or target_audience).strip() or target_audience

        # ---- Step 3: Generate Structured Storyboard Aligned to AI Watch/Article Notes ----
        if cancel_check and cancel_check():
            raise InterruptedError("使用者已取消分鏡生成")
        if progress_cb:
            progress_cb(3, 4, "步驟 3/4：依 AI 觀影與原文章整理結果自動生成分鏡腳本…")

        obs_txt = "\n".join(f"- {o}" for o in visual_obs[:6])
        hl_txt = "\n".join(
            f"- 片段{c.clip_no} ({c.start_sec:.1f}s~{c.end_sec:.1f}s)：{c.title} — {c.reason}"
            for c in highlights[:6]
        )
        enriched_brief = (
            f"【AI 觀影／閱讀重點整理】\n{ai_summary}\n\n"
            f"【公司業務切入點】\n{business_angle}\n"
            + (f"\n【原片畫面觀察】\n{obs_txt}\n" if obs_txt else "")
            + (f"\n【挑出之精彩片段】\n{hl_txt}\n" if hl_txt else "")
            + f"\n【原文素材摘錄】\n{combined_context[:1000]}"
        ).strip()

        target_dur = (
            max(12, min(180, int(round(sum(c.duration_sec for c in highlights)))))
            if highlights
            else safe_int(total_duration, default=30, min_val=12, max_val=180)
        )
        scenes = self.generate_storyboard(
            topic=suggested_topic,
            audience=target_audience,
            total_duration=target_dur,
            style=style,
            brief=enriched_brief,
            cancel_check=cancel_check,
        )

        # Hybrid storyboard alignment: when an original video was downloaded, weave highlight clips into the middle shots
        # while keeping opening hook & closing CTA as AI-generated shots!
        if primary_video and highlights and scenes:
            if len(scenes) >= 3:
                # Middle scenes use real clipped footage from the downloaded original video
                mid_indices = list(range(1, len(scenes) - 1))
                for pos, sc_idx in enumerate(mid_indices):
                    hl = highlights[pos % len(highlights)]
                    sc = scenes[sc_idx]
                    sc.shot_source = "original_clip"
                    sc.source_start_sec = hl.start_sec
                    sc.source_end_sec = hl.end_sec
                    sc.duration_sec = max(2, int(round(hl.duration_sec)))
                    sc.visual = f"[原片精華 {hl.start_sec:.1f}s~{hl.end_sec:.1f}s] {hl.title} — {sc.visual}"
            else:
                for idx_s, sc in enumerate(scenes):
                    hl = highlights[min(idx_s, len(highlights) - 1)]
                    sc.shot_source = "original_clip"
                    sc.source_start_sec = hl.start_sec
                    sc.source_end_sec = hl.end_sec
                    sc.duration_sec = max(2, int(round(hl.duration_sec)))

        # Collect extracted video keyframes + downloaded article images as visual references
        ref_visuals = [str(fp.resolve()) for _, fp in keyframes]
        for m in materials:
            for ip in m.image_paths:
                if ip not in ref_visuals:
                    ref_visuals.append(ip)

        pkg = MediaToVideoPackage(
            materials=materials,
            primary_video_path=primary_video,
            primary_subtitle_path=primary_sub,
            keyframe_paths=ref_visuals,
            ai_watch_summary=ai_summary,
            visual_observations=visual_obs,
            business_angle=business_angle,
            suggested_topic=suggested_topic,
            target_audience=target_audience,
            suggested_duration=sum(s.duration_sec for s in scenes) or target_dur,
            highlights=highlights,
            scenes=scenes,
            warnings=all_warnings,
        )

        if self.db:
            self.db.log_task(
                module="素材觀影分鏡",
                title=f"下載並整理分鏡：{suggested_topic[:24]}",
                status="完成",
                summary=f"處理 {len(materials)} 份素材（原片 {'有' if primary_video else '無'}、影格 {len(keyframes)} 張、分鏡 {len(scenes)} 幕）",
                output_path=primary_video or (materials[0].article_path if materials else ""),
            )
        if progress_cb:
            progress_cb(4, 4, f"已完成素材下載、AI 觀影整理與 {len(scenes)} 幕分鏡腳本！")
        return pkg

    def cut_downloaded_source_video(
        self,
        project_title: str,
        scenes: List[StoryboardScene],
        source_video_path: str,
        aspect_mode: str = "9:16",
        clips: Optional[List[VideoHighlightClip]] = None,
        output_dir: Optional[Path] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> HighlightReelResult:
        """Cut and stitch real downloaded source video clips aligned with AI highlights/storyboard."""
        src_p = Path(source_video_path) if source_video_path else None
        if not src_p or not src_p.exists():
            return HighlightReelResult(False, "找不到已下載的原始影片，若要從文字分鏡生成全新 AI 畫面請使用「調用 AI 模型生成影片」。")

        active_clips: List[VideoHighlightClip] = []
        if clips:
            active_clips = [c for c in clips if c.selected and c.end_sec > c.start_sec >= 0.0]
        if not active_clips:
            for idx, sc in enumerate(scenes, start=1):
                if (
                    sc.source_start_sec is not None
                    and sc.source_end_sec is not None
                    and sc.source_end_sec > sc.source_start_sec >= 0.0
                ):
                    active_clips.append(
                        VideoHighlightClip(
                            clip_no=idx,
                            start_sec=sc.source_start_sec,
                            end_sec=sc.source_end_sec,
                            title=f"第{idx}幕：{sc.visual[:20]}",
                            reason=sc.voiceover[:40] or "AI 觀影對應原片片段",
                            selected=True,
                        )
                    )

        res = render_highlight_reel(
            video_path=src_p,
            clips=active_clips,
            output_dir=output_dir,
            aspect_mode=aspect_mode,
            project_title=project_title,
            progress_cb=progress_cb,
            cancel_check=cancel_check,
        )
        if self.db:
            self.db.log_task(
                module="短片自動剪輯",
                title=f"剪輯原片精華：{project_title[:24]}",
                status="完成" if res.success else "已降級完成",
                summary=res.message,
                output_path=res.output_video_path or res.report_md_path,
            )
        return res
