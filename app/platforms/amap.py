"""高德地图 Web 服务:地理编码、驾车距离、目的地天气。

用的是免费 Web 服务 key(用户自行去 lbs.amap.com 申请),只读查询,
不涉及任何用户账号。未配置 key 或任何一步失败时返回空串,
不阻断主流程(prompt 里少一段参考信息而已)。
"""
import json
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from app.config import Settings

from .ratelimit import RateLimiter

_BASE = "https://restapi.amap.com/v3"
_TIMEOUT = 10


def staticmap_upstream_url(key: str, locs: str) -> str:
    """由坐标串(lon,lat;lon,lat;…)拼高德静态图上游 URL。key 只出现在服务端。"""
    params = {
        "key": key,
        "size": "750*400",
        "markers": f"mid,0xFF0000,A:{locs}",
    }
    if locs.count(";") >= 1:
        params["paths"] = f"4,0x0000FF,1,,:{locs}"
    return f"{_BASE}/staticmap?{urlencode(params)}"


# 高德导航模式 → 中文标签
MODE_LABELS = {"car": "驾车", "bus": "公交", "walk": "步行", "ride": "骑行"}


def nav_url(from_loc: str, to_loc: str, mode: str = "car") -> str:
    """由经纬度拼高德 URI 导航链接(无需 key,可在任意端打开)。"""
    return (
        "https://uri.amap.com/navigation"
        f"?from={from_loc}&to={to_loc}"
        f"&mode={mode}&policy=1&src=tourplan&coordinate=gaode&callnative=0"
    )


def haversine_km(a: str, b: str) -> float:
    """两个 "经度,纬度" 坐标串的球面距离(公里)。"""
    from math import asin, cos, radians, sin, sqrt

    lon1, lat1 = (float(x) for x in a.split(","))
    lon2, lat2 = (float(x) for x in b.split(","))
    dlon, dlat = radians(lon2 - lon1), radians(lat2 - lat1)
    h = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 6371 * 2 * asin(sqrt(h))


