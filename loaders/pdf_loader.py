"""PDF 文本抽取。

适用范围：
- 卖方研报、上市公司公告等 text-based PDF —— 直接抽取
- 扫描版 PDF（图片化）抽不到文字 —— 会返回空，日志提示"可能需要 OCR"

设计：
- 抽取结果缓存到 data/cache/pdf_text/，按 (路径 + mtime) 失效，避免每次 LLM 跑都重抽
- 失败容忍：单个 PDF 抽不出来不影响整个 pipeline
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def _cache_key(pdf_path: Path) -> str:
    mtime = pdf_path.stat().st_mtime
    raw = f"{pdf_path.resolve()}|{int(mtime)}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def extract_pdf_text(pdf_path: Path, cache_dir: Path) -> Optional[str]:
    """从 PDF 抽取纯文本。失败返回 None；扫描版 PDF 返回空串 ''。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        logger.error("未安装 pypdf，跳过 PDF：%s。运行 `pip install pypdf` 修复。", pdf_path.name)
        return None

    cache_dir.mkdir(parents=True, exist_ok=True)
    key = _cache_key(pdf_path)
    cache_file = cache_dir / f"{pdf_path.stem}-{key}.txt"

    if cache_file.exists():
        logger.debug("使用 PDF 缓存：%s", cache_file.name)
        return cache_file.read_text(encoding="utf-8")

    try:
        reader = PdfReader(str(pdf_path))
    except Exception as e:
        logger.warning("PDF 打开失败 %s：%s", pdf_path.name, e)
        return None

    parts = []
    page_count = len(reader.pages)
    for i, page in enumerate(reader.pages):
        try:
            t = page.extract_text() or ""
        except Exception as e:
            logger.warning("PDF %s 第 %d/%d 页抽取失败：%s", pdf_path.name, i + 1, page_count, e)
            t = ""
        if t.strip():
            parts.append(f"\n\n--- 第 {i + 1} 页 ---\n\n{t.strip()}")

    text = "".join(parts).strip()

    if not text:
        logger.warning(
            "PDF %s 抽出 0 字符，很可能是扫描版（图片化）。"
            "建议先在 macOS 预览中【⇧⌘4】OCR 选区复制，或用 ocrmypdf 处理后再丢进来。",
            pdf_path.name,
        )
        return ""

    cache_file.write_text(text, encoding="utf-8")
    logger.info(
        "PDF 已抽取并缓存：%s（%d 页，%d 字符 -> %s）",
        pdf_path.name, page_count, len(text), cache_file.name,
    )
    return text
