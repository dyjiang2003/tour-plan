"""图片解析(ImageResolver)离线测试:mock ddgs 图片搜索与 httpx 校验链,不触网。

覆盖契约:photo_for(name, city='') / photos_for(places, city=''),
DuckDuckGo 图片综合搜索 + 逐张校验(有效图/非图 content-type/小图)+ 高德兜底。
app/search/images.py 由并行任务提供,未落地前整文件跳过。
"""
import asyncio
import inspect

import httpx
import pytest

# 契约文件由并行任务提供,未落地前整文件跳过
images_mod = pytest.importorskip("app.search.images")

from app.config import Settings
from app.platforms.amap import AmapProvider

ImageResolver = images_mod.ImageResolver

GOOD_A = "https://img.example/a.jpg"
GOOD_B = "https://img.example/b.jpg"
AMAP_URL = "https://amap.example/poi.jpg"

_BIG = b"\xff\xd8\xff\xe0" + b"0" * 200_000  # 足够大的『图片』字节
_SMALL = b"\xff\xd8" + b"0" * 8              # 明显的小图


def _ddgs_hit(url, width=1600, height=1200):
    """ddgs images() 的单条结果结构。"""
    return {"title": "photo", "image": url, "thumbnail": url,
            "url": "https://page.example/", "width": width, "height": height}


class FakeDDGS:
    """假 DDGS:images() 返回类属性 results,兼容 with 用法。"""

    results: list = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def images(self, *args, **kwargs):
        return list(type(self).results)


class FakeResp:
    """最小化的 httpx.Response:状态码/头/内容,足够校验链使用;可 await。"""

    def __init__(self, content=_BIG, content_type="image/jpeg", status=200):
        self.status_code = status
        self.is_success = status < 400
        self.content = content
        self.headers = {
            "content-type": content_type,
            "content-length": str(len(content)),
        }

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"status {self.status_code}", request=None, response=None
            )

    def read(self):
        return self.content

    def iter_bytes(self, *args, **kwargs):
        yield self.content

    async def aiter_bytes(self, *args, **kwargs):
        yield self.content

    def __await__(self):
        # 兼容 await client.get(...) 的异步调用方式
        yield
        return self


class _StreamCtx:
    """httpx stream 的同步/异步上下文管理器包装。"""

    def __init__(self, resp):
        self._resp = resp

    def __enter__(self):
        return self._resp

    def __exit__(self, *args):
        return False

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *args):
        return False


class FakeHTTP:
    """按 URL 路由的假 httpx 层:get/head/stream/Client/AsyncClient 用法都接住。"""

    def __init__(self, routes):
        self._routes = dict(routes)
        self.requested: list[str] = []

    def _fetch(self, url):
        url = str(url)
        self.requested.append(url)
        hit = self._routes.get(url)
        if isinstance(hit, Exception):
            raise hit
        return hit if hit is not None else FakeResp(status=404, content_type="text/html")

    # 同步用法:httpx.get / httpx.head / httpx.stream
    def get(self, url, **kwargs):
        return self._fetch(url)

    def head(self, url, **kwargs):
        return self._fetch(url)

    def stream(self, method, url, **kwargs):
        return _StreamCtx(self._fetch(url))

    # Client/AsyncClient:构造返回自身,同步/异步上下文都支持
    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


@pytest.fixture
def fake_net(monkeypatch):
    """装配函数:给定 ddgs 候选与 URL->响应路由,布置好全部网络替身。"""

    def assemble(ddgs_results, routes):
        http = FakeHTTP(routes)
        monkeypatch.setattr(FakeDDGS, "results", list(ddgs_results))
        # 磁盘缓存隔离:不读真实 .cache/images.json,也不往里写
        monkeypatch.setattr(ImageResolver, "_load_cache", lambda self: {})
        monkeypatch.setattr(ImageResolver, "_save_cache", lambda self: None)
        # ddgs 的两种引用方式:images 模块内的 DDGS 名称 / ddgs 包属性
        monkeypatch.setattr(images_mod, "DDGS", FakeDDGS, raising=False)
        try:
            import ddgs as ddgs_pkg
        except ImportError:
            import duckduckgo_search as ddgs_pkg
        monkeypatch.setattr(ddgs_pkg, "DDGS", FakeDDGS, raising=False)
        # httpx:模块级函数 + Client/AsyncClient(全局与 images 模块内引用都盖)
        mapping = {"get": http.get, "head": http.head, "stream": http.stream,
                   "Client": http, "AsyncClient": http}
        for name, fake in mapping.items():
            monkeypatch.setattr(httpx, name, fake, raising=False)
            if name in vars(images_mod):
                monkeypatch.setattr(images_mod, name, fake)
        return http

    return assemble