class AmapProvider:
    """数据型插件:不实现文本搜索接口,由 planner 直接调用。"""

    name = "amap"
    display_name = "高德地图"
    requires_login = False

    def __init__(self, settings: Settings, limiter: RateLimiter):
        self.settings = settings
        self.limiter = limiter
        self.key = settings.amap_api_key
        self._cache_file = Path(".cache/amap_geo.json")
        self._geo: dict[str, str] = self._load_cache()
        self._photos_file = Path(".cache/amap_photos.json")
        self._photos: dict[str, str] = self._load_photos()
        self._hotels_file = Path(".cache/amap_hotels.json")
        self._hotels: dict[str, list] = self._load_hotels()

    def _load_cache(self) -> dict[str, str]:
        try:
            return json.loads(self._cache_file.read_text())
        except Exception:
            return {}

    def _load_photos(self) -> dict[str, str]:
        try:
            return json.loads(self._photos_file.read_text())
        except Exception:
            return {}

    def _save_photos(self) -> None:
        try:
            self._photos_file.parent.mkdir(parents=True, exist_ok=True)
            self._photos_file.write_text(
                json.dumps(self._photos, ensure_ascii=False, indent=1)
            )
        except Exception:
            pass  # 缓存失败仅影响下次启动速度

    def _save_cache(self) -> None:
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_file.write_text(
                json.dumps(self._geo, ensure_ascii=False, indent=1)
            )
        except Exception:
            pass  # 缓存失败仅影响下次启动速度

    def _load_hotels(self) -> dict[str, list]:
        try:
            return json.loads(self._hotels_file.read_text())
        except Exception:
            return {}

    def _save_hotels(self) -> None:
        try:
            self._hotels_file.parent.mkdir(parents=True, exist_ok=True)
            self._hotels_file.write_text(
                json.dumps(self._hotels, ensure_ascii=False, indent=1)
            )
        except Exception:
            pass  # 缓存失败仅影响下次启动速度

    async def geocode_destination(self, name: str) -> str | None:
        """目的地锚点坐标:先按城市编码,失败再按 POI 检索(如"青城山"这类景区名)。"""
        loc = await self._geocode(name)
        if loc:
            return loc
        return await self.geocode_poi(name)

    async def geocode_poi_near(
        self, name: str, anchors: list[str], max_km: float = 80.0
    ) -> str | None:
        """在目的地锚点附近检索地点:就近搜索 + 球面距离校验,防止全国同名错位。

        anchors:目的地城市锚点坐标列表(多目的地时逐个尝试);
        距所有锚点都超过 max_km 的结果一律丢弃。
        """
        name = name.strip()
        if not name or not anchors:
            return None
        cache_key = f"near|{name}|{'|'.join(anchors)}"
        if cache_key in self._geo:
            return self._geo[cache_key]
        for anchor in anchors:
            loc = await self._search_around(name, anchor)
            if loc and haversine_km(loc, anchor) <= max_km:
                self._geo[cache_key] = loc
                self._save_cache()
                return loc
        # 兜底:全国检索,但仍须落在某个锚点附近
        loc = await self.geocode_poi(name)
        if loc and any(haversine_km(loc, a) <= max_km for a in anchors):
            self._geo[cache_key] = loc
            self._save_cache()
            return loc
        return None

    async def _search_around(
        self, name: str, anchor: str, radius_m: int = 30000
    ) -> str | None:
        """place/around 以锚点为圆心就近检索,返回首个结果坐标。"""
        await self.limiter.acquire(self.name)
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(
                    f"{_BASE}/place/around",
                    params={
                        "key": self.key,
                        "keywords": name,
                        "location": anchor,
                        "radius": str(radius_m),
                        "offset": "3",
                    },
                )
            payload = resp.json()
            pois = payload.get("pois") or []
            if payload.get("status") != "1" or not pois:
                return None
            return pois[0].get("location")
        except Exception:
            return None

    async def geocode_poi(self, name: str, city: str = "") -> str | None:
        """景点/地点名 → "经度,纬度"(place/text 检索,限定城市提高命中),结果缓存。"""
        name = name.strip()
        if not name:
            return None
        cache_key = f"poi|{name}|{city}"
        if cache_key in self._geo:
            return self._geo[cache_key]
        await self.limiter.acquire(self.name)
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(
                    f"{_BASE}/place/text",
                    params={
                        "key": self.key,
                        "keywords": name,
                        "city": city,
                        "citylimit": "true",
                        "offset": "3",
                    },
                )
            payload = resp.json()
            pois = payload.get("pois") or []
            if payload.get("status") != "1" or not pois:
                return None
            location = pois[0].get("location")
            if location:
                self._geo[cache_key] = location
                self._save_cache()
            return location
        except Exception:
            return None

    async def _geocode(self, city: str) -> str | None:
        """城市名 → "经度,纬度",结果缓存到 .cache/amap_geo.json。"""
        city = city.strip()
        if city in self._geo:
            return self._geo[city]
        await self.limiter.acquire(self.name)
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(
                f"{_BASE}/geocode/geo",
                params={"key": self.key, "address": city, "city": city},
            )
        payload = resp.json()
        geocodes = payload.get("geocodes") or []
        if payload.get("status") != "1" or not geocodes:
            return None
        location = geocodes[0].get("location")
        if location:
            self._geo[city] = location
            self._save_cache()
        return location

    async def driving_summary(self, legs: list[tuple[str, str]]) -> str:
        """逐段(出发城市, 目的城市)查询驾车距离/时长,拼成 prompt 文本段。"""
        if not self.key or not legs:
            return ""
        try:
            lines = []
            for from_city, to_city in legs:
                origin = await self._geocode(from_city)
                destination = await self._geocode(to_city)
                if not origin or not destination:
                    continue
                await self.limiter.acquire(self.name)
                async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                    resp = await client.get(
                        f"{_BASE}/direction/driving",
                        params={
                            "key": self.key,
                            "origin": origin,
                            "destination": destination,
                        },
                    )
                payload = resp.json()
                paths = (payload.get("route") or {}).get("paths") or []
                if payload.get("status") != "1" or not paths:
                    continue
                km = float(paths[0]["distance"]) / 1000
                minutes = round(float(paths[0]["duration"]) / 60)
                lines.append(
                    f"{from_city} → {to_city}:约 {km:.0f} 公里,"
                    f"驾车约 {self._fmt_duration(minutes)}"
                )
            if not lines:
                return ""
            return "=== 驾车距离参考(高德)===\n" + "\n".join(lines)
        except Exception:
            return ""  # 高德不可用时主流程不受影响

    async def weather_summary(self, destinations: list[str]) -> str:
        """目的地实时天气,拼成 prompt 文本段。"""
        if not self.key or not destinations:
            return ""
        try:
            lines = []
            for city in destinations:
                await self.limiter.acquire(self.name)
                async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                    resp = await client.get(
                        f"{_BASE}/weather/weatherInfo",
                        params={"key": self.key, "city": city, "extensions": "base"},
                    )
                payload = resp.json()
                lives = payload.get("lives") or []
                if payload.get("status") != "1" or not lives:
                    continue
                live = lives[0]
                lines.append(
                    f"{city}:{live.get('weather')},气温 {live.get('temperature')}℃,"
                    f"{live.get('winddirection')}风 {live.get('windpower')} 级,"
                    f"湿度 {live.get('humidity')}%"
                )
            if not lines:
                return ""
            return "=== 目的地天气(高德)===\n" + "\n".join(lines)
        except Exception:
            return ""

    async def poi_photo(self, keyword: str, city: str = "") -> str:
        """POI 首图兜底:v3/place/text 取首个 POI 的 photos[0].url,失败返回 ''。"""
        if not self.key:
            return ""
        key = f"{city}|{keyword}"
        if key in self._photos:
            return self._photos[key]
        url = ""
        try:
            await self.limiter.acquire(self.name)
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(
                    f"{_BASE}/place/text",
                    params={"key": self.key, "keywords": keyword, "city": city},
                )
            payload = resp.json()
            pois = payload.get("pois") or []
            if payload.get("status") == "1" and pois:
                photos = pois[0].get("photos") or []
                if photos:
                    url = photos[0].get("url", "")
        except Exception:
            url = ""
        self._photos[key] = url
        self._save_photos()
        return url

    async def nav_links(
        self, legs: list[tuple[str, str]], mode: str = "car"
    ) -> list[dict]:
        """每段(出发地, 目的地)生成高德 URI 导航链接,失败/无 key 返回 []。

        mode: car(驾车)/ bus(公交)/ walk(步行)/ ride(骑行)。
        """
        if not self.key or not legs:
            return []
        mode_label = MODE_LABELS.get(mode, "驾车")
        try:
            links = []
            for from_city, to_city in legs:
                origin = await self._geocode(from_city)
                destination = await self._geocode(to_city)
                if not origin or not destination:
                    continue
                links.append(
                    {
                        "label": f"{from_city} → {to_city}({mode_label}导航)",
                        "url": nav_url(origin, destination, mode),
                    }
                )
            return links
        except Exception:
            return []

    async def static_map_url(self, cities: list[str]) -> str:
        """各城市标点并按顺序连线,返回本站静态图端点路径(key 不出服务端)。"""
        if not self.key or not cities:
            return ""
        try:
            coords = []
            for city in cities:
                location = await self._geocode(city)
                if location:
                    coords.append(location)
            if not coords:
                return ""
            locs = ";".join(coords)
            return f"/api/v1/amap/staticmap?locs={quote(locs, safe='')}"
        except Exception:
            return ""

    async def hotel_summary(self, destinations: list[str]) -> str:
        """每城搜住宿服务 POI(top8,名称+地址),拼成 prompt 文本段,失败返回 ''。"""
        if not self.key or not destinations:
            return ""
        try:
            lines = []
            for city in destinations:
                hotels = await self._hotels_for(city)
                if hotels:
                    lines.append(f"{city}:" + "、".join(hotels))
            if not lines:
                return ""
            return "=== 目的地酒店参考(高德 POI)===\n" + "\n".join(lines)
        except Exception:
            return ""

    async def _hotels_for(self, city: str) -> list[str]:
        """单城酒店名录,结果缓存到 .cache/amap_hotels.json。"""
        if city in self._hotels:
            return self._hotels[city]
        hotels: list[str] = []
        try:
            await self.limiter.acquire(self.name)
            async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
                resp = await client.get(
                    f"{_BASE}/place/text",
                    params={
                        "key": self.key,
                        "keywords": "酒店",
                        "city": city,
                        "citylimit": "true",
                        "types": "100000",  # 住宿服务
                        "offset": 8,
                        "page": 1,
                    },
                )
            payload = resp.json()
            if payload.get("status") == "1":
                for poi in payload.get("pois") or []:
                    name = poi.get("name")
                    address = poi.get("address")
                    if not isinstance(address, str):  # 无地址时高德返回空数组
                        address = ""
                    if name:
                        hotels.append(f"{name}({address})" if address else name)
        except Exception:
            hotels = []
        self._hotels[city] = hotels
        self._save_hotels()
        return hotels

    @staticmethod
    def _fmt_duration(minutes: int) -> str:
        h, m = divmod(minutes, 60)
        if h and m:
            return f"{h} 小时 {m} 分钟"
        if h:
            return f"{h} 小时"
        return f"{m} 分钟"
