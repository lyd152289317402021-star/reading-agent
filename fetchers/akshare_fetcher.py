"""akshare 财务数据抓取。

合规边界：
- akshare 是开源 Python 库（pip install akshare）
- 数据源来自巨潮 / 新浪 / 东财等公开网页接口
- 完全免费、合规、不需要任何账号

设计：
- 每家 A 股公司拉**最近 N 个报告期**的关键财务数据
- 落到 资料摘录/财务自动/<ticker>-<名称>.md，结构化 Markdown 表
- 一份文件覆盖一家公司多个报告期，便于 LLM 看时间序列
- 失败容忍：单家失败跳过，不阻塞其它

未来路径：Wind Python API 权限通了后，把 backend 切到 wind_fetcher 即可，
输出文件路径和格式保持一致。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# akshare 在 import 时会做一些 sslcheck，延迟 import 避免无依赖时 fetcher 模块崩
_ak = None


def _ensure_akshare():
    global _ak
    if _ak is not None:
        return _ak
    try:
        import akshare as ak
        _ak = ak
        return _ak
    except ImportError:
        logger.error("未安装 akshare。运行：.venv/bin/python -m pip install akshare")
        return None


# 关键科目（按时间序列拉，留时间序列在表里）
KEY_INDICATORS = [
    "报告期", "营业总收入", "营业总收入同比增长率",
    "净利润", "净利润同比增长率", "扣非净利润",
    "销售毛利率", "销售净利率", "净资产收益率",
    "每股经营现金流", "应收账款周转天数", "存货周转天数",
    "资产负债率",
]


def _format_value(v) -> str:
    """统一格式化：False/None 显示为「-」，数字保留原文。"""
    if v is None or v is False or v == "False" or v == "":
        return "—"
    return str(v)


def fetch_one_company(ticker: str, name: str, periods: int = 12) -> Optional[str]:
    """拉一家公司的最近 N 个报告期数据，返回 Markdown 表。"""
    ak = _ensure_akshare()
    if ak is None:
        return None

    try:
        df = ak.stock_financial_abstract_ths(symbol=ticker, indicator="按报告期")
    except Exception as e:
        logger.warning("akshare 拉 %s(%s) 财务摘要失败：%s", name, ticker, e)
        return None

    if df is None or df.empty:
        logger.warning("akshare 返回 %s(%s) 空数据", name, ticker)
        return None

    # 取最近 N 个报告期（按报告期倒序）
    df = df.sort_values("报告期", ascending=False).head(periods)
    df = df.iloc[::-1]  # 倒回时间正序，方便看变化

    # 只保留关键列（部分列可能缺失，按交集）
    cols = [c for c in KEY_INDICATORS if c in df.columns]
    df = df[cols]

    # 拼 Markdown 表
    lines = [
        f"# {name}（{ticker}）—— 财务摘要",
        "",
        f"> 数据来源：akshare（公开页面，巨潮/新浪/东财）。最近 {len(df)} 个报告期。",
        f"> 抽取时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]

    # 表头
    lines.append("| " + " | ".join(cols) + " |")
    lines.append("| " + " | ".join(["---"] * len(cols)) + " |")
    for _, row in df.iterrows():
        cells = [_format_value(row[c]).replace("|", "／") for c in cols]
        lines.append("| " + " | ".join(cells) + " |")

    lines.append("")
    lines.append("**说明**：「—」表示该报告期未披露该科目（例如季报只披露主要科目，年报才有完整数据）。")
    lines.append("数字直接从公开公告抽取，**Agent 不参与编算**。需要更早的报告期，请到巨潮原文查询。")
    return "\n".join(lines)


def fetch_all_financials(
    cfg: dict,
    vault_root: Path,
    source_folder: str,
) -> dict:
    """主入口：读 config.financial_data，给配置的每家公司拉一份财务表。"""
    fin_cfg = cfg.get("financial_data") or {}
    if not fin_cfg.get("enabled", False):
        logger.info("config.financial_data.enabled=false，跳过财务抓取。")
        return {}

    output_subdir = fin_cfg.get("output_subdir", "财务自动")
    periods = int(fin_cfg.get("periods", 12))
    request_gap_sec = float(fin_cfg.get("request_gap_sec", 1.0))
    companies = fin_cfg.get("companies") or []
    if not companies:
        logger.warning("config.financial_data.companies 为空，跳过。")
        return {}

    dest_dir = (
        Path(vault_root).expanduser().resolve()
        / source_folder
        / output_subdir
    )
    dest_dir.mkdir(parents=True, exist_ok=True)

    stats: Dict[str, dict] = {}
    success = 0
    for c in companies:
        ticker = str(c.get("code", "")).strip()
        name = c.get("name", "")
        if not ticker:
            continue
        time.sleep(request_gap_sec)
        md = fetch_one_company(ticker, name, periods=periods)
        if md is None:
            stats[ticker] = {"name": name, "ok": False}
            continue
        try:
            (dest_dir / f"{ticker}-{name}.md").write_text(md, encoding="utf-8")
            stats[ticker] = {"name": name, "ok": True}
            success += 1
            logger.info("[财务] %s(%s)：已写入", name, ticker)
        except OSError as e:
            logger.warning("写财务文件失败 %s：%s", ticker, e)
            stats[ticker] = {"name": name, "ok": False}

    logger.info("财务数据抓取完成：%d/%d 成功 -> %s", success, len(companies), dest_dir)
    return stats
