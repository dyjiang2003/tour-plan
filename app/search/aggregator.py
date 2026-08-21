"""聚合搜索:搜索引擎 + 各平台插件批量查询 → 去重 → 抓正文。

单个查询/抓取失败不影响整体;平台插件已带正文的结果跳过通用抓取。
"""
import asyncio
import logging
from urllib.parse import urlparse

from pydantic import BaseModel

from app.config import Settings

from .base import SearchProvider, SearchResult
from .duckduckgo import DuckDuckGoProvider
from .fetcher import fetch_page_text
from .tavily import TavilyProvider

logger = logging.getLogger(__name__)

# 同一域名最多进入正文抓取队列的篇数,避免来源被单一站点垄断
_MAX_PER_DOMAIN = 3
# 抓到的正文不足该长度视为无正文,回退 snippet
_MIN_CONTENT_CHARS = 100


class SearchDoc(BaseModel):
    title: str
    url: str
    snippet: str = ""
    content: str = ""


def create_search_provider(settings: Settings) -> SearchProvider:
    """按配置选择搜索引擎;tavily 缺 key 时回退 duckduckgo。"""
    if settings.search_provider == "tavily" and settings.tavily_api_key:
        return TavilyProvider(settings.tavily_api_key)
    return DuckDuckGoProvider()


class SearchAggregator:
    def __init__(
        self,
        settings: Settings,
        platform_providers: list[SearchProvider] | None = None,
    ):
        self.settings = settings
        self.engine = create_search_provider(settings)
        self.platforms = platform_providers or []
        # 引擎查询并发上限,避免瞬时大量请求触发搜索引擎限流
        self._engine_sem = asyncio.Semaphore(4)

    async def gather(
        self,
        queries: list[str],
        platform_queries: list[str] | None = None,
        on_result=None,
    ) -> list[SearchDoc]:
        # 1. 并发执行:引擎查全部查询;平台插件只查平台查询(关键词更短,控量)
        tasks = [
            self._safe_search(self.engine, q, sem=self._engine_sem)
            for q in queries
        ]
        tasks += [
            self._safe_search(p, q)
            for p in self.platforms
            for q in (platform_queries or [])
        ]
        results_lists = await asyncio.gather(*tasks)

        # 2. 按 URL 去重,保持先出现的优先;平台自带正文一并保留
        seen: set[str] = set()
        docs: list[SearchDoc] = []
        for results in results_lists:
            for r in results:
                if r.url and r.url not in seen:
                    seen.add(r.url)
                    doc = SearchDoc(
                        title=r.title,
                        url=r.url,
                        snippet=r.snippet,
                        content=r.content,
                    )
                    docs.append(doc)
                    if on_result:
                        on_result(doc)

        # 3. 只给没有正文的文档补抓;同域名最多 _MAX_PER_DOMAIN 篇进入抓取队列,
        # 其余保留 snippet,最多 N 篇,控制总耗时与 token 量
        domain_count: dict[str, int] = {}
        to_fetch: list[SearchDoc] = []
        for d in docs:
            if d.content:
                continue
            domain = urlparse(d.url).netloc
            if domain_count.get(domain, 0) >= _MAX_PER_DOMAIN:
                continue
            domain_count[domain] = domain_count.get(domain, 0) + 1
            to_fetch.append(d)
            if len(to_fetch) >= self.settings.search_max_pages:
                break
        contents = await asyncio.gather(
            *(self._safe_fetch(d.url) for d in to_fetch)
        )
        for doc, content in zip(to_fetch, contents):
            # 正文过短视为抓取失败,回退 snippet
            doc.content = content if len(content) >= _MIN_CONTENT_CHARS else ""
        return docs

    async def _safe_search(
        self,
        provider: SearchProvider,
        query: str,
        sem: asyncio.Semaphore | None = None,
    ) -> list[SearchResult]:
        try:
            if sem:
                async with sem:
                    return await provider.search(
                        query, self.settings.search_results_per_query
                    )
            return await provider.search(
                query, self.settings.search_results_per_query
            )
        except Exception as e:
            logger.warning("搜索失败,已跳过 [%s]: %s", query, e)
            return []

    async def _safe_fetch(self, url: str) -> str:
        try:
            return await fetch_page_text(
                url,
                timeout=self.settings.page_fetch_timeout,
                max_chars=self.settings.max_content_chars,
            )
        except Exception as e:
            logger.debug("正文抓取失败,已跳过 [%s]: %s", url, e)
            return ""
