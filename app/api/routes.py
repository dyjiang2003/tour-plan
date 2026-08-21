"""对外 HTTP 接口。网页前端走 /plan/tasks + SSE;同步 /plan 保留给脚本调用;
对话式规划走 /chat/sessions 系列端点,凑齐槽位后复用任务机制生成攻略。"""
import asyncio
import json
import re
import time
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.core.planner import TravelPlanner
from app.llm.base import LLMError
from app.llm.factory import create_llm_provider
from app.models.plan import TravelPlan
from app.models.request import TravelRequest
from app.platforms.registry import PlatformRegistry

router = APIRouter()


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("/config/providers")
async def providers(settings: Settings = Depends(get_settings)):
    """查看当前 LLM / 搜索 provider 配置(不回显 key)。"""
    return {
        "llm_provider": settings.llm_provider,
        "llm_base_url": settings.llm_base_url,
        "llm_model": settings.llm_model,
        "llm_configured": bool(settings.llm_api_key),
        "search_provider": settings.search_provider,
        "tavily_configured": bool(settings.tavily_api_key),
        "enabled_platforms": settings.enabled_platforms,
    }


@router.get("/platforms")
async def platforms(settings: Settings = Depends(get_settings)):
    """各平台启用状态/登录态/今日请求量(不含任何 cookie 内容)。"""
    return {"platforms": PlatformRegistry(settings).status()}


@router.post("/plan", response_model=TravelPlan)
async def create_plan(
    req: TravelRequest, settings: Settings = Depends(get_settings)
):
    """生成旅行攻略(同步,会阻塞数分钟;前端请用 /plan/tasks + SSE)。"""
    try:
        llm = create_llm_provider(settings)
    except LLMError as e:
        raise HTTPException(status_code=503, detail=str(e))
    planner = TravelPlanner(settings, llm)
    try:
        return await planner.plan(req)
    except LLMError as e:
        raise HTTPException(status_code=502, detail=str(e))


# ===== 任务 + SSE(网页前端用)=====

_TASKS: dict[str, dict] = {}
_TASK_TTL = 3600  # 任务结果保留 1 小时


def _cleanup_tasks() -> None:
    now = time.time()
    for tid in [t for t, v in _TASKS.items() if now - v["created"] > _TASK_TTL]:
        _TASKS.pop(tid, None)


def _spawn_plan_task(req: TravelRequest, settings: Settings) -> str:
    """创建攻略生成任务并注册到 _TASKS,返回 task_id(表单/对话两处复用)。"""
    try:
        llm = create_llm_provider(settings)
    except LLMError as e:
        raise HTTPException(status_code=503, detail=str(e))
    _cleanup_tasks()
    task_id = uuid.uuid4().hex[:12]
    queue: asyncio.Queue = asyncio.Queue()
    _TASKS[task_id] = {
        "queue": queue,
        "created": time.time(),
        "status": "running",  # running / done / error / cancelled
        "plan": None,
        "message": None,
        "task": None,  # asyncio task 引用,用于取消
    }
    planner = TravelPlanner(settings, llm)

    async def run():
        entry = _TASKS[task_id]

        def on_event(event, data):
            queue.put_nowait({"event": event, "data": data})

        try:
            plan = await planner.plan(req, on_event=on_event)
            entry["status"] = "done"
            entry["plan"] = plan.model_dump()  # 结果存入任务表,刷新后可找回
            queue.put_nowait({"event": "done", "data": {"plan": entry["plan"]}})
        except asyncio.CancelledError:
            entry["status"] = "cancelled"
            raise
        except Exception as e:
            entry["status"] = "error"
            entry["message"] = str(e)
            queue.put_nowait({"event": "error", "data": {"message": str(e)}})
        finally:
            queue.put_nowait(None)  # 流结束信号

    _TASKS[task_id]["task"] = asyncio.create_task(run())
    return task_id


@router.post("/plan/tasks")
async def create_plan_task(
    req: TravelRequest, settings: Settings = Depends(get_settings)
):
    """创建攻略生成任务,立即返回 task_id;用 GET /plan/tasks/{id}/events 订阅进度。"""
    return {"task_id": _spawn_plan_task(req, settings)}


@router.get("/plan/tasks/{task_id}")
async def get_plan_task(task_id: str):
    """查询任务状态与结果(刷新页面后找回已生成的攻略)。"""
    task = _TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return {
        "task_id": task_id,
        "status": task["status"],
        "plan": task["plan"],
        "message": task["message"],
    }


@router.delete("/plan/tasks/{task_id}")
async def delete_plan_task(task_id: str):
    """取消任务:中断后台生成并移除任务记录。"""
    task = _TASKS.pop(task_id, None)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    runner = task.get("task")
    if runner and not runner.done():
        runner.cancel()
    return {"task_id": task_id, "status": "cancelled"}


@router.get("/plan/tasks/{task_id}/events")
async def plan_task_events(task_id: str):
    """SSE 事件流:stage(阶段)/ source(来源)/ done(结果)/ error。"""
    task = _TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")

    async def stream():
        while True:
            item = await task["queue"].get()
            if item is None:
                break
            yield (
                f"event: {item['event']}\n"
                f"data: {json.dumps(item['data'], ensure_ascii=False)}\n\n"
            )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ===== 对话式规划(LLM 逐步收集槽位,凑齐后复用任务机制)=====

_CHAT_SESSIONS: set[str] = set()  # 本进程签发过的 session_id,用于 404 判断
_ENGINE = None  # ChatEngine 惰性单例


