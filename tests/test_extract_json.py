"""_extract_json:纯 JSON、围栏、前后杂文本、含 ¥ 金额等输入的解析。"""
from app.core.planner import _extract_json


def test_pure_json():
    assert _extract_json('{"summary": "你好", "days": 3}') == {
        "summary": "你好",
        "days": 3,
    }


def test_json_fence():
    text = '```json\n{"summary": "ok"}\n```'
    assert _extract_json(text) == {"summary": "ok"}


def test_plain_fence_without_lang():
    text = '```\n{"a": 1}\n```'
    assert _extract_json(text) == {"a": 1}


def test_surrounding_prose():
    text = '好的,这是攻略:\n{"summary": "西安四日游"}\n希望对你有帮助!'
    assert _extract_json(text) == {"summary": "西安四日游"}


def test_yen_amount_inside_string():
    # "¥1,200" 这类字符串金额会被 _clean_money 归一为数字,避免 TravelPlan 校验失败
    text = '{"budget_breakdown": [{"category": "交通", "amount": "¥1,200"}]}'
    data = _extract_json(text)
    assert data["budget_breakdown"][0]["amount"] == 1200.0


def test_yen_amount_in_prose():
    text = '总预算约 ¥5000 元。{"budget": 5000, "note": "含¥800门票"} 以上。'
    data = _extract_json(text)
    assert data == {"budget": 5000, "note": "含¥800门票"}


def test_invalid_returns_none():
    assert _extract_json("这不是 JSON") is None
    assert _extract_json("") is None
    assert _extract_json("{broken json}") is None
