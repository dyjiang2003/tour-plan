"""高德 AmapProvider 离线测试:全部 mock httpx,不发起真实请求、不需要任何 key。"""
import asyncio
import inspect

import pytest

# app/platforms/amap.py 由并行任务新增,未就绪前整组跳过
amap = pytest.importorskip("app.platforms.amap", reason="app/platforms/amap.py 尚未就绪")

from app.config import Settings
from app.platforms.ratelimit import RateLimiter


class _FakeResponse:
    """模拟高德接口的 JSON 响应体。"""

    def __init__(self, payload: dict):
        self._payload = payload

    def json(self) -> dict:
        return self._payload

    def raise_for_status(self):
        return None


class _FakeAsyncClient:
    """对应 httpx.AsyncClient 的 async with / await client.get 用法。"""

    def __init__(self, outer, *a, **kw):
        self._outer = outer

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, params=None, **kw):
        return self._outer.request(url, params)


class _FakeHttpx:
    """替换 amap 模块内的 httpx,记录请求次数,由 handler 决定返回内容。"""

    def __init__(self, handler):
        self._handler = handler
        self.calls: list = []

    def request(self, url, params):
        self.calls.append((url, params))
        return _FakeResponse(self._handler(url, params))

    def AsyncClient(self, *a, **kw):
        return _FakeAsyncClient(self)


@pytest.fixture
def fake_httpx(monkeypatch):
    """把 amap 模块内的 httpx 换成假货,返回 (fake, handler 持有器)。"""
    holder = {"handler": lambda url, params: {"status": "1"}}
    fake = _FakeHttpx(lambda url, params: holder["handler"](url, params))
    monkeypatch.setattr(amap, "httpx", fake)
    return fake, holder


@pytest.fixture
def make_provider(tmp_path):
    """构造 provider:限速归零、地理缓存指向临时目录,不碰项目 .cache/。"""

    def _make(key: str = "test-key") -> "amap.AmapProvider":
        settings = Settings(amap_api_key=key)
        limiter = RateLimiter(
            state_file=tmp_path / "ratelimit.json",
            min_interval=0,
            max_interval=0,
        )
        provider = amap.AmapProvider(settings, limiter)
        provider._cache_file = tmp_path / "amap_geo.json"
        provider._geo = {}
        # 照片/酒店缓存同样指向临时目录,不碰项目 .cache/
        provider._photos_file = tmp_path / "amap_photos.json"
        provider._photos = {}
        if hasattr(provider, "_hotels_file"):  # 酒店名录缓存(本轮新增)
            provider._hotels_file = tmp_path / "amap_hotels.json"
            provider._hotels = {}
        return provider

    return _make


_GEOCODE_PAYLOAD = {
    "status": "1",
    "geocodes": [{"location": "108.9402,34.3416", "formatted_address": "陕西省西安市"}],
}
_DRIVING_PAYLOAD = {
    "status": "1",
    "route": {"paths": [{"distance": "120000", "duration": "7200"}]},
}


def test_geocode_parses_coordinates(fake_httpx, make_provider):
    fake, holder = fake_httpx
    holder["handler"] = lambda url, params: _GEOCODE_PAYLOAD
    provider = make_provider()

    async def run():
        return await provider._geocode("西安")

    assert asyncio.run(run()) == "108.9402,34.3416"


def test_geocode_cache_hit_skips_second_request(fake_httpx, make_provider):
    fake, holder = fake_httpx
    holder["handler"] = lambda url, params: _GEOCODE_PAYLOAD
    provider = make_provider()

    async def run():
        first = await provider._geocode("西安")
        second = await provider._geocode("西安")
        return first, second

    first, second = asyncio.run(run())
    assert first == second == "108.9402,34.3416"
    assert len(fake.calls) == 1  # 第二次命中缓存,不再发请求


def test_driving_summary_without_key_returns_empty(fake_httpx, make_provider):
    fake, _ = fake_httpx
    provider = make_provider(key="")
    assert asyncio.run(provider.driving_summary([("北京", "西安")])) == ""
    assert fake.calls == []  # 无 key 不应发请求


