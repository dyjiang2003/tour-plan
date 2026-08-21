"""搜索抽象:新增数据源(专用爬虫、其他搜索 API)实现 search() 即可。"""
from abc import ABC, abstractmethod

from pydantic import BaseModel


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str = ""
    content: str = ""  # 平台插件已抓到正文时填充,聚合器据此跳过通用抓取


class SearchProvider(ABC):
    @abstractmethod
    async def search(self, query: str, max_results: int = 5) -> list[SearchResult]:
        """执行一次搜索,返回结果列表。"""
