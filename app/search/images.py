"""推荐地点图片:DuckDuckGo 图片搜索 + 逐张校验 + 高德兜底。

搜索结果按 城市+名称 缓存到 .cache/images.json,命中不发请求。
图片原始 URL 由后端代理(/api/v1/img?u=...)转发,避免前端直连外链。
"""
import asyncio
import json
from pathlib import Path
from urllib.parse import quote

import httpx

try:
    from ddgs import DDGS
except ImportError:  # pragma: no cover - 旧包名兼容
    from duckduckgo_search import DDGS

from app.config import Settings
from app.platforms.ratelimit import RateLimiter

_TIMEOUT = 5
_MIN_BYTES = 10 * 1024  # 小于 10KB 的大概率是占位图/缩略图


class ImageResolver:
    def __init__(self, settings: Settings, limiter: RateLimiter):
        self.settings = settings
        self.limiter = limiter
        self._cache_file = Path(".cache/images.json")
        self._cache: dict[str, str] = self._load_cache()
        self._amap = None  # 懒加载,避免无 key 时白建实例

    def _load_cache(self) -> dict[str, str]:
        try:
            return json.loads(self._cache_file.read_text())
        except Exception:
            return {}

    def _save_cache(self) -> None:
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_file.write_text(
                json.dumps(self._cache, ensure_ascii=False, indent=1)
            )
        except Exception:
            pass  # 缓存失败仅影响下次启动速度

    async def photo_for(self, name: str, city: str = "") -> str:
        """单个地点 → 校验通过的原始图片 URL,拿不到返回 ''。"""
        key = f"{city}|{name}"
        if key in self._cache:
            return self._cache[key]
        url = await self._search_images(name, city)
        if not url and getattr(self.settings, "amap_api_key", ""):
            url = await self._amap_fallback(name, city)
        self._cache[key] = url
        self._save_cache()
        return url

    async def photos_for(self, places: list[dict], city: str = "") -> list[dict]:
        """批量组装前端图片卡:[{title, subtitle, image_url, url}]。"""
        urls = await asyncio.gather(
            *(self.photo_for(p.get("name", ""), city) for p in places)
        )
        cards = []
        for place, raw in zip(places, urls):
            name = place.get("name", "")
            cards.append(
                {
                    "title": name,
                    "subtitle": place.get("subtitle", ""),
                    "image_url": (
                        f"/api/v1/img?u={quote(raw, safe='')}" if raw else ""
                    ),
                    "url": "https://uri.amap.com/search?keyword=" + quote(name),
                }
            )
        return cards

    async def _search_images(self, name: str, city: str) -> str:
        """ddgs 图片搜索,逐张校验候选,返回第一张有效图原始 URL。"""
        try:
            query = f"{city} {name} 景点".strip()
            await self.limiter.acquire("images")
            # 底层是同步库,放到线程池避免阻塞事件循环
            rows = await asyncio.to_thread(self._ddgs_images, query)
            for row in rows:
                raw = row.get("image", "")
                if raw and await self._validate(raw):
                    return raw
        except Exception:
            pass  # 搜索/校验任何一步失败都交给兜底
        return ""

    @staticmethod
    def _ddgs_images(query: str) -> list[dict]:
        return list(DDGS().images(query, region="cn-zh", max_results=5))

    async def _validate(self, url: str) -> bool:
        """逐张校验:200、image/* 类型、体积 > 10KB。"""
        try:
            await self.limiter.acquire("images")
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(url)
            return (
                resp.status_code == 200
                and resp.headers.get("content-type", "").startswith("image/")
                and len(resp.content) > _MIN_BYTES
            )
        except Exception:
            return False

    async def _amap_fallback(self, name: str, city: str) -> str:
        if self._amap is None:
            from app.platforms.amap import AmapProvider

            self._amap = AmapProvider(self.settings, self.limiter)
        try:
            return await self._amap.poi_photo(name, city)
        except Exception:
            return ""
