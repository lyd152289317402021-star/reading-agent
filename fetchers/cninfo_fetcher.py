"""巨潮资讯（cninfo.com.cn）公告抓取。

不依赖 selenium / akshare 等重量级库，两个公开接口：
1) 全市场公司清单（含 orgId）：GET /new/data/szse_stock.json  实际包含沪深京全部 A 股
2) 历史公告查询：POST /new/hisAnnouncement/query

设计原则：
- 缓存公司清单 24h，避免每次都拉
- 强制绕系统代理（Clash/Surge 等会破坏 localhost 与 http 直连）
- 失败容忍：单家公司接口异常时跳过 + 记日志
- 仅写 Markdown 元信息文件，不下载 PDF 全文；用户需要时点链接看
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

CNINFO_BASE = "http://www.cninfo.com.cn"
CNINFO_STATIC = "http://static.cninfo.com.cn"
COMPANY_LIST_URL = f"{CNINFO_BASE}/new/data/szse_stock.json"  # 实为全市场清单
HISANN_URL = f"{CNINFO_BASE}/new/hisAnnouncement/query"

# 业绩类公告关键词（标题中命中即视为业绩类，⭐⭐ 也全收）
DEFAULT_PERF_KEYWORDS = [
    "年度报告", "半年度报告", "一季度报告", "三季度报告",
    "业绩预告", "业绩快报",
    "年报", "半年报", "一季报", "三季报",
]

# 关键词过滤白名单（用于 ⭐⭐ 经营类公告）
DEFAULT_STORAGE_KEYWORDS = [
    "存储", "DRAM", "NAND", "HBM", "Flash", "SSD", "3D NAND",
    "长鑫", "长存", "长江存储", "晋华",
    "兆易", "海力士", "美光", "三星",
]

# 文件名安全字符过滤
_UNSAFE_FN = re.compile(r"[/\\:*?\"<>|\r\n]+")


@dataclass
class Announcement:
    ticker: str
    company: str
    title: str
    date: str           # YYYY-MM-DD
    category: str       # 我们自己判断出的简化分类（业绩/经营/...）
    raw_column_ids: str # 巨潮原始 columnId
    pdf_url: str        # 拼好的绝对地址
    org_id: str = ""

    def safe_filename(self) -> str:
        safe_title = _UNSAFE_FN.sub("_", self.title).strip()
        if len(safe_title) > 80:
            safe_title = safe_title[:80]
        return f"{self.ticker}-{self.company}-{safe_title}.md"

    def to_markdown(self) -> str:
        return (
            f"---\n"
            f"ticker: {self.ticker}\n"
            f"company: {self.company}\n"
            f"date: {self.date}\n"
            f"category: {self.category}\n"
            f"source: cninfo\n"
            f"pdf: {self.pdf_url}\n"
            f"---\n\n"
            f"# {self.title}\n\n"
            f"- 公司：{self.company}（{self.ticker}）\n"
            f"- 公告日期：{self.date}\n"
            f"- 公告分类：{self.category}\n"
            f"- 原文 PDF：{self.pdf_url}\n\n"
            f"> 自动抓自巨潮资讯。需要正文的话点上方链接，OCR/复制摘要后追加到本文件即可，"
            f"下一次 Agent 跑就能把摘要并入每日更新。\n"
        )


def _classify(title: str, perf_keywords: List[str], storage_keywords: List[str]) -> str:
    for kw in perf_keywords:
        if kw in title:
            return f"业绩类（{kw}）"
    for kw in storage_keywords:
        if kw.lower() in title.lower():
            return f"经营类·命中关键词（{kw}）"
    return "经营类·其它"


def _should_keep(tier: int, title: str, perf_keywords: List[str], storage_keywords: List[str]) -> bool:
    """tier 3：全收；tier 2：业绩类 + 含存储关键词的经营类才收。"""
    if tier == 3:
        return True
    if any(kw in title for kw in perf_keywords):
        return True
    return any(kw.lower() in title.lower() for kw in storage_keywords)


# ---------- 跨天去重 ----------
# 公告按「抓取日」归档、lookback_days 又 > 1，所以同一条公告会在相邻几天的
# 文件夹里各落一份，最终被 obsidian_loader 重复读进去喂给 LLM。这里用一个
# 跨天的 seen 文件（和 news_fetcher 同思路）保证一条公告全局只写一次。
def _ann_dedupe_id(ticker: str, date: str, title: str) -> str:
    raw = f"{ticker}|{date}|{title.strip()[:80]}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _load_seen_ids(seen_file: Path) -> set:
    if not seen_file.exists():
        return set()
    try:
        return set(seen_file.read_text(encoding="utf-8").splitlines())
    except OSError:
        return set()


def _save_seen_ids(seen_file: Path, ids: set) -> None:
    try:
        seen_file.parent.mkdir(parents=True, exist_ok=True)
        seen_file.write_text("\n".join(sorted(ids)), encoding="utf-8")
    except OSError as e:
        logger.warning("写公告去重表失败：%s", e)


class CninfoFetcher:
    def __init__(
        self,
        cache_dir: Path,
        timeout: int = 30,
        request_gap_sec: float = 0.5,
    ):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.request_gap_sec = request_gap_sec
        self._org_id_cache: Optional[Dict[str, dict]] = None
        # 强制绕代理：cninfo 是公网接口，但用户的全局代理会让请求 502
        self._proxies = {"http": "", "https": ""}
        self._headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": f"{CNINFO_BASE}/new/disclosure",
            "X-Requested-With": "XMLHttpRequest",
        }

    # ---------- 公司清单（含 orgId） ----------

    def _company_list_cache_path(self) -> Path:
        return self.cache_dir / "cninfo_company_list.json"

    def load_company_list(self, force_refresh: bool = False, max_age_hours: int = 24) -> Dict[str, dict]:
        """返回 {ticker: {orgId, name}}。"""
        if self._org_id_cache is not None and not force_refresh:
            return self._org_id_cache

        cache_file = self._company_list_cache_path()
        if cache_file.exists() and not force_refresh:
            age_hours = (datetime.now().timestamp() - cache_file.stat().st_mtime) / 3600
            if age_hours < max_age_hours:
                try:
                    self._org_id_cache = json.loads(cache_file.read_text(encoding="utf-8"))
                    logger.info("从缓存加载公司清单：%d 家（缓存 %.1fh 旧）",
                                len(self._org_id_cache), age_hours)
                    return self._org_id_cache
                except Exception as e:
                    logger.warning("缓存损坏，重新拉取：%s", e)

        logger.info("从 cninfo 拉取全市场公司清单 ...")
        try:
            r = requests.get(
                COMPANY_LIST_URL,
                headers=self._headers,
                proxies=self._proxies,
                timeout=self.timeout,
            )
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            logger.error("公司清单拉取失败：%s", e)
            return {}

        mapping: Dict[str, dict] = {}
        for it in data.get("stockList", []):
            code = it.get("code")
            if not code:
                continue
            mapping[code] = {
                "orgId": it.get("orgId", ""),
                "name": it.get("zwjc", ""),
            }
        cache_file.write_text(
            json.dumps(mapping, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self._org_id_cache = mapping
        logger.info("公司清单写入缓存：%s（%d 家）", cache_file, len(mapping))
        return mapping

    # ---------- 公告查询 ----------

    def query_announcements(
        self,
        ticker: str,
        lookback_days: int = 1,
        page_size: int = 30,
    ) -> List[Announcement]:
        companies = self.load_company_list()
        info = companies.get(ticker)
        if not info or not info.get("orgId"):
            logger.warning("找不到 ticker=%s 的 orgId，跳过", ticker)
            return []
        org_id = info["orgId"]
        name = info.get("name", "")

        end = datetime.now()
        start = end - timedelta(days=lookback_days)
        se_date = f"{start.strftime('%Y-%m-%d')}~{end.strftime('%Y-%m-%d')}"

        form = {
            "pageNum": "1",
            "pageSize": str(page_size),
            "column": "szse",  # 全市场清单用 szse 即可命中所有板块
            "tabName": "fulltext",
            "plate": "",
            "stock": f"{ticker},{org_id}",
            "searchkey": "",
            "secid": "",
            "category": "",
            "trade": "",
            "seDate": se_date,
            "sortName": "time",
            "sortType": "desc",
            "isHLtitle": "true",
        }

        try:
            r = requests.post(
                HISANN_URL,
                data=form,
                headers={
                    **self._headers,
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                },
                proxies=self._proxies,
                timeout=self.timeout,
            )
            r.raise_for_status()
            payload = r.json()
        except Exception as e:
            logger.warning("查询 %s(%s) 公告失败：%s", name, ticker, e)
            return []

        items = payload.get("announcements") or []
        out: List[Announcement] = []
        for it in items:
            ann_time = it.get("announcementTime")
            if isinstance(ann_time, (int, float)):
                ann_date = datetime.fromtimestamp(ann_time / 1000).strftime("%Y-%m-%d")
            else:
                ann_date = str(ann_time or "")[:10]

            adj = (it.get("adjunctUrl") or "").lstrip("/")
            pdf = f"{CNINFO_STATIC}/{adj}" if adj else ""

            out.append(
                Announcement(
                    ticker=ticker,
                    company=name or it.get("secName", ""),
                    title=(it.get("announcementTitle") or "").strip(),
                    date=ann_date,
                    category="",  # 后续由 _classify 填
                    raw_column_ids=it.get("columnId", ""),
                    pdf_url=pdf,
                    org_id=org_id,
                )
            )
        return out


def fetch_all_announcements(
    cfg: dict,
    vault_root: Path,
    source_folder: str,
    cache_dir: Path,
) -> dict:
    """主入口：读 config，按 tier3/tier2 两档抓取并写文件。

    返回统计字典：{ticker -> {fetched, kept, skipped}}
    """
    ann_cfg = cfg.get("announcements") or {}
    if not ann_cfg.get("enabled", True):
        logger.info("config.announcements.enabled=false，跳过公告抓取。")
        return {}

    lookback = int(ann_cfg.get("lookback_days", 1))
    output_subdir = ann_cfg.get("output_subdir", "公告自动")
    perf_kws = ann_cfg.get("performance_keywords") or DEFAULT_PERF_KEYWORDS
    storage_kws = ann_cfg.get("keywords") or DEFAULT_STORAGE_KEYWORDS

    tier3 = ann_cfg.get("tier3_tickers") or []
    tier2 = ann_cfg.get("tier2_tickers") or []

    if not tier3 and not tier2:
        logger.warning("config.announcements 未配置任何 ticker，跳过。")
        return {}

    fetcher = CninfoFetcher(cache_dir=cache_dir)
    fetcher.load_company_list()  # 预热缓存

    # 写入根目录：<vault>/<source_folder>/<output_subdir>/<YYYY-MM-DD>/
    today_str = datetime.now().strftime("%Y-%m-%d")
    dest_dir = (
        Path(vault_root).expanduser().resolve()
        / source_folder
        / output_subdir
        / today_str
    )

    stats: Dict[str, dict] = {}

    # 跨天去重表：一条公告（ticker+日期+标题）全局只写一份，避免 lookback 窗口
    # 重叠时在相邻几天的文件夹里各落一份、被重复喂给 LLM。
    seen_file = cache_dir / "cninfo_seen_ids.txt"
    seen = _load_seen_ids(seen_file)

    def _run_tier(items: list, tier: int):
        for entry in items:
            code = str(entry.get("code", "")).strip()
            if not code:
                continue
            time.sleep(fetcher.request_gap_sec)
            anns = fetcher.query_announcements(code, lookback_days=lookback)
            kept = 0
            for a in anns:
                if not _should_keep(tier, a.title, perf_kws, storage_kws):
                    continue
                uid = _ann_dedupe_id(a.ticker, a.date, a.title)
                if uid in seen:
                    # 之前某天已抓过这条公告，跳过（跨天去重）
                    continue
                a.category = _classify(a.title, perf_kws, storage_kws)
                try:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    fp = dest_dir / a.safe_filename()
                    if fp.exists():
                        # 同一公告今天已抓过，跳过
                        seen.add(uid)
                        continue
                    fp.write_text(a.to_markdown(), encoding="utf-8")
                    seen.add(uid)
                    kept += 1
                except OSError as e:
                    logger.warning("写入 %s 失败：%s", a.safe_filename(), e)
            stats[code] = {
                "name": entry.get("name", ""),
                "tier": tier,
                "fetched": len(anns),
                "kept": kept,
                "skipped": len(anns) - kept,
            }
            logger.info(
                "[tier %d] %s(%s)：拉取 %d / 保留 %d / 丢弃 %d",
                tier, entry.get("name", ""), code,
                len(anns), kept, len(anns) - kept,
            )

    _run_tier(tier3, tier=3)
    _run_tier(tier2, tier=2)

    _save_seen_ids(seen_file, seen)

    total_kept = sum(s["kept"] for s in stats.values())
    total_fetched = sum(s["fetched"] for s in stats.values())
    logger.info(
        "公告抓取完成：累计 %d 条，保留 %d 条 -> %s",
        total_fetched, total_kept, dest_dir,
    )

    # 即使 0 条也写一个"空跑标记"，让用户在 Vault 里能看到 agent 真的跑过了
    if total_kept == 0:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            note = (
                f"# {today_str} 公告抓取：0 条命中\n\n"
                f"- 抓取时间：{now_str}\n"
                f"- 抓取窗口：过去 {lookback} 天\n"
                f"- 已查询：tier 3 {len(tier3)} 家 + tier 2 {len(tier2)} 家\n"
                f"- 累计拉取：{total_fetched} 条\n"
                f"- 关键词过滤后保留：{total_kept} 条\n\n"
                f"## 可能原因\n\n"
                f"- 周末 / 节假日，上市公司没有披露\n"
                f"- 当天确实没有 30 家公司中任何一家发公告\n"
                f"- tier 2 公告全部不含存储关键词，被过滤掉（这是预期行为）\n\n"
                f"## 怎么排错\n\n"
                f"- 临时把 `config.yaml` 的 `lookback_days` 调到 3~7，覆盖更长窗口看是否真有公告\n"
                f"- 看 `data/logs/launchd-stdout.log` 末尾，确认 30 家都查询成功（没有 DNS 错）\n"
            )
            (dest_dir / "_empty_fetch.md").write_text(note, encoding="utf-8")
            logger.info("0 条命中：已写空跑标记 -> %s/_empty_fetch.md", dest_dir)
        except OSError as e:
            logger.warning("写空跑标记失败：%s", e)

    return stats
