"""对话式规划:多轮对话中逐步收集的旅行需求槽位与每轮输出。"""
from pydantic import BaseModel, Field


class ChatSlots(BaseModel):
    """TravelRequest 的对话版,字段全部可选,随对话逐步填满。"""

    departure: str | None = Field(None, description="出发地")
    destinations: list[str] | None = Field(None, description="目的地(允许多个)")
    return_to: str | None = Field(None, description="返回地")
    budget: float | None = Field(None, description="总预算(元)")
    days: int | None = Field(None, description="游玩天数")
    preferences: str | None = Field(None, description="个人偏好")
    travelers: int | None = Field(None, description="出游人数")
    trip_type: str | None = Field(None, description="出游类型")
    start_date: str | None = Field(None, description="出行日期,YYYY-MM-DD")


class PlaceCard(BaseModel):
    """推荐地点图片卡:title 为地点名,image_url 为空表示无图。"""

    title: str
    subtitle: str = ""
    image_url: str = ""
    url: str = ""


class ChatTurnOut(BaseModel):
    """对话引擎每轮的输出:回复文本、快捷回复、是否可生成攻略、已收集槽位、地点卡。"""

    reply: str = ""
    suggested_replies: list[str] = Field(default_factory=list)
    ready: bool = False
    slots: ChatSlots = Field(default_factory=ChatSlots)
    cards: list[PlaceCard] = Field(default_factory=list)
