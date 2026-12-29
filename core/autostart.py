"""Windows per-user startup (HKCU\\...\\Run) helper requiring zero admin privileges."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Tuple

from core.paths import get_app_root

_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_DEFAULT_VALUE_NAME = "AIWORK"


def build_autostart_command(minimized: bool = True) -> str:
    """Build the command line registered in Windows HKCU Run key."""
    flag = " --minimized" if minimized else ""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}"{flag}'
    py = Path(sys.executable).resolve()
    pyw = py.with_name("pythonw.exe")
    runner = pyw if pyw.exists() else py
    entry = (get_app_root() / "run_app.py").resolve()
    return f'"{runner}" "{entry}"{flag}'


def is_autostart_enabled(value_name: str = _DEFAULT_VALUE_NAME) -> bool:
    """Return True if AIWORK is currently registered in HKCU Windows startup."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart_enabled(
    enabled: bool,
    minimized: bool = True,
    value_name: str = _DEFAULT_VALUE_NAME,
) -> Tuple[bool, str]:
    """Enable or disable Windows per-user auto-start in background tray mode."""
    if sys.platform != "win32":
        return False, "僅 Windows 系統支援開機自動啟動。"
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = build_autostart_command(minimized=minimized)
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
                return True, "已開啟 Windows 開機自動背景啟動（靜默縮在右下角托盤）。"
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
            return True, "已關閉 Windows 開機自動啟動。"
    except Exception as exc:
        return False, f"設定開機自啟動失敗：{exc}"
