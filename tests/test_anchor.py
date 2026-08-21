"""锚点就近定位(geocode_poi_near)的离线测试:防止全国同名地点错位。

契约:
- geocode_poi_near(name, anchors, max_km=80):place/around 就近检索,
  结果须落在任一锚点 max_km 内,否则尝试下一个锚点/全国兜底,仍超距则丢弃;
- planner._locate_stops 优先走 geocode_destination + geocode_poi_near 契约。
"""
import asyncio

import pytest

amap_mod = pytest.importorskip("app.platforms.amap")
planner_mod = pytest.importorskip("app.core.planner")

from app.config import Settings
from app.platforms.ratelimit import RateLimiter

AmapProvider = amap_mod.AmapProvider
haversine_km = amap_mod.haversine_km

_ANCHOR = "103.60,30.90"      # 青城山一带
_FAR = "116.41,39.90"         # 北京(全国同名错位点)
_NEAR = "103.61,30.91"        # 青城山附近


def _provider(tmp_path):
    settings = Settings(amap_api_key="fake", secrets_dir=str(tmp_path))
    limiter = RateLimiter(tmp_path / "rl.json", 0.01, 0.02, 1000)
    return AmapProvider(settings, limiter)


def _patch_search(provider, around_loc, national_loc):
    """不触网:直接替换 around 检索与全国检索的返回值。"""
    async def fake_around(name, anchor, radius_m=30000):
        return around_loc

    async def fake_national(name, city=""):
        return national_loc

    provider._search_around = fake_around
    provider.geocode_poi = fake_national
    provider._geo = {}


def test_haversine_sanity():
    assert haversine_km(_ANCHOR, _ANCHOR) == 0
    # 青城山 → 北京 约 1500km 量级
    assert 1000 < haversine_km(_ANCHOR, _FAR) < 2500
    assert haversine_km(_ANCHOR, _NEAR) < 5


def test_near_result_accepted(tmp_path):
    p = _provider(tmp_path)
    _patch_search(p, _NEAR, _FAR)
    loc = asyncio.run(p.geocode_poi_near("老君阁", [_ANCHOR]))
    assert loc == _NEAR


def test_far_result_rejected_everywhere(tmp_path):
    """around 与全国兜底都超距 → 丢弃,绝不让北京的老君阁混进青城山。"""
    p = _provider(tmp_path)
    _patch_search(p, _FAR, _FAR)
    loc = asyncio.run(p.geocode_poi_near("老君阁", [_ANCHOR]))
    assert loc is None


def test_national_fallback_validated_by_distance(tmp_path):
    """around 没搜到(None)时全国兜底,但兜底结果也须在锚点附近。"""
    p = _provider(tmp_path)
    _patch_search(p, None, _NEAR)
    assert asyncio.run(p.geocode_poi_near("天师洞", [_ANCHOR])) == _NEAR

    p2 = _provider(tmp_path / "b")
    _patch_search(p2, None, _FAR)
    assert asyncio.run(p2.geocode_poi_near("天师洞", [_ANCHOR])) is None


def test_multi_anchor_second_city_accepted(tmp_path):
    """多目的地:离第一个锚点远、离第二个锚点近的点应被接受。"""
    p = _provider(tmp_path)
    _patch_search(p, _NEAR, None)
    anchors = [_FAR, _ANCHOR]  # 北京锚点 + 青城山锚点
    assert asyncio.run(p.geocode_poi_near("老君阁", anchors)) == _NEAR


def test_planner_drops_mislocated_stops(tmp_path):
    """planner 集成:同名错位点(北京的老君阁)不进本地路线图。"""
    import json

    from app.llm.base import LLMProvider
    from app.models.request import TravelRequest

    plan_json = json.dumps({
        "summary": "青城山两日游",
        "itinerary": [{"day": 1, "title": "登山", "activities": [], "meals": [],
                       "accommodation": "", "transport": "", "estimated_cost": 100}],
        "budget_breakdown": [],
        "route_stops": [{"name": "青城山站", "day": 1}, {"name": "老君阁", "day": 1}],
    }, ensure_ascii=False)

    class FakeLLM(LLMProvider):
        async def chat(self, system, user, fast=False):
            return plan_json

        def chat_stream(self, system, user, fast=False):
            raise NotImplementedError

    class FakeAmap:
        async def nav_links(self, legs, mode="car"):
            return []

        async def static_map_url(self, cities):
            return ""

        async def hotel_summary(self, d):
            return ""

        async def driving_summary(self, legs):
            return ""

        async def weather_summary(self, d):
            return ""

        async def geocode_destination(self, name):
            return _ANCHOR

        async def geocode_poi_near(self, name, anchors, max_km=80.0):
            # 模拟真实契约:青城山站定位成功;老君阁只有北京的同名点 → None
            return _NEAR if name == "青城山站" else None

    class FakeAgg:
        async def gather(self, queries, platform_queries, on_result=None):
            return []

    settings = Settings(amap_api_key="", enabled_platforms="", secrets_dir=str(tmp_path))
    planner = planner_mod.TravelPlanner(settings, FakeLLM())
    planner.rail = None
    planner.aggregator = FakeAgg()
    planner.amap = FakeAmap()
    req = TravelRequest(
        departure="绵阳", destinations=["青城山"], return_to="绵阳",
        budget=2000, days=2, preferences="",
    )
    plan = asyncio.run(planner.plan(req))
    # 只有青城山站一个有效点:出单点图,且不存在指向错位点的链接
    assert plan.local_map_image.startswith("/api/v1/amap/staticmap?locs=")
    assert not any("老君阁" in l.label for l in plan.map_links)
