"""Unified path resolution compatible with both source runs and PyInstaller bundles."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict


def hidden_subprocess_kwargs() -> Dict[str, Any]:
    """Return subprocess kwargs that completely suppress CMD console popups on Windows."""
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": si,
    }


def get_app_root() -> Path:
    """Return the application root directory (supports PyInstaller frozen executables)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_root() -> Path:
    """Return the read-only resource directory (for templates/assets)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent.parent


def get_data_dir(base_dir: Path | None = None) -> Path:
    """Return runtime data directory, creating it if needed."""
    env_override = os.environ.get("WORKBENCH_DATA_DIR")
    if base_dir is not None:
        root = Path(base_dir)
    elif env_override:
        root = Path(env_override)
    else:
        root = get_app_root() / "data"
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_test_data_dir() -> Path:
    """Return generated test_data directory."""
    path = get_app_root() / "test_data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_db_path(base_dir: Path | None = None) -> Path:
    """Return SQLite database path inside data/."""
    return get_data_dir(base_dir) / "workbench.db"


def get_exports_dir(sub_dir: str = "", base_dir: Path | None = None) -> Path:
    """Return export output directory inside data/exports/."""
    path = get_data_dir(base_dir) / "exports"
    if sub_dir:
        path = path / sub_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_archives_dir(base_dir: Path | None = None) -> Path:
    """Return non-destructive archive target directory."""
    path = get_data_dir(base_dir) / "archives"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_env_file_path() -> Path:
    """Return .env path at the application root."""
    return get_app_root() / ".env"