def _make_image_resolver(settings: Settings):
    """惰性创建 ImageResolver;模块/类未就绪时返回 None,不影响对话主流程。"""
    try:
        from app.search.images import ImageResolver
    except ImportError:
        return None
    try:
        # 图片搜索是匿名无账号的,不需要账号级慢限速;用独立快限速避免卡片拖慢对话
        from pathlib import Path

        from app.platforms.ratelimit import RateLimiter

        limiter = RateLimiter(
            Path(settings.secrets_dir) / "ratelimit.json",
            min_interval=0.5,
            max_interval=1.5,
            max_per_day=500,
        )
        return ImageResolver(settings, limiter)
    except Exception:
        return None


def _get_engine(settings: Settings):
    """取 ChatEngine 单例;延迟导入,避免对话模块未就绪时影响其他端点。"""
    global _ENGINE
    if _ENGINE is None:
        from app.core.chat_planner import ChatEngine

        try:
            llm = create_llm_provider(settings)
        except LLMError as e:
            raise HTTPException(status_code=503, detail=str(e))
        try:
            _ENGINE = ChatEngine(
                settings, llm, image_resolver=_make_image_resolver(settings)
            )
        except TypeError:
            _ENGINE = ChatEngine(settings, llm)  # 引擎未升级签名时的兼容
    return _ENGINE


class _ChatMessageIn(BaseModel):
    message: str


@router.post("/chat/sessions")
async def create_chat_session(settings: Settings = Depends(get_settings)):
    """开启对话会话,返回 session_id 与开场白(含快捷回复)。"""
    engine = _get_engine(settings)
    session_id = uuid.uuid4().hex[:12]
    turn = await engine.opening(session_id)
    _CHAT_SESSIONS.add(session_id)
    return {"session_id": session_id, "turn": turn}


@router.post("/chat/sessions/{session_id}/messages")
async def send_chat_message(
    session_id: str,
    body: _ChatMessageIn,
    settings: Settings = Depends(get_settings),
):
    """发送一轮用户消息,返回引擎回复(含快捷回复与槽位进度)。"""
    if session_id not in _CHAT_SESSIONS:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    engine = _get_engine(settings)
    turn = await engine.reply(session_id, body.message)
    return {"turn": turn}


def _sse(event: str, data) -> str:
    """格式化一条 SSE 消息。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/chat/sessions/{session_id}/stream")
async def stream_chat_message(
    session_id: str, message: str, settings: Settings = Depends(get_settings)
):
    """SSE 流式对话:token(逐字正文) → turn(整轮结果);GET 便于前端 EventSource。"""
    if session_id not in _CHAT_SESSIONS:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    engine = _get_engine(settings)

    async def stream():
        reply_stream = getattr(engine, "reply_stream", None)
        if reply_stream is None:
            yield _sse("error", {"message": "对话流式能力未就绪"})
            return
        try:
            async for item in reply_stream(session_id, message):
                yield _sse(item["event"], item["data"])
        except Exception as e:
            yield _sse("error", {"message": str(e)})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/sessions/{session_id}/plan")
async def create_chat_plan(
    session_id: str, settings: Settings = Depends(get_settings)
):
    """槽位凑齐后,用对话收集到的 TravelRequest 创建攻略生成任务。"""
    if session_id not in _CHAT_SESSIONS:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    engine = _get_engine(settings)
    req = engine.get_request(session_id)
    if req is None:
        raise HTTPException(status_code=409, detail="信息不足,请继续对话完善行程需求")
    return {"task_id": _spawn_plan_task(req, settings)}


# ===== 图片代理(前端图片卡经后端转发外链图片,绕过防盗链)=====

_IMG_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_IMG_MAX_BYTES = 3 * 1024 * 1024  # 单图上限 3MB


@router.get("/img")
async def proxy_image(u: str):
    """转发第三方图片:仅允许 http/https,响应必须是 image/* 且不超过 3MB。"""
    if not u.startswith(("http://", "https://")):
        raise HTTPException(status_code=404, detail="图片地址无效")
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": _IMG_UA}, timeout=5.0, follow_redirects=True
        ) as client:
            resp = await client.get(u)
        content_type = resp.headers.get("content-type", "")
        if (
            resp.status_code != 200
            or not content_type.startswith("image/")
            or len(resp.content) > _IMG_MAX_BYTES
        ):
            raise HTTPException(status_code=404, detail="图片获取失败")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=404, detail="图片获取失败")
    return Response(
        content=resp.content,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


_LOCS_RE = re.compile(r"^[\d.,;\-]+$")


@router.get("/amap/staticmap")
async def amap_staticmap(locs: str, settings: Settings = Depends(get_settings)):
    """静态路线图:服务端用 key 拼上游 URL 并取图,key 不下发到前端。"""
    if (
        not settings.amap_api_key
        or not locs
        or len(locs) > 500
        or not _LOCS_RE.match(locs)
    ):
        raise HTTPException(status_code=404, detail="地图不可用")
    from app.platforms.amap import staticmap_upstream_url

    url = staticmap_upstream_url(settings.amap_api_key, locs)
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": _IMG_UA}, timeout=10.0, follow_redirects=True
        ) as client:
            resp = await client.get(url)
        content_type = resp.headers.get("content-type", "")
        if resp.status_code != 200 or not content_type.startswith("image/"):
            raise HTTPException(status_code=404, detail="地图获取失败")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=404, detail="地图获取失败")
    return Response(
        content=resp.content,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )
