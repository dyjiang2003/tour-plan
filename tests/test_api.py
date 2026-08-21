"""HTTP 接口:health / config/providers / plan/tasks(离线,LLM 与规划器均 mock)。"""
import time

import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.api.server import create_app
from app.core.planner import TravelPlanner
from app.models.plan import TravelPlan


@pytest.fixture()
def client():
    with TestClient(create_app()) as c:
        yield c


def test_health(client):
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_config_providers(client):
    resp = client.get("/api/v1/config/providers")
    assert resp.status_code == 200
    data = resp.json()
    for key in (
        "llm_provider",
        "llm_base_url",
        "llm_model",
        "llm_configured",
        "search_provider",
        "tavily_configured",
        "enabled_platforms",
    ):
        assert key in data
    # 不回显任何密钥明文
    assert "llm_api_key" not in data
    assert "tavily_api_key" not in data
    assert "cookie_encryption_key" not in data


def test_create_plan_task_returns_task_id(client, monkeypatch):
    # 离线替身:不创建真实 LLM,不发起任何检索/网络请求
    monkeypatch.setattr(routes, "create_llm_provider", lambda settings: object())

    async def fake_plan(self, req, on_event=None):
        return TravelPlan(summary="测试攻略")

    monkeypatch.setattr(TravelPlanner, "plan", fake_plan)

    resp = client.post(
        "/api/v1/plan/tasks",
        json={
            "departure": "北京",
            "destinations": ["西安"],
            "return_to": "北京",
            "budget": 5000,
            "days": 4,
        },
    )
    assert resp.status_code == 200
    task_id = resp.json().get("task_id")
    assert task_id

    # 后台任务很快完成,轮询确认状态与结果
    for _ in range(50):
        status = client.get(f"/api/v1/plan/tasks/{task_id}").json()
        if status["status"] == "done":
            break
        time.sleep(0.05)
    assert status["status"] == "done"
    assert status["plan"]["summary"] == "测试攻略"


def test_create_plan_task_invalid_request(client, monkeypatch):
    monkeypatch.setattr(routes, "create_llm_provider", lambda settings: object())
    resp = client.post(
        "/api/v1/plan/tasks",
        json={
            "departure": "北京",
            "destinations": [],
            "return_to": "北京",
            "budget": -1,
            "days": 4,
        },
    )
    assert resp.status_code == 422
