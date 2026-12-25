"""Round 3 adversarial audit regression tests (HRService live LLM calls & graceful fallback)."""

from __future__ import annotations

from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.hr_service import HRService


def test_hr_generate_jd_live_llm_uses_complete_text_and_falls_back(tmp_path: Path) -> None:
    """Bug 1: HRService.generate_jd previously called nonexistent llm.chat() in live mode."""
    cfg = AppConfig(ai_mode="live", llm_api_key="sk-test-key", llm_base_url="https://api.example.com/v1")
    db = WorkbenchDB(tmp_path / "hr_jd.db")

    called: list[tuple[str, str]] = []

    def fake_caller(sys_p: str, usr_p: str) -> str:
        called.append((sys_p, usr_p))
        return "【AI 職位說明書】高級機電工程師（含 5 題面試問題）"

    llm = LLMAdapter(cfg, raw_caller=fake_caller)
    svc = HRService(db, llm, cfg)

    jd = svc.generate_jd("高級機電工程師", "機電部", "職安卡, 空調")
    assert "AI 職位說明書" in jd
    assert len(called) == 1

    # Transient API error must fall back cleanly to deterministic template instead of crashing
    def failing_caller(_sys_p: str, _usr_p: str) -> str:
        raise RuntimeError("network timeout")

    svc_fail = HRService(db, LLMAdapter(cfg, raw_caller=failing_caller), cfg)
    fallback_jd = svc_fail.generate_jd("高級機電工程師", "機電部", "職安卡, 空調")
    assert "職位說明書（草稿－待主管確認）" in fallback_jd
    assert "高級機電工程師" in fallback_jd


def test_hr_screen_resumes_live_llm_uses_complete_text_and_falls_back(tmp_path: Path) -> None:
    """Bug 2: HRService.screen_resumes previously called nonexistent llm.chat() outside try/except."""
    cfg = AppConfig(ai_mode="live", llm_api_key="sk-test-key", llm_base_url="https://api.example.com/v1")
    db = WorkbenchDB(tmp_path / "hr_screen.db")

    def fake_caller(_sys_p: str, _usr_p: str) -> str:
        return '{"score": 88, "highlights": "具備十年機電與職安卡經驗", "risks": "需核對電工牌效期"}'

    svc = HRService(db, LLMAdapter(cfg, raw_caller=fake_caller), cfg)
    res = svc.screen_resumes(
        "機電技師",
        "職安卡, 空調, 電工",
        [("resume_a.txt", "姓名：張大文\n熟悉空調維修與電工，持有有效職安卡。")],
    )
    assert len(res) == 1
    assert res[0].name == "張大文"
    assert res[0].score == 88.0
    assert res[0].highlights == "具備十年機電與職安卡經驗"
    assert res[0].status == "建議面試"

    # API failure must gracefully fall back to deterministic keyword score without aborting
    def failing_caller(_sys_p: str, _usr_p: str) -> str:
        raise ConnectionError("API unreachable")

    svc_fail = HRService(db, LLMAdapter(cfg, raw_caller=failing_caller), cfg)
    res_fb = svc_fail.screen_resumes(
        "機電技師",
        "職安卡, 空調",
        [("resume_b.txt", "姓名：李小強\n持有職安卡與空調保養經驗。")],
    )
    assert len(res_fb) == 1
    assert res_fb[0].name == "李小強"
    assert res_fb[0].score == 100.0
    assert res_fb[0].status == "建議面試"
