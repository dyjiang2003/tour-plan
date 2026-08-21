"""主编排:需求 → 生成查询 → 聚合搜索(引擎+平台)→ 12306 票价 → LLM 综合 → 结构化攻略。"""
import asyncio
import json
import re
from datetime import date, timedelta
from urllib.parse import quote

from app.config import Settings
from app.llm.base import LLMProvider
from app.models.plan import MapLink, Source, TravelPlan
from app.models.request import TravelRequest
from app.platforms.amap import MODE_LABELS, nav_url
from app.platforms.base import PlatformError
from app.platforms.registry import PlatformRegistry
from app.search.aggregator import SearchAggregator, SearchDoc

from .queries import build_platform_queries, build_queries

_MAX_SOURCES = 20


def _nav_mode(preferences: str) -> str:
    """从偏好里解析当地交通方式,映射到高德导航模式(car/bus/walk/ride)。"""
    if re.search(r"自驾|租车|包车", preferences):
        return "car"
    if re.search(r"公共交通|公交|地铁", preferences):
        return "bus"
    if re.search(r"步行", preferences):
        return "walk"
    if re.search(r"骑行", preferences):
        return "ride"
    return "car"  # 默认驾车(打车/出租车也走驾车模式)

_SYSTEM_PROMPT = """你是一名资深旅行规划师。根据用户给出的检索资料和旅行需求,输出一份 JSON 格式的旅行攻略。
严格只输出 JSON,不要输出任何其他文字。JSON 结构如下:
{
  "summary": "整体概述,150字以内",
  "itinerary": [
    {"day": 1, "title": "当天主题", "activities": ["上午/下午/晚上的具体安排"],
     "meals": ["餐饮建议"], "accommodation": "住宿建议", "transport": "当日交通",
     "estimated_cost": 0}
  ],
  "budget_breakdown": [
    {"category": "交通/住宿/门票/餐饮/其他", "amount": 0, "note": "说明"}
  ],
  "transport_tips": ["大交通及当地交通建议"],
  "accommodation_tips": ["住宿区域及价位建议"],
  "ticket_tips": ["门票价格、预约及购票平台建议"],
  "food_tips": ["美食建议"],
  "pitfalls": ["避坑提示"],
  "packing_list": ["出行必备物品,结合目的地气候与行程活动"],
  "best_season": "目的地最佳出行季节与天气提示",
  "route_stops": [{"name": "目的地内主要景点/停靠点", "day": 1}]
}
要求:
- 行程天数必须等于用户要求的天数,多目的地要合理分配天数与顺序;
- 每天行程具体到上午/下午/晚上;
- budget_breakdown 各项之和不得超过用户总预算;预算为全员总预算,餐饮、门票等按出游人数考虑人均与合计;
- 火车票价以"12306 票价参考"一节的数据为准;其余信息尽量基于检索资料,
  资料中没有或不确定的内容要注明"建议出行前核实";
- estimated_cost、amount 为数字,单位元;
- 若用户选择本地租车/包车,交通建议中给出取还车点建议、日均租车费用参考与驾驶注意事项;
- packing_list 结合目的地气候、行程活动给出必备物品;best_season 说明最佳出行季节及天气注意事项;
- route_stops 按游览顺序列出目的地内的主要景点/停靠点(最多 10 个,只含核心景点与中转点,
  不含酒店餐厅),name 要具体到可地图定位(如"报恩寺"而非"古寺"),day 为对应行程天数。"""


def _format_user_prompt(
    req: TravelRequest, docs: list[SearchDoc], rail_text: str, amap_text: str = ""
) -> str:
    parts = [
        "=== 旅行需求 ===",
        f"当前日期:{date.today().isoformat()}",
        f"出发地:{req.departure}",
        f"目的地:{', '.join(req.destinations)}",
        f"返回地:{req.return_to}",
        f"总预算:{req.budget:g} 元",
        f"游玩天数:{req.days} 天",
        f"出游人数:{req.travelers} 人",
        f"个人偏好:{req.preferences or '无'}",
    ]
    if req.trip_type:
        parts.append(f"出游类型:{req.trip_type}")
    if req.start_date:
        parts.append(f"出行日期:{req.start_date.isoformat()}")
    if rail_text:
        parts += ["", rail_text]
    if amap_text:
        parts += ["", amap_text]
    parts += ["", "=== 检索到的资料 ==="]
    for i, d in enumerate(docs, 1):
        body = d.content or d.snippet
        if not body:
            continue
        parts.append(f"[{i}] {d.title}\nURL: {d.url}\n{body}\n")
    return "\n".join(parts)


