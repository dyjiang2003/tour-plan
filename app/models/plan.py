"""输出的旅行攻略结构。"""
from pydantic import BaseModel, Field


class BudgetItem(BaseModel):
    category: str
    amount: float
    note: str = ""


class DayPlan(BaseModel):
    day: int
    title: str = ""
    activities: list[str] = Field(default_factory=list)
    meals: list[str] = Field(default_factory=list)
    accommodation: str = ""
    transport: str = ""
    estimated_cost: float | None = None


class Source(BaseModel):
    title: str
    url: str


class MapLink(BaseModel):
    label: str
    url: str


class RouteStop(BaseModel):
    """目的地内的主要游览停靠点(按游览顺序),用于绘制目的地内路线。"""

    name: str
    day: int = 1


class TravelPlan(BaseModel):
    summary: str = ""
    itinerary: list[DayPlan] = Field(default_factory=list)
    budget_breakdown: list[BudgetItem] = Field(default_factory=list)
    transport_tips: list[str] = Field(default_factory=list)
    accommodation_tips: list[str] = Field(default_factory=list)
    ticket_tips: list[str] = Field(default_factory=list)
    food_tips: list[str] = Field(default_factory=list)
    pitfalls: list[str] = Field(default_factory=list)
    packing_list: list[str] = Field(default_factory=list)  # 出行必备物品清单
    best_season: str = ""  # 目的地最佳出行季节与天气提示
    sources: list[Source] = Field(default_factory=list)
    map_image: str = ""  # 城际路线图(本站静态图端点路径),由代码填充,模型不产出
    map_links: list[MapLink] = Field(default_factory=list)  # 高德导航链接,由代码填充
    route_stops: list[RouteStop] = Field(default_factory=list)  # 目的地内停靠点,模型产出
    local_map_image: str = ""  # 目的地内路线图,由代码填充
    raw: str = ""  # LLM 输出无法解析为 JSON 时保存原文,便于降级展示
