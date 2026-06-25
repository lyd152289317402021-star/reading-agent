"""投研备考阅读助理 Agent —— 主入口。

用法：
    python run_agent.py
    python run_agent.py --stock 精测电子
    python run_agent.py --config ./config.yaml --skip-llm
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List

import yaml
from dotenv import load_dotenv

from fetchers.akshare_fetcher import fetch_all_financials
from fetchers.cninfo_fetcher import fetch_all_announcements
from fetchers.news_fetcher import fetch_all_news
from loaders.obsidian_loader import ObsidianLoader
from processors.classifier import CATEGORIES, ClassifiedDoc, classify_all
from processors.cleaner import CleanDoc, clean_all
from processors.report_extractor import extract_all as extract_reports
from processors.summarizer import Summarizer
from processors.supply_demand import calc_supply_demand
from writers.local_writer import LocalWriter
from writers.obsidian_api_writer import ObsidianApiWriter


ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "data" / "logs"

# 类目 -> 输出文件名（00 走专门的一页纸 prompt；其它走通用 section）
CATEGORY_TO_FILE: Dict[str, str] = {
    "行业逻辑": "01-行业逻辑.md",
    "存储周期": "02-存储周期.md",
    "客户CAPEX": "03-客户CAPEX.md",
    "财务兑现": "04-财务兑现.md",
    "估值逻辑": "05-估值风险.md",       # 估值与风险合并在 05
    "风险因素": "05-估值风险.md",
    # 「公司基本面」与「待判断资料」由「一页纸」整体消化
}


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logfile = LOG_DIR / f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(logfile, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def load_config(path: Path) -> dict:
    if not path.exists():
        print(f"[错误] 找不到配置文件：{path}", file=sys.stderr)
        sys.exit(2)
    with path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if not isinstance(cfg, dict):
        print("[错误] config.yaml 顶层必须是字典。", file=sys.stderr)
        sys.exit(2)
    return cfg


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="投研备考阅读助理 Agent")
    p.add_argument("--config", default=str(ROOT / "config.yaml"), help="配置文件路径")
    p.add_argument("--stock", default=None, help="覆盖 config 中的股票名")
    p.add_argument(
        "--skip-llm",
        action="store_true",
        help="跳过 LLM 调用，仅做读取/清洗/分类，便于排错",
    )
    p.add_argument(
        "--no-daily",
        action="store_true",
        help="不生成每日更新笔记",
    )
    p.add_argument(
        "--no-announcements",
        action="store_true",
        help="跳过公告抓取（默认会按 config.announcements 跑）",
    )
    p.add_argument(
        "--no-news",
        action="store_true",
        help="跳过新闻 RSS 抓取（默认会按 config.news 跑）",
    )
    p.add_argument(
        "--only-fetch",
        action="store_true",
        help="只抓公告，不跑后续 LLM 流程，用于排错",
    )
    return p.parse_args()


def docs_of(classified: List[ClassifiedDoc], category: str) -> List[CleanDoc]:
    return [c.doc for c in classified if c.primary == category]


def doc_kind(doc: CleanDoc) -> str:
    """按 relative_name 路径前缀判断资料类型。

    - stock：标的专项资料（手动/标的/ 下，或没分子目录的旧布局兜底）
    - industry：行业研报（手动/行业/ 下）
    - announcement：自动抓的公告（公告自动/ 下）
    - news：自动抓的新闻（新闻自动/ 下）
    """
    rel = doc.relative_name
    if rel.startswith("手动/标的/"):
        return "stock"
    if rel.startswith("手动/行业/"):
        return "industry"
    if rel.startswith("公告自动"):
        return "announcement"
    if rel.startswith("新闻自动"):
        return "news"
    if rel.startswith("财务自动"):
        return "financial"
    # 兜底：用户没分子目录时，手动/ 下任何东西按"标的"对待（向后兼容）
    if rel.startswith("手动/"):
        return "stock"
    return "stock"


def docs_for_section(
    classified: List[ClassifiedDoc],
    section_keywords: List[str],
    primary_category: str = None,
    stock_name: str = "",
    allow_kinds: List[str] = None,
) -> List[CleanDoc]:
    """章节级资料筛选：返回与本章节高度相关的资料。

    allow_kinds: 允许喂进本章节的资料类型（stock/industry/announcement），
                  None 表示全允许。
    """
    if allow_kinds is None:
        allow_kinds = ["stock", "industry", "announcement"]

    seen_paths = set()
    out: List[CleanDoc] = []

    def _add(doc):
        if doc.relative_name in seen_paths:
            return
        if doc_kind(doc) not in allow_kinds:
            return
        seen_paths.add(doc.relative_name)
        out.append(doc)

    # 1) 分类器直接命中的
    if primary_category:
        for c in classified:
            if c.primary == primary_category:
                _add(c.doc)

    # 2) 含 section_keywords 任一 + 含 stock_name 的
    for c in classified:
        text = c.doc.content
        text_lower = text.lower()
        hit_section = any(
            (kw.lower() in text_lower if kw.isascii() else kw in text)
            for kw in section_keywords
        )
        hit_stock = (stock_name in text) if stock_name else True
        if hit_section and hit_stock:
            _add(c.doc)

    # 3) 兜底：含 stock_name 且 kind 允许的资料
    if not out and stock_name:
        for c in classified:
            if stock_name in c.doc.content:
                _add(c.doc)

    return out


# 每日更新的「上游信号」关键词：其它公司的资料只有命中这些，才算对标的有意义；
# 否则（如某同行「完成工商变更登记 / 董事变更 / 审计报告」）属于噪声，剔除掉，
# 避免当天材料被这类无关公告带跑偏 + 把每日更新写成别家公司的研报。
DAILY_SIGNAL_KWS: List[str] = [
    "存储", "DRAM", "NAND", "HBM", "Flash", "SSD", "颗粒",
    "现货价", "合约价", "库存", "稼动率",
    "CAPEX", "Capex", "资本开支", "资本支出", "扩产", "投产", "新厂", "fab", "产线",
    "招标", "中标", "设备", "订单",
    "量测", "检测", "量检测", "国产替代", "国产化", "业绩", "营收", "净利润",
]


def filter_daily_relevant(docs: List[CleanDoc], stock_name: str) -> List[CleanDoc]:
    """每日更新只保留：提到标的 / 含上游信号关键词 的资料。

    财务自动表每次运行都会重写（mtime 永远是最新），不做处理会每天重复刷屏，
    且它属于「快照」而非「当日变化」，这里直接排除（6 份长期笔记仍会消化它）。
    """
    out: List[CleanDoc] = []
    for d in docs:
        if d.relative_name.startswith("财务自动"):
            continue
        txt = d.content
        if stock_name and stock_name in txt:
            out.append(d)
            continue
        low = txt.lower()
        if any((k.lower() in low) if k.isascii() else (k in txt) for k in DAILY_SIGNAL_KWS):
            out.append(d)
    return out


def write_output(
    use_api: bool,
    api_writer: ObsidianApiWriter,
    local_writer: LocalWriter,
    filename: str,
    content: str,
) -> None:
    """主写入路径：优先 API，失败回落到本地。"""
    if use_api and api_writer.is_configured():
        ok = api_writer.write(filename, content)
        if ok:
            return
        logging.warning("Obsidian API 写入失败，回落到本地写入：%s", filename)
    local_writer.write(filename, content)


def main() -> int:
    setup_logging()
    load_dotenv(dotenv_path=ROOT / ".env", override=False)

    args = parse_args()
    cfg = load_config(Path(args.config))

    stock_name = args.stock or cfg.get("stock_name") or "未命名标的"
    ticker = cfg.get("ticker", "")
    industry = cfg.get("industry", "")
    vault_path = cfg.get("obsidian_vault_path", "")
    source_folder = cfg.get("source_folder", "")
    output_folder = cfg.get("output_folder", "")
    use_api = bool(cfg.get("use_obsidian_api", False))
    api_url = cfg.get("obsidian_api_url", os.getenv("OBSIDIAN_API_URL", ""))
    provider = (cfg.get("model_provider") or "").lower()
    # 嵌套配置：claude.model / ollama.{model,url}
    claude_cfg = cfg.get("claude") or {}
    ollama_cfg = cfg.get("ollama") or {}
    claude_model = claude_cfg.get("model", "claude-opus-4-7")
    ollama_model = ollama_cfg.get("model", "qwen2.5:3b")
    ollama_url = ollama_cfg.get("url")  # 可为空，summarizer 会回退到 .env / 默认值
    max_chunk_chars = int(cfg.get("max_chunk_chars", 6000))
    max_doc_chars = int(cfg.get("max_doc_chars", 25000))
    generate_daily = bool(cfg.get("generate_daily_update", True)) and not args.no_daily

    logging.info("研究对象：%s（%s，%s）", stock_name, ticker, industry)
    logging.info("Vault：%s", vault_path)
    logging.info("资料子目录：%s", source_folder)
    logging.info("输出目录：%s", output_folder)
    if provider == "claude":
        logging.info("模型：provider=claude, model=%s", claude_model)
        if not os.getenv("ANTHROPIC_API_KEY", "").strip() and not args.skip_llm:
            logging.warning(
                "未检测到 ANTHROPIC_API_KEY，Claude 调用会失败并写入占位内容。"
                "可改用 ollama，或加 --skip-llm 先跑通管道。"
            )
    elif provider == "ollama":
        logging.info("模型：provider=ollama, model=%s, url=%s",
                     ollama_model, ollama_url or "(默认 .env / localhost:11434)")
    else:
        logging.warning("model_provider=%r 未识别，将跳过 LLM 调用。", provider)

    # ---- 0. 公告抓取（如果启用） ----
    cache_dir = ROOT / "data" / "cache"
    ann_enabled = bool((cfg.get("announcements") or {}).get("enabled", False))
    if ann_enabled and not args.no_announcements:
        logging.info("开始抓取公告 ...")
        try:
            fetch_all_announcements(
                cfg=cfg,
                vault_root=Path(vault_path),
                source_folder=source_folder,
                cache_dir=cache_dir,
            )
        except Exception as e:
            logging.exception("公告抓取异常（不阻塞后续流程）：%s", e)

    # ---- 0.5 新闻 RSS 抓取（覆盖未上市公司） ----
    news_enabled = bool((cfg.get("news") or {}).get("enabled", False))
    if news_enabled and not args.no_news:
        logging.info("开始抓取新闻（Google News RSS）...")
        try:
            fetch_all_news(
                cfg=cfg,
                vault_root=Path(vault_path),
                source_folder=source_folder,
                cache_dir=cache_dir,
            )
        except Exception as e:
            logging.exception("新闻抓取异常（不阻塞后续流程）：%s", e)

    # ---- 0.7 财务数据抓取（akshare，未来切 WindPy） ----
    fin_enabled = bool((cfg.get("financial_data") or {}).get("enabled", False))
    if fin_enabled:
        logging.info("开始抓取财务数据 ...")
        try:
            fetch_all_financials(
                cfg=cfg,
                vault_root=Path(vault_path),
                source_folder=source_folder,
            )
        except Exception as e:
            logging.exception("财务数据抓取异常（不阻塞后续）：%s", e)

    if args.only_fetch:
        logging.info("--only-fetch：跳过后续 LLM 流程。")
        return 0

    # ---- 1. 读取 ----
    loader = ObsidianLoader(vault_path=vault_path, source_folder=source_folder)
    err = loader.validate()
    if err:
        logging.error(err)
        print(f"[错误] {err}", file=sys.stderr)
        return 1

    raw_docs = loader.load_all()
    if not raw_docs:
        logging.warning("没有读到任何资料，仍会生成空骨架笔记便于排错。")

    # ---- 2. 清洗 ----
    clean_docs = clean_all(raw_docs)

    # ---- 3. 分类 ----
    classified = classify_all(clean_docs)

    # ---- 4. LLM 摘要 ----
    summarizer = Summarizer(
        provider=provider,
        stock_name=stock_name,
        ticker=ticker,
        industry=industry,
        claude_model=claude_model,
        ollama_model=ollama_model,
        ollama_url=ollama_url,
        max_chunk_chars=max_chunk_chars,
        max_doc_chars=max_doc_chars,
    )

    # 当 --skip-llm，统一返回占位字符串，便于排查管道
    def _maybe_llm(call):
        if args.skip_llm:
            return "（已用 --skip-llm 跳过 LLM 调用，仅用于管道排错。）"
        return call()

    # ---- 4.5 研报抽取（模块 2）+ 供需测算（模块 3） ----
    extract_cfg = cfg.get("report_extract") or {}
    if extract_cfg.get("enabled", False):
        extract_dir = (
            Path(vault_path).expanduser().resolve()
            / source_folder
            / extract_cfg.get("output_subdir", "抽取数据")
        )
        try:
            extract_reports(
                docs=clean_docs,
                summarizer=summarizer,
                output_dir=extract_dir,
                skip_llm=args.skip_llm,
            )
        except Exception as e:
            logging.exception("研报抽取异常（不阻塞后续）：%s", e)

    sd_cfg = cfg.get("supply_demand") or {}
    if sd_cfg.get("enabled", False):
        sd_filename = sd_cfg.get("output_filename", "07-供需测算.md")
        sd_output_path = (
            Path(vault_path).expanduser().resolve()
            / output_folder
            / sd_filename
        )
        sd_extract_dir = (
            Path(vault_path).expanduser().resolve()
            / source_folder
            / (extract_cfg.get("output_subdir", "抽取数据"))
        )
        try:
            calc_supply_demand(
                extract_dir=sd_extract_dir,
                output_path=sd_output_path,
                assumptions={
                    "unit_investment_yi_per_wan": sd_cfg.get("unit_investment_yi_per_wan", 8.0),
                    "fab_total_to_equipment_ratio": sd_cfg.get("fab_total_to_equipment_ratio", 1.5),
                },
            )
        except Exception as e:
            logging.exception("供需测算异常（不阻塞后续）：%s", e)

    # ---- 5. 写出 ----
    local_writer = LocalWriter(vault_path=vault_path, output_folder=output_folder)
    api_writer = ObsidianApiWriter(api_url=api_url, output_folder=output_folder)

    # 章节关键词：定义每章应该看什么样的资料
    SECTION_KWS = {
        "行业逻辑": ["半导体设备", "检测设备", "量测设备", "国产替代", "竞争格局", "市场规模", "渗透率"],
        "存储周期": ["DRAM", "NAND", "HBM", "存储", "美光", "海力士", "三星", "长鑫", "长存", "晋华", "现货价", "合约价", "库存", "颗粒"],
        "客户CAPEX": ["CAPEX", "Capex", "资本开支", "资本支出", "扩产", "投产", "新厂", "fab", "产线", "招标", "中标", "设备采购"],
        "财务兑现": ["营收", "收入", "净利润", "毛利率", "净利率", "存货", "合同负债", "在手订单", "现金流", "季报", "半年报", "年报"],
        "估值风险": ["估值", "PE", "PB", "市盈率", "市净率", "目标价", "风险", "不及预期", "诉讼", "出口管制", "解禁"],
    }

    # 资料类型权限（按章节分流，避免行业研报 / 公告污染公司层面分析）
    # 财务自动表是高度结构化的真实数据，所有"标的层面"章节都应该看到
    STOCK_ONLY = ["stock", "financial"]                              # 00 / 04 / 05：标的 + 财务表
    STOCK_PLUS_INDUSTRY = ["stock", "industry", "news", "financial"] # 01 / 02 / 03：+ 行业 + 新闻 + 财务
    ALL_KINDS = ["stock", "industry", "announcement", "news", "financial"]   # 06 + 每日更新：全部

    # 00 一页纸：标的研报 + 财务自动表（akshare/WindPy 拉的真实数据）
    stock_docs_for_one_pager = [
        c.doc for c in classified
        if doc_kind(c.doc) in ("stock", "financial")
    ]
    has_stock_docs = bool(stock_docs_for_one_pager)
    if not has_stock_docs:
        logging.warning(
            "标的/ 下没有专项资料 —— 00 / 04 / 05 将跳过生成，"
            "请把 %s 的个股深度研报放到 资料摘录/手动/标的/ 后重跑。",
            stock_name,
        )

    NO_STOCK_DOC_PLACEHOLDER = (
        f"# {stock_name} —— 暂无专项资料\n\n"
        f"`资料摘录/手动/标的/` 目录下没有 {stock_name} 的个股研报 / 财报片段 / 深度笔记。\n\n"
        f"本章节需要标的专项资料才能写得准（行业研报会让 LLM 偏向行业宏观叙述）。\n\n"
        f"请按如下步骤补料：\n\n"
        f"1. 找一份关于 {stock_name}（{ticker}）的**个股研报**（标题里有 {stock_name} 四个字 + 股票代码）\n"
        f"2. 拖到 `资料摘录/手动/标的/`\n"
        f"3. 终端跑 `research`（或点 Obsidian 按钮）\n\n"
        f"行业研报和上下游公司公告应放到 `手动/行业/`，自动抓取的公告在 `公告自动/`。\n"
    )

    if has_stock_docs:
        one_pager = _maybe_llm(lambda: summarizer.summary_one_pager(stock_docs_for_one_pager))
    else:
        one_pager = NO_STOCK_DOC_PLACEHOLDER
    write_output(use_api, api_writer, local_writer, "00-一页纸总结.md", one_pager)

    # 01 行业逻辑：标的 + 行业研报
    write_output(
        use_api, api_writer, local_writer, "01-行业逻辑.md",
        _maybe_llm(lambda: summarizer.section(
            docs_for_section(classified, SECTION_KWS["行业逻辑"], "行业逻辑", stock_name, STOCK_PLUS_INDUSTRY),
            "行业逻辑",
        )),
    )

    # 02 存储周期（存储 IDM 行业周期，是精测订单的前置变量）：标的 + 行业
    write_output(
        use_api, api_writer, local_writer, "02-存储周期.md",
        _maybe_llm(lambda: summarizer.section(
            docs_for_section(classified, SECTION_KWS["存储周期"], "存储周期", stock_name, STOCK_PLUS_INDUSTRY),
            "存储周期",
        )),
    )

    # 03 客户 CAPEX（精测客户 = 晶圆厂/存储 IDM 的资本开支）：标的 + 行业
    write_output(
        use_api, api_writer, local_writer, "03-客户CAPEX.md",
        _maybe_llm(lambda: summarizer.section(
            docs_for_section(classified, SECTION_KWS["客户CAPEX"], "客户CAPEX", stock_name, STOCK_PLUS_INDUSTRY),
            "客户CAPEX",
        )),
    )

    # 04 财务兑现 —— 严格只看 标的/，不让行业研报污染
    if has_stock_docs:
        write_output(
            use_api, api_writer, local_writer, "04-财务兑现.md",
            _maybe_llm(lambda: summarizer.section(
                docs_for_section(classified, SECTION_KWS["财务兑现"], "财务兑现", stock_name, STOCK_ONLY),
                "财务兑现",
            )),
        )
    else:
        write_output(use_api, api_writer, local_writer, "04-财务兑现.md", NO_STOCK_DOC_PLACEHOLDER)

    # 05 估值风险（合并 估值逻辑 + 风险因素）—— 严格只看 标的/
    if has_stock_docs:
        write_output(
            use_api, api_writer, local_writer, "05-估值风险.md",
            _maybe_llm(lambda: summarizer.section(
                docs_for_section(classified, SECTION_KWS["估值风险"], "估值逻辑", stock_name, STOCK_ONLY) +
                docs_for_section(classified, SECTION_KWS["估值风险"], "风险因素", stock_name, STOCK_ONLY),
                "估值与核心风险",
            )),
        )
    else:
        write_output(use_api, api_writer, local_writer, "05-估值风险.md", NO_STOCK_DOC_PLACEHOLDER)

    # 06 待补充资料 —— 看全部
    write_output(
        use_api, api_writer, local_writer, "06-待补充资料.md",
        _maybe_llm(lambda: summarizer.missing_info(clean_docs)),
    )

    # 每日更新：窗口取「上次成功跑到现在」，断更几天也能补上中间的；
    # 没有记录时回落到配置小时数（默认 48h）。
    if generate_daily:
        state_file = cache_dir / "last_daily_run.txt"
        fallback_hours = int(cfg.get("daily_update_lookback_hours", 48))
        since = None
        if state_file.exists():
            try:
                ts = float(state_file.read_text(encoding="utf-8").strip())
                since = datetime.fromtimestamp(ts, tz=timezone.utc)
            except Exception:
                since = None
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(hours=fallback_hours)
        # 留 1 小时重叠，避免边界上恰好漏掉
        since = since - timedelta(hours=1)
        logging.info("每日更新窗口：自 %s 起的新增/修改资料", since.isoformat())

        recent_raw = [d for d in raw_docs if d.mtime >= since]
        recent_clean = filter_daily_relevant(clean_all(recent_raw), stock_name)
        if not recent_clean:
            logging.info("窗口内无与标的相关的新增资料，跳过每日更新。")
        else:
            daily_md = _maybe_llm(lambda: summarizer.daily_update(recent_clean))
            today = datetime.now()
            daily_filename = f"每日更新/{today.strftime('%Y-%m-%d')}.md"
            write_output(use_api, api_writer, local_writer, daily_filename, daily_md)
            # 仅在真正调用了 LLM 时才推进「上次成功」时间戳
            if not args.skip_llm:
                try:
                    state_file.write_text(
                        str(datetime.now(timezone.utc).timestamp()), encoding="utf-8"
                    )
                except OSError as e:
                    logging.warning("写每日更新时间戳失败：%s", e)

    logging.info("全部完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
