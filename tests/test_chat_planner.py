"""对话规划引擎(ChatEngine)离线测试:全部 mock LLM,不打真实 API。

覆盖本次对话模式升级的契约:时间校准、启发式双模型路由、流式输出重组、
无分隔符降级、图片卡片。上游未落地的部分用守卫跳过,保证本文件独立可跑。
"""
import asyncio
import inspect
import json
from datetime import date

import pytest

# 契约文件由并行任务提供,未落地前整文件跳过
chat_models = pytest.importorskip("app.models.chat")
chat_planner = pytest.importorskip("app.core.chat_planner")

from app.config import Settings
from app.llm.base import LLMProvider
from app.models.request import TravelRequest

ChatSlots = chat_models.ChatSlots
ChatTurnOut = chat_models.ChatTurnOut
ChatEngine = chat_planner.ChatEngine

# 开场白:引擎可能用 LLM 生成,也可能是固定文案,两种实现都要过
OPENING_OUT = json.dumps({
    "reply": "你好!我是旅行规划助手。这次想从哪里出发、去哪里玩?",
    "suggested_replies": ["北京出发去西安", "上海出发去杭州"],
    "ready": False,
    "slots": {},
}, ensure_ascii=False)

# 第一轮:用户给出出发地+目的地
TURN1_OUT = json.dumps({
    "reply": "从北京去西安,不错的选择!打算玩几天呢?",
    "suggested_replies": ["3天", "4天", "5天"],
    "ready": False,
    "slots": {"departure": "北京", "destinations": ["西安"]},
}, ensure_ascii=False)

# 第二轮:补齐天数与预算,信息齐 ready=true
TURN2_OUT = json.dumps({
    "reply": "好的,4天行程、预算5000元,信息齐了,这就为你生成攻略!",
    "suggested_replies": ["生成攻略"],
    "ready": True,
    "slots": {"days": 4, "budget": 5000},
}, ensure_ascii=False)

# 非 JSON 输出:测降级路径
NOT_JSON = "抱歉,我没太听懂,能再具体说说你想去哪里吗?"


class FakeLLM(LLMProvider):
    """按队列依次返回预置文本的假 LLM,并记录调用(含 fast 路由参数)。"""

    def __init__(self, outputs: list[str] = (), stream_chunks: list[str] = ()):
        self._outputs = list(outputs)
        self._stream_chunks = list(stream_chunks)
        self.calls: list[tuple[str, str]] = []
        self.fast_flags: list[bool] = []
        self.stream_calls: list[tuple[str, str]] = []

    async def chat(self, system: str, user: str, fast: bool = False) -> str:
        self.calls.append((system, user))
        self.fast_flags.append(fast)
        return self._outputs.pop(0) if self._outputs else ""

    async def chat_stream(self, system: str, user: str, fast: bool = False):
        self.stream_calls.append((system, user))
        self.fast_flags.append(fast)
        for chunk in self._stream_chunks:
            yield chunk


def _engine(outputs: list[str]) -> ChatEngine:
    return ChatEngine(Settings(), FakeLLM(outputs))


def test_opening_returns_turn_out_with_reply():
    async def run():
        engine = _engine([OPENING_OUT])
        turn = await engine.opening("s1")
        assert isinstance(turn, ChatTurnOut)
        assert turn.reply.strip() != ""

    asyncio.run(run())


def test_two_turns_accumulate_slots_and_ready_flips():
    async def run():
        engine = _engine([TURN1_OUT, TURN2_OUT])
        t1 = await engine.reply("s1", "我想从北京去西安玩")
        assert t1.ready is False
        assert t1.slots.departure == "北京"
        assert t1.slots.destinations == ["西安"]

        t2 = await engine.reply("s1", "玩4天,预算5000")
        assert t2.ready is True
        assert t2.slots.days == 4

    asyncio.run(run())


def test_get_request_assembles_travel_request_with_defaults():
    async def run():
        engine = _engine([TURN1_OUT, TURN2_OUT])
        await engine.reply("s1", "我想从北京去西安玩")
        await engine.reply("s1", "玩4天,预算5000")
        return engine.get_request("s1")

    req = asyncio.run(run())
    assert isinstance(req, TravelRequest)
    assert req.departure == "北京"
    assert req.destinations == ["西安"]
    assert req.days == 4
    assert req.budget == 5000
    # 对话中没提返回地与人数,应取默认值
    assert req.return_to == "北京"
    assert req.travelers == 1


