"""资料清洗。

任务：
- 去掉多余空行（连续 >=3 行空行压成 1 行）
- 去掉行尾空格
- 把 Obsidian 的 wikilink/embed 等噪声轻度处理
- 在每篇资料正文前打一行「来源：xxx」便于后续 LLM 引用
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import List

from loaders.obsidian_loader import RawDoc

logger = logging.getLogger(__name__)


# 连续空行压缩
_BLANK_LINES = re.compile(r"\n\s*\n\s*\n+")
# 行尾空白
_TRAILING_WS = re.compile(r"[ \t]+\n")
# Obsidian 嵌入 ![[xxx]] -> [嵌入: xxx]，免得 LLM 看到一堆奇怪标记
_EMBED = re.compile(r"!\[\[([^\]]+)\]\]")


@dataclass
class CleanDoc:
    relative_name: str
    content: str            # 已清洗、已带「来源」前缀
    raw_chars: int
    clean_chars: int


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _TRAILING_WS.sub("\n", text)
    text = _BLANK_LINES.sub("\n\n", text)
    text = _EMBED.sub(r"[嵌入: \1]", text)
    return text.strip()


def clean_doc(doc: RawDoc) -> CleanDoc | None:
    raw = doc.content
    if not raw or not raw.strip():
        logger.info("清洗时发现空内容：%s", doc.relative_name)
        return None

    normalized = _normalize(raw)
    if not normalized:
        logger.info("清洗后为空：%s", doc.relative_name)
        return None

    wrapped = f"【来源：{doc.relative_name}】\n{normalized}"
    return CleanDoc(
        relative_name=doc.relative_name,
        content=wrapped,
        raw_chars=len(raw),
        clean_chars=len(normalized),
    )


def clean_all(docs: List[RawDoc]) -> List[CleanDoc]:
    out: List[CleanDoc] = []
    for d in docs:
        cd = clean_doc(d)
        if cd is None:
            continue
        out.append(cd)
    logger.info("清洗完成：%d / %d 篇可用", len(out), len(docs))
    return out
