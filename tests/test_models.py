"""模型校验:TravelPlan(含 packing_list/best_season/map_*)与 TravelRequest。"""
import pytest
from pydantic import ValidationError

import app.models.plan as plan_models
from app.models.plan import TravelPlan
from app.models.request import TravelRequest

# packing_list / best_season 由并行任务在 app/models/plan.py 中新增,
# 字段未落地前相关用例跳过,落地后自动生效
_HAS_NEW_FIELDS = "packing_list" in TravelPlan.model_fields
# travelers / trip_type 由并行任务在 app/models/request.py 中新增,未落地前跳过
_HAS_TRAVELERS = "travelers" in TravelRequest.model_fields
# map_image / map_links(MapLink)由并行任务新增,未落地前跳过
MapLink = getattr(plan_models, "MapLink", None)
_HAS_MAP_FIELDS = (
    {"map_image", "map_links"} <= set(TravelPlan.model_fields) and MapLink is not None
)


def test_travel_plan_defaults():
    plan = TravelPlan()
    assert plan.summary == ""
    assert plan.itinerary == []
    assert plan.budget_breakdown == []
    assert plan.sources == []
    assert plan.raw == ""


@pytest.mark.skipif(not _HAS_NEW_FIELDS, reason="plan.py 尚未新增 packing_list/best_season")
def test_travel_plan_packing_list_and_best_season():
    plan = TravelPlan(
        summary="西安四日游",
        packing_list=["身份证", "充电宝", "防晒霜"],
        best_season="春秋两季最佳",
    )
    assert plan.packing_list == ["身份证", "充电宝", "防晒霜"]
    assert plan.best_season == "春秋两季最佳"


@pytest.mark.skipif(not _HAS_NEW_FIELDS, reason="plan.py 尚未新增 packing_list/best_season")
def test_travel_plan_new_fields_defaults():
    plan = TravelPlan()
    assert plan.packing_list == []
    assert plan.best_season == ""


@pytest.mark.skipif(not _HAS_MAP_FIELDS, reason="plan.py 尚未新增 map_image/map_links")
def test_travel_plan_map_fields_defaults():
    plan = TravelPlan()
    assert plan.map_image == ""
    assert plan.map_links == []


@pytest.mark.skipif(not _HAS_MAP_FIELDS, reason="plan.py 尚未新增 map_image/map_links")
def test_travel_plan_map_fields_construct():
    plan = TravelPlan(
        map_image="/api/v1/img?u=https%3A%2F%2Frestapi.amap.com%2Fv3%2Fstaticmap%3Fx",
        map_links=[
            MapLink(
                label="成都 → 大理",
                url="https://uri.amap.com/navigation?from=104.0,30.5,成都&to=100.2,25.6,大理",
            )
        ],
    )
    assert plan.map_image.startswith("/api/v1/img?u=")
    assert len(plan.map_links) == 1
    assert plan.map_links[0].label == "成都 → 大理"
    assert "from=" in plan.map_links[0].url and "to=" in plan.map_links[0].url


def _valid_req(**kw) -> dict:
    base = dict(
        departure="北京",
        destinations=["西安"],
        return_to="北京",
        budget=5000,
        days=4,
    )
    base.update(kw)
    return base


def test_travel_request_valid():
    req = TravelRequest(**_valid_req())
    assert req.preferences == ""
    assert req.start_date is None


def test_travel_request_negative_budget_rejected():
    with pytest.raises(ValidationError):
        TravelRequest(**_valid_req(budget=-100))
    with pytest.raises(ValidationError):
        TravelRequest(**_valid_req(budget=0))


def test_travel_request_empty_destinations_rejected():
    with pytest.raises(ValidationError):
        TravelRequest(**_valid_req(destinations=[]))


def test_travel_request_invalid_days_rejected():
    with pytest.raises(ValidationError):
        TravelRequest(**_valid_req(days=0))


@pytest.mark.skipif(not _HAS_TRAVELERS, reason="request.py 尚未新增 travelers/trip_type")
def test_travel_request_travelers_and_trip_type_defaults():
    req = TravelRequest(**_valid_req())
    assert req.travelers == 1
    assert req.trip_type == ""


@pytest.mark.skipif(not _HAS_TRAVELERS, reason="request.py 尚未新增 travelers/trip_type")
def test_travel_request_travelers_zero_rejected():
    with pytest.raises(ValidationError):
        TravelRequest(**_valid_req(travelers=0))
