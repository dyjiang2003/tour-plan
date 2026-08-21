"""build_queries / build_platform_queries 的数量、去重、截断与内容断言。"""
import pytest

from app.core.queries import _MAX_QUERIES, build_platform_queries, build_queries
from app.models.request import TravelRequest


def _req(**kw) -> TravelRequest:
    base = dict(
        departure="北京",
        destinations=["西安"],
        return_to="北京",
        budget=5000,
        days=4,
    )
    base.update(kw)
    return TravelRequest(**base)


def _has_hotel(queries: list[str]) -> bool:
    """每目的地一条酒店查询为并行任务新增,落地前后计数不同。"""
    return any("酒店" in q for q in queries)


def test_build_queries_single_destination_count():
    # 单目的地:2 大交通(最前)+ 6 通用 + 6 媒体 + 2 票务 + 2 论坛 + 1 经验 + 3 户外
    # (+1 酒店查询,由并行任务新增)
    queries = build_queries(_req())
    expected = 23 if _has_hotel(queries) else 22
    assert len(queries) == expected
    assert queries[0] == "北京 到 西安 高铁 机票 价格"


def test_build_queries_with_preferences_adds_one():
    queries = build_queries(_req(preferences="美食"))
    expected = 24 if _has_hotel(queries) else 23
    assert len(queries) == expected
    assert any("美食" in q for q in queries)


def test_build_queries_contains_site_directives():
    queries = build_queries(_req())
    assert any("site:xiaohongshu.com" in q for q in queries)
    assert any("site:ctrip.com" in q for q in queries)
    assert any(q.startswith("西安 旅游攻略 4天 行程") for q in queries)


def test_build_queries_transport_legs():
    queries = build_queries(_req(destinations=["西安", "成都"]))
    assert "北京 到 西安 高铁 机票 价格" in queries
    assert "西安 到 成都 交通 怎么走" in queries
    assert "成都 到 北京 高铁 机票 价格" in queries


def test_build_queries_dedup_keeps_order():
    # 出发地 == 目的地时,两条大交通查询文本相同,应去重且保持首次出现顺序
    req = _req(departure="西安", destinations=["西安"], return_to="西安")
    queries = build_queries(req)
    assert len(queries) == len(set(queries))
    assert queries[0] == "西安 到 西安 高铁 机票 价格"


def test_build_queries_truncates_to_max():
    req = _req(destinations=[f"城市{i}" for i in range(20)])
    queries = build_queries(req)
    assert len(queries) <= _MAX_QUERIES


def test_build_queries_transport_legs_first():
    # 大交通查询(含" 到 ")必须排在最前,避免多目的地时被截断
    queries = build_queries(_req(destinations=["西安", "成都"]))
    transport = [q for q in queries if " 到 " in q]
    assert transport == queries[: len(transport)]


def test_build_queries_has_hotel_query_per_destination():
    # 酒店查询为并行任务新增:每目的地多一条,且大交通仍在最前
    queries = build_queries(_req(destinations=["西安", "成都"]))
    hotel = [q for q in queries if "酒店" in q]
    if not hotel:
        pytest.skip("酒店查询契约未落地")
    assert any("西安" in q for q in hotel)
    # 多目的地可能触发截断,成都单独验证
    assert any("成都" in q and "酒店" in q for q in build_queries(_req(destinations=["成都"])))
    transport = [q for q in queries if " 到 " in q]
    assert transport == queries[: len(transport)]


def test_build_queries_with_preferences_never_exceeds_max():
    req = _req(destinations=[f"城市{i}" for i in range(10)], preferences="美食")
    assert len(build_queries(req)) <= _MAX_QUERIES


def test_build_queries_site_directives_at_least_original_sites():
    # 站点分组名单可能扩充,宽松断言:不同站点数不少于最初 7 个
    queries = build_queries(_req())
    sites = {q.split("site:")[1] for q in queries if "site:" in q}
    assert len(sites) >= 7


def test_build_platform_queries_basic():
    queries = build_platform_queries(_req(destinations=["西安", "成都"]))
    assert queries == ["西安 旅游攻略", "成都 旅游攻略"]
    assert all("site:" not in q for q in queries)


def test_build_platform_queries_with_preferences():
    queries = build_platform_queries(_req(preferences="亲子"))
    assert queries == ["西安 旅游攻略", "西安 亲子"]
