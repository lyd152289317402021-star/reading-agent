"""资料分类。

策略：
- 默认用关键词打分（零依赖、零成本、可在无 LLM 时跑通）。
- 后续如果开启 use_llm_classify，再用 LLM 对「待判断资料」二次分类。

八大类目：
- 公司基本面 / 行业逻辑 / 存储周期 / 客户 CAPEX /
  财务兑现 / 估值逻辑 / 风险因素 / 待判断资料
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List

from processors.cleaner import CleanDoc

logger = logging.getLogger(__name__)


CATEGORIES = [
    "公司基本面",
    "行业逻辑",
    "存储周期",
    "客户CAPEX",
    "财务兑现",
    "估值逻辑",
    "风险因素",
    "待判断资料",
]


# 每个类目的关键词。命中越多得分越高。
# 故意写得偏「投研词典」，避免泛泛。
KEYWORDS: Dict[str, List[str]] = {
    "公司基本面": [
        "主营业务", "产品结构", "客户", "订单", "产能", "技术路线",
        "管理层", "股权", "管理团队", "实控人", "员工", "研发人员",
        "精测", "OLED", "前道", "后道", "膜厚", "AOI", "Inspection",
    ],
    "行业逻辑": [
        "行业空间", "市场规模", "竞争格局", "国产替代", "进口替代",
        "渗透率", "份额", "周期", "景气", "需求", "供给", "产业链",
        "半导体设备", "检测设备", "测试设备", "晶圆厂",
    ],
    "存储周期": [
        "存储", "DRAM", "NAND", "HBM", "美光", "海力士", "三星",
        "颗粒", "Wafer", "晶圆", "价格", "现货价", "合约价", "库存",
        "稼动率", "扩产", "去库存", "周期反转",
    ],
    "客户CAPEX": [
        "CAPEX", "资本开支", "扩产", "投产", "新厂", "fab", "产线",
        "招标", "中标", "设备采购", "Capex", "资本支出",
    ],
    "财务兑现": [
        "营收", "收入", "净利润", "毛利率", "净利率", "ROE", "现金流",
        "应收账款", "存货", "合同负债", "预收", "在手订单", "业绩预告",
        "季报", "半年报", "年报", "扣非",
    ],
    "估值逻辑": [
        "估值", "PE", "PB", "PS", "EV/EBITDA", "目标价", "市盈率",
        "市净率", "DCF", "可比公司", "估值切换", "估值修复",
    ],
    "风险因素": [
        "风险", "下行", "不及预期", "诉讼", "违规", "处罚",
        "应收风险", "商誉减值", "解禁", "限售", "客户集中",
        "技术替代", "出口管制", "禁令", "制裁",
    ],
}


@dataclass
class ClassifiedDoc:
    doc: CleanDoc
    primary: str                       # 主类目
    scores: Dict[str, int] = field(default_factory=dict)


def _score(text: str) -> Dict[str, int]:
    """按关键词命中次数打分。文本做小写后简单匹配。"""
    t = text  # 中文不做 lowercase，英文关键词用 in 即可
    t_lower = text.lower()
    scores: Dict[str, int] = {c: 0 for c in CATEGORIES if c != "待判断资料"}
    for cat, kws in KEYWORDS.items():
        for kw in kws:
            if not kw:
                continue
            # 英文关键词大小写不敏感；中文关键词按原样
            if kw.isascii():
                scores[cat] += t_lower.count(kw.lower())
            else:
                scores[cat] += t.count(kw)
    return scores


def classify_all(docs: List[CleanDoc]) -> List[ClassifiedDoc]:
    out: List[ClassifiedDoc] = []
    bucket = defaultdict(int)
    for d in docs:
        scores = _score(d.content)
        # 找最高分；若全 0 则归到「待判断资料」
        primary = max(scores, key=lambda k: scores[k])
        if scores[primary] == 0:
            primary = "待判断资料"
        out.append(ClassifiedDoc(doc=d, primary=primary, scores=scores))
        bucket[primary] += 1

    for cat in CATEGORIES:
        logger.info("分类结果：%s -> %d 篇", cat, bucket.get(cat, 0))
    return out
