"""TravelPlanner 组装离线测试:FakeLLM + 假高德/假聚合,不触网、不需要任何 key。

覆盖本轮契约:攻略的 map_image / map_links 由代码调用高德填充,
模型输出里没有这些字段也能填上。上游(模型字段、planner 填充逻辑)
未落地时整组跳过,落地后自动生效。
"""
import asyncio
import inspect
import json

import pytest

plan_models = pytest.importorskip("app.models.plan")
planner_mod = pytest.importorskip("app.core.planner")

from app.config import Settings
from app.llm.base import LLMProvider
from app.models.request import TravelRequest

TravelPlan = plan_models.TravelPlan
TravelPlanner = planner_mod.TravelPlanner

# map_image/map_links 字段与 planner 端填充逻辑分属不同并行任务,两侧都落地才生效
_HAS_MAP_FIELDS = {"map_image", "map_links"} <= set(TravelPlan.model_fields)
try:
    _PLANNER_FILLS = "map_links" in inspect.getsource(TravelPlanner.plan)
except (TypeError, OSError):  # pragma: no cover - 源码不可读时按未落地处理
    _PLANNER_FILLS = False
_READY = _HAS_MAP_FIELDS and _PLANNER_FILLS

# 合法攻略 JSON:故意不含 map_image/map_links,验证由代码补齐
PLAN_JSON = json.dumps({
    "summary": "成都飞大理后租车自驾五日游",
    "itinerary": [
        {"day": 1, "title": "飞抵大理,机场取车",
         "activities": ["上午飞大理", "下午取车逛古城", "晚上人民路夜市"],
         "meals": ["乳扇、喜洲粑粑"], "accommodation": "大理古城客栈",
         "transport": "飞机+当地租车", "estimated_cost": 1200},
    ],
    "budget_breakdown": [
        {"category": "交通", "amount": 3000, "note": "机票+租车"},
        {"category": "住宿", "amount": 1500, "note": "古城客栈 4 晚"},
    ],
    "transport_tips": ["成都飞大理,当地租车自驾"],
    "accommodation_tips": ["住古城或洱海边"],
}, ensure_ascii=False)


class FakeLLM(LLMProvider):
    """固定输出一段合法攻略 JSON 的假 LLM。"""

    def __init__(self, output: str):
        self._output = output

    async def chat(self, system: str, user: str, fast: bool = False) -> str:
        return self._output

    def chat_stream(self, system: str, user: str, fast: bool = False):
        raise NotImplementedError


class _FakeAmap:
    """假高德:结构对齐 AmapProvider 新契约(nav_links/static_map_url/hotel_summary)。"""

    async def driving_summary(self, legs) -> str:
        return ""

    async def weather_summary(self, destinations) -> str:
        return ""

    async def hotel_summary(self, destinations) -> str:
        return "=== 酒店参考(高德)===\n大理:大理古城客栈"

    async def nav_links(self, legs) -> list[dict]:
        return [
            {
                "label": f"{a} → {b}",
                "url": (
                    "https://uri.amap.com/navigation"
                    f"?from=104.06,30.57,{a}&to=100.22,25.60,{b}&mode=car"
                ),
            }
            for a, b in legs
        ]

    async def static_map_url(self, cities) -> str:
        return "/api/v1/amap/staticmap?locs=104.06,30.57;100.22,25.60"


class _FakeAggregator:
    """假聚合搜索:不触网,返回空资料列表。"""

    async def gather(self, queries, platform_queries, on_result=None) -> list:
        return []


def _field(link, name: str) -> str:
    """map_links 元素可能是 MapLink 或 dict,宽松取值。"""
    if isinstance(link, dict):
        return link.get(name, "")
    return getattr(link, name, "")


@pytest.mark.skipif(not _READY, reason="TravelPlan.map_* 字段或 planner 填充逻辑未落地")
def test_planner_fills_map_fields_from_code(tmp_path):
    async def run():
        settings = Settings(
            amap_api_key="",  # registry 不建真高德实例,统一用 _FakeAmap
            enabled_platforms="",  # 不建 12306/内容平台,避免任何真实请求
            secrets_dir=str(tmp_path),
        )
        planner = TravelPlanner(settings, FakeLLM(PLAN_JSON))
        planner.rail = None
        planner.aggregator = _FakeAggregator()
        planner.amap = _FakeAmap()
        req = TravelRequest(
            departure="成都", destinations=["大理"], return_to="成都",
            budget=6000, days=5, preferences="当地租车自驾",
        )
        return await planner.plan(req)

    plan = asyncio.run(run())
    # 模型输出的正常字段不受影响
    assert plan.summary == "成都飞大理后租车自驾五日游"
    assert len(plan.itinerary) == 1
    # 模型 JSON 里没有 map_*,必须由代码填充
    assert "map_links" not in json.loads(PLAN_JSON)
    assert plan.map_image.startswith("/api/v1/amap/staticmap?locs=")
    assert "key=" not in plan.map_image  # 高德 key 不下发到前端
    assert len(plan.map_links) >= 1
    urls = [_field(link, "url") for link in plan.map_links]
    assert all("from=" in u and "to=" in u for u in urls)
    assert any("uri.amap.com/navigation" in u for u in urls)
