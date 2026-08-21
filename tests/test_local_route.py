"""目的地内路线(local_map_image/本地导航链接)的离线测试。

契约:
- LLM 攻略 JSON 可带 route_stops: [{name, day}](游览顺序的主要停靠点);
- planner 用 amap.geocode_poi 逐点定位,产出 local_map_image
  (/api/v1/amap/staticmap?locs= 路径,无 key),并按用户当地交通方式
  (偏好中的 自驾/租车/包车→car、公共交通→bus)生成相邻停靠点导航链接。
"""
import asyncio
import json

import pytest

plan_models = pytest.importorskip("app.models.plan")
planner_mod = pytest.importorskip("app.core.planner")

from app.config import Settings
from app.llm.base import LLMProvider
from app.models.request import TravelRequest

TravelPlan = plan_models.TravelPlan
TravelPlanner = planner_mod.TravelPlanner

_HAS_LOCAL = {"route_stops", "local_map_image"} <= set(TravelPlan.model_fields)

PLAN_JSON = json.dumps({
    "summary": "绵阳到平武两日自驾游",
    "itinerary": [
        {"day": 1, "title": "报恩寺", "activities": ["上午报恩寺"], "meals": [],
         "accommodation": "平武县城", "transport": "驾车", "estimated_cost": 500},
        {"day": 2, "title": "天母湖", "activities": ["上午天母湖"], "meals": [],
         "accommodation": "", "transport": "驾车", "estimated_cost": 400},
    ],
    "budget_breakdown": [{"category": "交通", "amount": 800, "note": ""}],
    "route_stops": [
        {"name": "平武县城", "day": 1},
        {"name": "报恩寺", "day": 1},
        {"name": "天母湖", "day": 2},
    ],
}, ensure_ascii=False)

# 假坐标:县城/报恩寺/天母湖
_FAKE_GEO = {
    "平武县城": "104.5,32.4",
    "报恩寺": "104.55,32.41",
    "天母湖": "104.7,32.5",
}


class FakeLLM(LLMProvider):
    async def chat(self, system: str, user: str, fast: bool = False) -> str:
        return PLAN_JSON

    def chat_stream(self, system: str, user: str, fast: bool = False):
        raise NotImplementedError


class _FakeAmap:
    async def nav_links(self, legs, mode: str = "car") -> list[dict]:
        return []

    async def static_map_url(self, cities) -> str:
        return "/api/v1/amap/staticmap?locs=104.0,30.0;104.5,32.4"

    async def hotel_summary(self, destinations) -> str:
        return ""

    async def driving_summary(self, legs) -> str:
        return ""

    async def weather_summary(self, destinations) -> str:
        return ""

    async def geocode_poi(self, name, city: str = ""):
        return _FAKE_GEO.get(name)


class _FakeAggregator:
    async def gather(self, queries, platform_queries, on_result=None) -> list:
        return []


def _make_planner(tmp_path, preferences: str) -> TravelPlanner:
    settings = Settings(
        amap_api_key="", enabled_platforms="", secrets_dir=str(tmp_path)
    )
    planner = TravelPlanner(settings, FakeLLM())
    planner.rail = None
    planner.aggregator = _FakeAggregator()
    planner.amap = _FakeAmap()
    return planner


def _req(preferences: str) -> TravelRequest:
    return TravelRequest(
        departure="绵阳", destinations=["平武"], return_to="绵阳",
        budget=3000, days=2, preferences=preferences,
    )


@pytest.mark.skipif(not _HAS_LOCAL, reason="route_stops/local_map_image 未落地")
def test_local_map_image_and_drive_links(tmp_path):
    planner = _make_planner(tmp_path, "当地租车自驾")
    plan = asyncio.run(planner.plan(_req("当地租车自驾")))

    assert plan.local_map_image.startswith("/api/v1/amap/staticmap?locs=")
    assert "key=" not in plan.local_map_image
    # 三个停靠点全部进入坐标串
    for coord in _FAKE_GEO.values():
        assert any(coord.replace(",", "%2C") in plan.local_map_image or coord in plan.local_map_image for _ in [0])

    local_links = [l for l in plan.map_links if "报恩寺" in l.label]
    assert local_links, "应有相邻停靠点导航链接"
    assert "驾车导航" in local_links[0].label
    assert "mode=car" in local_links[0].url


@pytest.mark.skipif(not _HAS_LOCAL, reason="route_stops/local_map_image 未落地")
def test_local_links_follow_public_transit(tmp_path):
    planner = _make_planner(tmp_path, "当地公共交通")
    plan = asyncio.run(planner.plan(_req("当地公共交通")))

    local_links = [l for l in plan.map_links if "报恩寺" in l.label]
    assert local_links, "应有相邻停靠点导航链接"
    assert "公交导航" in local_links[0].label
    assert "mode=bus" in local_links[0].url


def test_nav_mode_mapping():
    from app.core.planner import _nav_mode

    assert _nav_mode("当地租车自驾") == "car"
    assert _nav_mode("当地包车") == "car"
    assert _nav_mode("当地公共交通") == "bus"
    assert _nav_mode("骑行") == "ride"
    assert _nav_mode("") == "car"  # 默认驾车