def test_driving_summary_text_format(fake_httpx, make_provider):
    fake, holder = fake_httpx

    def _handler(url, params):
        if "geocode" in url:
            return _GEOCODE_PAYLOAD
        return _DRIVING_PAYLOAD

    holder["handler"] = _handler
    provider = make_provider()
    text = asyncio.run(provider.driving_summary([("北京", "西安")]))
    assert "北京 → 西安" in text
    assert "120 公里" in text  # 120000 米 → 120 公里
    assert "2 小时" in text  # 7200 秒 → 120 分钟 → 2 小时


def test_driving_summary_failure_returns_empty(fake_httpx, make_provider):
    fake, holder = fake_httpx

    def _boom(url, params):
        raise RuntimeError("network down")

    holder["handler"] = _boom
    provider = make_provider()
    assert asyncio.run(provider.driving_summary([("北京", "西安")])) == ""


def test_weather_summary_failure_returns_empty(fake_httpx, make_provider):
    fake, holder = fake_httpx

    def _boom(url, params):
        raise RuntimeError("network down")

    holder["handler"] = _boom
    provider = make_provider()
    assert asyncio.run(provider.weather_summary(["西安"])) == ""


# ---------- 本轮升级:路径规划链接 / 静态路线图 / 酒店摘要 ----------
# 契约:nav_links(legs)->list[dict]、static_map_url(cities)->str(代理包装)、
# hotel_summary(destinations)->str(失败 '');均为并行任务新增,未落地前跳过

_HAS_NAV_LINKS = hasattr(amap.AmapProvider, "nav_links")
_HAS_STATIC_MAP = hasattr(amap.AmapProvider, "static_map_url")
_HAS_HOTEL_SUMMARY = hasattr(amap.AmapProvider, "hotel_summary")


def _run(value):
    """兼容同步/异步两种实现。"""
    if inspect.isawaitable(value):
        return asyncio.run(value)
    return value


# POI 文本搜索(酒店)响应体
_HOTEL_PAYLOAD = {
    "status": "1",
    "pois": [
        {"name": "大理古城客栈", "type": "住宿服务;宾馆酒店;经济型连锁酒店",
         "address": "大理市古城人民路 1 号"},
        {"name": "洱海海景酒店", "type": "住宿服务;宾馆酒店;高档酒店",
         "address": "大理市洱海生态廊道旁"},
    ],
}


@pytest.mark.skipif(not _HAS_NAV_LINKS, reason="AmapProvider.nav_links 尚未就绪")
def test_nav_links_urls_have_from_and_to(fake_httpx, make_provider):
    fake, holder = fake_httpx
    holder["handler"] = lambda url, params: _GEOCODE_PAYLOAD
    provider = make_provider()

    links = _run(provider.nav_links([("成都", "大理"), ("大理", "成都")]))
    assert isinstance(links, list) and len(links) == 2
    for link in links:
        assert isinstance(link, dict)
        assert link.get("label") and link.get("url")
        assert "uri.amap.com/navigation" in link["url"]
        assert "from=" in link["url"] and "to=" in link["url"]


@pytest.mark.skipif(not _HAS_STATIC_MAP, reason="AmapProvider.static_map_url 尚未就绪")
def test_static_map_url_is_proxied(fake_httpx, make_provider):
    fake, holder = fake_httpx
    holder["handler"] = lambda url, params: _GEOCODE_PAYLOAD
    provider = make_provider()

    url = _run(provider.static_map_url(["西安", "成都"]))
    assert isinstance(url, str)
    # 走本站静态图端点,高德 key 不出现在下发给前端的 URL 里
    assert url.startswith("/api/v1/amap/staticmap?locs=")
    assert "key=" not in url


@pytest.mark.skipif(not _HAS_HOTEL_SUMMARY, reason="AmapProvider.hotel_summary 尚未就绪")
def test_hotel_summary_text_format(fake_httpx, make_provider):
    fake, holder = fake_httpx
    holder["handler"] = lambda url, params: _HOTEL_PAYLOAD
    provider = make_provider()

    text = _run(provider.hotel_summary(["大理"]))
    assert "酒店参考" in text
    assert "大理古城客栈" in text


@pytest.mark.skipif(not _HAS_HOTEL_SUMMARY, reason="AmapProvider.hotel_summary 尚未就绪")
def test_hotel_summary_failure_returns_empty(fake_httpx, make_provider):
    fake, holder = fake_httpx

    def _boom(url, params):
        raise RuntimeError("network down")

    holder["handler"] = _boom
    provider = make_provider()
    assert _run(provider.hotel_summary(["大理"])) == ""