def test_non_json_llm_output_degrades_gracefully():
    async def run():
        engine = _engine([NOT_JSON])
        turn = await engine.reply("s1", "你好")  # 不应抛异常
        assert turn.ready is False
        assert NOT_JSON in turn.reply  # 原文进 reply

    asyncio.run(run())


def test_slots_merge_keeps_history_across_turns():
    async def run():
        engine = _engine([TURN1_OUT, TURN2_OUT])
        await engine.reply("s1", "我想从北京去西安玩")
        t2 = await engine.reply("s1", "玩4天,预算5000")
        # 第二轮的累积槽位里第一轮给的值仍在
        assert t2.slots.departure == "北京"
        assert t2.slots.destinations == ["西安"]
        assert t2.slots.days == 4

    asyncio.run(run())


# ---------- 本次升级:时间校准 / 启发式路由 / 流式输出 / 图片卡片 ----------

# 流式输出:正文 + 分隔符 + JSON,分隔符故意切在两个 chunk 中间
STREAM_BODY = "好的,4天行程、预算5000元,信息齐了,这就为你生成攻略!"
STREAM_JSON = json.dumps({
    "reply": STREAM_BODY,
    "suggested_replies": ["生成攻略"],
    "ready": True,
    "slots": {"days": 4, "budget": 5000},
}, ensure_ascii=False)
STREAM_CHUNKS = [
    STREAM_BODY[:5], STREAM_BODY[5:11], STREAM_BODY[11:],
    "\n<<<JS", "ON>>>",  # <<<JSON>>> 被切在两个 chunk 中间
    STREAM_JSON,
]

# 带推荐地点的一轮:信息齐 ready=true,recommend_places 触发图片卡
CARD_TURN_OUT = json.dumps({
    "reply": "好的,4天行程、预算5000元,信息齐了,这就为你生成攻略!",
    "suggested_replies": ["生成攻略"],
    "ready": True,
    "slots": {"days": 4, "budget": 5000},
    "recommend_places": [{"name": "大雁塔", "subtitle": "西安地标"}],
}, ensure_ascii=False)


def _llm_contract_ready() -> bool:
    """上游契约:LLMProvider.chat 增加 fast 路由参数(随本次升级一起落地)。"""
    return "fast" in inspect.signature(LLMProvider.chat).parameters


def _cards_contract_ready() -> bool:
    """上游契约:PlaceCard 模型 + ChatTurnOut.cards + ChatEngine(image_resolver=...)。"""
    return (
        getattr(chat_models, "PlaceCard", None) is not None
        and "cards" in ChatTurnOut.model_fields
        and "image_resolver" in inspect.signature(ChatEngine.__init__).parameters
    )


class _AwaitableStr(str):
    """既是 str 又可 await,兼容 resolver 同步/异步两种实现。"""

    def __await__(self):
        yield
        return str(self)


class _AwaitableList(list):
    """既是 list 又可 await,兼容 resolver 同步/异步两种实现。"""

    def __await__(self):
        yield
        return self


class FakeImageResolver:
    """假图片解析器:photos_for 返回预置图片字典(title/subtitle/image_url/url)。

    raises=True 时 photos_for 直接抛错,模拟解析器整体失败。
    """

    def __init__(self, photos: list[dict], raises: bool = False):
        self._photos = photos
        self._raises = raises
        self.calls: list[tuple] = []

    def photo_for(self, name: str, city: str = ""):
        self.calls.append((name, city))
        return _AwaitableStr(self._photos[0].get("image_url", "") if self._photos else "")

    def photos_for(self, places, city: str = ""):
        self.calls.append((list(places), city))
        if self._raises:
            raise RuntimeError("resolver down")
        return _AwaitableList(self._photos)


# photos_for 的单条返回结构(与 ImageResolver 契约一致)
_SAMPLE_PHOTO = {
    "title": "大雁塔", "subtitle": "西安地标",
    "image_url": "https://img.example/dy.jpg", "url": "https://page.example/dy",
}


