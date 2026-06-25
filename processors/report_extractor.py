"""研报数据抽取（模块 2）。

把卖方研报按 6 维 schema（产能 / 产品 / 财务 / 设备拉动 / 周期信号 / 卖方判断）
抽成结构化 JSON，再多份研报聚合成 5 张 Markdown 表，落到
`资料摘录/抽取数据/`。

抽取由 LLM 完成（确定性低），聚合与冲突标注由 Python 完成（确定性 100%）。

设计要点：
- LLM 输出必须是 JSON，但小模型经常会包 markdown 或加前言 —— 用容错解析
- 多份研报对同一 (公司, 报告期) 的同一字段，**全部保留并标 ⚠️ 冲突**，不让模型挑
- 没有真实研报样本时（资料摘录里只有 .md/.txt 笔记），写空骨架表 + 说明
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from processors.cleaner import CleanDoc
from processors.summarizer import Summarizer

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


# 容错 JSON 解析：直接 -> markdown 代码块 -> 第一段花括号
def parse_llm_json(text: str) -> Optional[Any]:
    if not text:
        return None
    t = text.strip()
    # 1) 直接 parse
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    # 2) markdown 代码块
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.DOTALL | re.IGNORECASE)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            pass
    # 3) 第一段 { ... } 或 [ ... ]
    m = re.search(r"(\{.*\}|\[.*\])", t, re.DOTALL)
    if m:
        snippet = m.group(0)
        try:
            return json.loads(snippet)
        except json.JSONDecodeError:
            # 最后再尝试把 trailing comma 之类的瑕疵简单清理一下
            snippet2 = re.sub(r",\s*([}\]])", r"\1", snippet)
            try:
                return json.loads(snippet2)
            except json.JSONDecodeError:
                pass
    return None


@dataclass
class ExtractedReport:
    source_file: str
    raw_json: dict = field(default_factory=dict)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.raw_json)


class ReportExtractor:
    """单文件级别的抽取——给一份研报，调 LLM，返回结构化 JSON。"""

    def __init__(self, summarizer: Summarizer):
        self.summarizer = summarizer
        self._prompt_tmpl = (PROMPTS_DIR / "report_extract_prompt.txt").read_text(encoding="utf-8")

    def extract_one(self, doc: CleanDoc) -> ExtractedReport:
        # 复用 summarizer 内部的 LLM 调用 + 截断逻辑
        prompt = self._prompt_tmpl.format(
            stock_name=self.summarizer.stock_name,
            ticker=self.summarizer.ticker,
            industry=self.summarizer.industry,
            source_file=doc.relative_name,
            materials=doc.content[: self.summarizer.max_chunk_chars * 4],
        )

        # provider 选用 —— Ollama 走 JSON 强制模式 + temperature=0
        if self.summarizer.provider == "claude":
            raw = self.summarizer._call_claude(prompt)
        elif self.summarizer.provider == "ollama":
            raw = self.summarizer._call_ollama(prompt, json_mode=True)
        else:
            return ExtractedReport(
                source_file=doc.relative_name,
                error="未配置 LLM provider，跳过抽取",
            )

        parsed = parse_llm_json(raw)
        if parsed is None or not isinstance(parsed, dict):
            return ExtractedReport(
                source_file=doc.relative_name,
                error=f"LLM 返回非 JSON 或无法解析（前 200 字符：{raw[:200]!r}）",
            )
        # 健康检查：返回 JSON 必须至少有一个我们 schema 里的 key，否则视为"模型跑偏自己造字段"
        expected_keys = {"broker", "report_date", "core_thesis", "rating",
                         "companies", "supply", "equipment", "cycle"}
        if not (set(parsed.keys()) & expected_keys):
            return ExtractedReport(
                source_file=doc.relative_name,
                error=f"LLM 返回的 JSON 字段名不符合 schema（实际 keys={list(parsed.keys())}）",
            )
        return ExtractedReport(source_file=doc.relative_name, raw_json=parsed)


# ---------- 聚合：把多份研报的结构化 JSON 汇成五张 Markdown 表 ----------

# 每张表的字段顺序（对齐新版 prompt 的 schema）
SUPPLY_COLS = [
    ("company", "公司"),
    ("period", "报告期"),
    ("medium", "介质"),
    ("spec", "规格/代际"),
    ("monthly_capacity_wan_pcs", "月产能(万片/月)"),
    ("under_construction_wan_pcs", "在建(万片/月)"),
    ("planned_capacity_wan_pcs", "规划(万片/月)"),
    ("utilization_pct", "开工率(%)"),
    ("cumulative_capex_yi", "累计Capex(亿元)"),
]
FINANCIAL_COLS = [
    ("name", "公司"),
    ("ticker", "ticker"),
    ("period", "报告期"),
    ("revenue_yi", "营收(亿元)"),
    ("revenue_yoy_pct", "营收YoY(%)"),
    ("gross_margin_pct", "毛利率(%)"),
    ("net_margin_pct", "净利率(%)"),
    ("inventory_yi", "存货(亿元)"),
    ("contract_liabilities_yi", "合同负债(亿元)"),
    ("operating_cash_flow_yi", "经营现金流(亿元)"),
]
EQUIPMENT_COLS = [
    ("fab", "Fab/IDM"),
    ("period", "报告期"),
    ("total_equipment_orders_yi", "设备订单总额(亿元)"),
    ("domestic_equipment_pct", "国产设备占比(%)"),
    ("metrology_inspection_domestic_pct", "量测国产化率(%)"),
    ("key_metrology_suppliers", "主要量测/检测供应商"),
]
CYCLE_COLS = [
    ("date", "时间"),
    ("medium", "介质"),
    ("spot_price_change_pct", "现货价环比(%)"),
    ("industry_doi_days", "行业DOI(天)"),
    ("trend", "趋势"),
    ("expansion_signal", "扩产信号"),
]
BROKER_COLS = [
    ("broker", "卖方"),
    ("report_date", "研报日期"),
    ("core_thesis", "核心逻辑"),
    ("key_risks", "风险点"),
    ("target_price", "目标价"),
    ("rating", "评级"),
]


def _format_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return " / ".join(str(x) for x in val)
    if isinstance(val, dict):
        return "; ".join(f"{k}: {' / '.join(str(x) for x in v) if isinstance(v, list) else v}" for k, v in val.items())
    return str(val)


def _md_table(rows: List[dict], col_specs: List[Tuple[str, str]], extra_cols: List[str] = None) -> str:
    """rows: 每行包含 schema 字段 + 'source_file' + 'evidence'（可选） + '_conflict' 标记"""
    extra_cols = extra_cols or []
    headers = [name for _, name in col_specs] + extra_cols
    sep = ["---"] * len(headers)
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(sep) + " |"]
    for row in rows:
        cells = [_format_cell(row.get(k)) for k, _ in col_specs]
        for ec in extra_cols:
            cells.append(_format_cell(row.get(ec, "")))
        # 数据冲突的行加 ⚠️ 前缀
        if row.get("_conflict"):
            cells[0] = "⚠️ " + cells[0]
        lines.append("| " + " | ".join(c.replace("|", "／") for c in cells) + " |")
    return "\n".join(lines)


def _add_provenance(rows: List[dict], source_file: str) -> List[dict]:
    """给每一行加上 source_file / evidence 字段。"""
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        r2 = dict(r)
        r2["来源研报"] = source_file
        r2.setdefault("evidence", r2.pop("evidence", ""))
        r2["原文依据"] = r2.pop("evidence", "")
        out.append(r2)
    return out


def _detect_conflicts(
    rows: List[dict],
    key_cols: List[str],
    value_cols: List[str],
) -> List[dict]:
    """同 (key_cols) 组的不同行，如果 value_cols 任一字段不一致，所有相关行标 _conflict=True。"""
    groups = defaultdict(list)
    for r in rows:
        key = tuple(str(r.get(k, "")) for k in key_cols)
        groups[key].append(r)
    for key, group in groups.items():
        if len(group) <= 1:
            continue
        for col in value_cols:
            vals = {str(r.get(col, "")) for r in group if r.get(col) not in (None, "", [])}
            if len(vals) > 1:
                for r in group:
                    r["_conflict"] = True
                break
    return rows


def aggregate_and_write(
    extracted_reports: List[ExtractedReport],
    output_dir: Path,
) -> Dict[str, Path]:
    """把多份研报的 JSON 合并成 5 张 Markdown 表写到 output_dir/。"""
    output_dir.mkdir(parents=True, exist_ok=True)

    supply_rows: List[dict] = []
    financial_rows: List[dict] = []
    equipment_rows: List[dict] = []
    cycle_rows: List[dict] = []
    broker_rows: List[dict] = []

    for er in extracted_reports:
        if not er.ok:
            continue
        j = er.raw_json
        # 顶层字段就是 broker/report_date 等（新 schema）
        broker_name = j.get("broker", "")
        report_date = j.get("report_date", "")

        supply_rows.extend(_add_provenance(j.get("supply") or [], er.source_file))
        financial_rows.extend(_add_provenance(j.get("companies") or [], er.source_file))
        equipment_rows.extend(_add_provenance(j.get("equipment") or [], er.source_file))
        cycle_rows.extend(_add_provenance(j.get("cycle") or [], er.source_file))

        # 卖方判断：从顶层字段直接组装
        if broker_name or j.get("core_thesis"):
            row = {
                "broker": broker_name,
                "report_date": report_date,
                "core_thesis": j.get("core_thesis", ""),
                "key_risks": j.get("key_risks", []),
                "target_price": j.get("target_price", ""),
                "rating": j.get("rating", ""),
                "来源研报": er.source_file,
            }
            broker_rows.append(row)

    # 冲突检测：相同 (公司, 报告期, 介质+规格) 的关键数值字段
    _detect_conflicts(
        supply_rows,
        key_cols=["company", "period", "medium", "spec"],
        value_cols=["monthly_capacity_wan_pcs", "under_construction_wan_pcs", "cumulative_capex_yi"],
    )
    _detect_conflicts(
        financial_rows,
        key_cols=["name", "period"],
        value_cols=["revenue_yi", "gross_margin_pct", "net_margin_pct"],
    )
    _detect_conflicts(
        equipment_rows,
        key_cols=["fab", "period"],
        value_cols=["total_equipment_orders_yi", "domestic_equipment_pct"],
    )

    def _write(filename: str, title: str, col_specs, rows, extra_cols=None):
        path = output_dir / filename
        if rows:
            body = _md_table(rows, col_specs, extra_cols or ["来源研报", "原文依据"])
            count_line = f"> 抽取自 {len({r.get('来源研报', '') for r in rows})} 份研报，共 {len(rows)} 行。带 ⚠️ 的行表示多份研报数据冲突，请人工核对。\n\n"
        else:
            body = "_（暂无数据：往 `资料摘录/手动/` 丢真实研报后再跑 `research` 就会出现内容）_"
            count_line = ""
        content = f"# {title}\n\n{count_line}{body}\n"
        path.write_text(content, encoding="utf-8")
        return path

    written = {
        "supply": _write("IDM_供给数据.md", "IDM / 上市存储设计公司：产能与扩产（维度 A+B）", SUPPLY_COLS, supply_rows),
        "financial": _write("上市公司财务.md", "上市公司财务兑现（维度 C）", FINANCIAL_COLS, financial_rows),
        "equipment": _write("设备材料拉动.md", "设备与材料拉动 —— 精测视角核心（维度 D）", EQUIPMENT_COLS, equipment_rows),
        "cycle": _write("行业周期信号.md", "行业周期信号（维度 E）", CYCLE_COLS, cycle_rows),
        "broker": _write("卖方判断.md", "卖方观点汇总（维度 F）", BROKER_COLS, broker_rows, extra_cols=["来源研报"]),
    }

    return written


# ---------- 主入口 ----------

# 判定一篇资料是否"看起来像研报"的关键词（避免对公告/财报片段也调 LLM 抽取）
_REPORT_HINT_KWS = [
    "报告期", "投资评级", "买入", "增持", "中性", "目标价",
    "盈利预测", "调研纪要", "调研报告", "深度报告", "行业研究",
    "首次覆盖", "维持", "上调", "下调",
    "中信证券", "中金", "国信证券", "海通证券", "招商证券", "广发证券",
    "国泰君安", "申万宏源", "民生证券", "天风证券", "兴业证券",
]


def _looks_like_report(doc: CleanDoc) -> bool:
    txt = doc.content
    # 长度低于一定阈值的，多半是新闻片段或短摘录，不是研报
    if len(txt) < 1500:
        return False
    return any(kw in txt for kw in _REPORT_HINT_KWS)


def extract_all(
    docs: List[CleanDoc],
    summarizer: Summarizer,
    output_dir: Path,
    skip_llm: bool = False,
) -> Dict[str, Any]:
    """主入口：从清洗后的资料里筛出研报，逐个抽取，聚合写盘。"""
    output_dir.mkdir(parents=True, exist_ok=True)

    if skip_llm:
        logger.info("--skip-llm：写出空骨架表（不调 LLM）。")
        aggregate_and_write([], output_dir)
        return {"reports_processed": 0, "errors": [], "skipped": True}

    candidates = [d for d in docs if _looks_like_report(d)]
    if not candidates:
        logger.info("没有识别到研报样本（按关键词判断）。写出空骨架表。")
        aggregate_and_write([], output_dir)
        return {"reports_processed": 0, "errors": [], "skipped": False}

    logger.info("识别到 %d 份疑似研报，开始 LLM 抽取 ...", len(candidates))
    extractor = ReportExtractor(summarizer)
    results: List[ExtractedReport] = []
    errors: List[str] = []
    for d in candidates:
        logger.info("抽取：%s", d.relative_name)
        r = extractor.extract_one(d)
        if not r.ok:
            errors.append(f"{d.relative_name}: {r.error}")
            logger.warning("抽取失败：%s -> %s", d.relative_name, r.error)
        results.append(r)

    aggregate_and_write(results, output_dir)
    logger.info("研报抽取完成：成功 %d / 失败 %d", sum(1 for r in results if r.ok), len(errors))
    return {"reports_processed": len(results), "errors": errors, "skipped": False}
