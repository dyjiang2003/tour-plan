"""DuckDuckGo 免费搜索(无需 key)。

ddgs 是 duckduckgo-search 的新包名,两种都兼容。
"""
import asyncio

try:
    from ddgs import DDGS
except ImportError:  # pragma: no cover - 旧包名兼容
    from duckduckgo_search import DDGS

from .base import SearchProvider, SearchResult


class DuckDuckGoProvider(SearchProvider):
    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        # 底层是同步库,放到线程池避免阻塞事件循环
        return await asyncio.to_thread(self._search_sync, query, max_results)

    @staticmethod
    def _search_sync(query: str, max_results: int) -> list[SearchResult]:
        rows = list(DDGS().text(query, region="cn-zh", max_results=max_results))
        return [
            SearchResult(
                title=r.get("title", ""),
                url=r.get("href", ""),
                snippet=r.get("body", ""),
            )
            for r in rows
        ]