def test_system_prompt_contains_today():
    """时间校准:reply 后 LLM 收到的 system 应含今天日期,模型才知道『今天几号』。"""
    if not _llm_contract_ready():
        pytest.skip("LLM fast 契约未落地,时间校准随同一升级提供")

    async def run():
        llm = FakeLLM([TURN1_OUT])
        engine = ChatEngine(Settings(), llm)
        await engine.reply("s1", "我想从北京去西安玩")
        return llm.calls[-1][0]

    system = asyncio.run(run())
    assert date.today().isoformat() in system


def test_heuristic_fast_model_routing():
    """启发式双模型路由:短答走快速模型(fast=True),复杂轮走高级模型。"""
    if not _llm_contract_ready():
        pytest.skip("LLMProvider.chat 尚无 fast 参数")

    async def run():
        llm = FakeLLM([TURN1_OUT, TURN1_OUT])
        engine = ChatEngine(Settings(), llm)
        await engine.reply("s1", "好的")
        await engine.reply("s1", "帮我对比一下杭州和苏州,详细规划一下行程")
        return llm.fast_flags

    flags = asyncio.run(run())
    assert flags[0] is True
    assert flags[1] is False


def test_reply_stream_reassembles_split_separator():
    """流式重组:分隔符被切在两个 chunk 中间时,token 拼回正文、turn 解析正确。"""
    if not hasattr(ChatEngine, "reply_stream"):
        pytest.skip("ChatEngine.reply_stream 未就绪")

    async def run():
        llm = FakeLLM([TURN1_OUT], stream_chunks=STREAM_CHUNKS)
        engine = ChatEngine(Settings(), llm)
        await engine.reply("s1", "我想从北京去西安玩")  # 先埋下出发地/目的地
        return [event async for event in engine.reply_stream("s1", "玩4天,预算5000")]

    events = asyncio.run(run())
    assert events[-1]["event"] == "turn"
    tokens = "".join(e["data"]["text"] for e in events if e["event"] == "token")
    assert tokens.rstrip("\n") == STREAM_BODY  # 分隔符前的正文逐字流出
    data = events[-1]["data"]
    assert data["ready"] is True
    assert data["slots"]["days"] == 4
    assert data["slots"]["departure"] == "北京"  # 累计槽位不丢


def test_reply_stream_without_separator_degrades():
    """降级:模型输出没有分隔符时,ready=False 且原文进 reply。"""
    if not hasattr(ChatEngine, "reply_stream"):
        pytest.skip("ChatEngine.reply_stream 未就绪")

    async def run():
        llm = FakeLLM(stream_chunks=["抱歉,", "我没太听懂,", "能再具体说说吗?"])
        engine = ChatEngine(Settings(), llm)
        return [event async for event in engine.reply_stream("s1", "你好")]

    events = asyncio.run(run())
    turn = events[-1]
    assert turn["event"] == "turn"
    assert turn["data"]["ready"] is False
    assert "抱歉,我没太听懂,能再具体说说吗?" in turn["data"]["reply"]


def test_turn_cards_use_resolver_photos():
    """图片卡片:resolver 返回带图卡片时,turn.cards 结构正确。"""
    if not _cards_contract_ready():
        pytest.skip("图片卡片契约(PlaceCard/cards/image_resolver)未就绪")

    async def run():
        llm = FakeLLM([TURN1_OUT, CARD_TURN_OUT])
        engine = ChatEngine(
            Settings(), llm, image_resolver=FakeImageResolver([_SAMPLE_PHOTO])
        )
        await engine.reply("s1", "我想从北京去西安玩")
        return await engine.reply("s1", "玩4天,预算5000")

    turn = asyncio.run(run())
    assert turn.ready is True
    assert len(turn.cards) == 1
    card = turn.cards[0]
    assert card.title == "大雁塔"
    assert card.subtitle == "西安地标"
    assert card.image_url == "https://img.example/dy.jpg"
    assert card.url == "https://page.example/dy"


def test_turn_cards_without_resolver_have_empty_image_url():
    """图片卡片:resolver=None 时卡片骨架仍在,但 image_url 为空串。"""
    if not _cards_contract_ready():
        pytest.skip("图片卡片契约(PlaceCard/cards/image_resolver)未就绪")

    async def run():
        llm = FakeLLM([TURN1_OUT, CARD_TURN_OUT])
        engine = ChatEngine(Settings(), llm)  # image_resolver 缺省为 None
        await engine.reply("s1", "我想从北京去西安玩")
        return await engine.reply("s1", "玩4天,预算5000")

    turn = asyncio.run(run())
    assert len(turn.cards) == 1
    card = turn.cards[0]
    assert card.title == "大雁塔"  # 卡片骨架仍在
    assert card.image_url == ""


