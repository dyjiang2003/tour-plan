"""用户输入的旅行需求。"""
from datetime import date

from pydantic import BaseModel, Field


class TravelRequest(BaseModel):
    departure: str = Field(..., description="出发地(1个)")
    destinations: list[str] = Field(..., min_length=1, description="目的地(允许多个)")
    return_to: str = Field(..., description="返回地(1个)")
    budget: float = Field(..., gt=0, description="总预算(元)")
    days: int = Field(..., gt=0, description="游玩天数")
    preferences: str = Field("", description="个人偏好,如:美食、亲子、穷游、摄影")
    travelers: int = Field(1, ge=1, description="出游人数")
    trip_type: str = Field("", description="出游类型,如:独自/情侣/亲子/带老人/朋友/团建")
    start_date: date | None = Field(
        None, description="出行日期(可选),用于查询真实票价;不填则以7天后为采样参考"
    )
