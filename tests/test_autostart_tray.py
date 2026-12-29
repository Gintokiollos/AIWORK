"""Unit tests for Windows per-user autostart helper and background tray config persistence."""

from __future__ import annotations

from pathlib import Path

from core.autostart import build_autostart_command, is_autostart_enabled, set_autostart_enabled
from core.config import AppConfig


def test_build_autostart_command_contains_minimized_flag() -> None:
    cmd_min = build_autostart_command(minimized=True)
    cmd_norm = build_autostart_command(minimized=False)
    assert "--minimized" in cmd_min
    assert "--minimized" not in cmd_norm
    assert "run_app.py" in cmd_min or ".exe" in cmd_min.lower()


def test_autostart_config_roundtrip(tmp_path: Path) -> None:
    env_p = tmp_path / ".env"
    cfg = AppConfig(minimize_to_tray=True, auto_start_on_boot=True)
    cfg.save_to_env(env_p)
    loaded = AppConfig.load(env_path=env_p)
    assert loaded.minimize_to_tray is True
    assert loaded.auto_start_on_boot is True

    cfg2 = AppConfig(minimize_to_tray=False, auto_start_on_boot=False)
    cfg2.save_to_env(env_p)
    loaded2 = AppConfig.load(env_path=env_p)
    assert loaded2.minimize_to_tray is False
    assert loaded2.auto_start_on_boot is False


def test_windows_registry_autostart_toggle_isolated_key() -> None:
    """Use an isolated test registry value name and always clean it up."""
    test_val = "AIWORK_PYTEST_TEMP"
    ok_on, _ = set_autostart_enabled(True, minimized=True, value_name=test_val)
    if ok_on:
        assert is_autostart_enabled(value_name=test_val) is True
        ok_off, _ = set_autostart_enabled(False, value_name=test_val)
        assert ok_off is True
        assert is_autostart_enabled(value_name=test_val) is False
