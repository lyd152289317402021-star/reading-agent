"""调用 LLM 生成摘要 / 一页纸 / 每日更新等。

支持两种后端：
- Anthropic Claude（官方 SDK）
- Ollama 本地模型（HTTP /api/generate）

设计原则：
- 没有 API key 也不要崩，返回明确提示串，让上层照常写文件，方便先把 pipeline 跑通。
- LLM 调用一律带超时与异常兜底。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import List, Optional

import requests

from processors.cleaner import CleanDoc

logger = logging.getLogger(__name__)


PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

_NO_MODEL_HINT = (
    "未检测到模型 API，请先配置 ANTHROPIC_API_KEY 或启用 Ollama。\n"
    "本节为占位输出。请按 README 提示配置后重新运行。"
)


class Summarizer:
    def __init__(
        self,
        provider: str,
        stock_name: str,
        ticker: str,
        industry: str,
        claude_model: str = "claude-opus-4-7",
        ollama_model: str = "qwen2.5:3b",
        ollama_url: Optional[str] = None,
        max_chunk_chars: int = 6000,
        max_doc_chars: int = 25000,
    ):
        self.provider = (provider or "").lower().strip()
        self.stock_name = stock_name
        self.ticker = ticker
        self.industry = industry
        self.claude_model = claude_model
        self.ollama_model = ollama_model
        self.max_chunk_chars = max_chunk_chars
        self.max_doc_chars = max_doc_chars

        # ollama_url 优先级：函数参数 > .env > 默认值
        self.ollama_url = (
            ollama_url
            or os.getenv("OLLAMA_API_URL")
            or "http://localhost:11434/api/generate"
        ).strip()

        # 不在这里读 ANTHROPIC_API_KEY，避免 ollama 模式下的无谓告警
        self._claude_client = None

    # ---------- 公共入口 ----------

    def summary_one_pager(self, docs: List[CleanDoc]) -> str:
        return self._render(self._load_prompt("summary_prompt.txt"), docs)

    def daily_update(self, docs: List[CleanDoc]) -> str:
        return self._render(self._load_prompt("daily_update_prompt.txt"), docs)

    def missing_info(self, docs: List[CleanDoc]) -> str:
        return self._render(self._load_prompt("missing_info_prompt.txt"), docs)

    def section(self, docs: List[CleanDoc], section_title: str) -> str:
        """通用「单一维度」摘要：行业逻辑 / 存储周期 / 客户 CAPEX 等。"""
        prompt_tmpl = (
            "你是一名投研分析师，正在为 {stock_name}（{ticker}，{industry}）"
            "写「{section}」专题笔记。\n\n"
            "硬性规则（违反即作废）：\n"
            "1. 中文，简洁正式，不要写成公众号或行业宏观叙述。\n"
            "2. **本笔记的研究对象是 {stock_name}**——所有结论必须围绕这家公司展开。"
            "如果资料里讲的是其它公司（同行/客户/竞争对手），只在它对 {stock_name} "
            "有直接影响时才写一笔，且必须说清楚关联。\n"
            "3. 每个结论尽量在句末以「（来源：文件名）」标注依据。\n"
            "4. 资料里没有的内容必须写「待补充」，**绝对不准编数字**。"
            "看到任何数字（营收/产能/价格/比例）必须能在资料原文里搜得到。\n"
            "5. 区分「确定结论」与「需要验证的判断」。\n"
            "6. 不给买入/卖出建议。\n\n"
            "输出 Markdown，包含以下二级标题（## 开头，必须按顺序）：\n"
            "## 核心观点（3-5 条短句）\n"
            "## 关键事实与数据\n"
            "## 推断与待验证判断\n"
            "## 风险点\n"
            "## 待补充资料\n\n"
            "【资料正文开始】\n{materials}\n【资料正文结束】\n\n"
            "请直接输出 Markdown，不要前言。"
        )
        return self._render(prompt_tmpl, docs, section=section_title)

    # ---------- 内部 ----------

    def _load_prompt(self, name: str) -> str:
        p = PROMPTS_DIR / name
        return p.read_text(encoding="utf-8")

    def _build_materials(self, docs: List[CleanDoc]) -> str:
        if not docs:
            return "（资料为空）"
        # ★ 优先级：手动资料（研报/财报/深度笔记） >> 自动抓的公告
        # 公告每份都很短且重复，正文喂进去对一页纸总结意义不大，
        # 用"标题清单"形式压缩成一段即可，把上下文预算留给研报正文。
        manual_docs = [
            d for d in docs
            if not d.relative_name.startswith("公告自动")
            and not d.relative_name.startswith("新闻自动")
        ]
        announce_docs = [
            d for d in docs
            if d.relative_name.startswith("公告自动") or d.relative_name.startswith("新闻自动")
        ]

        chunks: List[str] = []
        budget = max(self.max_chunk_chars * 8, 8000)
        used = 0

        # 1) 手动资料全量优先喂，每份单独受 max_doc_chars 限制
        # 每份资料前加一段「研究对象锚定」，防止 LLM 把研报里的"东吴证券/中信证券"
        # （分析师机构）误认为研究对象
        for d in manual_docs:
            piece = d.content
            if len(piece) > self.max_doc_chars:
                piece = piece[: self.max_doc_chars] + f"\n...（已截断，单份资料上限 {self.max_doc_chars} 字符）"
            anchor = (
                f"⚠️【研究对象：{self.stock_name}（{self.ticker}）】"
                f"下面这份资料是关于 {self.stock_name} 的研报或公告。"
                f"资料里可能出现 \"东吴证券 / 中信证券 / 国信证券\" 等字样——这些是**分析师所在机构**，"
                f"不是研究对象。所有结论必须围绕 {self.stock_name} 展开。\n\n"
            )
            piece = anchor + piece
            if used + len(piece) > budget:
                remain = max(0, budget - used)
                if remain > 200:
                    chunks.append(piece[:remain] + "\n...（已截断）")
                break
            chunks.append(piece)
            used += len(piece)

        # 2) 公告压缩成 「来源 + 标题」 一行式清单
        if announce_docs and used < budget:
            ann_lines = ["【自动抓取的公告 + 新闻摘要 —— 仅作信号参考，正文请按需点链接】"]
            for d in announce_docs:
                # CleanDoc.content 头部是「【来源：xxx】」+ 正文，正文第一段一般是公告标题
                first_real_line = ""
                for line in d.content.splitlines():
                    line = line.strip()
                    if not line or line.startswith("【来源："):
                        continue
                    if line.startswith("#"):
                        first_real_line = line.lstrip("# ").strip()
                    else:
                        first_real_line = line
                    break
                ann_lines.append(f"- {d.relative_name}：{first_real_line[:80]}")
            ann_block = "\n".join(ann_lines)
            if used + len(ann_block) <= budget:
                chunks.append(ann_block)
                used += len(ann_block)

        if not chunks:
            return "（资料为空）"

        # 全局研究对象锚定：放在所有资料最前面，防止当天材料被某家上下游公司
        # （公告/新闻量大时）带跑偏 —— 例如把每日更新写成了「澜起科技投资分析报告」。
        banner = (
            f"【全局研究对象锚定】本批资料服务于对 {self.stock_name}"
            f"（{self.ticker}，{self.industry}）的研究。资料里会出现大量其它公司"
            f"（同行 / 客户 / 上游存储厂 / 券商机构），它们只作为影响 {self.stock_name} "
            f"的外部信号存在，**绝不能喧宾夺主**。所有结论必须落到 {self.stock_name} 身上；"
            f"若某条资料与 {self.stock_name} 无关，忽略它，不要单独为它写分析。\n\n"
        )
        return banner + "\n\n---\n\n".join(chunks)

    # 整篇被 ```/```markdown 代码围栏包裹时，捕获里面的正文
    _FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.DOTALL)

    def _postprocess(self, text: str) -> str:
        """清理 LLM 常见脏包裹，让写进 Obsidian 的 Markdown 能正常渲染。

        1. 整篇被 ``` / ```markdown 围栏包住 -> 剥掉围栏（02/04 笔记踩过这个坑）
        2. 首行是单独的 `---` -> Obsidian 会当成 YAML frontmatter 起始，删掉（06 踩过）
        不动 JSON 抽取路径（那条路直接调 _call_*，不经过这里）。
        """
        if not text:
            return text
        t = text.strip()
        m = self._FENCE_RE.match(t)
        if m:
            t = m.group(1).strip()
        if t.startswith("---"):
            lines = t.splitlines()
            if lines and lines[0].strip() == "---":
                t = "\n".join(lines[1:]).strip()
        return t

    def _render(self, prompt_template: str, docs: List[CleanDoc], **extra) -> str:
        materials = self._build_materials(docs)
        prompt = prompt_template.format(
            stock_name=self.stock_name,
            ticker=self.ticker,
            industry=self.industry,
            materials=materials,
            **extra,
        )

        if self.provider == "claude":
            out = self._call_claude(prompt)
        elif self.provider == "ollama":
            out = self._call_ollama(prompt)
        else:
            logger.warning("未识别的 model_provider=%r，跳过 LLM 调用。", self.provider)
            return _NO_MODEL_HINT

        # 研究对象跑偏检测：正文里完全没出现标的名 -> 大概率写偏了（如写成了别家公司）
        if out and out != _NO_MODEL_HINT and self.stock_name and self.stock_name not in out:
            logger.warning(
                "LLM 输出里没有出现研究对象「%s」，可能跑偏到了其它公司，请人工核对。",
                self.stock_name,
            )
        return self._postprocess(out)

    def _ensure_claude(self):
        if self._claude_client is not None:
            return self._claude_client
        # 仅在确实要走 Claude 时才查环境变量，避免 ollama 模式下的无谓告警
        api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            return None
        try:
            from anthropic import Anthropic  # 延迟 import，缺包时给好提示
        except ImportError:
            logger.error("未安装 anthropic 包，请 pip install anthropic")
            return None
        self._claude_client = Anthropic(api_key=api_key)
        return self._claude_client

    def _call_claude(self, prompt: str) -> str:
        client = self._ensure_claude()
        if client is None:
            logger.warning("未检测到 ANTHROPIC_API_KEY，跳过 Claude 调用。")
            return _NO_MODEL_HINT
        try:
            resp = client.messages.create(
                model=self.claude_model,
                max_tokens=4000,
                messages=[{"role": "user", "content": prompt}],
            )
            # SDK 返回的是 content blocks
            parts = []
            for blk in resp.content:
                text = getattr(blk, "text", None)
                if text:
                    parts.append(text)
            return "\n".join(parts).strip() or _NO_MODEL_HINT
        except Exception as e:
            logger.exception("Claude 调用失败：%s", e)
            return f"{_NO_MODEL_HINT}\n\n（错误信息：{e}）"

    def _call_ollama(self, prompt: str, json_mode: bool = False) -> str:
        body = {
            "model": self.ollama_model,
            "prompt": prompt,
            "stream": False,
        }
        if json_mode:
            # 强制返回合法 JSON，避免 markdown 包裹 / 自由发挥
            body["format"] = "json"
            # 抽取任务把 temperature 设到 0，减少幻觉
            body["options"] = {"temperature": 0.0}
        try:
            r = requests.post(
                self.ollama_url,
                json=body,
                timeout=600,
                # 强制绕过系统代理：Ollama 只监听 127.0.0.1，若走 HTTP_PROXY
                # （Clash/Surge/V2Ray 等）会被反向代理截走，返回 502。
                proxies={"http": "", "https": ""},
            )
            r.raise_for_status()
            data = r.json()
            return (data.get("response") or "").strip() or _NO_MODEL_HINT
        except Exception as e:
            logger.exception("Ollama 调用失败：%s", e)
            return f"{_NO_MODEL_HINT}\n\n（错误信息：{e}）"