def _clean_money(data: dict) -> dict:
    """把模型写成 "¥500"/"500元" 的字符串金额转成数字,避免字段校验失败。"""
    def to_num(v):
        if isinstance(v, str):
            m = re.search(r"-?\d+(?:\.\d+)?", v.replace(",", ""))
            if m:
                return float(m.group())
        return v

    itinerary = data.get("itinerary")
    if isinstance(itinerary, list):
        for day in itinerary:
            if isinstance(day, dict) and "estimated_cost" in day:
                day["estimated_cost"] = to_num(day["estimated_cost"])
    budget = data.get("budget_breakdown")
    if isinstance(budget, list):
        for item in budget:
            if isinstance(item, dict) and "amount" in item:
                item["amount"] = to_num(item["amount"])
    return data


def _extract_json(text: str) -> dict | None:
    """从模型输出中提取 JSON,兼容 ```json 围栏和前后杂文本。"""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return _clean_money(json.loads(text))
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return _clean_money(json.loads(text[start : end + 1]))
        except json.JSONDecodeError:
            return None
    return None


class TravelPlanner:
    def __init__(self, settings: Settings, llm: LLMProvider):
        self.settings = settings
        self.llm = llm
        registry = PlatformRegistry(settings)
        self.aggregator = SearchAggregator(settings, registry.content_providers())
        self.rail = registry.rail_provider()
        # 高德插件由 registry 可选提供,未实现/未配置时为 None
        amap_getter = getattr(registry, "amap_provider", None)
        self.amap = amap_getter() if callable(amap_getter) else None

    @staticmethod
    def _emit(on_event, event: str, **data) -> None:
        """向前端/SSE 推送进度事件;on_event 为同步回调。"""
        if on_event:
            on_event(event, data)

    async def plan(self, req: TravelRequest, on_event=None) -> TravelPlan:
        queries = build_queries(req)
        platform_queries = build_platform_queries(req)
        self._emit(
            on_event, "stage", stage="queries",
            message=f"已生成 {len(queries)} 条检索查询", count=len(queries),
        )
        # 检索、票价与高德数据查询并行;平台插件失败已在各自内部兜底
        docs, rail_text, amap_text = await asyncio.gather(
            self.aggregator.gather(
                queries,
                platform_queries,
                on_result=lambda d: self._emit(
                    on_event, "source", title=d.title, url=d.url
                ),
            ),
            self._rail_section(req),
            self._amap_section(req),
        )
        self._emit(
            on_event, "stage", stage="search_done",
            message=f"检索完成,共 {len(docs)} 篇资料", count=len(docs),
        )
        if rail_text:
            self._emit(
                on_event, "stage", stage="rail_done", message="12306 票价查询完成"
            )
        self._emit(on_event, "stage", stage="llm_start", message="大模型综合生成中…")
        user_prompt = _format_user_prompt(req, docs, rail_text, amap_text)

        content = await self.llm.chat(_SYSTEM_PROMPT, user_prompt)
        data = _extract_json(content)
        if data is None:
            # 让模型自我修正一次
            content = await self.llm.chat(
                _SYSTEM_PROMPT,
                user_prompt + "\n\n注意:上一次输出不是合法 JSON,请严格只输出 JSON。",
            )
            data = _extract_json(content)

        sources = [
            Source(title=d.title, url=d.url)
            for d in docs[:_MAX_SOURCES]
            if d.content or d.snippet
        ]
        if data is None:
            return TravelPlan(
                summary="模型输出解析失败,raw 字段为原始输出", raw=content, sources=sources
            )

        known = {
            k: v
            for k, v in data.items()
            # map_* 由代码填充,不接受模型产出
            if k in TravelPlan.model_fields
            and k not in ("map_image", "map_links", "local_map_image")
        }
        try:
            plan = TravelPlan(**known)
        except Exception:
            return TravelPlan(
                summary="模型输出字段校验失败,raw 字段为原始输出",
                raw=content,
                sources=sources,
            )
        plan.sources = sources
        await self._fill_map(plan, req)
        return plan

    async def _fill_map(self, plan: TravelPlan, req: TravelRequest) -> None:
        """攻略末尾补导航链接与路线图:城际往返 + 目的地内停靠点动线;失败静默跳过。"""
        if not self.amap:
            return
        try:
            # 城市序列:出发地 + 各目的地 + 返回地,去重保持顺序
            cities = list(
                dict.fromkeys([req.departure, *req.destinations, req.return_to])
            )
            links, image = await asyncio.gather(
                self.amap.nav_links(self._legs(req)),
                self.amap.static_map_url(cities),
            )
            plan.map_links = [MapLink(**link) for link in links]
            plan.map_image = image
            await self._fill_local_map(plan, req)
        except Exception:
            pass  # 地图增强失败不影响攻略本身

    async def _fill_local_map(self, plan: TravelPlan, req: TravelRequest) -> None:
        """按 route_stops 顺序绘制目的地内路线图,并生成与当地交通方式匹配的导航链接。"""
        if not plan.route_stops:
            return
        coords, names = await self._locate_stops(plan, req)
        if not coords:
            return
        locs = ";".join(coords)
        plan.local_map_image = f"/api/v1/amap/staticmap?locs={quote(locs, safe='')}"
        if len(coords) >= 2:
            mode = _nav_mode(req.preferences)
            label = MODE_LABELS.get(mode, "驾车")
            for i in range(len(coords) - 1):
                plan.map_links.append(
                    MapLink(
                        label=f"{names[i]} → {names[i + 1]}({label}导航)",
                        url=nav_url(coords[i], coords[i + 1], mode),
                    )
                )

    async def _locate_stops(
        self, plan: TravelPlan, req: TravelRequest
    ) -> tuple[list[str], list[str]]:
        """逐点定位 route_stops;优先锚点就近检索,剔除全国同名错位点。"""
        coords: list[str] = []
        names: list[str] = []
        geo_near = getattr(self.amap, "geocode_poi_near", None)
        geo_dest = getattr(self.amap, "geocode_destination", None)
        if callable(geo_near) and callable(geo_dest):
            # 每个目的地城市一个锚点(多目的地兼容)
            anchors = []
            for d in dict.fromkeys(req.destinations):
                loc = await geo_dest(d)
                if loc:
                    anchors.append(loc)
            if not anchors:
                return coords, names
            for stop in plan.route_stops[:10]:
                loc = await geo_near(stop.name, anchors)
                if loc:
                    coords.append(loc)
                    names.append(stop.name)
            return coords, names
        # 回退:旧契约,城市限定检索
        geo = getattr(self.amap, "geocode_poi", None)
        if not callable(geo):
            return coords, names
        city = req.destinations[0] if req.destinations else ""
        for stop in plan.route_stops[:10]:
            loc = await geo(stop.name, city)
            if loc:
                coords.append(loc)
                names.append(stop.name)
        return coords, names

    @staticmethod
    def _legs(req: TravelRequest) -> list[tuple[str, str]]:
        """交通段:出发地→各目的地→返回地,去重保持顺序。"""
        legs = [(req.departure, req.destinations[0])]
        legs += list(zip(req.destinations, req.destinations[1:]))
        legs.append((req.destinations[-1], req.return_to))
        return list(dict.fromkeys(legs))

    async def _rail_section(self, req: TravelRequest) -> str:
        """按交通段查 12306 真实票价注入 prompt。"""
        if not self.rail:
            return ""
        legs = self._legs(req)

        sample_date = req.start_date or (date.today() + timedelta(days=7))
        note = "" if req.start_date else ",未指定出行日,仅供参考"
        lines = [f"=== 12306 票价参考({sample_date.isoformat()}{note})==="]
        for a, b in legs:
            try:
                trains = await self.rail.query_trains(a, b, sample_date, max_results=3)
            except PlatformError as e:
                lines.append(f"{a} → {b}:查询失败({e})")
                continue
            if not trains:
                lines.append(f"{a} → {b}:当日未查到直达车次,可考虑中转")
                continue
            for t in trains:
                prices = " ".join(
                    f"{k}{v}" for k, v in t.seat_prices.items()
                )
                lines.append(
                    f"{a} → {b}:{t.train_no} {t.depart_time}-{t.arrive_time}"
                    f"(历时{t.duration}) {prices}"
                )
        return "\n".join(lines)

    async def _amap_section(self, req: TravelRequest) -> str:
        """高德数据:交通段驾车摘要 + 目的地天气 + 酒店名录;无 key/未实现/失败时静默跳过。"""
        if not self.amap:
            return ""
        try:
            driving, weather, hotels = await asyncio.gather(
                self.amap.driving_summary(self._legs(req)),
                self.amap.weather_summary(req.destinations),
                self._hotel_section(req),
            )
        except Exception:
            return ""
        return "\n\n".join(t for t in (driving, weather, hotels) if t)

    async def _hotel_section(self, req: TravelRequest) -> str:
        """高德酒店名录文本段;hotel_summary 未实现或失败时返回 ''。"""
        hotel_fn = getattr(self.amap, "hotel_summary", None)
        if not callable(hotel_fn):
            return ""
        try:
            return await hotel_fn(req.destinations)
        except Exception:
            return ""