@pytest.fixture
def fake_amap(monkeypatch):
    """把高德 poi_photo 换成假实现(异步,与真实签名一致),返回固定图 URL。"""
    calls = []

    async def fake_poi_photo(self, keyword, city=""):
        calls.append((keyword, city))
        return AMAP_URL

    monkeypatch.setattr(AmapProvider, "poi_photo", fake_poi_photo, raising=False)
    fake_poi_photo.calls = calls
    return fake_poi_photo


class _FakeLimiter:
    """不限速的假 RateLimiter。"""

    async def acquire(self, name: str):
        return None


def _resolver(settings: Settings | None = None):
    """按真实签名构造 ImageResolver(settings, limiter)。"""
    return ImageResolver(settings or Settings(), _FakeLimiter())


def _call(fn, *args, **kwargs):
    """同步/异步实现都能调:返回协程就跑完它。"""

    async def main():
        value = fn(*args, **kwargs)
        if inspect.isawaitable(value):
            value = await value
        return value

    return asyncio.run(main())


def test_photo_for_returns_first_valid_image(fake_net):
    http = fake_net([_ddgs_hit(GOOD_A), _ddgs_hit(GOOD_B)],
                    {GOOD_A: FakeResp(), GOOD_B: FakeResp()})
    resolver = _resolver()
    url = _call(resolver.photo_for, "西湖", city="杭州")
    assert url == GOOD_A
    assert GOOD_B not in http.requested  # 第一张就有效,逐张校验短路


def test_photo_for_skips_non_image_content_type(fake_net):
    fake_net([_ddgs_hit(GOOD_A), _ddgs_hit(GOOD_B)],
             {GOOD_A: FakeResp(content_type="text/html", content=b"<html></html>"),
              GOOD_B: FakeResp()})
    resolver = _resolver()
    assert _call(resolver.photo_for, "西湖", city="杭州") == GOOD_B


def test_photo_for_skips_too_small_image(fake_net):
    # 小图在两个层面都可识别:ddgs 元数据尺寸小 + 实际内容字节少
    fake_net([_ddgs_hit(GOOD_A, width=64, height=64), _ddgs_hit(GOOD_B)],
             {GOOD_A: FakeResp(content=_SMALL), GOOD_B: FakeResp()})
    resolver = _resolver()
    assert _call(resolver.photo_for, "西湖", city="杭州") == GOOD_B


def test_photo_for_falls_back_to_amap_when_all_fail(fake_net, fake_amap):
    # 三种失败混在一起:网络异常 / 非图 content-type / 小图
    fake_net(
        [_ddgs_hit(GOOD_A), _ddgs_hit(GOOD_B), _ddgs_hit("https://img.example/c.jpg")],
        {GOOD_A: httpx.ConnectError("boom"),
         GOOD_B: FakeResp(content_type="text/html", content=b"<html/>"),
         "https://img.example/c.jpg": FakeResp(content=_SMALL)},
    )
    # 高德兜底只在配置了 amap_api_key 时启用
    resolver = _resolver(Settings(amap_api_key="test-key"))
    url = _call(resolver.photo_for, "西湖", city="杭州")
    assert url == AMAP_URL
    assert fake_amap.calls
    assert fake_amap.calls[0][0] == "西湖"


def test_photos_for_returns_one_entry_per_place(fake_net):
    if not hasattr(ImageResolver, "photos_for"):
        pytest.skip("ImageResolver.photos_for 未就绪")
    fake_net([_ddgs_hit(GOOD_A), _ddgs_hit(GOOD_B)],
             {GOOD_A: FakeResp(), GOOD_B: FakeResp()})
    resolver = _resolver()
    places = [{"name": "西湖", "subtitle": "断桥残雪"}, {"name": "灵隐寺"}]
    cards = _call(resolver.photos_for, places, city="杭州")
    assert len(list(cards)) == 2
