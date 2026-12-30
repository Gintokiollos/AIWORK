"""Unit tests for Module 6: AI Video Studio storyboard generation and adapter graceful fallback."""

from __future__ import annotations

import json
from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.video_adapter import VideoAdapter
from services.video_studio import VideoStudioService


def test_video_studio_no_key_degrades_to_storyboard_pack(
    ensure_test_data: Path, mock_config: AppConfig, mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    vdir = ensure_test_data / "module6_video"
    params = json.loads((vdir / "video_params.json").read_text(encoding="utf-8"))
    brief = (vdir / "product_brief.txt").read_text(encoding="utf-8")

    adapter = VideoAdapter(mock_config)
    svc = VideoStudioService(mock_llm, adapter, temp_db)

    scenes = svc.generate_storyboard(
        topic=params["topic"],
        audience=params["audience"],
        total_duration=params["total_duration"],
        style=params["style"],
        brief=brief,
    )
    assert len(scenes) >= 4
    assert sum(s.duration_sec for s in scenes) == params["total_duration"]

    res = svc.generate_or_export_video(params, scenes, output_dir=tmp_path)
    assert res.mode == "fallback_pack"
    assert res.status == "degraded_exported"
    assert Path(res.pack_json_path).exists()
    assert Path(res.pack_md_path).exists()
    pack_data = json.loads(Path(res.pack_json_path).read_text(encoding="utf-8"))
    assert len(pack_data["scenes"]) == len(scenes)


def test_video_studio_timeout_and_malformed_api_gracefully_degrade(
    mock_config: AppConfig, mock_llm: LLMAdapter, tmp_path: Path
):
    meta = {"topic": "節能專案影片", "audience": "工程主管", "style": "專業商務科技風"}

    # 1. Simulated timeout
    def timeout_sender(_url, _payload, _timeout):
        raise TimeoutError("Remote video render API timed out after 90s")

    svc_timeout = VideoStudioService(mock_llm, VideoAdapter(mock_config, http_sender=timeout_sender))
    scenes = svc_timeout.generate_storyboard(meta["topic"], meta["audience"], 24)
    res_to = svc_timeout.generate_or_export_video(meta, scenes, output_dir=tmp_path)
    assert res_to.status == "error_degraded"
    assert "降級" in res_to.message
    assert Path(res_to.pack_json_path).exists()

    # 2. Simulated malformed API response (missing id/url)
    def bad_format_sender(_url, _payload, _timeout):
        return {"unexpected": "garbage"}

    svc_bad = VideoStudioService(mock_llm, VideoAdapter(mock_config, http_sender=bad_format_sender))
    res_bad = svc_bad.generate_or_export_video(meta, scenes, output_dir=tmp_path)
    assert res_bad.status == "error_degraded"
    assert Path(res_bad.pack_md_path).exists()


def test_video_adapter_resolution_selector_sets_low_cost_480p_and_720p_payloads(mock_config: AppConfig) -> None:
    adapter = VideoAdapter(mock_config)
    c480 = adapter._build_candidates(
        "https://router.gpufree.cn/v1", "doubao-seedance-2-5-260628", "test", 5, "9:16", resolution="480p"
    )
    ark_480 = dict(c480[0][2])
    gen_480 = dict(c480[1][2])
    assert ark_480["resolution"] == "480p"
    assert gen_480["resolution"] == "480p" and gen_480["size"] == "480x854"

    c1080 = adapter._build_candidates(
        "https://router.gpufree.cn/v1", "doubao-seedance-2-5-260628", "test", 5, "16:9", resolution="1080p"
    )
    assert c1080[0][2]["resolution"] == "1080p"
    assert c1080[1][2]["size"] == "1920x1080"
