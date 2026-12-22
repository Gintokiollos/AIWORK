"""Build a zero-CMD standalone Windows bundle (dist/AIWORK/AIWORK.exe + distributable ZIP)."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.version import APP_NAME, APP_VERSION  # noqa: E402


def _generate_app_ico(out_ico: Path) -> Path:
    """Render our branded vector icon into a multi-resolution Windows .ico file."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PIL import Image
    from PySide6.QtWidgets import QApplication

    from ui.icons import make_icon

    _ = QApplication.instance() or QApplication([])
    icon = make_icon("brand", size=128)
    px = icon.pixmap(256, 256)
    tmp_png = out_ico.with_suffix(".png")
    out_ico.parent.mkdir(parents=True, exist_ok=True)
    px.save(str(tmp_png), "PNG")
    with Image.open(tmp_png) as img:
        img.convert("RGBA").save(
            out_ico,
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
    tmp_png.unlink(missing_ok=True)
    return out_ico


def _zip_directory(src_dir: Path, zip_path: Path) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    base_name = src_dir.name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_dir():
                continue
            rel = file_path.relative_to(src_dir)
            # Never accidentally package user secrets or runtime data inside a release archive
            if rel.parts and rel.parts[0].lower() in (".env", "data", "test_data"):
                continue
            zf.write(file_path, arcname=f"{base_name}/{rel.as_posix()}")
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build standalone Windows AIWORK executable and release zip.")
    parser.add_argument("--no-ffmpeg", action="store_true", help="Do not bundle local ffmpeg/ffprobe into bin/.")
    parser.add_argument("--no-zip", action="store_true", help="Skip generating the distributable release zip.")
    args = parser.parse_args()

    build_dir = ROOT / "build"
    dist_dir = ROOT / "dist"
    target_dir = dist_dir / APP_NAME
    ico_path = _generate_app_ico(build_dir / "aiwork.ico")
    print(f"[1/4] Generated Windows icon: {ico_path}")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",  # GUI subsystem: ZERO CMD console window!
        "--onedir",
        "--name",
        APP_NAME,
        "--icon",
        str(ico_path),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir / "pyinstaller_work"),
        "--specpath",
        str(build_dir),
        # Hidden imports & data needed by dynamic dependencies
        "--hidden-import",
        "openpyxl.cell._writer",
        "--hidden-import",
        "ezdxf",
        "--hidden-import",
        "pypdf",
        "--hidden-import",
        "docx",
        "--hidden-import",
        "yt_dlp",
        "--hidden-import",
        "certifi",
        "--collect-data",
        "certifi",
        "--collect-data",
        "docx",
        # Trim unused giant modules to keep startup fast and release zip smaller
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "PySide6.QtWebEngineCore",
        "--exclude-module",
        "PySide6.QtWebEngineWidgets",
        "--exclude-module",
        "PySide6.Qt3DCore",
        "--exclude-module",
        "PySide6.Qt3DRender",
        "--exclude-module",
        "PySide6.QtQuick",
        "--exclude-module",
        "PySide6.QtQml",
        "--exclude-module",
        "PySide6.QtMultimedia",
        "--exclude-module",
        "PySide6.QtPdf",
        "--exclude-module",
        "PySide6.QtSql",
        "--exclude-module",
        "PySide6.QtTest",
        str(ROOT / "run_app.py"),
    ]

    print(f"[2/4] Running PyInstaller ({APP_NAME} v{APP_VERSION}, windowed/no-CMD)...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        print(f"PyInstaller failed with exit code {proc.returncode}")
        return proc.returncode

    # Include .env.example template (never real .env!)
    env_example = ROOT / ".env.example"
    if env_example.exists():
        shutil.copy2(env_example, target_dir / ".env.example")

    # Optionally bundle ffmpeg/ffprobe into dist/AIWORK/bin/ for zero-prerequisite video features
    if not args.no_ffmpeg:
        bin_dir = target_dir / "bin"
        bundled: list[str] = []
        for tool in ("ffmpeg", "ffprobe"):
            found = shutil.which(tool)
            if found and Path(found).is_file():
                bin_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(found, bin_dir / Path(found).name)
                bundled.append(Path(found).name)
        if bundled:
            print(f"[3/4] Bundled media binaries into {bin_dir}: {', '.join(bundled)}")
        else:
            print("[3/4] No local ffmpeg/ffprobe found on PATH; skipped bundling bin/.")
    else:
        print("[3/4] Skipped bundling ffmpeg/ffprobe (--no-ffmpeg).")

    if not args.no_zip:
        zip_path = dist_dir / f"{APP_NAME}-Windows-v{APP_VERSION}.zip"
        _zip_directory(target_dir, zip_path)
        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"[4/4] Created release archive: {zip_path} ({size_mb:.1f} MB)")
    else:
        print("[4/4] Skipped release zip (--no-zip).")

    print(f"Done! Executable ready at: {target_dir / f'{APP_NAME}.exe'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
