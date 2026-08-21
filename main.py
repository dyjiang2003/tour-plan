"""CLI 调试入口(无前端时验证用)。

用法:
    python main.py                              # 用内置示例跑一次
    python main.py '{"departure":"上海","destinations":["杭州","苏州"],
                     "return_to":"上海","budget":5000,"days":5,
                     "preferences":"美食、古镇"}'
"""
import asyncio
import json
import logging
import sys

from app.config import get_settings
from app.core.planner import TravelPlanner
from app.llm.factory import create_llm_provider
from app.models.request import TravelRequest

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

_EXAMPLE = {
    "departure": "上海",
    "destinations": ["杭州"],
    "return_to": "上海",
    "budget": 3000,
    "days": 3,
    "preferences": "美食、自然风光",
}


async def main():
    payload = json.loads(sys.argv[1]) if len(sys.argv) > 1 else _EXAMPLE
    req = TravelRequest(**payload)

    settings = get_settings()
    llm = create_llm_provider(settings)  # key 缺失时在此抛出清晰错误
    planner = TravelPlanner(settings, llm)

    print(f"需求:{req.model_dump_json()}\n检索并生成中,请稍候……\n")
    plan = await planner.plan(req)
    print(f"检索完成:引用来源 {len(plan.sources)} 条\n")
    print(json.dumps(plan.model_dump(exclude={"raw"}), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
