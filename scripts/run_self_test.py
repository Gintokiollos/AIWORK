"""One-click self-test runner: generates reproducible test data, runs pytest, and writes test_report.txt."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    print("=== 1/2 產生六大模組測試資料 ===")
    gen = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "generate_test_data.py")],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    print(gen.stdout)
    if gen.returncode != 0:
        print(gen.stderr)
        return gen.returncode

    print("=== 2/2 執行 pytest 全量自動化測試（含無頭 UI 冒煙測試） ===")
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["AI_MODE"] = "mock"

    res = subprocess.run(
        [sys.executable, "-m", "pytest", "-v"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    print(res.stdout)
    if res.stderr:
        print(res.stderr)

    report_path = ROOT / "test_report.txt"
    report_content = (
        f"Company AI Workbench Self-Test Report\n"
        f"Generated At: {datetime.now().isoformat(timespec='seconds')}\n"
        f"Exit Code: {res.returncode}\n"
        f"{'=' * 60}\n"
        f"{res.stdout}\n"
        f"{res.stderr}\n"
    )
    report_path.write_text(report_content, encoding="utf-8")
    print(f"測試報告已輸出至：{report_path}")
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
