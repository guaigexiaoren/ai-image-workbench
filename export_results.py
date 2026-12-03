"""手工补跑生成结果导出的命令行入口。

日常出图流程会自动导出；这个脚本用于补跑历史结果或重新生成对比图。
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PIPELINE_DIR = APP_DIR / "ai-image-pipeline"
sys.path.insert(0, str(PIPELINE_DIR))


def main() -> int:
    from app.exporter import main as exporter_main

    return exporter_main(
        sys.argv[1:],
        config_path=PIPELINE_DIR / "config" / "config.json",
    )


if __name__ == "__main__":
    raise SystemExit(main())