# ---------- 本轮升级:骨架卡片保底 ----------
# 契约:recommend_places 非空时,即使 resolver=None / 一张图都没拿到,
# 也必须输出骨架 PlaceCard(image_url='');字段缺失/空列表才给 []

# resolver 一张图都没返回(空列表)的一轮,与 CARD_TURN_OUT 同结构
NO_NAME_TURN_OUT = json.dumps({
    "reply": "这几个地方都值得去!",
    "suggested_replies": ["生成攻略"],
    "ready": False,
    "slots": {"days": 4, "budget": 5000},
    "recommend_places": [{"subtitle": "没名字"}],  # 条目缺 name,应被过滤
}, ensure_ascii=False)

# recommend_places 为空列表的一轮
EMPTY_PLACES_TURN_OUT = json.dumps({
    "reply": "好的,信息齐了!",
    "suggested_replies": ["生成攻略"],
    "ready": False,
    "slots": {"days": 4, "budget": 5000},
    "recommend_places": [],
}, ensure_ascii=False)

# 没有 recommend_places 字段的一轮
MISSING_PLACES_TURN_OUT = json.dumps({
    "reply": "好的,信息齐了!",
    "suggested_replies": ["生成攻略"],
    "ready": False,
    "slots": {"days": 4, "budget": 5000},
}, ensure_ascii=False)


def test_turn_cards_skeleton_when_resolver_returns_nothing():
    """骨架保底:resolver 一张图都没拿到时,卡片仍在、image_url 为空串。"""
    if not _cards_contract_ready():
        pytest.skip("图片卡片契约(PlaceCard/cards/image_resolver)未就绪")

    async def run():
        llm = FakeLLM([TURN1_OUT, CARD_TURN_OUT])
        engine = ChatEngine(Settings(), llm, image_resolver=FakeImageResolver([]))
        await engine.reply("s1", "我想从北京去西安玩")
        return await engine.reply("s1", "玩4天,预算5000")

    turn = asyncio.run(run())
    assert len(turn.cards) == 1
    card = turn.cards[0]
    assert card.title == "大雁塔"  # 回退到 recommend_places 的名称
    assert card.subtitle == "西安地标"
    assert card.image_url == ""


def test_turn_cards_skeleton_when_resolver_raises():
    """骨架保底:resolver 抛异常时降级为无图骨架卡,不影响整轮输出。"""
    if not _cards_contract_ready():
        pytest.skip("图片卡片契约(PlaceCard/cards/image_resolver)未就绪")

    async def run():
        llm = FakeLLM([TURN1_OUT, CARD_TURN_OUT])
        engine = ChatEngine(
            Settings(), llm, image_resolver=FakeImageResolver([_SAMPLE_PHOTO], raises=True)
        )
        await engine.reply("s1", "我想从北京去西安玩")
        return await engine.reply("s1", "玩4天,预算5000")

    turn = asyncio.run(run())
    assert len(turn.cards) == 1
    assert turn.cards[0].title == "大雁塔"
    assert turn.cards[0].image_url == ""


def test_turn_cards_empty_only_when_places_missing():
    """契约:recommend_places 字段缺失/空列表/条目缺 name 时才给 []。"""
    if not _cards_contract_ready():
        pytest.skip("图片卡片契约(PlaceCard/cards/image_resolver)未就绪")

    async def run():
        llm = FakeLLM([EMPTY_PLACES_TURN_OUT, MISSING_PLACES_TURN_OUT, NO_NAME_TURN_OUT])
        engine = ChatEngine(
            Settings(), llm, image_resolver=FakeImageResolver([_SAMPLE_PHOTO])
        )
        t1 = await engine.reply("s1", "玩4天")
        t2 = await engine.reply("s1", "预算5000")
        t3 = await engine.reply("s1", "就按这个来")
        return t1, t2, t3

    t1, t2, t3 = asyncio.run(run())
    assert t1.cards == []  # 空列表
    assert t2.cards == []  # 字段缺失
    assert t3.cards == []  # 唯一条目缺 name,被过滤后为空
