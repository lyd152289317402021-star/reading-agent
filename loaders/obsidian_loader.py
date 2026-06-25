"""从 Obsidian Vault 的指定子目录里读取 .md / .txt 资料。

设计原则：
- 只做最朴素的本地文件读取，不动网络，不动爬虫。
- 对单个文件的失败要容忍：跳过 + 写日志，不要让整个流程崩溃。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional

from loaders.image_ocr import SUPPORTED_IMG_EXTS, extract_image_text
from loaders.pdf_loader import extract_pdf_text

logger = logging.getLogger(__name__)

SUPPORTED_EXTS = {".md", ".txt", ".pdf"} | SUPPORTED_IMG_EXTS

# PDF / 图片抽取缓存
_PDF_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "pdf_text"
_IMG_CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "image_ocr"


@dataclass
class RawDoc:
    """一篇原始资料。"""

    path: Path
    relative_name: str          # 相对 source_folder 的展示名，写笔记时引用
    content: str
    mtime: datetime
    size: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.content or not self.content.strip()


class ObsidianLoader:
    """从 Vault 子目录读取所有受支持的文本文件。"""

    def __init__(
        self,
        vault_path: str | os.PathLike,
        source_folder: str,
        encoding: str = "utf-8",
    ):
        self.vault_path = Path(vault_path).expanduser().resolve()
        self.source_folder = source_folder.strip("/").strip("\\")
        self.encoding = encoding
        self.source_root = self.vault_path / self.source_folder

    def validate(self) -> Optional[str]:
        """返回 None 代表配置可用；否则返回错误描述（中文，便于日志展示）。"""
        if not self.vault_path.exists():
            return f"Obsidian Vault 路径不存在：{self.vault_path}"
        if not self.source_root.exists():
            return f"资料子目录不存在：{self.source_root}"
        if not self.source_root.is_dir():
            return f"资料子目录不是文件夹：{self.source_root}"
        return None

    def iter_files(self) -> Iterable[Path]:
        for p in sorted(self.source_root.rglob("*")):
            if not p.is_file():
                continue
            if p.suffix.lower() not in SUPPORTED_EXTS:
                continue
            # 跳过隐藏文件（.DS_Store / .obsidian/ 等）
            if any(part.startswith(".") for part in p.parts):
                continue
            yield p

    def load_all(self) -> List[RawDoc]:
        err = self.validate()
        if err:
            logger.error(err)
            return []

        docs: List[RawDoc] = []
        for p in self.iter_files():
            try:
                ext = p.suffix.lower()
                if ext == ".pdf":
                    text = extract_pdf_text(p, _PDF_CACHE_DIR)
                    if text is None:
                        # pypdf 未装或抽取库本身炸了，已写日志，跳过
                        continue
                elif ext in SUPPORTED_IMG_EXTS:
                    text = extract_image_text(p, _IMG_CACHE_DIR)
                    if text is None:
                        # OCR 框架未装或调用失败，已写日志，跳过
                        continue
                else:
                    text = p.read_text(encoding=self.encoding, errors="ignore")
            except Exception as e:
                logger.warning("读取失败，跳过：%s （%s）", p, e)
                continue

            mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            rel = p.relative_to(self.source_root).as_posix()
            doc = RawDoc(
                path=p,
                relative_name=rel,
                content=text,
                mtime=mtime,
                size=p.stat().st_size,
            )
            if doc.is_empty:
                logger.info("文件为空，跳过：%s", rel)
                continue

            docs.append(doc)

        logger.info("共读取 %d 篇资料 from %s", len(docs), self.source_root)
        return docs

    def load_recent(self, since: datetime) -> List[RawDoc]:
        """读取修改时间 >= since 的资料，用于每日更新。"""
        all_docs = self.load_all()
        return [d for d in all_docs if d.mtime >= since]
