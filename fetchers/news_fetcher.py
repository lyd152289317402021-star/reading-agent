"""新闻 RSS 聚合抓取。

合规边界：
- 只订阅公开 RSS（Google News RSS / 其它公开 feed），不爬需要登录的网站
- 不绕过任何反爬、不抓 Wind/同花顺/东财
- 每条新闻只存"元信息"（标题、链接、摘要），不下载原文正文
- 用户需要正文时点链接看

设计：
- 每个目标公司一条 Google News 查询，RSS 拉最近新闻
- 关键词二次过滤（防"精测"误中"精密测量仪"）
- 按 (公司 + 标题前缀) 哈希去重，避免每天抓到同一篇
- 写到 资料摘录/新闻自动/YYYY-MM-DD/
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set

import feedparser
import requests

logger = logging.getLogger(__name__)

# 默认 Google News RSS 模板（中文优先 + 简体）
GOOGLE_NEWS_RSS_TPL = (
    "https://news.google.com/rss/search?q={query}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
)

_HTML_TAGS = re.compile(r"<[^>]+>")
_UNSAFE_FN = re.compile(r"[/\\:*?\"<>|\r\n]+")


@dataclass
class NewsItem:
    company: str            # 命中的目标公司名
    title: str
    link: str               # 原文链接（Google News 跳转链接）
    pubdate: str            # YYYY-MM-DD
    summary: str            # 已去 HTML 的简述
    source: str             # 媒体来源（如"驱动之家"）

    def safe_filename(self) -> str:
        safe_title = _UNSAFE_FN.sub("_", self.title).strip()
        if len(safe_title) > 80:
            safe_title = safe_title[:80]
        return f"{self.pubdate}-{self.company}-{safe_title}.md"

    def to_markdown(self) -> str:
        return (
            f"---\n"
            f"company: {self.company}\n"
            f"date: {self.pubdate}\n"
            f"source: {self.source}\n"
            f"link: {self.link}\n"
            f"channel: news\n"
            f"---\n\n"
            f"# {self.title}\n\n"
            f"- 公司：{self.company}\n"
            f"- 媒体：{self.source}\n"
            f"- 日期：{self.pubdate}\n"
            f"- 原文链接：{self.link}\n\n"
            f"## 摘要（RSS feed 提供）\n\n"
            f"{self.summary}\n\n"
            f"> 自动抓自 Google News RSS。要看正文请点原文链接。"
            f"如果摘要让你觉得这条值得深入，复制正文段落到本文件追加，下一次 `research` 会读进每日更新。\n"
        )


def _clean_summary(raw: str) -> str:
    """RSS description 通常带 HTML 标签和 link 包裹。去掉。"""
    if not raw:
        return ""
    txt = html.unescape(raw)
    txt = _HTML_TAGS.sub("", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _build_query(company_name: str, aliases: Optional[List[str]] = None) -> str:
    """构造 Google News 查询：主公司名 + 别名（OR）。"""
    terms = [company_name] + (aliases or [])
    # 中文短语用双引号包起来，让 Google News 当成精确短语
    quoted = [f'"{t}"' for t in terms if t]
    query = " OR ".join(quoted)
    return urllib.parse.quote(query)


def _id_for_dedupe(company: str, title: str) -> str:
    raw = f"{company}|{title.strip()[:60]}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _load_seen_ids(seen_file: Path) -> Set[str]:
    if not seen_file.exists():
        return set()
    try:
        return set(seen_file.read_text(encoding="utf-8").splitlines())
    except OSError:
        return set()


def _save_seen_ids(seen_file: Path, ids: Set[str]) -> None:
    seen_file.parent.mkdir(parents=True, exist_ok=True)
    seen_file.write_text("\n".join(sorted(ids)), encoding="utf-8")


def _matches_keywords(text: str, keywords: List[str]) -> bool:
    """是否含至少一个关键词。"""
    if not keywords:
        return True
    t = text.lower()
    for kw in keywords:
        if not kw:
            continue
        if kw.isascii():
            if kw.lower() in t:
                return True
        else:
            if kw in text:
                return True
    return False


def _matches_excludes(text: str, excludes: List[str]) -> bool:
    """是否含任一排除关键词。"""
    if not excludes:
        return False
    for kw in excludes:
        if not kw:
            continue
        if (kw.lower() in text.lower()) if kw.isascii() else (kw in text):
            return True
    return False


def fetch_company_news(
    company: dict,
    proxies: Optional[Dict[str, str]] = None,
    timeout: int = 30,
    max_items: int = 20,
    lookback_days: int = 0,
) -> List[NewsItem]:
    """单家公司：拉 Google News RSS，过滤后返回 NewsItem 列表。

    lookback_days > 0 时，丢弃发布日期早于该窗口的老新闻（Google News RSS 经常
    把几个月前的旧文混进结果里）。发布日期解析不出来的条目保守保留。
    """
    name = company.get("name", "").strip()
    if not name:
        return []

    cutoff_date = None
    if lookback_days and lookback_days > 0:
        cutoff_date = (datetime.now() - timedelta(days=lookback_days)).date()
    aliases = company.get("aliases") or []
    must_keywords = company.get("must_keywords") or []  # 标题/正文必须命中其中之一
    excludes = company.get("excludes") or []             # 命中任意一项就丢弃

    query = _build_query(name, aliases)
    url = GOOGLE_NEWS_RSS_TPL.format(query=query)

    try:
        # feedparser 不直接支持 proxies 参数 → 用 requests 拉再喂给 feedparser
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            proxies=proxies,
            timeout=timeout,
        )
        r.raise_for_status()
        parsed = feedparser.parse(r.content)
    except Exception as e:
        logger.warning("拉 %s RSS 失败：%s", name, e)
        return []

    entries = parsed.get("entries", [])[:max_items]
    out: List[NewsItem] = []
    for e in entries:
        title = (e.get("title") or "").strip()
        if not title:
            continue
        summary = _clean_summary(e.get("summary") or e.get("description") or "")
        # 过滤：必须含 must_keywords 之一（除非未配置）
        joined = f"{title} {summary}"
        if must_keywords and not _matches_keywords(joined, must_keywords):
            continue
        if _matches_excludes(joined, excludes):
            continue

        # 时间
        pub_date_obj = None
        if e.get("published_parsed"):
            try:
                pub_date_obj = datetime(*e["published_parsed"][:6]).date()
            except Exception:
                pub_date_obj = None
        # 发布日期窗口过滤：早于 cutoff 的老新闻丢弃（无法解析日期的保守保留）
        if cutoff_date and pub_date_obj and pub_date_obj < cutoff_date:
            continue
        pubdate = (pub_date_obj or datetime.now().date()).strftime("%Y-%m-%d")

        # source
        src_obj = e.get("source") or {}
        if isinstance(src_obj, dict):
            source = src_obj.get("title") or src_obj.get("href") or ""
        else:
            source = str(src_obj or "")

        out.append(NewsItem(
            company=name,
            title=title,
            link=e.get("link") or "",
            pubdate=pubdate,
            summary=summary,
            source=source,
        ))
    return out


def fetch_all_news(
    cfg: dict,
    vault_root: Path,
    source_folder: str,
    cache_dir: Path,
) -> dict:
    """主入口。返回 {company: {fetched, kept}}。"""
    news_cfg = cfg.get("news") or {}
    if not news_cfg.get("enabled", False):
        logger.info("config.news.enabled=false，跳过新闻抓取。")
        return {}

    output_subdir = news_cfg.get("output_subdir", "新闻自动")
    lookback_days = int(news_cfg.get("lookback_days", 0))
    companies = news_cfg.get("companies") or []
    if not companies:
        logger.warning("config.news.companies 为空，跳过新闻抓取。")
        return {}

    proxies = None
    raw_proxy = news_cfg.get("proxy")
    if raw_proxy:
        proxies = {"http": raw_proxy, "https": raw_proxy}

    # 归档根目录：每条新闻按它**自己的发布日期**落到子目录（而非抓取日），
    # 避免一个 YYYY-MM-DD 文件夹里混进几个月前发布的老文。
    today_str = datetime.now().strftime("%Y-%m-%d")
    base_dir = (
        Path(vault_root).expanduser().resolve()
        / source_folder
        / output_subdir
    )

    # 全局去重表（跨日期，避免昨天抓过的今天再次写入）
    seen_file = cache_dir / "news_seen_ids.txt"
    seen = _load_seen_ids(seen_file)

    stats: Dict[str, dict] = {}
    total_kept = 0
    total_fetched = 0

    for comp in companies:
        time.sleep(news_cfg.get("request_gap_sec", 1.0))
        items = fetch_company_news(
            comp,
            proxies=proxies,
            max_items=int(news_cfg.get("max_items_per_company", 20)),
            lookback_days=lookback_days,
        )
        kept = 0
        for it in items:
            uid = _id_for_dedupe(it.company, it.title)
            if uid in seen:
                continue
            seen.add(uid)
            try:
                # 按发布日期归档
                item_dir = base_dir / it.pubdate
                item_dir.mkdir(parents=True, exist_ok=True)
                fp = item_dir / it.safe_filename()
                if fp.exists():
                    continue
                fp.write_text(it.to_markdown(), encoding="utf-8")
                kept += 1
            except OSError as e:
                logger.warning("写新闻文件失败 %s：%s", it.safe_filename(), e)

        stats[comp.get("name", "?")] = {
            "fetched": len(items),
            "kept": kept,
            "skipped": len(items) - kept,
        }
        total_fetched += len(items)
        total_kept += kept
        logger.info(
            "[新闻] %s：RSS 命中 %d / 新增写入 %d / 重复或过滤 %d",
            comp.get("name", "?"), len(items), kept, len(items) - kept,
        )

    _save_seen_ids(seen_file, seen)

    logger.info(
        "新闻抓取完成：累计 %d 条 / 新增 %d 条 -> %s",
        total_fetched, total_kept, base_dir,
    )

    # 空跑标记（落到今天的子目录）
    if total_kept == 0:
        try:
            today_dir = base_dir / today_str
            today_dir.mkdir(parents=True, exist_ok=True)
            (today_dir / "_empty_fetch.md").write_text(
                f"# {today_str} 新闻抓取：0 条新增\n\n"
                f"- 已查询：{len(companies)} 家公司\n"
                f"- 累计 RSS 命中：{total_fetched} 条\n"
                f"- 新增写入：{total_kept} 条\n\n"
                f"很可能 RSS 拉到的新闻昨天/前天已经抓过，被去重过滤掉了。\n"
                f"打开 `data/cache/news_seen_ids.txt` 清掉就会重新抓所有。\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    return stats
