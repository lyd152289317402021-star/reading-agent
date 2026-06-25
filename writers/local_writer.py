"""把生成的 Markdown 直接写入本地文件系统。

目录结构：
    <vault_path>/<output_folder>/
        00-一页纸总结.md
        01-行业逻辑.md
        ...
        每日更新/YYYY-MM-DD.md
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class LocalWriter:
    def __init__(self, vault_path: str, output_folder: str):
        self.root = (Path(vault_path).expanduser().resolve() / output_folder).resolve()
        self.daily_dir = self.root / "每日更新"

    def ensure_dirs(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.daily_dir.mkdir(parents=True, exist_ok=True)

    def write(self, filename: str, content: str) -> Path:
        self.ensure_dirs()
        if not content.endswith("\n"):
            content += "\n"
        target = self.root / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        logger.info("已写入：%s", target)
        return target

    def write_daily(self, content: str, day: Optional[datetime] = None) -> Path:
        self.ensure_dirs()
        day = day or datetime.now()
        filename = f"每日更新/{day.strftime('%Y-%m-%d')}.md"
        return self.write(filename, content)
