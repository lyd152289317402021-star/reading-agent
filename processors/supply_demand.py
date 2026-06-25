"""供需测算（模块 3）—— 纯 Python 确定性计算。

输入：模块 2 写出的 5 张 Markdown 表（资料摘录/抽取数据/）
输出：Agent输出/07-供需测算.md（每个数字都标注来源 + 公式）

【设计原则】
- LLM 不参与"算"，只把数据搬到表里。
- 公式都是 Python 函数，输入→输出确定性 100%，可复现。
- 假设系数（如"单位产能投资"）走 config.yaml，让用户随时调。
- 输入缺数据时给出"待补充"，不准外推、不准编造。

【V1 公式集】
1. capex_path_capacity      累计 Capex / 单位产能投资 = 估算增量产能
2. doi_days                  库存(亿元) / 月销售(亿元) × 30 = 库存天数（粗）
3. supply_demand_ratio       供给增速 / 需求增速
4. equipment_to_fab          设备订单 × 系数 = 推算 fab 扩产规模
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ============ 公式部分 ============

@dataclass
class FormulaResult:
    value: Optional[float]
    formula: str            # 公式文本，可直接写进 markdown
    inputs: Dict[str, Any]  # 输入数据，用于追溯
    note: str = ""          # 备注或"数据不足"原因

    def is_valid(self) -> bool:
        return self.value is not None


def capex_path_capacity(cumulative_capex_yi: Optional[float],
                        unit_investment_yi_per_wan: float) -> FormulaResult:
    """CAPEX 法：累计 Capex(亿元) / 单位产能投资(亿元/万片) = 增量产能(万片/月)。"""
    inputs = {"cumulative_capex_yi": cumulative_capex_yi,
              "unit_investment_yi_per_wan": unit_investment_yi_per_wan}
    if cumulative_capex_yi is None or unit_investment_yi_per_wan in (None, 0):
        return FormulaResult(None, "累计Capex / 单位产能投资", inputs, "缺累计 Capex 数据")
    val = round(cumulative_capex_yi / unit_investment_yi_per_wan, 1)
    return FormulaResult(
        value=val,
        formula=f"{cumulative_capex_yi} 亿元 / {unit_investment_yi_per_wan} 亿元/万片",
        inputs=inputs,
    )


def doi_days(inventory_yi: Optional[float], revenue_yi_quarterly: Optional[float]) -> FormulaResult:
    """库存天数 = 存货(亿元) / (季度营收/90 = 日均销售) ≈ 存货/季度营收 × 90。"""
    inputs = {"inventory_yi": inventory_yi, "revenue_yi_quarterly": revenue_yi_quarterly}
    if inventory_yi is None or not revenue_yi_quarterly:
        return FormulaResult(None, "存货 / (季度营收/90)", inputs, "缺存货或营收数据")
    val = round(inventory_yi / revenue_yi_quarterly * 90, 1)
    return FormulaResult(
        value=val,
        formula=f"{inventory_yi} 亿元 / ({revenue_yi_quarterly} 亿元 / 90 天)",
        inputs=inputs,
    )


def supply_demand_ratio(supply_growth_pct: Optional[float],
                        demand_growth_pct: Optional[float]) -> FormulaResult:
    """供需平衡度 = 供给增速 / 需求增速。>1.0 说明供给过剩，<1.0 说明供给紧张。"""
    inputs = {"supply_growth_pct": supply_growth_pct, "demand_growth_pct": demand_growth_pct}
    if supply_growth_pct is None or not demand_growth_pct:
        return FormulaResult(None, "供给增速 / 需求增速", inputs, "缺增速数据")
    val = round(supply_growth_pct / demand_growth_pct, 2)
    judgment = "供给过剩" if val > 1.1 else ("供给紧张" if val < 0.9 else "基本平衡")
    return FormulaResult(
        value=val,
        formula=f"{supply_growth_pct}% / {demand_growth_pct}% = {val} ({judgment})",
        inputs=inputs,
    )


def equipment_to_fab(equipment_orders_yi: Optional[float],
                     ratio: float) -> FormulaResult:
    """设备订单反推 fab 扩产 = 设备订单(亿元) × ratio。
    ratio 是 fab 总投资中设备占比的倒数（一般 fab 投资中设备占 50-70%）。"""
    inputs = {"equipment_orders_yi": equipment_orders_yi, "fab_total_to_equipment_ratio": ratio}
    if equipment_orders_yi is None or not ratio:
        return FormulaResult(None, "设备订单 × fab 总投资/设备 比", inputs, "缺设备订单数据")
    val = round(equipment_orders_yi * ratio, 1)
    return FormulaResult(
        value=val,
        formula=f"{equipment_orders_yi} 亿元 × {ratio}",
        inputs=inputs,
    )


# ============ Markdown 表解析（从模块 2 的输出读回数据） ============

# 数字提取：可能含逗号、小数点、亿元等单位，取 [0-9.] 部分
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _parse_number(s: str) -> Optional[float]:
    if not s or s == "" or s.startswith("⚠️"):
        return None
    m = _NUMBER_RE.search(str(s).replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def parse_md_table(md_path: Path) -> List[dict]:
    """简易 Markdown 表格解析。表头第一行用于列名。"""
    if not md_path.exists():
        return []
    text = md_path.read_text(encoding="utf-8")
    # 找到第一个表格块
    lines = [ln for ln in text.splitlines() if ln.strip().startswith("|")]
    if len(lines) < 2:
        return []
    headers = [c.strip() for c in lines[0].strip("|").split("|")]
    rows = []
    for ln in lines[2:]:  # 跳过表头和分隔线
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if len(cells) != len(headers):
            continue
        row = dict(zip(headers, cells))
        rows.append(row)
    return rows


# ============ 主入口 ============

def calc_supply_demand(
    extract_dir: Path,
    output_path: Path,
    assumptions: Dict[str, float],
) -> bool:
    """从模块 2 的抽取数据读数据，跑公式，写到 output_path。

    返回 True 表示有有效计算结果，False 表示无数据（写出占位说明）。
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    supply_rows = parse_md_table(extract_dir / "IDM_供给数据.md")
    financial_rows = parse_md_table(extract_dir / "上市公司财务.md")
    equipment_rows = parse_md_table(extract_dir / "设备材料拉动.md")
    cycle_rows = parse_md_table(extract_dir / "行业周期信号.md")

    unit_invest = float(assumptions.get("unit_investment_yi_per_wan", 8.0))
    fab_ratio = float(assumptions.get("fab_total_to_equipment_ratio", 1.5))

    sections: List[str] = []
    sections.append(f"# 供需测算（模块 3 输出）\n")
    sections.append(
        "> 全部数字由 Python 确定性公式算出，**LLM 不参与计算**。\n"
        "> 每个数字标注来源行 + 公式，可逐个核对。\n"
        "> 假设系数来自 `config.yaml` 的 `supply_demand` 段。\n"
    )

    sections.append("\n## 假设系数（来自 config.yaml）\n")
    sections.append(
        f"- 单位产能投资：**{unit_invest}** 亿元/万片（DRAM 12 寸约 5-10，NAND 略低，按你研究的代际调）\n"
        f"- fab 总投资 / 设备订单 = **{fab_ratio}**（设备占 fab 总投资约 60-70%，倒数 1.4-1.7）\n"
    )

    # ---- 1. CAPEX 法：估算增量产能 ----
    sections.append("\n## 1. CAPEX 法：估算各 IDM 增量产能\n")
    sections.append("| 公司 | 报告期 | 介质 | 累计Capex | 估算总产能(万片/月) | 公式 | 来源行 |")
    sections.append("|---|---|---|---|---|---|---|")
    any_supply = False
    for r in supply_rows:
        capex = _parse_number(r.get("累计Capex(亿元)", ""))
        res = capex_path_capacity(capex, unit_invest)
        if res.is_valid():
            any_supply = True
            sections.append(
                f"| {r.get('公司','')} | {r.get('报告期','')} | {r.get('介质','')} "
                f"| {r.get('累计Capex(亿元)','')} | **{res.value}** | {res.formula} | {r.get('来源研报','')} |"
            )
    if not any_supply:
        sections.append("| _无数据_ | | | | | | |")

    # ---- 2. 库存天数 ----
    sections.append("\n## 2. 库存天数（DOI）— 上市公司\n")
    sections.append("| 公司 | 报告期 | 存货 | 营收 | DOI(天) | 公式 | 来源行 |")
    sections.append("|---|---|---|---|---|---|---|")
    any_fin = False
    for r in financial_rows:
        inv = _parse_number(r.get("存货(亿元)", ""))
        rev = _parse_number(r.get("营收(亿元)", ""))
        res = doi_days(inv, rev)
        if res.is_valid():
            any_fin = True
            sections.append(
                f"| {r.get('公司','')} | {r.get('报告期','')} | {r.get('存货(亿元)','')} "
                f"| {r.get('营收(亿元)','')} | **{res.value}** | {res.formula} | {r.get('来源研报','')} |"
            )
    if not any_fin:
        sections.append("| _无数据_ | | | | | | |")

    # ---- 3. 设备订单反推 fab 扩产规模 ----
    sections.append("\n## 3. 设备订单反推 fab 投资规模\n")
    sections.append("| Fab/IDM | 报告期 | 设备订单 | 推算 fab 总投资(亿元) | 国产化率 | 公式 | 来源行 |")
    sections.append("|---|---|---|---|---|---|---|")
    any_eq = False
    for r in equipment_rows:
        eq = _parse_number(r.get("设备订单总额(亿元)", ""))
        res = equipment_to_fab(eq, fab_ratio)
        if res.is_valid():
            any_eq = True
            sections.append(
                f"| {r.get('Fab/IDM','')} | {r.get('报告期','')} | {r.get('设备订单总额(亿元)','')} "
                f"| **{res.value}** | {r.get('国产设备占比(%)','')}% | {res.formula} | {r.get('来源研报','')} |"
            )
    if not any_eq:
        sections.append("| _无数据_ | | | | | | |")

    # ---- 4. 周期信号速览（不算，仅汇总） ----
    sections.append("\n## 4. 行业周期信号速览（来自研报抽取）\n")
    if cycle_rows:
        sections.append("| 时间 | 介质 | 现货价环比 | 行业 DOI | 趋势 | 扩产信号 | 来源 |")
        sections.append("|---|---|---|---|---|---|---|")
        for r in cycle_rows:
            sections.append(
                f"| {r.get('时间','')} | {r.get('介质','')} | {r.get('现货价环比(%)','')}% "
                f"| {r.get('行业DOI(天)','')} 天 | {r.get('趋势','')} | {r.get('扩产信号','')} | {r.get('来源研报','')} |"
            )
    else:
        sections.append("_无数据_")

    # ---- 5. 整体提示 ----
    sections.append("\n## 5. 使用提示\n")
    sections.append(
        "- 这些数字是**机械计算**，不是结论。例如「估算总产能 155 万片/月」只是 Capex 除以你给的单位投资系数，"
        "现实里某 IDM 可能买的是更先进节点（单位投资偏高），数字会高估。**调假设系数前先看看研报里有没有更直接的产能数字**。\n"
        "- 同一行带 ⚠️ 表示数据来源研报间互相冲突，已在【模块 2 输出表】里标出，这里直接跳过没计算。\n"
        "- 想加新公式？在 `processors/supply_demand.py` 里加函数，再在本文件对应章节调用。\n"
    )

    has_data = any_supply or any_fin or any_eq or bool(cycle_rows)
    if not has_data:
        sections.append("\n---\n\n## ⏳ 暂无可用数据\n\n")
        sections.append(
            "本文件为占位输出。模块 2 还没抽到结构化数据 —— 往 `资料摘录/手动/` 丢真实研报，"
            "跑一次 `research`（带 LLM），模块 2 会先抽取数据落到 `资料摘录/抽取数据/`，"
            "然后模块 3 就会有数据可算了。\n"
        )

    output_path.write_text("\n".join(sections) + "\n", encoding="utf-8")
    logger.info("供需测算写入：%s", output_path)
    return has_data
